"""Runtime platform settings: MongoDB overrides + .env API key management for Super Admin."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal
from pydantic import BaseModel, Field

from app.config import ROOT_DIR, settings
from app.db import get_db


class CustomProviderItem(BaseModel):
    id: str = Field(..., min_length=1, max_length=60)
    display_name: str = Field(..., min_length=2, max_length=80)
    api_key: str = Field(..., min_length=4, max_length=300)
    model_name: str = Field(..., min_length=2, max_length=120)
    fallback_model: str = Field(default="", max_length=120)
    base_url: str = Field(default="", max_length=240)


class PlatformSettingsPayload(BaseModel):
    # Branding
    app_name: str = Field(default=settings.app_name, min_length=2, max_length=80)
    app_logo_path: str = Field(default=settings.app_logo_path, min_length=3, max_length=200)

    # AI & STT
    gemini_model: str = Field(default=settings.gemini_model, max_length=80)
    gemini_model_fallback: str = Field(default=settings.gemini_model_fallback, max_length=80)
    openrouter_model: str = Field(default="meta-llama/llama-3.3-70b-instruct:free", max_length=120)
    openrouter_model_fallback: str = Field(default="google/gemma-3-27b-it:free", max_length=120)
    stt_provider: Literal["deepgram", "whisper"] = "deepgram"
    deepgram_model: Literal["nova-3", "nova-2"] = "nova-3"
    deepgram_language: str = Field(default=settings.deepgram_language, min_length=2, max_length=16)

    # Bot Worker Pool
    bot_name: str = Field(default="AI Interviewer", min_length=2, max_length=60)
    bot_provider: Literal["self_hosted"] = "self_hosted"
    bot_max_concurrent: int = Field(default=5, ge=1, le=50)
    bot_headless: bool = True
    bot_silence_timeout_sec: int = Field(default=25, ge=5, le=180)
    bot_warn_before_sec: int = Field(default=60, ge=10, le=300)
    bot_candidate_wait_timeout_sec: int = Field(
        default=int(os.getenv("BOT_CANDIDATE_WAIT_TIMEOUT_SEC", "300") or 300),
        ge=10,
        le=1800,
    )

    # Security & Demo
    single_session_per_user: bool = Field(default=settings.single_session_per_user)
    demo_notify_email: str = Field(default=settings.demo_notify_email, max_length=160)

    # Public Tunnel (Ngrok)
    public_base_url: str = Field(default="", max_length=240)
    ngrok_domain: str = Field(default="", max_length=160)
    ngrok_authtoken: str = Field(default="", max_length=240)

    # Centralized SMTP (Shared across all Company/College tenants)
    smtp_host: str = Field(default="smtp.gmail.com", max_length=120)
    smtp_port: str = Field(default="587", max_length=10)
    from_email: str = Field(default="", max_length=160)
    smtp_user: str = Field(default="", max_length=160)
    smtp_password: str = Field(default="", max_length=200)

    # AI, STT & Conferencing API Keys (stored in root .env, editable by Super Admin)
    gemini_api_key: str = Field(default="", max_length=300)
    openrouter_api_key: str = Field(default="", max_length=300)
    deepgram_api_key: str = Field(default="", max_length=300)
    zoom_account_id: str = Field(default="", max_length=120)
    zoom_client_id: str = Field(default="", max_length=120)
    zoom_client_secret: str = Field(default="", max_length=200)
    zoom_video_sdk_key: str = Field(default="", max_length=120)
    zoom_video_sdk_secret: str = Field(default="", max_length=200)
    google_meet_client_id: str = Field(default="", max_length=200)
    google_meet_client_secret: str = Field(default="", max_length=200)
    google_meet_refresh_token: str = Field(default="", max_length=400)

    # Dynamic custom AI providers added from UI
    custom_providers: List[CustomProviderItem] = Field(default_factory=list)


API_KEY_ENV_MAP = {
    "gemini_api_key": "GEMINI_API_KEY",
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "openrouter_model": "OPENROUTER_MODEL",
    "openrouter_model_fallback": "OPENROUTER_MODEL_FALLBACK",
    "deepgram_api_key": "DEEPGRAM_API_KEY",
    "smtp_host": "SMTP_HOST",
    "smtp_port": "SMTP_PORT",
    "from_email": "FROM_EMAIL",
    "smtp_user": "SMTP_USER",
    "smtp_password": "SMTP_PASSWORD",
    "public_base_url": "PUBLIC_BASE_URL",
    "ngrok_domain": "NGROK_DOMAIN",
    "ngrok_authtoken": "NGROK_AUTHTOKEN",
    "zoom_account_id": "ZOOM_ACCOUNT_ID",
    "zoom_client_id": "ZOOM_CLIENT_ID",
    "zoom_client_secret": "ZOOM_CLIENT_SECRET",
    "zoom_video_sdk_key": "ZOOM_VIDEO_SDK_KEY",
    "zoom_video_sdk_secret": "ZOOM_VIDEO_SDK_SECRET",
    "google_meet_client_id": "GOOGLE_MEET_CLIENT_ID",
    "google_meet_client_secret": "GOOGLE_MEET_CLIENT_SECRET",
    "google_meet_refresh_token": "GOOGLE_MEET_REFRESH_TOKEN",
}


def _read_env_keys() -> Dict[str, str]:
    out = {field: os.getenv(env_name, "").strip() for field, env_name in API_KEY_ENV_MAP.items()}
    if not out.get("openrouter_model"):
        out["openrouter_model"] = "meta-llama/llama-3.3-70b-instruct:free"
    if not out.get("openrouter_model_fallback"):
        out["openrouter_model_fallback"] = "google/gemma-3-27b-it:free"
    if not out.get("smtp_host"):
        out["smtp_host"] = "smtp.gmail.com"
    if not out.get("smtp_port"):
        out["smtp_port"] = "587"
    if not out.get("public_base_url") and out.get("ngrok_domain"):
        dom = out["ngrok_domain"].replace("https://", "").replace("http://", "").strip("/")
        if dom:
            out["public_base_url"] = f"https://{dom}"
    return out


def _write_raw_env(env_updates: Dict[str, str]) -> None:
    """Upsert arbitrary KEY=VALUE pairs into root .env and os.environ."""
    env_path: Path = ROOT_DIR / ".env"
    if not env_path.exists():
        for key, val in env_updates.items():
            os.environ[key] = str(val).strip()
        return
    lines = env_path.read_text(encoding="utf-8").splitlines()
    cleaned = {str(k).strip(): str(v).strip() for k, v in env_updates.items() if str(k).strip()}

    out = []
    seen = set()
    for line in lines:
        if "=" in line and not line.strip().startswith("#"):
            key = line.split("=", 1)[0].strip()
            if key in cleaned:
                out.append(f"{key}={cleaned[key]}")
                os.environ[key] = cleaned[key]
                seen.add(key)
                continue
        out.append(line)

    for key, val in cleaned.items():
        if key not in seen:
            out.append(f"{key}={val}")
            os.environ[key] = val

    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _write_env_keys(updates: Dict[str, str]) -> None:
    env_updates = {API_KEY_ENV_MAP[k]: str(v).strip() for k, v in updates.items() if k in API_KEY_ENV_MAP}
    _write_raw_env(env_updates)

    token = env_updates.get("NGROK_AUTHTOKEN", "").strip()
    if token:
        ngrok_cfg = ROOT_DIR / "ngrok.yml"
        ngrok_cfg.write_text(f'version: "2"\nauthtoken: {token}\n', encoding="utf-8")


def _env_int(key: str, default: int, lo: int, hi: int) -> int:
    raw = os.getenv(key, "").strip()
    if raw.isdigit():
        return max(lo, min(hi, int(raw)))
    return default


def get_env_defaults() -> Dict[str, Any]:
    return PlatformSettingsPayload(
        stt_provider="whisper" if settings.stt_provider == "whisper" else "deepgram",
        deepgram_model="nova-2" if settings.deepgram_model == "nova-2" else "nova-3",
        bot_max_concurrent=_env_int("BOT_MAX_CONCURRENT", 5, 1, 50),
        **_read_env_keys(),
    ).model_dump()


def get_effective_settings() -> Dict[str, Any]:
    """Return .env defaults + API keys merged with MongoDB platform_settings overrides."""
    base = get_env_defaults()
    try:
        db = get_db()
        doc = db.platform_settings.find_one({"_id": "global"}, {"_id": 0, "updated_at": 0, "updated_by": 0})
        if doc:
            for k, v in doc.items():
                if k in base and k not in API_KEY_ENV_MAP and v is not None:
                    base[k] = v
    except Exception:
        pass
    base.update(_read_env_keys())
    return base


def get_public_base_url() -> str:
    """Resolve the active public HTTPS origin (PUBLIC_BASE_URL / NGROK_DOMAIN) or local frontend URL."""
    eff = get_effective_settings()
    pub = (eff.get("public_base_url") or "").strip().rstrip("/")
    if pub:
        return pub
    dom = (eff.get("ngrok_domain") or "").strip().replace("https://", "").replace("http://", "").strip("/")
    if dom:
        return f"https://{dom}"
    return (settings.frontend_url or "http://localhost:1903").rstrip("/")


def save_platform_settings(payload: PlatformSettingsPayload, updated_by: str) -> Dict[str, Any]:
    data = payload.model_dump()
    if not (data.get("public_base_url") or "").strip() and (data.get("ngrok_domain") or "").strip():
        dom = data["ngrok_domain"].strip().replace("https://", "").replace("http://", "").strip("/")
        if dom:
            data["public_base_url"] = f"https://{dom}"
    elif (data.get("public_base_url") or "").strip():
        data["public_base_url"] = data["public_base_url"].strip().rstrip("/")

    api_updates = {k: str(data.pop(k, "") or "") for k in list(API_KEY_ENV_MAP.keys())}
    _write_env_keys(api_updates)
    _write_raw_env({"BOT_MAX_CONCURRENT": str(int(data.get("bot_max_concurrent") or 5))})

    db = get_db()
    db.platform_settings.update_one(
        {"_id": "global"},
        {
            "$set": {
                **data,
                "updated_by": updated_by,
                "updated_at": datetime.now(timezone.utc),
            }
        },
        upsert=True,
    )
    return {**data, **api_updates}
