"""Pluggable Speech-to-Text engine (Deepgram Nova REST + local faster-whisper fallback)."""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

from .config import BotWorkerSettings, bot_settings

log = logging.getLogger("bot_worker.transcriber")

_WHISPER_LOCK = threading.Lock()
_WHISPER_MODELS: Dict[str, Any] = {}


def _get_shared_whisper_model(model_name: str) -> Any:
    """Load and cache one shared faster-whisper model per model size across all worker threads."""
    key = (model_name or "base").strip() or "base"
    with _WHISPER_LOCK:
        model = _WHISPER_MODELS.get(key)
        if model is None:
            from faster_whisper import WhisperModel  # type: ignore

            model = WhisperModel(key, device="cpu", compute_type="int8")
            _WHISPER_MODELS[key] = model
        return model


@dataclass
class TranscriptionResult:
    text: str
    provider: str
    word_count: int = 0
    error: Optional[str] = None


class AudioTranscriber:
    def __init__(self, config: Optional[BotWorkerSettings] = None) -> None:
        self.config = config or bot_settings

    async def transcribe_file(self, audio_path: Path) -> TranscriptionResult:
        if not audio_path or not audio_path.exists() or audio_path.stat().st_size < 400:
            return TranscriptionResult(text="", provider="none", word_count=0)

        provider = (self.config.stt_provider or "deepgram").lower()
        dg_key = (self.config.deepgram_api_key or "").strip()

        if provider == "deepgram" and dg_key:
            res = await self._transcribe_deepgram(audio_path, dg_key)
            if not res.error:
                return res
            log.warning("[Transcriber] Deepgram error (%s); trying whisper fallback", res.error)

        try:
            return await self._transcribe_local_whisper(audio_path)
        except Exception as exc:
            return TranscriptionResult(text="", provider=provider, error=str(exc))

    async def _transcribe_deepgram(self, audio_path: Path, api_key: str) -> TranscriptionResult:
        model = self.config.deepgram_model or "nova-3"
        language = self.config.deepgram_language or "en"
        url = (
            f"https://api.deepgram.com/v1/listen"
            f"?model={model}&language={language}&smart_format=true&punctuate=true"
        )
        ext = audio_path.suffix.lower()
        ct = "audio/webm" if ext == ".webm" else "audio/ogg" if ext == ".ogg" else "audio/wav"
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(
                    url,
                    content=audio_path.read_bytes(),
                    headers={"Authorization": f"Token {api_key}", "Content-Type": ct},
                )
            if resp.status_code >= 400:
                return TranscriptionResult(text="", provider="deepgram", error=f"HTTP {resp.status_code}")
            data = resp.json()
            alts = data.get("results", {}).get("channels", [{}])[0].get("alternatives", [{}])[0]
            txt = (alts.get("transcript") or "").strip()
            return TranscriptionResult(text=txt, provider="deepgram", word_count=len(txt.split()) if txt else 0)
        except Exception as exc:
            return TranscriptionResult(text="", provider="deepgram", error=str(exc))

    def _run_whisper_sync(self, audio_path: Path) -> str:
        model = _get_shared_whisper_model(self.config.whisper_model or "base")
        segments, _ = model.transcribe(str(audio_path), vad_filter=True)
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    async def _transcribe_local_whisper(self, audio_path: Path) -> TranscriptionResult:
        try:
            txt = await asyncio.to_thread(self._run_whisper_sync, audio_path)
            return TranscriptionResult(text=txt, provider="whisper", word_count=len(txt.split()) if txt else 0)
        except ImportError:
            return TranscriptionResult(text="", provider="none", error="faster-whisper not installed")
