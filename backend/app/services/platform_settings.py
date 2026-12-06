"""Runtime platform settings: MongoDB overrides + .env API key management for Super Admin."""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from fastapi import HTTPException, status
from pydantic import BaseModel, Field

from app.config import ROOT_DIR, settings
from app.db import get_db


class CustomProviderItem(BaseModel):
    id: str = Field(..., min_length=1, max_length=60)
    display_name: str = Field(..., min_length=2, max_length=80)
    api_key: str = Field(default="", max_length=300)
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
    zoom_bot_join_as_host: bool = False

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
    teams_tenant_id: str = Field(default="", max_length=120)
    teams_client_id: str = Field(default="", max_length=120)
    teams_client_secret: str = Field(default="", max_length=250)
    teams_organizer_user_id: str = Field(default="", max_length=180)

    # Dynamic custom AI providers added from UI
    custom_providers: List[CustomProviderItem] = Field(default_factory=list)
    clear_secrets: List[str] = Field(default_factory=list)


SECRET_SETTINGS_KEYS = frozenset({
    "gemini_api_key",
    "openrouter_api_key",
    "deepgram_api_key",
    "smtp_password",
    "ngrok_authtoken",
    "zoom_client_secret",
    "zoom_video_sdk_secret",
    "google_meet_client_secret",
    "google_meet_refresh_token",
    "teams_client_secret",
})
_MASKED_SENTINELS = frozenset({"***", "********", "••••••••", "__MASKED__"})
GOOGLE_AUTH_COOKIE_NAMES = frozenset({
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "SAPISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
})
_gmeet_rr_lock = threading.Lock()
_gmeet_rr_idx = 0


def _is_masked_or_blank(val: Any) -> bool:
    s = str(val or "").strip()
    return (not s) or (s in _MASKED_SENTINELS) or (set(s) <= {"*", "•"})


def validate_google_meet_storage_state(raw_obj: Any, *, label: str = "") -> Dict[str, Any]:
    """Validate and normalize a Playwright storage_state JSON object for Google Meet."""
    if not isinstance(raw_obj, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session file: expected a JSON object with Playwright cookies.",
        )
    raw_cookies = raw_obj.get("cookies")
    if not isinstance(raw_cookies, list) or not raw_cookies:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid session file: 'cookies' array is missing or empty.",
        )

    cleaned_cookies: List[Dict[str, Any]] = []
    google_cookie_count = 0
    auth_names = set()
    expiries: List[float] = []

    for c in raw_cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        domain = str(c.get("domain") or "").strip()
        if not name or not domain:
            continue
        cleaned_cookies.append(dict(c))
        dom_l = domain.lower()
        if "google.com" in dom_l or "meet.google.com" in dom_l:
            google_cookie_count += 1
            if name in GOOGLE_AUTH_COOKIE_NAMES and value:
                auth_names.add(name)
                try:
                    exp_val = float(c.get("expires") or 0)
                    if exp_val > 0:
                        expiries.append(exp_val)
                except (TypeError, ValueError):
                    pass

    if google_cookie_count == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded JSON has no google.com / meet.google.com cookies. Generate it using save_gmeet_session.",
        )
    if not auth_names:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded JSON is not signed into a Google account (missing Google auth cookies). Sign in completely before saving.",
        )

    now_ts = datetime.now(timezone.utc).timestamp()
    earliest_expiry = min(expiries) if expiries else None
    if earliest_expiry is not None and earliest_expiry <= now_ts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded Google session cookies are already expired. Generate a fresh session JSON.",
        )

    raw_origins = raw_obj.get("origins")
    cleaned_origins = [o for o in raw_origins if isinstance(o, dict)] if isinstance(raw_origins, list) else []
    normalized_state = {"cookies": cleaned_cookies, "origins": cleaned_origins}
    if len(json.dumps(normalized_state)) > 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Session JSON exceeds 1MB limit.",
        )

    clean_label = (label or "google_meet_session.json").strip()[:80] or "google_meet_session.json"
    return {
        "label": clean_label,
        "cookie_count": len(cleaned_cookies),
        "google_cookie_count": google_cookie_count,
        "auth_cookie_count": len(auth_names),
        "has_auth_cookies": True,
        "earliest_expiry": int(earliest_expiry) if earliest_expiry else None,
        "storage_state": normalized_state,
    }


def _read_raw_google_meet_sessions(db: Any = None) -> List[Dict[str, Any]]:
    try:
        conn = db if db is not None else get_db()
        doc = conn.platform_settings.find_one({"_id": "global"}, {"google_meet_bot_sessions": 1, "_id": 0})
        raw = (doc or {}).get("google_meet_bot_sessions")
        if isinstance(raw, list):
            return [s for s in raw if isinstance(s, dict) and isinstance(s.get("storage_state"), dict)]
    except Exception:
        pass
    return []


def mask_google_meet_bot_sessions(raw_sessions: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Return safe session metadata without exposing cookie values to browser UI."""
    sessions = raw_sessions if raw_sessions is not None else _read_raw_google_meet_sessions()
    now_ts = datetime.now(timezone.utc).timestamp()
    out: List[Dict[str, Any]] = []
    for s in sessions:
        exp = s.get("earliest_expiry")
        is_expired = bool(isinstance(exp, (int, float)) and exp > 0 and exp <= now_ts)
        out.append({
            "id": str(s.get("id") or ""),
            "label": str(s.get("label") or "google_meet_session.json"),
            "cookie_count": int(s.get("cookie_count") or 0),
            "google_cookie_count": int(s.get("google_cookie_count") or 0),
            "auth_cookie_count": int(s.get("auth_cookie_count") or 0),
            "has_auth_cookies": bool(s.get("has_auth_cookies")),
            "earliest_expiry": exp,
            "is_expired": is_expired,
            "uploaded_at": str(s.get("uploaded_at") or ""),
        })
    return out


def add_google_meet_bot_session(
    raw_obj: Any,
    *,
    label: str = "",
    uploaded_by: str = "superadmin",
    db: Any = None,
) -> Dict[str, Any]:
    parsed = validate_google_meet_storage_state(raw_obj, label=label)
    conn = db if db is not None else get_db()
    existing = _read_raw_google_meet_sessions(conn)
    now_iso = datetime.now(timezone.utc).isoformat()
    entry = {
        "id": f"gm_{uuid.uuid4().hex[:10]}",
        "label": parsed["label"],
        "cookie_count": parsed["cookie_count"],
        "google_cookie_count": parsed["google_cookie_count"],
        "auth_cookie_count": parsed["auth_cookie_count"],
        "has_auth_cookies": parsed["has_auth_cookies"],
        "earliest_expiry": parsed["earliest_expiry"],
        "uploaded_at": now_iso,
        "uploaded_by": uploaded_by,
        "storage_state": parsed["storage_state"],
    }
    # Replace existing entry with same filename label so re-uploading updates cleanly; cap at 20 pool accounts.
    updated = [s for s in existing if str(s.get("label") or "").lower() != parsed["label"].lower()]
    updated.append(entry)
    if len(updated) > 20:
        updated = updated[-20:]
    conn.platform_settings.update_one(
        {"_id": "global"},
        {"$set": {"google_meet_bot_sessions": updated, "updated_by": uploaded_by, "updated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )
    return mask_google_meet_bot_sessions([entry])[0]


def delete_google_meet_bot_session(session_id: str, *, updated_by: str = "superadmin", db: Any = None) -> List[Dict[str, Any]]:
    conn = db if db is not None else get_db()
    if (session_id or "").strip().lower() == "all":
        updated: List[Dict[str, Any]] = []
    else:
        existing = _read_raw_google_meet_sessions(conn)
        updated = [s for s in existing if str(s.get("id") or "") != session_id]
    conn.platform_settings.update_one(
        {"_id": "global"},
        {"$set": {"google_meet_bot_sessions": updated, "updated_by": updated_by, "updated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )
    return mask_google_meet_bot_sessions(updated)


def get_google_meet_storage_state_by_id(session_id: Optional[str] = None, db: Any = None) -> Optional[Dict[str, Any]]:
    sessions = _read_raw_google_meet_sessions(db)
    if not sessions:
        return None
    if session_id:
        for s in sessions:
            if str(s.get("id") or "") == session_id:
                return copy.deepcopy(s["storage_state"])
        return None
    return copy.deepcopy(sessions[0]["storage_state"])


def pick_google_meet_storage_state(db: Any = None) -> Optional[Dict[str, Any]]:
    """Select an active non-expired Google Meet storage_state dict round-robin from the pool."""
    global _gmeet_rr_idx
    sessions = _read_raw_google_meet_sessions(db)
    if not sessions:
        return None
    now_ts = datetime.now(timezone.utc).timestamp()
    active = [
        s for s in sessions
        if not (isinstance(s.get("earliest_expiry"), (int, float)) and s["earliest_expiry"] > 0 and s["earliest_expiry"] <= now_ts)
    ]
    pool = active or sessions
    with _gmeet_rr_lock:
        chosen = pool[_gmeet_rr_idx % len(pool)]
        _gmeet_rr_idx = (_gmeet_rr_idx + 1) % len(pool)
    return copy.deepcopy(chosen["storage_state"])


def mask_platform_settings(eff: Dict[str, Any]) -> Dict[str, Any]:
    """Return a deep copy of settings with all raw secrets stripped for browser UI responses."""
    out = copy.deepcopy(eff)
    out.pop("clear_secrets", None)
    out.pop("google_meet_bot_sessions", None)
    for k in SECRET_SETTINGS_KEYS:
        if k in out:
            out[k] = ""
    if isinstance(out.get("custom_providers"), list):
        masked_cps = []
        for cp in out["custom_providers"]:
            if isinstance(cp, dict):
                cp_copy = dict(cp)
                cp_copy["has_api_key"] = bool(str(cp_copy.get("api_key") or "").strip())
                cp_copy["api_key"] = ""
                masked_cps.append(cp_copy)
        out["custom_providers"] = masked_cps
    out["google_meet_bot_sessions"] = mask_google_meet_bot_sessions()
    return out


def build_secrets_status(eff: Dict[str, Any]) -> Dict[str, Any]:
    """Return boolean configuration status flags without exposing raw secret characters."""
    gm_sessions = mask_google_meet_bot_sessions()
    active_gm_sessions = [s for s in gm_sessions if s.get("has_auth_cookies") and not s.get("is_expired")]
    return {
        "gemini_api_key": bool(eff.get("gemini_api_key")),
        "openrouter_api_key": bool(eff.get("openrouter_api_key")),
        "deepgram_api_key": bool(eff.get("deepgram_api_key")),
        "smtp_password": bool(eff.get("smtp_password")),
        "ngrok_authtoken": bool(eff.get("ngrok_authtoken")),
        "zoom_client_secret": bool(eff.get("zoom_client_secret")),
        "zoom_video_sdk_secret": bool(eff.get("zoom_video_sdk_secret")),
        "google_meet_client_secret": bool(eff.get("google_meet_client_secret")),
        "google_meet_refresh_token": bool(eff.get("google_meet_refresh_token")),
        "google_meet_bot_session_configured": bool(active_gm_sessions),
        "google_meet_bot_session_count": len(active_gm_sessions),
        "teams_client_secret": bool(eff.get("teams_client_secret")),
        "smtp_configured": bool(eff.get("smtp_user") and eff.get("smtp_password")),
        "zoom_configured": bool(eff.get("zoom_account_id") and eff.get("zoom_client_id") and eff.get("zoom_client_secret")),
        "zoom_video_sdk_configured": bool(
            (eff.get("zoom_video_sdk_key") and eff.get("zoom_video_sdk_secret"))
            or (eff.get("zoom_client_id") and eff.get("zoom_client_secret"))
        ),
        "google_meet_configured": bool(
            eff.get("google_meet_client_id") and eff.get("google_meet_client_secret") and eff.get("google_meet_refresh_token")
        ),
        "teams_configured": bool(
            eff.get("teams_tenant_id")
            and eff.get("teams_client_id")
            and eff.get("teams_client_secret")
            and eff.get("teams_organizer_user_id")
        ),
        "ngrok_configured": bool(eff.get("public_base_url") or eff.get("ngrok_domain")),
        "custom_provider_keys": {
            str(cp.get("id")): bool(str(cp.get("api_key") or "").strip())
            for cp in (eff.get("custom_providers") or [])
            if isinstance(cp, dict) and cp.get("id")
        },
    }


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
    "teams_tenant_id": "TEAMS_TENANT_ID",
    "teams_client_id": "TEAMS_CLIENT_ID",
    "teams_client_secret": "TEAMS_CLIENT_SECRET",
    "teams_organizer_user_id": "TEAMS_ORGANIZER_USER_ID",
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


def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key, "").strip().lower()
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    return default


def get_env_defaults() -> Dict[str, Any]:
    return PlatformSettingsPayload(
        stt_provider="whisper" if settings.stt_provider == "whisper" else "deepgram",
        deepgram_model="nova-2" if settings.deepgram_model == "nova-2" else "nova-3",
        bot_max_concurrent=_env_int("BOT_MAX_CONCURRENT", 5, 1, 50),
        zoom_bot_join_as_host=_env_bool("ZOOM_BOT_JOIN_AS_HOST", False),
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
    existing_eff = get_effective_settings()
    data = payload.model_dump()
    clear_set = {str(s).strip() for s in (data.pop("clear_secrets", None) or []) if str(s).strip()}

    if not (data.get("public_base_url") or "").strip() and (data.get("ngrok_domain") or "").strip():
        dom = data["ngrok_domain"].strip().replace("https://", "").replace("http://", "").strip("/")
        if dom:
            data["public_base_url"] = f"https://{dom}"
    elif (data.get("public_base_url") or "").strip():
        data["public_base_url"] = data["public_base_url"].strip().rstrip("/")

    # Preserve existing secrets when browser submits blank/masked values unless explicitly cleared
    for sk in SECRET_SETTINGS_KEYS:
        if sk in clear_set:
            data[sk] = ""
        elif _is_masked_or_blank(data.get(sk)):
            data[sk] = str(existing_eff.get(sk, "") or "")
        else:
            data[sk] = str(data.get(sk) or "").strip()

    existing_custom_keys = {
        str(cp.get("id")): str(cp.get("api_key") or "").strip()
        for cp in (existing_eff.get("custom_providers") or [])
        if isinstance(cp, dict) and cp.get("id")
    }
    resolved_custom: List[Dict[str, Any]] = []
    for cp in (data.get("custom_providers") or []):
        cp_id = str(cp.get("id") or "").strip()
        raw_key = str(cp.get("api_key") or "").strip()
        if f"custom:{cp_id}" in clear_set:
            resolved_key = ""
        elif _is_masked_or_blank(raw_key):
            resolved_key = existing_custom_keys.get(cp_id, "")
        else:
            resolved_key = raw_key
        if len(resolved_key) < 4:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Custom provider '{cp.get('display_name') or cp_id}' requires an API key of at least 4 characters.",
            )
        cp["api_key"] = resolved_key
        resolved_custom.append(cp)
    data["custom_providers"] = resolved_custom

    api_updates = {k: str(data.pop(k, "") or "") for k in list(API_KEY_ENV_MAP.keys())}
    _write_env_keys(api_updates)
    _write_raw_env(
        {
            "BOT_MAX_CONCURRENT": str(int(data.get("bot_max_concurrent") or 5)),
            "ZOOM_BOT_JOIN_AS_HOST": "true" if data.get("zoom_bot_join_as_host") else "false",
        }
    )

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
