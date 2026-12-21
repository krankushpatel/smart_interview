"""Audio proctoring: pure-NumPy GE2E voiceprint verification & hybrid multi-speaker detection."""
from __future__ import annotations

import asyncio
import io
import logging
import math
import struct
import threading
import time
import uuid
import wave
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np
import webrtcvad
from scipy.ndimage import binary_dilation
from scipy.signal import resample_poly

log = logging.getLogger("interview_new.speaker_monitor")

SAMPLE_RATE = 16000
MEL_WINDOW_LENGTH_MS = 25
MEL_WINDOW_STEP_MS = 10
MEL_N_CHANNELS = 40
PARTIALS_N_FRAMES = 160  # 1.6s partial windows
VAD_WINDOW_MS = 30
VAD_SAMPLES_PER_FRAME = (SAMPLE_RATE * VAD_WINDOW_MS) // 1000  # 480 samples
VAD_FRAME_BYTES = VAD_SAMPLES_PER_FRAME * 2  # 960 bytes (Int16 mono)
VAD_MOVING_AVG_WIDTH = 8
VAD_MAX_SILENCE_LENGTH = 6
AUDIO_NORM_TARGET_DBFS = -30.0
INT16_MAX = float((2**15) - 1)

WEIGHTS_PATH = Path(__file__).resolve().parents[1] / "assets" / "voice_encoder_weights.npz"

# Similarity & cooldown tuning
MIN_ENROLL_VOICED_SEC = 1.4
MIN_VERIFY_VOICED_SEC = 1.8
VOICE_MATCH_THRESHOLD = 0.64
VOICE_STRONG_MISMATCH_THRESHOLD = 0.52
MULTI_SPEAKER_CLUSTER_SIM_THRESHOLD = 0.62
MULTI_SPEAKER_CLUSTER_SEPARATION_THRESHOLD = 0.58
MULTI_SPEAKER_COOLDOWN_SEC = 25.0
VOICE_MISMATCH_COOLDOWN_SEC = 25.0
AUDIO_STRIKE_COOLDOWN_SEC = 25.0


def _sigmoid(x: np.ndarray) -> np.ndarray:
    x_clipped = np.clip(x, -40.0, 40.0)
    return 1.0 / (1.0 + np.exp(-x_clipped))


def _hz_to_mel_slaney(freqs: np.ndarray) -> np.ndarray:
    f_min = 0.0
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = math.log(6.4) / 27.0
    mels = (freqs - f_min) / f_sp
    mask = freqs >= min_log_hz
    mels[mask] = min_log_mel + np.log(np.maximum(freqs[mask], 1e-12) / min_log_hz) / logstep
    return mels


def _mel_to_hz_slaney(mels: np.ndarray) -> np.ndarray:
    f_min = 0.0
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = math.log(6.4) / 27.0
    freqs = f_min + f_sp * mels
    mask = mels >= min_log_mel
    freqs[mask] = min_log_hz * np.exp(logstep * (mels[mask] - min_log_mel))
    return freqs


def _build_slaney_mel_basis(sr: int, n_fft: int, n_mels: int, fmin: float = 0.0, fmax: Optional[float] = None) -> np.ndarray:
    """Build exact Slaney-scaled Mel filterbank matching librosa.filters.mel(..., norm='slaney')."""
    if fmax is None:
        fmax = float(sr) / 2.0
    n_freqs = 1 + n_fft // 2
    weights = np.zeros((n_mels, n_freqs), dtype=np.float32)
    fftfreqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    mel_pts = np.linspace(
        float(_hz_to_mel_slaney(np.array([fmin]))[0]),
        float(_hz_to_mel_slaney(np.array([fmax]))[0]),
        n_mels + 2,
    )
    mel_f = _mel_to_hz_slaney(mel_pts)
    fdiff = np.diff(mel_f)
    ramps = np.subtract.outer(mel_f, fftfreqs)
    for i in range(n_mels):
        lower = -ramps[i] / max(fdiff[i], 1e-12)
        upper = ramps[i + 2] / max(fdiff[i + 1], 1e-12)
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))
    enorm = 2.0 / np.maximum(mel_f[2 : n_mels + 2] - mel_f[:n_mels], 1e-12)
    weights *= enorm[:, np.newaxis]
    return weights.astype(np.float32)


class NumpyVoiceEncoder:
    """Exact Resemblyzer 3-layer LSTM + Linear GE2E voice encoder running purely in NumPy."""

    def __init__(self, weights_path: Path = WEIGHTS_PATH) -> None:
        if not weights_path.exists():
            raise FileNotFoundError(f"Missing voice encoder weights: {weights_path}")
        raw = np.load(str(weights_path))
        self.layers: List[Tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        for idx in range(3):
            w_ih_t = np.ascontiguousarray(raw[f"lstm__weight_ih_l{idx}"].T, dtype=np.float32)
            w_hh_t = np.ascontiguousarray(raw[f"lstm__weight_hh_l{idx}"].T, dtype=np.float32)
            bias = np.ascontiguousarray(
                raw[f"lstm__bias_ih_l{idx}"] + raw[f"lstm__bias_hh_l{idx}"],
                dtype=np.float32,
            )
            self.layers.append((w_ih_t, w_hh_t, bias))
        self.linear_w_t = np.ascontiguousarray(raw["linear__weight"].T, dtype=np.float32)
        self.linear_b = np.ascontiguousarray(raw["linear__bias"], dtype=np.float32)
        self._n_fft = int(SAMPLE_RATE * MEL_WINDOW_LENGTH_MS / 1000)
        self._hop_length = int(SAMPLE_RATE * MEL_WINDOW_STEP_MS / 1000)
        self._hann = (0.5 * (1.0 - np.cos(2.0 * np.pi * np.arange(self._n_fft) / self._n_fft))).astype(np.float32)
        self._mel_basis_t = np.ascontiguousarray(
            _build_slaney_mel_basis(SAMPLE_RATE, self._n_fft, MEL_N_CHANNELS).T,
            dtype=np.float32,
        )

    def _wav_to_mel_spectrogram(self, wav: np.ndarray) -> np.ndarray:
        pad_len = self._n_fft // 2
        if len(wav) <= pad_len:
            padded = np.pad(wav, pad_len, mode="constant")
        else:
            padded = np.pad(wav, pad_len, mode="reflect")
        frames = np.lib.stride_tricks.sliding_window_view(padded, self._n_fft)[:: self._hop_length]
        windowed = frames.astype(np.float32) * self._hann
        power = np.abs(np.fft.rfft(windowed, axis=-1)) ** 2
        return (power.astype(np.float32) @ self._mel_basis_t).astype(np.float32)

    def forward_mels(self, mels: np.ndarray) -> np.ndarray:
        """Compute L2-normalized 256-D embeddings for batch (B, T, 40) of mel frames."""
        x = np.ascontiguousarray(mels, dtype=np.float32)
        batch_size, n_steps, _ = x.shape
        hidden_size = 256
        final_h = None

        for layer_idx, (w_ih_t, w_hh_t, bias) in enumerate(self.layers):
            gates_x = x @ w_ih_t + bias
            h = np.zeros((batch_size, hidden_size), dtype=np.float32)
            c = np.zeros((batch_size, hidden_size), dtype=np.float32)
            collect_seq = layer_idx < (len(self.layers) - 1)
            seq_out = np.empty((batch_size, n_steps, hidden_size), dtype=np.float32) if collect_seq else None

            for t in range(n_steps):
                gates = gates_x[:, t, :] + h @ w_hh_t
                i_g = _sigmoid(gates[:, :hidden_size])
                f_g = _sigmoid(gates[:, hidden_size : 2 * hidden_size])
                g_g = np.tanh(gates[:, 2 * hidden_size : 3 * hidden_size])
                o_g = _sigmoid(gates[:, 3 * hidden_size :])
                c = f_g * c + i_g * g_g
                h = o_g * np.tanh(c)
                if seq_out is not None:
                    seq_out[:, t, :] = h

            if seq_out is not None:
                x = seq_out
            else:
                final_h = h

        embeds_raw = np.maximum(0.0, final_h @ self.linear_w_t + self.linear_b)
        norms = np.maximum(np.linalg.norm(embeds_raw, axis=1, keepdims=True), 1e-12)
        return (embeds_raw / norms).astype(np.float32)

    @staticmethod
    def _compute_partial_slices(n_samples: int, rate: float = 1.3, min_coverage: float = 0.75):
        samples_per_frame = int(SAMPLE_RATE * MEL_WINDOW_STEP_MS / 1000)
        n_frames = int(np.ceil((n_samples + 1) / samples_per_frame))
        frame_step = max(1, int(np.round((SAMPLE_RATE / rate) / samples_per_frame)))
        mel_slices: List[slice] = []
        wav_slices: List[slice] = []
        steps = max(1, n_frames - PARTIALS_N_FRAMES + frame_step + 1)
        for i in range(0, steps, frame_step):
            mel_range = (i, i + PARTIALS_N_FRAMES)
            mel_slices.append(slice(*mel_range))
            wav_slices.append(slice(mel_range[0] * samples_per_frame, mel_range[1] * samples_per_frame))
        if len(mel_slices) > 1:
            last_wav = wav_slices[-1]
            coverage = (n_samples - last_wav.start) / max(1, (last_wav.stop - last_wav.start))
            if coverage < min_coverage:
                mel_slices = mel_slices[:-1]
                wav_slices = wav_slices[:-1]
        return wav_slices, mel_slices

    def embed_utterance(self, wav: np.ndarray, rate: float = 1.3, min_coverage: float = 0.75) -> np.ndarray:
        """Compute L2-normalized 256-D utterance embedding from preprocessed 16 kHz float32 wav."""
        wav_slices, mel_slices = self._compute_partial_slices(len(wav), rate=rate, min_coverage=min_coverage)
        max_wave_length = wav_slices[-1].stop
        if max_wave_length >= len(wav):
            wav = np.pad(wav, (0, max_wave_length - len(wav)), "constant")
        mel = self._wav_to_mel_spectrogram(wav)
        mels = np.stack([mel[s] for s in mel_slices], axis=0)
        partial_embeds = self.forward_mels(mels)
        raw_embed = np.mean(partial_embeds, axis=0)
        norm = max(float(np.linalg.norm(raw_embed, 2)), 1e-12)
        return (raw_embed / norm).astype(np.float32)


_ENCODER_LOCK = threading.Lock()
_ENCODER_SINGLETON: Optional[NumpyVoiceEncoder] = None


def get_voice_encoder() -> Optional[NumpyVoiceEncoder]:
    """Lazily initialize singleton pure-NumPy VoiceEncoder."""
    global _ENCODER_SINGLETON
    if _ENCODER_SINGLETON is not None:
        return _ENCODER_SINGLETON
    with _ENCODER_LOCK:
        if _ENCODER_SINGLETON is None:
            try:
                _ENCODER_SINGLETON = NumpyVoiceEncoder()
                log.info("[SpeakerMonitor] Loaded pure-NumPy VoiceEncoder from %s", WEIGHTS_PATH.name)
            except Exception as exc:
                log.warning("[SpeakerMonitor] VoiceEncoder unavailable: %s", exc)
                _ENCODER_SINGLETON = None
        return _ENCODER_SINGLETON


def _to_16k_mono(data: np.ndarray, source_sr: int) -> np.ndarray:
    if data.ndim > 1:
        data = data.mean(axis=1)
    data = np.asarray(data, dtype=np.float32)
    if source_sr and source_sr != SAMPLE_RATE:
        g = math.gcd(int(source_sr), SAMPLE_RATE)
        up = SAMPLE_RATE // g
        down = int(source_sr) // g
        data = resample_poly(data, up, down).astype(np.float32)
    return np.ascontiguousarray(data, dtype=np.float32)


def decode_audio_to_16k_mono(audio_bytes: bytes, *, pcm_sample_rate: Optional[int] = None) -> np.ndarray:
    """Decode WAV/PCM/WebM/MP4/OGG bytes into 16 kHz mono float32 waveform."""
    if not audio_bytes:
        raise ValueError("Empty audio buffer.")

    # Fast path 1: Standard WAV container
    if audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        elif sw == 4:
            arr = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / float(2**31)
        else:
            raise ValueError(f"Unsupported WAV sample width: {sw}")
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        return _to_16k_mono(arr, sr)

    # Fast path 2: Raw Int16 PCM bytes when caller supplies pcm_sample_rate
    if pcm_sample_rate:
        even_len = len(audio_bytes) - (len(audio_bytes) % 2)
        arr = np.frombuffer(audio_bytes[:even_len], dtype=np.int16).astype(np.float32) / 32768.0
        return _to_16k_mono(arr, pcm_sample_rate)

    errors: List[str] = []
    try:
        import soundfile as sf

        data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32")
        return _to_16k_mono(data, int(sr))
    except Exception as exc:
        errors.append(f"soundfile: {exc}")

    try:
        import av

        parts: List[np.ndarray] = []
        with av.open(io.BytesIO(audio_bytes)) as container:
            stream = next((st for st in container.streams if st.type == "audio"), None)
            if stream is None:
                raise ValueError("no audio stream found")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)

            def _collect(out: Any) -> None:
                items = out if isinstance(out, list) else [out]
                for frm in items:
                    if frm is not None:
                        parts.append(frm.to_ndarray().reshape(-1))

            for frame in container.decode(stream):
                _collect(resampler.resample(frame))
            _collect(resampler.resample(None))
        if not parts:
            raise ValueError("decoded 0 samples")
        return np.ascontiguousarray(np.concatenate(parts), dtype=np.float32)
    except Exception as exc:
        errors.append(f"pyav: {exc}")

    raise ValueError("Could not decode audio (" + " | ".join(errors) + ")")


def normalize_volume(wav: np.ndarray, target_dbfs: float = AUDIO_NORM_TARGET_DBFS, increase_only: bool = True) -> np.ndarray:
    if len(wav) == 0:
        return wav
    rms = float(np.sqrt(np.mean((wav * INT16_MAX) ** 2)))
    if rms <= 1e-6:
        return wav
    wave_dbfs = 20.0 * math.log10(rms / INT16_MAX)
    change = target_dbfs - wave_dbfs
    if increase_only and change < 0.0:
        return wav
    return (wav * (10.0 ** (change / 20.0))).astype(np.float32)


def extract_voiced_wav(wav_16k: np.ndarray, vad_mode: int = 2) -> np.ndarray:
    """Filter waveform to voiced speech regions at 16 kHz (returns contiguous float32)."""
    if len(wav_16k) < VAD_SAMPLES_PER_FRAME:
        return np.array([], dtype=np.float32)

    normed = normalize_volume(wav_16k, AUDIO_NORM_TARGET_DBFS, increase_only=True)
    usable = len(normed) - (len(normed) % VAD_SAMPLES_PER_FRAME)
    trimmed = np.clip(normed[:usable], -1.0, 1.0)
    int16_wav = np.round(trimmed * INT16_MAX).astype(np.int16)
    pcm_bytes = struct.pack(f"{len(int16_wav)}h", *int16_wav)

    vad = webrtcvad.Vad(mode=vad_mode)
    voice_flags: List[int] = []
    for start in range(0, usable, VAD_SAMPLES_PER_FRAME):
        end = start + VAD_SAMPLES_PER_FRAME
        chunk_bytes = pcm_bytes[start * 2 : end * 2]
        rms = float(np.sqrt(np.mean(trimmed[start:end] ** 2)))
        try:
            is_v = vad.is_speech(chunk_bytes, SAMPLE_RATE) and rms >= 0.008
        except Exception:
            is_v = rms >= 0.015
        voice_flags.append(1 if is_v else 0)

    if not voice_flags or sum(voice_flags) == 0:
        return np.array([], dtype=np.float32)

    flags_arr = np.array(voice_flags, dtype=float)
    width = VAD_MOVING_AVG_WIDTH
    padded = np.concatenate((np.zeros((width - 1) // 2), flags_arr, np.zeros(width // 2)))
    csum = np.cumsum(padded, dtype=float)
    csum[width:] = csum[width:] - csum[:-width]
    smoothed = np.round(csum[width - 1 :] / width).astype(bool)
    mask = binary_dilation(smoothed, np.ones(VAD_MAX_SILENCE_LENGTH + 1, dtype=bool))
    sample_mask = np.repeat(mask, VAD_SAMPLES_PER_FRAME)
    return np.ascontiguousarray(trimmed[sample_mask], dtype=np.float32)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def compute_voiceprint_from_bytes(audio_bytes: bytes, *, pcm_sample_rate: Optional[int] = None) -> Tuple[Optional[List[float]], float, str]:
    """Extract normalized 256-D voiceprint from uploaded audio; returns (embedding, voiced_sec, reason)."""
    encoder = get_voice_encoder()
    if encoder is None:
        return None, 0.0, "voice_encoder_unavailable"

    wav = decode_audio_to_16k_mono(audio_bytes, pcm_sample_rate=pcm_sample_rate)
    voiced = extract_voiced_wav(wav, vad_mode=2)
    voiced_sec = len(voiced) / float(SAMPLE_RATE)
    if voiced_sec < MIN_ENROLL_VOICED_SEC:
        return None, round(voiced_sec, 2), f"insufficient_voiced_speech ({voiced_sec:.2f}s)"

    emb = encoder.embed_utterance(voiced)
    return [round(float(v), 6) for v in emb], round(voiced_sec, 2), "ok"


def enroll_student_voice(
    db: Any,
    tenant_id: str,
    username: str,
    audio_bytes: bytes,
    *,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Enroll or refresh candidate's 256-D voiceprint embedding in MongoDB & live monitor cache."""
    emb, voiced_sec, reason = compute_voiceprint_from_bytes(audio_bytes)
    if not emb:
        return {
            "enrolled": False,
            "voiced_sec": voiced_sec,
            "reason": reason,
        }

    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    db.users.update_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {
            "$set": {
                "voice_registered": True,
                "voice_embedding": emb,
                "voice_registered_at": now,
                "updated_at": now,
            }
        },
    )
    if session_id:
        db.exam_sessions.update_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"$set": {"voice_embedding": emb, "voice_registered_at": now}},
        )

    monitor = get_existing_monitor(tenant_id, username, session_id)
    if monitor is not None:
        monitor.set_baseline_embedding(np.array(emb, dtype=np.float32), source="enrolled")

    return {
        "enrolled": True,
        "voiced_sec": voiced_sec,
        "embedding_dim": len(emb),
        "voice_registered_at": now,
    }


@dataclass
class SpeakerCluster:
    centroid: np.ndarray
    count: int
    last_seen: float


@dataclass
class SessionAudioMonitor:
    """Shared per-session coordinator combining acoustic overlap, VAD/embedding tracking, and Deepgram diarization."""

    tenant_id: str
    username: str
    session_id: str
    max_warnings: int = 5
    baseline_embedding: Optional[np.ndarray] = None
    baseline_source: str = "none"  # "enrolled" | "session_anchor" | "none"

    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _vad: webrtcvad.Vad = field(default_factory=lambda: webrtcvad.Vad(2), repr=False)

    # PCM stream state (16 kHz mono Int16)
    _pcm_buf: bytearray = field(default_factory=bytearray, repr=False)
    _voiced_pcm_buf: bytearray = field(default_factory=bytearray, repr=False)
    _energy_history: Deque[float] = field(default_factory=lambda: deque(maxlen=35), repr=False)
    _overlap_counter: int = 0

    # Deepgram diarization state
    _last_dg_speaker: Optional[int] = None
    _last_dg_switch_ts: float = 0.0
    _dg_switch_count: int = 0
    _dg_speaker_window: Deque[Tuple[float, int]] = field(default_factory=lambda: deque(maxlen=30), repr=False)

    # Embedding mismatch & cluster tracking
    _consecutive_voice_mismatch: int = 0
    _clusters: List[SpeakerCluster] = field(default_factory=list, repr=False)
    _last_multi_cluster_trigger_pair: Optional[Tuple[int, int]] = None

    # Strike cooldown timestamps
    _last_audio_event_ts: float = 0.0
    _last_multi_event_ts: float = 0.0
    _last_mismatch_event_ts: float = 0.0
    _ref_count: int = 0
    pcm_ws_count: int = 0
    _bot_acquired: bool = False
    _pending_snapshot_b64: Optional[str] = None

    def set_baseline_embedding(self, emb: np.ndarray, source: str = "enrolled") -> None:
        norm = max(float(np.linalg.norm(emb)), 1e-12)
        self.baseline_embedding = (emb / norm).astype(np.float32)
        self.baseline_source = source
        self._consecutive_voice_mismatch = 0

    def ensure_baseline_loaded(self, db: Any) -> None:
        if self.baseline_embedding is not None:
            return
        if self.session_id:
            sess = db.exam_sessions.find_one(
                {"tenant_id": self.tenant_id, "username": self.username, "session_id": self.session_id},
                {"_id": 0, "voice_embedding": 1},
            ) or {}
            vec = sess.get("voice_embedding")
            if isinstance(vec, list) and len(vec) == 256:
                self.set_baseline_embedding(np.array(vec, dtype=np.float32), source="enrolled")
                return
        user = db.users.find_one(
            {"tenant_id": self.tenant_id, "username": self.username, "role": "student"},
            {"_id": 0, "voice_embedding": 1},
        ) or {}
        vec = user.get("voice_embedding")
        if isinstance(vec, list) and len(vec) == 256:
            self.set_baseline_embedding(np.array(vec, dtype=np.float32), source="enrolled")

    def _can_emit(self, kind: str, now: float) -> bool:
        if self._last_audio_event_ts > 0.0 and (now - self._last_audio_event_ts) < AUDIO_STRIKE_COOLDOWN_SEC:
            return False
        if kind == "multiple_speakers_detected":
            if self._last_multi_event_ts > 0.0 and (now - self._last_multi_event_ts) < MULTI_SPEAKER_COOLDOWN_SEC:
                return False
            self._last_multi_event_ts = now
            self._last_audio_event_ts = now
            return True
        if kind == "voice_mismatch":
            if self._last_mismatch_event_ts > 0.0 and (now - self._last_mismatch_event_ts) < VOICE_MISMATCH_COOLDOWN_SEC:
                return False
            self._last_mismatch_event_ts = now
            self._last_audio_event_ts = now
            return True
        return False

    def _reset_secondary_clusters(self) -> None:
        """Retain only the primary voice cluster so resolved noise/disturbances cannot re-trigger across cooldowns."""
        if self._clusters:
            if self.baseline_embedding is not None:
                primary = max(self._clusters, key=lambda c: cosine_similarity(self.baseline_embedding, c.centroid))
            else:
                primary = max(self._clusters, key=lambda c: (c.count, c.last_seen))
            self._clusters = [primary]
        self._last_multi_cluster_trigger_pair = None
        self._overlap_counter = 0

    def _reset_deepgram_window(self) -> None:
        self._dg_speaker_window.clear()
        self._dg_switch_count = 0
        self._last_dg_speaker = None
        self._last_dg_switch_ts = 0.0

    def _record_event(self, db: Any, event_type: str, detail: str) -> Dict[str, Any]:
        if not self.session_id:
            return {
                "type": "proctor_alert",
                "event": event_type,
                "detail": detail,
                "warnings": None,
                "max_warnings": self.max_warnings,
                "should_terminate": False,
            }
        from app.services.proctoring_service import record_proctor_event

        bucket = int(time.time() // 8)
        event_id = f"aud_{event_type}_{self.session_id}_{bucket}_{uuid.uuid4().hex[:6]}"
        res = record_proctor_event(
            db=db,
            tenant_id=self.tenant_id,
            username=self.username,
            session_id=self.session_id,
            event_type=event_type,
            detail=detail,
            event_id=event_id,
            max_warnings=self.max_warnings,
            snapshot_b64=getattr(self, "_pending_snapshot_b64", None),
        )
        return {
            "type": "proctor_alert",
            "event": event_type,
            "detail": detail,
            "warnings": res.get("warnings"),
            "max_warnings": res.get("max_warnings", self.max_warnings),
            "should_terminate": bool(res.get("should_terminate", False)),
        }

    async def process_deepgram_words(self, db: Any, words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Inspect final Deepgram diarize word tokens for sustained simultaneous or alternating speakers."""
        if not words:
            return []
        async with self._lock:
            now = time.monotonic()
            speaker_word_counts: Dict[int, int] = {}
            for w in words:
                spk = w.get("speaker")
                if spk is None:
                    continue
                conf = float(w.get("confidence", 1.0) or 0.0)
                if conf < 0.60:
                    continue
                spk_int = int(spk)
                speaker_word_counts[spk_int] = speaker_word_counts.get(spk_int, 0) + 1

            if not speaker_word_counts:
                return []

            events: List[Dict[str, Any]] = []
            # Record speakers with substantive confident words (>= 2) in a 15s sliding window
            for spk_int, cnt in speaker_word_counts.items():
                if cnt >= 2:
                    self._dg_speaker_window.append((now, spk_int))

            while self._dg_speaker_window and (now - self._dg_speaker_window[0][0]) > 15.0:
                self._dg_speaker_window.popleft()
                if not self._dg_speaker_window:
                    self._dg_switch_count = 0

            substantive_speakers = sorted(s for s, c in speaker_word_counts.items() if c >= 2)

            # Case 1: Multiple speakers each contributing >= 2 high-confidence words in one final batch
            if len(substantive_speakers) >= 2:
                if self._can_emit("multiple_speakers_detected", now):
                    detail = f"Multiple speakers detected in live speech (speakers {substantive_speakers})"
                    ev = await asyncio.to_thread(self._record_event, db, "multiple_speakers_detected", detail)
                    events.append(ev)
                    self._reset_deepgram_window()
                    return events

            # Case 2: Repeated back-and-forth alternation (>= 2 switches within 15s window)
            if len(speaker_word_counts) == 1:
                only_spk, word_cnt = next(iter(speaker_word_counts.items()))
                if word_cnt >= 2:
                    if self._last_dg_speaker is not None and only_spk != self._last_dg_speaker:
                        gap = now - self._last_dg_switch_ts if self._last_dg_switch_ts else 999.0
                        if gap <= 12.0:
                            self._dg_switch_count += 1
                        else:
                            self._dg_switch_count = 1
                        recent_distinct = sorted({s for (_, s) in self._dg_speaker_window})
                        if self._dg_switch_count >= 2 and len(recent_distinct) >= 2 and self._can_emit("multiple_speakers_detected", now):
                            detail = f"Multiple speakers alternating (speakers {recent_distinct})"
                            ev = await asyncio.to_thread(self._record_event, db, "multiple_speakers_detected", detail)
                            events.append(ev)
                            self._reset_deepgram_window()
                            return events
                    self._last_dg_speaker = only_spk
                    self._last_dg_switch_ts = now

            return events

    def _analyze_pcm_frames_sync(self, pcm_bytes: bytes, source_sr: int) -> Tuple[bool, Optional[bytes]]:
        """Process Int16 mono PCM into overlap signals and voiced-only 2.2s embedding window."""
        if source_sr and source_sr != SAMPLE_RATE:
            arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            resamp = _to_16k_mono(arr, source_sr)
            pcm_16k = np.clip(np.round(resamp * INT16_MAX), -32768, 32767).astype(np.int16).tobytes()
        else:
            pcm_16k = pcm_bytes

        self._pcm_buf.extend(pcm_16k)
        overlap_triggered = False

        while len(self._pcm_buf) >= VAD_FRAME_BYTES:
            frame = bytes(self._pcm_buf[:VAD_FRAME_BYTES])
            del self._pcm_buf[:VAD_FRAME_BYTES]

            arr = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
            energy = float(np.sqrt(np.mean(arr * arr)))
            zcr = float(np.mean(np.abs(np.diff(np.sign(arr)))) * 0.5) if len(arr) > 1 else 0.0

            try:
                is_speech = self._vad.is_speech(frame, SAMPLE_RATE) and energy >= 0.008
            except Exception:
                is_speech = energy >= 0.015 and zcr < 0.28

            if not is_speech:
                self._overlap_counter = max(0, self._overlap_counter - 1)
                continue

            self._voiced_pcm_buf.extend(frame)
            self._energy_history.append(energy)
            if len(self._energy_history) < 10:
                continue

            recent = list(self._energy_history)[-30:]
            weights = [1.4 ** (i / 15.0) for i in range(len(recent))]
            w_sum = sum(weights)
            recent_avg = sum(e * w for e, w in zip(recent, weights)) / w_sum
            variance = sum(((e - recent_avg) ** 2) * w for e, w in zip(recent, weights)) / w_sum

            ratio = energy / (recent_avg + 1e-4)
            if ratio > 2.2:
                # Single-voice spike / cough / knock suppressor
                self._overlap_counter = max(0, self._overlap_counter - 2)
            elif 1.28 < ratio < 1.95 and variance > 0.000012 and recent_avg > 0.018 and 0.025 < zcr < 0.28:
                self._overlap_counter += 1
            else:
                self._overlap_counter = max(0, self._overlap_counter - 1)

            if self._overlap_counter >= 18:
                self._overlap_counter = 0
                overlap_triggered = True

        chunk_for_embed: Optional[bytes] = None
        needed_voiced_bytes = int(SAMPLE_RATE * 2.2) * 2
        if len(self._voiced_pcm_buf) >= needed_voiced_bytes:
            chunk_for_embed = bytes(self._voiced_pcm_buf[:needed_voiced_bytes])
            # Consume disjoint voiced windows so a single momentary sound never spans 2 consecutive checks
            del self._voiced_pcm_buf[:needed_voiced_bytes]

        return overlap_triggered, chunk_for_embed

    @staticmethod
    def _embed_pcm_sync(chunk_bytes: bytes) -> Optional[np.ndarray]:
        encoder = get_voice_encoder()
        if encoder is None:
            return None
        wav = np.frombuffer(chunk_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        voiced = extract_voiced_wav(wav, vad_mode=2)
        if len(voiced) < int(SAMPLE_RATE * 1.4):
            return None
        return encoder.embed_utterance(voiced)

    def _update_clusters_and_check_multi(self, emb: np.ndarray, now: float) -> Optional[str]:
        # Prune stale clusters > 35s inactive
        self._clusters = [c for c in self._clusters if (now - c.last_seen) <= 35.0]
        if not self._clusters:
            self._clusters.append(SpeakerCluster(centroid=emb.copy(), count=1, last_seen=now))
            return None

        sims = [cosine_similarity(emb, c.centroid) for c in self._clusters]
        best_idx = int(np.argmax(sims))
        best_sim = sims[best_idx]

        if best_sim >= MULTI_SPEAKER_CLUSTER_SIM_THRESHOLD:
            cl = self._clusters[best_idx]
            weight = min(cl.count, 15)
            new_c = cl.centroid * weight + emb
            norm = max(float(np.linalg.norm(new_c)), 1e-12)
            cl.centroid = (new_c / norm).astype(np.float32)
            cl.count += 1
            cl.last_seen = now
        else:
            if len(self._clusters) >= 4:
                dominant_idx = max(range(len(self._clusters)), key=lambda i: (self._clusters[i].count, self._clusters[i].last_seen))
                evict_candidates = [i for i in range(len(self._clusters)) if i != dominant_idx]
                evict_idx = min(evict_candidates, key=lambda i: (self._clusters[i].count, self._clusters[i].last_seen))
                self._clusters.pop(evict_idx)
            self._clusters.append(SpeakerCluster(centroid=emb.copy(), count=1, last_seen=now))

        # Require >= 2 clusters, BOTH confirmed by >= 2 disjoint voiced windows (primary within 20s,
        # secondary active within 8s), and cleanly separated in embedding space so stale noise never lingers.
        confirmed = [
            c
            for c in self._clusters
            if (now - c.last_seen) <= 20.0 and c.count >= 2
        ]
        if len(confirmed) >= 2:
            primary = max(confirmed, key=lambda c: (c.count, c.last_seen))
            distinct_others = [
                c
                for c in confirmed
                if c is not primary
                and (now - c.last_seen) <= 8.0
                and cosine_similarity(primary.centroid, c.centroid) < MULTI_SPEAKER_CLUSTER_SEPARATION_THRESHOLD
            ]
            if distinct_others:
                return f"Multiple distinct voice profiles active in session ({1 + len(distinct_others)} speakers)"
        return None

    def _prepare_pcm_chunk_sync(self, db: Any, pcm_bytes: bytes, source_sr: int) -> Tuple[bool, Optional[bytes]]:
        self.ensure_baseline_loaded(db)
        return self._analyze_pcm_frames_sync(pcm_bytes, source_sr)

    def _anchor_session_baseline_sync(self, db: Any, emb: List[float]) -> None:
        live = db.live_exams.find_one(
            {"tenant_id": self.tenant_id, "username": self.username, "session_id": self.session_id},
            {"_id": 0, "identity_status": 1},
        ) or {}
        if live.get("identity_status") != "mismatch":
            self.set_baseline_embedding(emb, source="session_anchor")
            db.exam_sessions.update_one(
                {"tenant_id": self.tenant_id, "username": self.username, "session_id": self.session_id},
                {"$set": {"voice_embedding": [round(float(v), 6) for v in self.baseline_embedding]}},
            )
            log.info("[SpeakerMonitor] Auto-anchored session baseline for %s/%s", self.tenant_id, self.username)

    def _mark_voice_verified_sync(self, db: Any) -> None:
        db.live_exams.update_one(
            {"tenant_id": self.tenant_id, "username": self.username, "session_id": self.session_id},
            {"$set": {"voice_status": "verified"}},
        )

    async def process_pcm_chunk(
        self,
        db: Any,
        pcm_bytes: bytes,
        source_sr: int = SAMPLE_RATE,
        *,
        snapshot_b64: Optional[str] = None,
        match_threshold: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Process raw Int16 mono PCM stream for overlap, multi-speaker clusters, and enrolled voice verification."""
        if not pcm_bytes:
            return []

        eff_threshold = float(match_threshold) if match_threshold is not None else VOICE_MATCH_THRESHOLD

        async with self._lock:
            overlap_triggered, chunk_for_embed = await asyncio.to_thread(
                self._prepare_pcm_chunk_sync, db, pcm_bytes, source_sr
            )
            now = time.monotonic()
            events: List[Dict[str, Any]] = []

        if chunk_for_embed is None:
            if overlap_triggered:
                async with self._lock:
                    now = time.monotonic()
                    if self._can_emit("multiple_speakers_detected", now):
                        self._pending_snapshot_b64 = snapshot_b64
                        try:
                            ev = await asyncio.to_thread(
                                self._record_event,
                                db,
                                "multiple_speakers_detected",
                                "Overlapping voices detected in microphone audio",
                            )
                        finally:
                            self._pending_snapshot_b64 = None
                        self._reset_secondary_clusters()
                        self._consecutive_voice_mismatch = 0
                        events.append(ev)
            return events

        emb = await asyncio.to_thread(self._embed_pcm_sync, chunk_for_embed)
        if emb is None:
            return events

        async with self._lock:
            now = time.monotonic()
            # Fallback auto-anchor only if pre-exam Voice Check wasn't saved and Face ID is not mismatched
            if self.baseline_embedding is None and self.session_id:
                await asyncio.to_thread(self._anchor_session_baseline_sync, db, emb)

            multi_reason = self._update_clusters_and_check_multi(emb, now)

            mismatch_detail: Optional[str] = None
            if self.baseline_embedding is not None:
                sim = cosine_similarity(self.baseline_embedding, emb)
                if sim < eff_threshold:
                    self._consecutive_voice_mismatch += 1
                    if self._consecutive_voice_mismatch >= 2:
                        mismatch_detail = f"Speaker voice does not match registered candidate (similarity={sim:.2f}, threshold={eff_threshold:.2f})"
                else:
                    self._consecutive_voice_mismatch = 0
                    if self.session_id:
                        await asyncio.to_thread(self._mark_voice_verified_sync, db)

            # Emit at most ONE strike per audio chunk (prefer multi-speaker cluster evidence over mismatch, never double-count)
            if multi_reason and self._can_emit("multiple_speakers_detected", now):
                self._pending_snapshot_b64 = snapshot_b64
                try:
                    ev = await asyncio.to_thread(self._record_event, db, "multiple_speakers_detected", multi_reason)
                finally:
                    self._pending_snapshot_b64 = None
                self._consecutive_voice_mismatch = 0
                self._reset_secondary_clusters()
                events.append(ev)
            elif mismatch_detail and self._can_emit("voice_mismatch", now):
                self._consecutive_voice_mismatch = 0
                self._pending_snapshot_b64 = snapshot_b64
                try:
                    ev = await asyncio.to_thread(self._record_event, db, "voice_mismatch", mismatch_detail)
                finally:
                    self._pending_snapshot_b64 = None
                self._reset_secondary_clusters()
                events.append(ev)
            elif not events and overlap_triggered and self._can_emit("multiple_speakers_detected", now):
                self._pending_snapshot_b64 = snapshot_b64
                try:
                    ev = await asyncio.to_thread(
                        self._record_event,
                        db,
                        "multiple_speakers_detected",
                        "Overlapping voices detected in microphone audio",
                    )
                finally:
                    self._pending_snapshot_b64 = None
                self._consecutive_voice_mismatch = 0
                self._reset_secondary_clusters()
                events.append(ev)

        return events


_MONITORS_LOCK = threading.Lock()
_MONITORS: Dict[Tuple[str, str, str], SessionAudioMonitor] = {}


def get_existing_monitor(tenant_id: str, username: str, session_id: Optional[str]) -> Optional[SessionAudioMonitor]:
    sid = (session_id or "").strip()
    if not sid:
        return None
    with _MONITORS_LOCK:
        return _MONITORS.get((tenant_id, username, sid))


def acquire_session_monitor(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: Optional[str],
    max_warnings: int = 5,
) -> SessionAudioMonitor:
    sid = (session_id or "").strip() or f"anon_{uuid.uuid4().hex[:8]}"
    key = (tenant_id, username, sid)
    with _MONITORS_LOCK:
        mon = _MONITORS.get(key)
        if mon is None:
            mon = SessionAudioMonitor(
                tenant_id=tenant_id,
                username=username,
                session_id=sid if not sid.startswith("anon_") else "",
                max_warnings=max_warnings,
            )
            mon.ensure_baseline_loaded(db)
            _MONITORS[key] = mon
        else:
            mon.max_warnings = max_warnings
        mon._ref_count += 1
        return mon


def release_session_monitor(tenant_id: str, username: str, session_id: Optional[str]) -> None:
    sid = (session_id or "").strip()
    if not sid:
        return
    key = (tenant_id, username, sid)
    with _MONITORS_LOCK:
        mon = _MONITORS.get(key)
        if mon is None:
            return
        mon._ref_count -= 1
        if mon._ref_count <= 0:
            _MONITORS.pop(key, None)


def acquire_bot_session_monitor(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: Optional[str],
    max_warnings: int = 5,
) -> SessionAudioMonitor:
    """Acquire (or reuse idempotently) a persistent monitor held by an external bot meeting session."""
    mon = acquire_session_monitor(db, tenant_id, username, session_id, max_warnings=max_warnings)
    with _MONITORS_LOCK:
        if mon._bot_acquired:
            mon._ref_count -= 1
        else:
            mon._bot_acquired = True
        return mon


def release_bot_session_monitor(tenant_id: str, username: str, session_id: Optional[str]) -> None:
    """Idempotently release the monitor reference held by a bot meeting session."""
    sid = (session_id or "").strip()
    if not sid:
        return
    key = (tenant_id, username, sid)
    with _MONITORS_LOCK:
        mon = _MONITORS.get(key)
        if mon is None or not mon._bot_acquired:
            return
        mon._bot_acquired = False
    release_session_monitor(tenant_id, username, sid)
