"""Centralized backend configuration loaded from root .env."""
from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env", override=False)


def _get_int(key: str, default: int) -> int:
    raw = os.getenv(key, "").strip()
    return int(raw) if raw.isdigit() else default


def _get_float(key: str, default: float) -> float:
    raw = os.getenv(key, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # Branding
    app_name: str = os.getenv("APP_NAME", "Interview Platform")
    app_logo_path: str = os.getenv("APP_LOGO_PATH", "assets/brand/Interviewer.png")
    app_favicon_path: str = os.getenv("APP_FAVICON_PATH", "assets/brand/Interviewer.png")

    # Server & URLs
    backend_port: int = _get_int("BACKEND_PORT", 7500)
    frontend_url: str = os.getenv("FRONTEND_URL", "http://localhost:1903").rstrip("/")
    bot_worker_url: str = os.getenv("BOT_WORKER_URL", "http://localhost:7501").rstrip("/")
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    cors_origins: str = os.getenv("CORS_ORIGINS", "*")

    # Auth
    jwt_secret_key: str = os.getenv("JWT_SECRET_KEY", "dev-secret-change-in-production")
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    jwt_expire_minutes: int = _get_int("JWT_EXPIRE_MINUTES", 480)
    single_session_per_user: bool = os.getenv("SINGLE_SESSION_PER_USER", "false").strip().lower() in ("true", "1", "yes")
    super_admin_tenant_id: str = os.getenv("SUPER_ADMIN_TENANT_ID", "190307").strip().lower() or "190307"

    # Email / SMTP
    smtp_host: str = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port: int = _get_int("SMTP_PORT", 587)
    smtp_user: str = os.getenv("SMTP_USER", "").strip()
    smtp_password: str = os.getenv("SMTP_PASSWORD", "").strip()
    from_email: str = os.getenv("FROM_EMAIL", "").strip() or os.getenv("SMTP_USER", "").strip()
    demo_notify_email: str = os.getenv("DEMO_NOTIFY_EMAIL", "").strip() or os.getenv("FROM_EMAIL", "").strip() or os.getenv("SMTP_USER", "").strip()

    # Database
    mongo_uri: str = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    mongo_db_name: str = os.getenv("MONGO_DB_NAME", "interview_new")

    # AI / LLM
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    gemini_model_fallback: str = os.getenv("GEMINI_MODEL_FALLBACK", "gemini-3.1-flash-lite")
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", "").strip()
    openrouter_model: str = os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3.5-lightning:free").strip()

    # STT
    stt_provider: str = os.getenv("STT_PROVIDER", "deepgram").strip().lower()
    deepgram_api_key: str = os.getenv("DEEPGRAM_API_KEY", "").strip()
    deepgram_model: str = os.getenv("DEEPGRAM_MODEL", "nova-3")
    deepgram_language: str = os.getenv("DEEPGRAM_LANGUAGE", "en")

    # Exam Rules
    default_question_timer_sec: int = _get_int("DEFAULT_QUESTION_TIMER_SEC", 300)
    default_max_warnings: int = _get_int("DEFAULT_MAX_WARNINGS", 5)
    exam_pass_score_threshold: int = _get_int("EXAM_PASS_SCORE_THRESHOLD", 55)
    exam_excellent_score_threshold: int = _get_int("EXAM_EXCELLENT_SCORE_THRESHOLD", 70)
    face_match_threshold_pre_exam: float = _get_float("FACE_MATCH_THRESHOLD_PRE_EXAM", 0.42)
    face_match_threshold_continuous: float = _get_float("FACE_MATCH_THRESHOLD_CONTINUOUS", 0.44)

    # Directories
    uploads_dir: Path = BACKEND_DIR / "uploads"


settings = Settings()
settings.uploads_dir.mkdir(parents=True, exist_ok=True)
