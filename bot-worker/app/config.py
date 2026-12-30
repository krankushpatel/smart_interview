"""Bot Worker Pool configuration loaded from root .env."""
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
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


def _get_float(key: str, default: float) -> float:
    raw = os.getenv(key, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _default_browser_channel() -> str:
    if "BOT_CHANNEL" in os.environ:
        return os.getenv("BOT_CHANNEL", "").strip()
    if Path("/.dockerenv").exists() or _get_bool("BOT_CONTAINERIZED", False):
        return ""
    return "chrome"


def _default_uploads_dir() -> Path:
    raw = os.getenv("BOT_UPLOADS_DIR", "").strip()
    if raw:
        return Path(raw).resolve()
    return ROOT_DIR / "backend" / "uploads"


@dataclass
class BotWorkerSettings:
    port: int = _get_int("BOT_WORKER_PORT", 7501)
    backend_url: str = os.getenv("BACKEND_URL", "http://localhost:7500").rstrip("/")
    bot_name: str = os.getenv("BOT_NAME", "AI Interviewer")
    max_concurrent: int = _get_int("BOT_MAX_CONCURRENT", 5)
    browser_launch_concurrency: int = max(1, _get_int("BOT_LAUNCH_CONCURRENCY", 2))
    screencast_interval_sec: float = max(0.15, _get_float("BOT_SCREENCAST_INTERVAL_SEC", 0.45))
    identity_verify_interval_sec: float = max(2.0, _get_float("BOT_IDENTITY_VERIFY_INTERVAL_SEC", 8.0))
    storage_state_path: str = os.getenv("BOT_STORAGE_STATE_PATH", "").strip()
    storage_state: Optional[Dict[str, Any]] = None
    user_data_dir: str = os.getenv("BOT_USER_DATA_DIR", "").strip()
    headless: bool = _get_bool("BOT_HEADLESS", True)
    browser_channel: str = _default_browser_channel()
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
    face_match_threshold_arrival: float = _get_float("FACE_MATCH_THRESHOLD_ARRIVAL", 0.42)
    face_match_threshold_continuous: float = _get_float("FACE_MATCH_THRESHOLD_CONTINUOUS", 0.44)
    whisper_model: str = os.getenv("WHISPER_MODEL", "base").strip() or "base"
    uploads_dir: Optional[Path] = None
    audio_dir: Optional[Path] = None
    brand_title: str = os.getenv("APP_NAME", "AI Interview Platform")
    execution_mode: str = os.getenv("BOT_EXECUTION_MODE", "local").strip().lower() or "local"
    container_image: str = os.getenv("BOT_CONTAINER_IMAGE", "smart-interview-bot-worker:latest").strip()
    container_cpus: str = os.getenv("BOT_CONTAINER_CPUS", "1.5").strip() or "1.5"
    container_memory: str = os.getenv("BOT_CONTAINER_MEMORY", "2g").strip() or "2g"
    container_shm_size: str = os.getenv("BOT_CONTAINER_SHM_SIZE", "512m").strip() or "512m"
    container_network: str = os.getenv("BOT_CONTAINER_NETWORK", "").strip()
    container_backend_host: str = os.getenv("BOT_CONTAINER_BACKEND_HOST", "host.docker.internal").strip() or "host.docker.internal"
    container_uploads_host_path: str = os.getenv("BOT_UPLOADS_HOST_PATH", "").strip()
    container_uploads_volume: str = os.getenv("BOT_UPLOADS_VOLUME", "").strip()
    insecure_secure_origins: str = os.getenv(
        "BOT_INSECURE_SECURE_ORIGINS",
        "http://host.docker.internal:7500,http://backend:7500",
    ).strip()
    proxy_enabled: bool = _get_bool("PROXY_ENABLED", False)
    proxy_gateway_url: str = os.getenv("PROXY_GATEWAY_URL", "").strip()
    proxy_username: str = os.getenv("PROXY_USERNAME", "").strip()
    proxy_password: str = os.getenv("PROXY_PASSWORD", "").strip()
    proxy_session_ttl_minutes: int = max(5, _get_int("PROXY_SESSION_TTL_MINUTES", 45))
    join_jitter_min_sec: float = max(0.0, _get_float("BOT_JOIN_JITTER_MIN_SEC", 2.0))
    join_jitter_max_sec: float = max(0.0, _get_float("BOT_JOIN_JITTER_MAX_SEC", 12.0))
    zoom_session_warn_minutes: int = max(1, _get_int("ZOOM_SESSION_WARN_MINUTES", 32))
    zoom_session_hard_end_minutes: int = max(2, _get_int("ZOOM_SESSION_HARD_END_MINUTES", 35))
    meet_session_warn_minutes: int = max(1, _get_int("MEET_SESSION_WARN_MINUTES", 52))
    meet_session_hard_end_minutes: int = max(2, _get_int("MEET_SESSION_HARD_END_MINUTES", 55))

    def __post_init__(self) -> None:
        if self.uploads_dir is None:
            self.uploads_dir = _default_uploads_dir()
        else:
            self.uploads_dir = Path(self.uploads_dir)
        if self.audio_dir is None:
            raw_aud = os.getenv("BOT_AUDIO_DIR", "").strip()
            self.audio_dir = Path(raw_aud).resolve() if raw_aud else (self.uploads_dir / "bot_audio")
        else:
            self.audio_dir = Path(self.audio_dir)


bot_settings = BotWorkerSettings()
bot_settings.audio_dir.mkdir(parents=True, exist_ok=True)


def enforce_bot_pool_capacity(
    sessions: Dict[Any, Any],
    tenant_id: str,
    payload: Dict[str, Any],
    settings_obj: BotWorkerSettings,
    *,
    pool_label: str = "Bot worker pool",
) -> None:
    """Enforce per-organization and global concurrent bot limits before starting a session."""
    from fastapi import HTTPException, status

    req_max = payload.get("max_concurrent")
    if req_max is not None:
        try:
            settings_obj.max_concurrent = max(1, min(5000, int(req_max)))
        except (TypeError, ValueError):
            pass

    req_tenant_max = payload.get("tenant_max_concurrent")
    if req_tenant_max is not None:
        try:
            tenant_limit = max(1, min(5000, int(req_tenant_max)))
        except (TypeError, ValueError):
            tenant_limit = None
        if tenant_limit is not None:
            canon_tid = (tenant_id or "default").strip().lower()
            tenant_active = sum(
                1
                for k in sessions.keys()
                if isinstance(k, tuple) and len(k) >= 1 and str(k[0]).strip().lower() == canon_tid
            )
            if tenant_active >= tenant_limit:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=(
                        f"Organization bot limit reached for '{canon_tid}' "
                        f"({tenant_active}/{tenant_limit} concurrent sessions active)."
                    ),
                )

    if len(sessions) >= settings_obj.max_concurrent:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{pool_label} is full ({settings_obj.max_concurrent} concurrent sessions active).",
        )
