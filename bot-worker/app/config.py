"""Bot Worker Pool configuration loaded from root .env."""
from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env", override=False)


def _get_int(key: str, default: int) -> int:
    raw = os.getenv(key, "").strip()
    return int(raw) if raw.isdigit() else default


def _get_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key, "").strip().lower()
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    return default


@dataclass
class BotWorkerSettings:
    port: int = _get_int("BOT_WORKER_PORT", 7501)
    backend_url: str = os.getenv("BACKEND_URL", "http://localhost:7500").rstrip("/")
    bot_name: str = os.getenv("BOT_NAME", "AI Interviewer")
    max_concurrent: int = _get_int("BOT_MAX_CONCURRENT", 5)
    headless: bool = _get_bool("BOT_HEADLESS", True)
    browser_channel: str = os.getenv("BOT_CHANNEL", "chrome")
    canvas_width: int = 1280
    canvas_height: int = 720
    canvas_fps: int = 15
    default_time_limit_sec: int = 300
    warn_before_sec: int = _get_int("BOT_WARN_BEFORE_SEC", 60)
    silence_timeout_sec: int = _get_int("BOT_SILENCE_TIMEOUT_SEC", 25)
    lobby_wait_timeout_sec: int = _get_int("BOT_LOBBY_WAIT_TIMEOUT_SEC", 180)
    candidate_wait_timeout_sec: int = _get_int("BOT_CANDIDATE_WAIT_TIMEOUT_SEC", 300)
    record_camera: bool = _get_bool("BOT_RECORD_CAMERA", False)
    record_screen: bool = _get_bool("BOT_RECORD_SCREEN", False)
    candidate_settle_sec: float = 3.0
    ready_buffer_sec: int = 15
    stt_provider: str = os.getenv("STT_PROVIDER", "deepgram").strip().lower() or "deepgram"
    deepgram_api_key: str = os.getenv("DEEPGRAM_API_KEY", "").strip()
    deepgram_model: str = os.getenv("DEEPGRAM_MODEL", "nova-3").strip() or "nova-3"
    deepgram_language: str = os.getenv("DEEPGRAM_LANGUAGE", "en").strip() or "en"
    whisper_model: str = os.getenv("WHISPER_MODEL", "base").strip() or "base"
    uploads_dir: Path = ROOT_DIR / "backend" / "uploads"
    audio_dir: Path = ROOT_DIR / "backend" / "uploads" / "bot_audio"
    brand_title: str = os.getenv("APP_NAME", "AI Interview Platform")


bot_settings = BotWorkerSettings()
bot_settings.audio_dir.mkdir(parents=True, exist_ok=True)
