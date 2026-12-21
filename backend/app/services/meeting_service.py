"""Zoom, Google Meet auto-provisioning, and Bot Worker HTTP bridge."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import string
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse
from weakref import WeakKeyDictionary

import httpx
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from app.config import settings
from app.services.platform_settings import get_effective_settings

log = logging.getLogger("interview_new.meeting_service")

_zoom_token_cache: Dict[str, Any] = {"key": "", "token": "", "expires_at": 0.0}
_zoom_hosts_cache: Dict[str, Any] = {"key": "", "hosts": [], "expires_at": 0.0}
_zoom_host_inflight: Dict[str, int] = {}
_zoom_alloc_locks: WeakKeyDictionary[Any, asyncio.Lock] = WeakKeyDictionary()
_room_pool_locks: WeakKeyDictionary[Any, asyncio.Lock] = WeakKeyDictionary()
_meet_token_cache: Dict[str, Any] = {"key": "", "token": "", "expires_at": 0.0}
_teams_token_cache: Dict[str, Any] = {"key": "", "token": "", "expires_at": 0.0}


def get_zoom_allocation_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _zoom_alloc_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _zoom_alloc_locks[loop] = lock
    return lock


def get_room_pool_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _room_pool_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _room_pool_locks[loop] = lock
    return lock


def bot_internal_secret() -> str:
    return hmac.new(
        settings.jwt_secret_key.encode("utf-8"),
        b"interview_new_bot_bridge",
        hashlib.sha256,
    ).hexdigest()


FACE_PAGE_TOKEN_TTL_SEC = max(300, int(os.getenv("FACE_PAGE_TOKEN_TTL_SEC", "86400")))
VOICE_PAGE_TOKEN_TTL_SEC = max(300, int(os.getenv("VOICE_PAGE_TOKEN_TTL_SEC", "1800")))
VOICE_PASS_TOKEN_TTL_SEC = max(120, int(os.getenv("VOICE_PASS_TOKEN_TTL_SEC", "900")))
SESSION_ROOM_TOKEN_TTL_SEC = max(600, int(os.getenv("SESSION_ROOM_TOKEN_TTL_SEC", "10800")))

ZOOM_HOST_LOCK_STALE_MINUTES = 45
ZOOM_HOST_DAILY_MEETING_CAP = 95
ZOOM_BASIC_MEETING_DURATION_MINUTES = 38


def _sign_scoped_token(
    scope: str,
    tenant_id: str,
    username: str,
    ttl_sec: int,
    nonce: str = "",
) -> str:
    """Sign an expiring HMAC-SHA256 token scoped to a tenant/candidate pair."""
    ttl = max(60, int(ttl_sec))
    exp_ts = int(time.time()) + ttl
    payload = f"{scope}:{tenant_id}:{username}:{nonce}:{exp_ts}" if nonce else f"{scope}:{tenant_id}:{username}:{exp_ts}"
    sig = hmac.new(settings.jwt_secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp_ts}.{nonce}.{sig}" if nonce else f"{exp_ts}.{sig}"


def _verify_scoped_token(
    scope: str,
    tenant_id: str,
    username: str,
    token: str,
    *,
    require_nonce: bool = False,
    expected_nonce: Optional[str] = None,
) -> bool:
    """Verify an expiring scoped HMAC token and optional single-use nonce."""
    parts = (token or "").strip().split(".")
    if require_nonce:
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        if not nonce or not expected_nonce or not hmac.compare_digest(str(expected_nonce), nonce):
            return False
    else:
        if len(parts) != 2:
            return False
        exp_str, sig = parts
        nonce = ""
    if not exp_str.isdigit() or not sig:
        return False
    if int(time.time()) > int(exp_str):
        return False
    payload = f"{scope}:{tenant_id}:{username}:{nonce}:{exp_str}" if nonce else f"{scope}:{tenant_id}:{username}:{exp_str}"
    expected_sig = hmac.new(settings.jwt_secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected_sig, sig)


def sign_face_page_token(tenant_id: str, username: str, ttl_sec: Optional[int] = None) -> str:
    return _sign_scoped_token(
        "face-reg",
        tenant_id,
        username,
        ttl_sec if ttl_sec is not None else FACE_PAGE_TOKEN_TTL_SEC,
    )


def verify_face_page_token(tenant_id: str, username: str, token: str) -> bool:
    return _verify_scoped_token("face-reg", tenant_id, username, token)


def sign_voice_page_token(tenant_id: str, username: str, ttl_sec: Optional[int] = None) -> str:
    """Sign a short-lived token authorizing standalone pre-join voice enrollment."""
    return _sign_scoped_token(
        "voice-reg",
        tenant_id,
        username,
        ttl_sec if ttl_sec is not None else VOICE_PAGE_TOKEN_TTL_SEC,
    )


def verify_voice_page_token(tenant_id: str, username: str, token: str) -> bool:
    """Validate a pre-join voice enrollment page token."""
    return _verify_scoped_token("voice-reg", tenant_id, username, token)


def sign_voice_pass_token(
    tenant_id: str,
    username: str,
    nonce: str,
    ttl_sec: Optional[int] = None,
) -> str:
    """Sign a per-attempt voice-pass token bound to a server-stored nonce."""
    return _sign_scoped_token(
        "voice-pass",
        tenant_id,
        username,
        ttl_sec if ttl_sec is not None else VOICE_PASS_TOKEN_TTL_SEC,
        nonce=nonce,
    )


def verify_voice_pass_token(
    tenant_id: str,
    username: str,
    token: str,
    expected_nonce: Optional[str] = None,
) -> bool:
    """Validate a per-attempt voice-pass token against the candidate's active nonce."""
    return _verify_scoped_token(
        "voice-pass",
        tenant_id,
        username,
        token,
        require_nonce=True,
        expected_nonce=expected_nonce,
    )


def sign_session_room_token(
    tenant_id: str,
    username: str,
    session_id: str,
    ttl_sec: Optional[int] = None,
) -> str:
    """Sign an expiring token authorizing the pre-join waiting room & live status monitor."""
    clean_sid = (session_id or "").strip()
    return _sign_scoped_token(
        f"session-room:{clean_sid}",
        tenant_id,
        username,
        ttl_sec if ttl_sec is not None else SESSION_ROOM_TOKEN_TTL_SEC,
    )


def verify_session_room_token(
    tenant_id: str,
    username: str,
    session_id: str,
    token: str,
) -> bool:
    """Validate a pre-join waiting room & status monitor token."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return False
    return _verify_scoped_token(f"session-room:{clean_sid}", tenant_id, username, token)


def sign_zoom_sdk_bot_token(
    tenant_id: str,
    username: str,
    session_id: str,
    ttl_sec: Optional[int] = None,
) -> str:
    """Sign a scoped token authorizing the bot worker to load /meetings/zoom-sdk-bot."""
    clean_sid = (session_id or "").strip()
    return _sign_scoped_token(
        f"zoom-sdk-bot:{clean_sid}",
        tenant_id,
        username,
        ttl_sec if ttl_sec is not None else SESSION_ROOM_TOKEN_TTL_SEC,
    )


def verify_zoom_sdk_bot_token(
    tenant_id: str,
    username: str,
    session_id: str,
    token: str,
) -> bool:
    """Validate a scoped token for /meetings/zoom-sdk-bot."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return False
    return _verify_scoped_token(f"zoom-sdk-bot:{clean_sid}", tenant_id, username, token)


def normalize_meeting_room_key(provider: str, url: str) -> str:
    """Normalize Zoom/Meet/Teams URLs into a canonical room key so variants match identically."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").strip()
    prov = (provider or "").strip().lower()

    if prov == "zoom" or "zoom.us" in host:
        m = re.search(r"/(?:j|s|wc)/(\d{7,14})", path)
        if m:
            return f"zoom:{m.group(1)}"

    if prov == "google_meet" or "meet.google.com" in host:
        code = path.strip("/").split("/")[0]
        if code:
            return f"google_meet:{code.lower()}"

    if prov == "teams" or any(d in host for d in ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")):
        decoded_path = unquote(path)
        m_meetup = re.search(r"/l/meetup-join/([^/?#]+)", decoded_path, re.IGNORECASE)
        if m_meetup:
            return f"teams:{m_meetup.group(1).strip('/').lower()}"
        m_meet = re.search(r"/meet/([^/?#]+)", decoded_path, re.IGNORECASE)
        if m_meet:
            return f"teams:meet_{m_meet.group(1).strip('/').lower()}"

    qs = parse_qs(parsed.query, keep_blank_values=False)
    for transient in ("uname", "authuser", "hs", "anon", "deeplinkid", "launchagent", "type", "enablemobilepage", "suppressprompt"):
        qs.pop(transient, None)
        for existing_k in list(qs.keys()):
            if existing_k.lower() == transient:
                qs.pop(existing_k, None)
    clean_q = urlencode(sorted((k, v[0]) for k, v in qs.items() if v))
    clean_path = path.rstrip("/") or "/"
    base = f"{parsed.scheme.lower() or 'https'}://{host}{clean_path}"
    return f"{base}?{clean_q}" if clean_q else base


def is_zoom_oauth_configured() -> bool:
    eff = get_effective_settings()
    return bool(
        (eff.get("zoom_account_id") or "").strip()
        and (eff.get("zoom_client_id") or "").strip()
        and (eff.get("zoom_client_secret") or "").strip()
    )


def is_google_meet_api_configured() -> bool:
    eff = get_effective_settings()
    return bool(
        (eff.get("google_meet_client_id") or "").strip()
        and (eff.get("google_meet_client_secret") or "").strip()
        and (eff.get("google_meet_refresh_token") or "").strip()
    )


def is_teams_api_configured() -> bool:
    eff = get_effective_settings()
    return bool(
        (eff.get("teams_tenant_id") or "").strip()
        and (eff.get("teams_client_id") or "").strip()
        and (eff.get("teams_client_secret") or "").strip()
        and (eff.get("teams_organizer_user_id") or "").strip()
    )


def is_zoom_video_sdk_configured() -> bool:
    eff = get_effective_settings()
    key = (eff.get("zoom_video_sdk_key") or eff.get("zoom_client_id") or "").strip()
    sec = (eff.get("zoom_video_sdk_secret") or eff.get("zoom_client_secret") or "").strip()
    return bool(key and sec)


def generate_video_sdk_token(
    *,
    session_name: str,
    user_identity: str,
    role: int = 0,
    session_key: str = "",
    duration_seconds: int = 86400,
) -> Dict[str, Any]:
    """Generate a HS256 Zoom Video SDK session JWT."""
    from jose import jwt

    eff = get_effective_settings()
    sdk_key = (eff.get("zoom_video_sdk_key") or eff.get("zoom_client_id") or "zoom_video_sdk_dev").strip()
    sdk_secret = (eff.get("zoom_video_sdk_secret") or eff.get("zoom_client_secret") or settings.jwt_secret_key).strip()
    now = int(time.time())
    iat = now - 30
    exp = now + max(60, duration_seconds)

    payload: Dict[str, Any] = {
        "app_key": sdk_key,
        "version": 1,
        "user_identity": user_identity,
        "iat": iat,
        "exp": exp,
        "tpc": session_name,
        "role_type": 1 if role == 1 else 0,
        "cloud_recording_option": 0,
    }
    if session_key:
        payload["session_key"] = session_key

    token = jwt.encode(payload, sdk_secret, algorithm="HS256")
    return {
        "token": token,
        "session_name": session_name,
        "sdk_key": sdk_key,
        "user_identity": user_identity,
        "role": payload["role_type"],
        "expires_at": exp,
    }


def is_zoom_meeting_sdk_configured() -> bool:
    """Return True when Super Admin has saved dedicated Zoom General App (Meeting SDK) keys."""
    eff = get_effective_settings()
    return bool(
        (eff.get("zoom_meeting_sdk_client_id") or "").strip()
        and (eff.get("zoom_meeting_sdk_client_secret") or "").strip()
    )


def parse_zoom_meeting_credentials(join_url: str, fallback_meeting_id: str = "") -> tuple[str, str]:
    """Extract clean numeric Zoom meeting number and optional passcode from a Zoom URL/ID."""
    raw_url = (join_url or "").strip()
    clean_id = re.sub(r"\D+", "", (fallback_meeting_id or "").strip())
    passcode = ""
    if raw_url:
        parsed = urlparse(raw_url)
        qs = parse_qs(parsed.query or "", keep_blank_values=False)
        passcode = str((qs.get("pwd") or [""])[0] or "").strip()
        if not clean_id:
            m = re.search(r"/(?:j|s|wc)/(\d{7,14})", parsed.path or "")
            if m:
                clean_id = m.group(1)
            else:
                confno = (qs.get("confno") or [""])[0]
                clean_id = re.sub(r"\D+", "", str(confno or ""))
    return clean_id, passcode


async def get_zoom_user_zak(user_id: str = "me") -> str:
    """Fetch a Zoom Access Key (ZAK) via Server-to-Server OAuth for host/authenticated SDK join."""
    if not is_zoom_oauth_configured():
        return ""
    try:
        token = await _get_zoom_access_token()
        uid = quote((user_id or "me").strip() or "me", safe="")
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"https://api.zoom.us/v2/users/{uid}/token",
                params={"type": "zak"},
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code >= 400:
                log.warning("Zoom ZAK fetch failed (%s): %s", resp.status_code, resp.text[:240])
                return ""
            data = resp.json() if resp.content else {}
            return str(data.get("token") or "").strip()
    except Exception as exc:
        log.warning("Zoom ZAK fetch exception: %s", exc)
        return ""


def generate_meeting_sdk_signature(
    *,
    meeting_number: str,
    role: int = 0,
    duration_seconds: int = 7200,
) -> Dict[str, Any]:
    """Generate a HS256 Zoom Meeting SDK / In-Client Web Signature."""
    from jose import jwt

    eff = get_effective_settings()
    msdk_id = (eff.get("zoom_meeting_sdk_client_id") or "").strip()
    msdk_secret = (eff.get("zoom_meeting_sdk_client_secret") or "").strip()
    using_general_app = bool(msdk_id and msdk_secret)
    if using_general_app:
        client_id, client_secret = msdk_id, msdk_secret
    else:
        client_id = (eff.get("zoom_client_id") or eff.get("zoom_video_sdk_key") or "zoom_client_dev").strip()
        client_secret = (eff.get("zoom_client_secret") or eff.get("zoom_video_sdk_secret") or settings.jwt_secret_key).strip()

    clean_mn = re.sub(r"\D+", "", str(meeting_number or "")) or str(meeting_number or "").strip()
    now = int(time.time())
    iat = now - 30
    # Zoom Meeting SDK JWT validation requires exp - iat >= 1800s and <= 48h.
    exp = iat + min(172800, max(1800, int(duration_seconds)))

    payload = {
        "appKey": client_id,
        "sdkKey": client_id,
        "mn": clean_mn,
        "role": 1 if role == 1 else 0,
        "iat": iat,
        "exp": exp,
        "tokenExp": exp,
    }
    signature = jwt.encode(payload, client_secret, algorithm="HS256")
    return {
        "signature": signature,
        "sdk_key": client_id,
        "meeting_number": clean_mn,
        "role": payload["role"],
        "expires_at": exp,
        "using_general_app": using_general_app,
    }


async def _get_zoom_access_token(force_refresh: bool = False) -> str:
    eff = get_effective_settings()
    acc_id = (eff.get("zoom_account_id") or "").strip()
    c_id = (eff.get("zoom_client_id") or "").strip()
    c_sec = (eff.get("zoom_client_secret") or "").strip()
    if not (acc_id and c_id and c_sec):
        raise ValueError("Zoom S2S OAuth credentials are not configured.")

    cache_key = f"{acc_id}:{c_id}"
    now = time.time()
    if (
        not force_refresh
        and _zoom_token_cache["key"] == cache_key
        and _zoom_token_cache["token"]
        and now < _zoom_token_cache["expires_at"]
    ):
        return _zoom_token_cache["token"]

    auth_hdr = base64.b64encode(f"{c_id}:{c_sec}".encode("utf-8")).decode("utf-8")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://zoom.us/oauth/token",
            params={"grant_type": "account_credentials", "account_id": acc_id},
            headers={"Authorization": f"Basic {auth_hdr}", "Content-Type": "application/x-www-form-urlencoded"},
        )
    if resp.status_code != 200:
        raise RuntimeError(f"Zoom OAuth failed ({resp.status_code}): {resp.text[:250]}")

    data = resp.json()
    token = data.get("access_token") or ""
    expires_in = int(data.get("expires_in") or 3600)
    _zoom_token_cache.update({"key": cache_key, "token": token, "expires_at": now + max(60, expires_in - 300)})
    return token


async def list_zoom_hosts(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Return configured Zoom host pool or auto-discover active users via GET /v2/users."""
    eff = get_effective_settings()
    raw_pool = str(eff.get("zoom_host_pool") or "").strip()
    if raw_pool:
        hosts: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for item in re.split(r"[\r\n,;]+", raw_pool):
            hid = item.strip()
            if not hid or hid.lower() in seen:
                continue
            seen.add(hid.lower())
            hosts.append({"id": hid, "email": hid, "type": 2, "source": "configured"})
        if hosts:
            return hosts

    if not is_zoom_oauth_configured():
        return [{"id": "me", "email": "me", "type": 1, "source": "fallback"}]

    acc_id = (eff.get("zoom_account_id") or "").strip()
    c_id = (eff.get("zoom_client_id") or "").strip()
    cache_key = f"{acc_id}:{c_id}"
    now = time.time()
    if (
        not force_refresh
        and _zoom_hosts_cache["key"] == cache_key
        and _zoom_hosts_cache["hosts"]
        and now < _zoom_hosts_cache["expires_at"]
    ):
        return list(_zoom_hosts_cache["hosts"])

    try:
        token = await _get_zoom_access_token()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://api.zoom.us/v2/users",
                params={"status": "active", "page_size": 300},
                headers={"Authorization": f"Bearer {token}"},
            )
        if resp.status_code != 200:
            log.warning("Zoom host list discovery failed (%s): %s", resp.status_code, resp.text[:240])
            return [{"id": "me", "email": "me", "type": 1, "source": "fallback"}]
        raw_users = (resp.json() or {}).get("users") or []
        discovered: List[Dict[str, Any]] = []
        for idx, u in enumerate(raw_users):
            if not isinstance(u, dict):
                continue
            if str(u.get("status") or "active").strip().lower() != "active":
                continue
            uid = str(u.get("id") or u.get("email") or "").strip()
            if not uid:
                continue
            utype = int(u.get("type") or 1)
            discovered.append(
                {
                    "id": uid,
                    "email": str(u.get("email") or uid).strip(),
                    "type": utype,
                    "order": idx,
                    "source": "oauth",
                }
            )
        # Prioritize Licensed/Pro/Business/Enterprise users (type >= 2) ahead of Basic (type == 1)
        discovered.sort(key=lambda h: (0 if int(h.get("type") or 1) >= 2 else 1, int(h.get("order") or 0)))
        if discovered:
            _zoom_hosts_cache["key"] = cache_key
            _zoom_hosts_cache["hosts"] = discovered
            _zoom_hosts_cache["expires_at"] = now + 120.0
            return list(discovered)
    except Exception as exc:
        log.warning("Zoom host discovery exception: %s", exc)

    return [{"id": "me", "email": "me", "type": 1, "source": "fallback"}]


def count_active_zoom_hosts(db: Any, *, stale_seconds: int = 3600) -> Dict[str, int]:
    """Count currently active Zoom sessions grouped by zoom_host_user_id."""
    counts: Dict[str, int] = {}
    if db is None or getattr(db, "live_exams", None) is None:
        return counts
    now_utc = datetime.now(timezone.utc)
    terminal = {"completed", "failed", "unavailable", "aborted", "no_show", "queued"}
    for live in db.live_exams.find(
        {"is_live": True, "mode": "zoom"},
        {"_id": 0, "zoom_host_user_id": 1, "bot_status": 1, "updated_at": 1, "started_at": 1},
    ):
        bst = str(live.get("bot_status") or "").strip().lower()
        if bst in terminal:
            continue
        raw_ts = str(live.get("updated_at") or live.get("started_at") or "").strip()
        if raw_ts:
            try:
                dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age = (now_utc - dt).total_seconds()
                limit = 300 if bst in ("", "launching") else stale_seconds
                if age > limit:
                    continue
            except Exception:
                pass
        hid = str(live.get("zoom_host_user_id") or "me").strip() or "me"
        counts[hid] = counts.get(hid, 0) + 1
    return counts


async def reserve_zoom_host_slot(db: Any, *, max_per_host: int = 1) -> Optional[Dict[str, Any]]:
    """Atomically select and reserve the least-loaded Zoom host below max_per_host."""
    cap = max(1, int(max_per_host or 1))
    async with get_zoom_allocation_lock():
        hosts = await list_zoom_hosts()
        if not hosts:
            return None
        db_counts = count_active_zoom_hosts(db)
        best_host: Optional[Dict[str, Any]] = None
        best_key = (10**9, 10**9, 10**9)
        default_hid = str(hosts[0].get("id") or "me")
        for idx, host in enumerate(hosts):
            hid = str(host.get("id") or "").strip()
            if not hid:
                continue
            email_key = str(host.get("email") or "").strip()
            load = db_counts.get(hid, 0)
            if email_key and email_key != hid:
                load += db_counts.get(email_key, 0)
            if hid != "me" and hid == default_hid:
                load += db_counts.get("me", 0)
            load += _zoom_host_inflight.get(hid, 0)
            if load >= cap:
                continue
            tier_rank = 0 if int(host.get("type") or 1) >= 2 else 1
            cand_key = (load, tier_rank, idx)
            if cand_key < best_key:
                best_key = cand_key
                best_host = host
        if best_host is None:
            return None
        chosen_id = str(best_host["id"])
        _zoom_host_inflight[chosen_id] = _zoom_host_inflight.get(chosen_id, 0) + 1
        return best_host


def release_zoom_host_reservation(host_id: str) -> None:
    """Release an in-flight Zoom host reservation counter once DB state is written."""
    hid = (host_id or "").strip()
    if not hid:
        return
    cur = _zoom_host_inflight.get(hid, 0)
    if cur <= 1:
        _zoom_host_inflight.pop(hid, None)
    else:
        _zoom_host_inflight[hid] = cur - 1


def _to_utc_dt(val: Any) -> Optional[datetime]:
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val.astimezone(timezone.utc)
    raw = str(val or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except Exception:
        return None


def _col_count(col: Any, filt: Optional[Dict[str, Any]] = None) -> int:
    query = filt or {}
    cnt_fn = getattr(col, "count_documents", None)
    if callable(cnt_fn):
        try:
            return int(cnt_fn(query))
        except Exception:
            pass
    return len(list(col.find(query)))


def _generate_strong_zoom_password(length: int = 16) -> str:
    """Generate a strong random Zoom-compliant password (upper, lower, digit, special)."""
    sys_rand = secrets.SystemRandom()
    uppers = string.ascii_uppercase
    lowers = string.ascii_lowercase
    digits = string.digits
    specials = "!@#$%^&*"
    chars = [
        secrets.choice(uppers),
        secrets.choice(uppers),
        secrets.choice(lowers),
        secrets.choice(lowers),
        secrets.choice(digits),
        secrets.choice(digits),
        secrets.choice(specials),
        secrets.choice(specials),
    ]
    pool = uppers + lowers + digits + specials
    while len(chars) < max(12, length):
        chars.append(secrets.choice(pool))
    sys_rand.shuffle(chars)
    return "".join(chars)


def _next_zoom_host_sequence(db: Any) -> int:
    """Atomically increment and return the monotonic host index counter."""
    counters = getattr(db, "counters", None)
    if counters is not None and callable(getattr(counters, "find_one_and_update", None)):
        res = counters.find_one_and_update(
            {"_id": "zoom_host_seq"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        if isinstance(res, dict) and res.get("seq") is not None:
            return int(res["seq"])
    hosts_col = getattr(db, "zoom_hosts", None)
    cur_count = _col_count(hosts_col) if hosts_col is not None else 0
    return cur_count + 1


def reset_expired_daily_zoom_counters(db: Any, *, now_utc: Optional[datetime] = None) -> int:
    """Reset daily_meetings_created = 0 on any Zoom host whose 24-hour reset timestamp has passed."""
    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    if hosts_col is None:
        return 0
    now = now_utc or datetime.now(timezone.utc)
    next_reset = now + timedelta(hours=24)
    upd = {
        "$set": {
            "daily_meetings_created": 0,
            "daily_reset_at": next_reset,
            "updated_at": now,
        }
    }
    res = hosts_col.update_many(
        {
            "$or": [
                {"daily_reset_at": {"$lte": now}},
                {"daily_reset_at": {"$exists": False}},
                {"daily_reset_at": None},
            ]
        },
        upd,
    )
    return int(getattr(res, "matched_count", 0) or 0)


def release_stale_zoom_host_locks(
    db: Any,
    *,
    stale_minutes: int = ZOOM_HOST_LOCK_STALE_MINUTES,
    now_utc: Optional[datetime] = None,
) -> int:
    """Release any zoom_hosts locked longer than stale_minutes (or whose session terminated) and reset expired 24h counters."""
    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    if hosts_col is None:
        return 0
    now = now_utc or datetime.now(timezone.utc)
    reset_expired_daily_zoom_counters(db, now_utc=now)
    cutoff = now - timedelta(minutes=max(1, int(stale_minutes or ZOOM_HOST_LOCK_STALE_MINUTES)))
    res = hosts_col.update_many(
        {
            "is_in_use": True,
            "$or": [
                {"locked_at": {"$lt": cutoff}},
                {"locked_at": None},
                {"locked_at": {"$exists": False}},
            ],
        },
        {
            "$set": {
                "is_in_use": False,
                "locked_at": None,
                "locked_by_session": "",
                "updated_at": now,
            }
        },
    )
    released = int(getattr(res, "matched_count", 0) or 0)
    if released:
        log.info("[ZoomHosts] Released %s stale Zoom host lock(s) older than %sm.", released, stale_minutes)
    return released


def _normalize_zoom_host_return(doc: Dict[str, Any]) -> Dict[str, Any]:
    uid = str(doc.get("zoom_user_id") or doc.get("email") or "").strip()
    email = str(doc.get("email") or uid).strip().lower()
    return {
        "id": uid,
        "zoom_user_id": uid,
        "email": email,
        "type": int(doc.get("user_type") or 1),
        "daily_meetings_created": int(doc.get("daily_meetings_created") or 0),
        "source": str(doc.get("source") or "zoom_hosts"),
    }


def _try_acquire_existing_zoom_host(
    db: Any,
    *,
    now_utc: datetime,
    session_id: str = "",
    email_filter: str = "",
) -> Optional[Dict[str, Any]]:
    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    if hosts_col is None or not callable(getattr(hosts_col, "find_one_and_update", None)):
        return None
    stale_cutoff = now_utc - timedelta(minutes=ZOOM_HOST_LOCK_STALE_MINUTES)
    filt: Dict[str, Any] = {
        "is_active": True,
        "daily_meetings_created": {"$lt": ZOOM_HOST_DAILY_MEETING_CAP},
        "$or": [
            {"is_in_use": False},
            {"is_in_use": {"$exists": False}},
            {"locked_at": {"$lt": stale_cutoff}},
            {"locked_at": None},
        ],
    }
    if email_filter:
        filt["email"] = email_filter.strip().lower()
    acquired = hosts_col.find_one_and_update(
        filt,
        {
            "$set": {
                "is_in_use": True,
                "locked_at": now_utc,
                "locked_by_session": str(session_id or ""),
                "updated_at": now_utc,
            }
        },
        sort=[("daily_meetings_created", ASCENDING), ("updated_at", ASCENDING)],
        return_document=ReturnDocument.AFTER,
    )
    if not acquired:
        return None
    return _normalize_zoom_host_return(acquired)


def _upsert_synced_zoom_user(
    db: Any,
    user_obj: Dict[str, Any],
    *,
    now_utc: datetime,
    source: str = "synced",
) -> Optional[Dict[str, Any]]:
    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    if hosts_col is None:
        return None
    uid = str(user_obj.get("id") or "").strip()
    email = str(user_obj.get("email") or uid).strip().lower()
    if not email:
        return None
    utype = int(user_obj.get("type") or 1)
    is_act = str(user_obj.get("status") or "active").strip().lower() == "active"
    next_reset = now_utc + timedelta(hours=24)
    hosts_col.update_one(
        {"email": email},
        {
            "$set": {
                "email": email,
                **({"zoom_user_id": uid} if uid else {}),
                "first_name": str(user_obj.get("first_name") or "").strip(),
                "last_name": str(user_obj.get("last_name") or "").strip(),
                "user_type": utype,
                "is_active": is_act,
                "updated_at": now_utc,
            },
            "$setOnInsert": {
                "is_in_use": False,
                "locked_at": None,
                "locked_by_session": "",
                "daily_meetings_created": 0,
                "daily_reset_at": next_reset,
                "source": source,
                "created_at": now_utc,
            },
        },
        upsert=True,
    )
    return hosts_col.find_one({"email": email}, {"_id": 0})


async def sync_existing_zoom_users(db: Any) -> Dict[str, Any]:
    """Import all active Zoom users under the SuperAdmin Zoom account into db.zoom_hosts via GET /v2/users."""
    if not is_zoom_oauth_configured():
        raise RuntimeError("Zoom Server-to-Server OAuth credentials are not configured.")
    token = await _get_zoom_access_token()
    now_utc = datetime.now(timezone.utc)
    all_users: List[Dict[str, Any]] = []
    next_page_token = ""

    async with httpx.AsyncClient(timeout=20.0) as client:
        for _ in range(25):
            params: Dict[str, Any] = {"status": "active", "page_size": 300}
            if next_page_token:
                params["next_page_token"] = next_page_token
            resp = await client.get(
                "https://api.zoom.us/v2/users",
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Zoom GET /v2/users failed ({resp.status_code}): {resp.text[:250]}")
            data = resp.json() if resp.content else {}
            batch = data.get("users") or []
            all_users.extend(u for u in batch if isinstance(u, dict))
            next_page_token = str(data.get("next_page_token") or "").strip()
            if not next_page_token:
                break

    synced_count = 0
    for u in all_users:
        saved = _upsert_synced_zoom_user(db, u, now_utc=now_utc, source="synced")
        if saved:
            synced_count += 1

    # Advance atomic counter if needed so newly auto-created emails never collide unnecessarily
    hosts_col = getattr(db, "zoom_hosts", None)
    counters = getattr(db, "counters", None)
    total_hosts = _col_count(hosts_col) if hosts_col is not None else synced_count
    if counters is not None and total_hosts > 0:
        cur_seq = counters.find_one({"_id": "zoom_host_seq"}) or {}
        if int(cur_seq.get("seq") or 0) < total_hosts:
            counters.update_one(
                {"_id": "zoom_host_seq"},
                {"$set": {"seq": total_hosts}},
                upsert=True,
            )

    _zoom_hosts_cache.update({"key": "", "hosts": [], "expires_at": 0.0})
    return {
        "synced": synced_count,
        "total_hosts": total_hosts,
    }


def increment_zoom_host_daily_count(
    db: Any,
    *,
    host_user_id: str = "",
    host_email: str = "",
) -> None:
    """Atomically increment daily_meetings_created on the host doc after meeting creation."""
    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    if hosts_col is None:
        return
    now_utc = datetime.now(timezone.utc)
    reset_expired_daily_zoom_counters(db, now_utc=now_utc)
    clean_id = (host_user_id or "").strip()
    clean_email = (host_email or "").strip().lower()
    clauses: List[Dict[str, Any]] = []
    if clean_id:
        clauses.append({"zoom_user_id": clean_id})
        clauses.append({"email": clean_id.lower()})
    if clean_email:
        clauses.append({"email": clean_email})
    if not clauses:
        return
    filt: Dict[str, Any] = clauses[0] if len(clauses) == 1 else {"$or": clauses}
    hosts_col.update_one(
        filt,
        {"$inc": {"daily_meetings_created": 1}, "$set": {"updated_at": now_utc}},
    )


def release_zoom_host_lock(
    db: Any,
    *,
    host_user_id: str = "",
    host_email: str = "",
    session_id: str = "",
) -> bool:
    """Release an active zoom_hosts lock (is_in_use=False, locked_at=None) safely."""
    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    if hosts_col is None:
        return False
    clean_id = (host_user_id or "").strip()
    clean_email = (host_email or "").strip().lower()
    clauses: List[Dict[str, Any]] = []
    if clean_id and clean_id != "me":
        clauses.append({"zoom_user_id": clean_id})
        clauses.append({"email": clean_id.lower()})
    if clean_email and clean_email != "me":
        clauses.append({"email": clean_email})
    if not clauses and not (session_id or "").strip():
        return False

    now_utc = datetime.now(timezone.utc)
    filt: Dict[str, Any]
    clean_sid = (session_id or "").strip()
    if clauses and clean_sid:
        filt = {
            "$and": [
                clauses[0] if len(clauses) == 1 else {"$or": clauses},
                {"$or": [{"locked_by_session": clean_sid}, {"locked_by_session": ""}, {"locked_by_session": {"$exists": False}}]},
            ]
        }
    elif clean_sid:
        filt = {"locked_by_session": clean_sid}
    else:
        filt = clauses[0] if len(clauses) == 1 else {"$or": clauses}

    res = hosts_col.update_many(
        filt,
        {
            "$set": {
                "is_in_use": False,
                "locked_at": None,
                "locked_by_session": "",
                "updated_at": now_utc,
            }
        },
    )
    return bool(int(getattr(res, "matched_count", 0) or 0) > 0)


async def acquire_or_provision_zoom_host(
    db: Any,
    *,
    session_id: str = "",
    effective_settings: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Acquire a free/stale-recovered zoom_hosts entry or auto-provision a Zoom Basic host via POST /v2/users."""
    eff = effective_settings if isinstance(effective_settings, dict) else get_effective_settings()
    domain = str(eff.get("zoom_host_email_domain") or "").strip().lstrip("@").lower()
    prefix = (
        re.sub(r"[^a-zA-Z0-9._-]", "", str(eff.get("zoom_host_email_prefix") or "interview-host").strip())
        or "interview-host"
    )
    action = str(eff.get("zoom_user_create_action") or "autoCreate").strip()
    if action not in ("autoCreate", "custCreate", "create"):
        action = "autoCreate"
    max_auto = max(1, min(5000, int(eff.get("zoom_max_auto_hosts") or 500)))

    hosts_col = getattr(db, "zoom_hosts", None) if db is not None else None
    now_utc = datetime.now(timezone.utc)

    # Maintain existing Phase 2 single-host / mock list_zoom_hosts compatibility when zoom_hosts is empty & no domain configured
    if hosts_col is None or (_col_count(hosts_col) == 0 and not domain):
        return await reserve_zoom_host_slot(
            db,
            max_per_host=max(1, int(eff.get("zoom_max_concurrent_per_host") or 1)),
        )

    # 1. Reset expired 24h counters & atomically lock any free or stale (>45m) host in zoom_hosts
    reset_expired_daily_zoom_counters(db, now_utc=now_utc)
    acquired = _try_acquire_existing_zoom_host(db, now_utc=now_utc, session_id=session_id)
    if acquired is not None:
        return acquired

    if not domain or not is_zoom_oauth_configured():
        return None

    # 2. All existing hosts are busy -> serialize auto-creation below ZOOM_MAX_AUTO_HOSTS
    async with get_zoom_allocation_lock():
        now_utc = datetime.now(timezone.utc)
        reset_expired_daily_zoom_counters(db, now_utc=now_utc)
        acquired = _try_acquire_existing_zoom_host(db, now_utc=now_utc, session_id=session_id)
        if acquired is not None:
            return acquired

        token = await _get_zoom_access_token()
        for _ in range(5):
            total_hosts = _col_count(hosts_col)
            if total_hosts >= max_auto:
                log.warning(
                    "[ZoomHosts] Reached ZOOM_MAX_AUTO_HOSTS cap (%s/%s); queuing candidate.",
                    total_hosts,
                    max_auto,
                )
                return None

            next_index = _next_zoom_host_sequence(db)
            gen_email = f"{prefix}-{next_index}@{domain}".lower()
            user_info: Dict[str, Any] = {
                "email": gen_email,
                "type": 1,
                "first_name": "Interview",
                "last_name": f"Host {next_index}",
            }
            if action != "custCreate":
                user_info["password"] = _generate_strong_zoom_password()

            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    "https://api.zoom.us/v2/users",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                    json={"action": action, "user_info": user_info},
                )

                if resp.status_code in (200, 201):
                    created = resp.json() if resp.content else {}
                    uid = str(created.get("id") or "").strip()
                    email = str(created.get("email") or gen_email).strip().lower()
                    host_doc = {
                        **({"zoom_user_id": uid} if uid else {}),
                        "email": email,
                        "first_name": str(created.get("first_name") or "Interview"),
                        "last_name": str(created.get("last_name") or f"Host {next_index}"),
                        "user_type": int(created.get("type") or 1),
                        "is_active": True,
                        "is_in_use": True,
                        "locked_at": now_utc,
                        "locked_by_session": str(session_id or ""),
                        "daily_meetings_created": 0,
                        "daily_reset_at": now_utc + timedelta(hours=24),
                        "source": "auto_provisioned",
                        "created_at": now_utc,
                        "updated_at": now_utc,
                    }
                    hosts_col.update_one({"email": email}, {"$set": host_doc}, upsert=True)
                    _zoom_hosts_cache.update({"key": "", "hosts": [], "expires_at": 0.0})
                    log.info("[ZoomHosts] Auto-provisioned Zoom Basic host %s (id=%s).", email, uid or "-")
                    return _normalize_zoom_host_return(host_doc)

                err_txt = resp.text[:300] if getattr(resp, "text", None) else ""
                already_exists = resp.status_code == 409 or "already exists" in err_txt.lower() or "1005" in err_txt
                if already_exists:
                    lookup = await client.get(
                        f"https://api.zoom.us/v2/users/{quote(gen_email, safe='')}",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    if lookup.status_code == 200:
                        u_data = lookup.json() if lookup.content else {}
                        _upsert_synced_zoom_user(db, u_data, now_utc=now_utc, source="synced")
                        synced_acq = _try_acquire_existing_zoom_host(
                            db,
                            now_utc=now_utc,
                            session_id=session_id,
                            email_filter=str(u_data.get("email") or gen_email),
                        )
                        if synced_acq is not None:
                            return synced_acq
                        continue
                raise RuntimeError(f"Zoom user creation failed ({resp.status_code}): {err_txt}")
    return None


acquireOrProvisionZoomHost = acquire_or_provision_zoom_host


async def create_zoom_meeting(
    *,
    topic: str,
    candidate_username: str = "",
    start_time: Optional[str] = None,
    duration_minutes: int = ZOOM_BASIC_MEETING_DURATION_MINUTES,
    host_user_id: str = "me",
) -> Dict[str, Any]:
    """Create a Zoom scheduled meeting with join_before_host=True & waiting_room=False."""
    token = await _get_zoom_access_token()
    clean_host = (host_user_id or "me").strip() or "me"
    formatted_start = None
    if start_time:
        try:
            dt = datetime.fromisoformat(start_time.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            formatted_start = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            formatted_start = start_time

    payload: Dict[str, Any] = {
        "topic": topic,
        "type": 2,
        "duration": duration_minutes,
        "timezone": "Asia/Kolkata",
        "settings": {
            "host_video": True,
            "participant_video": True,
            "join_before_host": True,
            "jbh_time": 0,
            "mute_upon_entry": False,
            "waiting_room": False,
            "meeting_authentication": False,
            "approval_type": 2,
            "audio": "both",
            "enforce_login": False,
        },
    }
    if formatted_start:
        payload["start_time"] = formatted_start

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"https://api.zoom.us/v2/users/{quote(clean_host, safe='')}/meetings",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
        )
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"Zoom meeting creation failed ({resp.status_code}): {resp.text[:250]}")

    m = resp.json()
    meeting_id = str(m.get("id") or "")
    password = m.get("password") or ""
    join_url = m.get("join_url") or ""
    start_url = m.get("start_url") or ""
    encoded_uname = quote(candidate_username or "Candidate")
    sep = "&" if "?" in join_url else "?"
    return {
        "provider": "zoom",
        "host_user_id": clean_host,
        "meeting_id": meeting_id,
        "password": password,
        "join_url": join_url,
        "candidate_web_url": f"{join_url}{sep}uname={encoded_uname}" if join_url else "",
        "app_url": f"zoommtg://zoom.us/join?confno={meeting_id}&pwd={password}&uname={encoded_uname}",
        "host_url": start_url,
    }


async def get_fresh_zoom_start_url(meeting_id: str) -> Optional[str]:
    """Fetch a fresh Host start_url (ZAK token) so the Zoom bot opens the room immediately."""
    if not meeting_id or not is_zoom_oauth_configured():
        return None
    try:
        token = await _get_zoom_access_token()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"https://api.zoom.us/v2/meetings/{meeting_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
        if resp.status_code == 200:
            su = (resp.json() or {}).get("start_url") or ""
            if "zak=" in su:
                return su
    except Exception as exc:
        log.warning("Could not refresh Zoom start_url for %s: %s", meeting_id, exc)
    return None


_zoom_guard_tasks: Dict[str, asyncio.Task[Any]] = {}


def cancel_zoom_duration_guard(session_id: str) -> bool:
    """Cancel any active server-side Zoom session timer task cleanly (skipping self-cancel)."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return False
    task = _zoom_guard_tasks.get(clean_sid)
    if task is None:
        return False
    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    if task is current:
        return False
    _zoom_guard_tasks.pop(clean_sid, None)
    if not task.done():
        task.cancel()
        return True
    return False


def schedule_zoom_duration_guard(
    *,
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    meeting_id: str = "",
    host_user_id: str = "",
    warn_seconds: Optional[float] = None,
    hard_end_seconds: Optional[float] = None,
    on_finalize_eval: Optional[Any] = None,
    provider: str = "zoom",
) -> Optional[asyncio.Task[Any]]:
    """Start server-side warning + hard auto-termination guard for timed Zoom (32/35m) and Google Meet (52/55m) sessions."""
    clean_sid = (session_id or "").strip()
    if not clean_sid:
        return None
    cancel_zoom_duration_guard(clean_sid)

    clean_prov = (provider or "zoom").strip().lower()
    is_meet = clean_prov == "google_meet"
    eff = get_effective_settings()
    default_warn = int(eff.get("meet_session_warn_minutes") or 52) if is_meet else int(eff.get("zoom_session_warn_minutes") or 32)
    default_end = int(eff.get("meet_session_hard_end_minutes") or 55) if is_meet else int(eff.get("zoom_session_hard_end_minutes") or 35)
    warn_sec = float(
        warn_seconds
        if warn_seconds is not None
        else max(60, default_warn * 60)
    )
    end_sec = float(
        hard_end_seconds
        if hard_end_seconds is not None
        else max(int(warn_sec) + 30, default_end * 60)
    )
    if end_sec <= warn_sec:
        end_sec = warn_sec + 1.0
    prov_label = "Google Meet" if is_meet else "Zoom"
    log_tag = "MeetGuard" if is_meet else "ZoomGuard"

    async def _guard_runner() -> None:
        from app.realtime.admin_ws_manager import admin_ws_manager
        from app.services.exam_session_service import end_exam_session

        try:
            await asyncio.sleep(max(0.05, warn_sec))
            sess = db.exam_sessions.find_one(
                {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
                {"_id": 0, "status": 1},
            )
            if not sess or sess.get("status") in ("completed", "terminated", "abandoned", "ended"):
                return

            warn_msg = f"⏳ 3 minutes remaining before this {prov_label} interview session automatically concludes."
            await send_bot_chat_notice(tenant_id, username, warn_msg)
            now_warn = datetime.now(timezone.utc).isoformat()
            db.exam_sessions.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
                {"$set": {"duration_warned_at": now_warn}},
            )
            db.live_exams.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": clean_sid, "is_live": True},
                {"$set": {"audio_alert": warn_msg, "updated_at": now_warn}},
            )
            admin_ws_manager.schedule_broadcast(db, tenant_id)

            remaining = max(0.05, end_sec - warn_sec)
            await asyncio.sleep(remaining)

            sess2 = db.exam_sessions.find_one(
                {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
                {"_id": 0, "status": 1, "meeting_id": 1, "zoom_host_user_id": 1},
            )
            if not sess2 or sess2.get("status") in ("completed", "terminated", "abandoned", "ended"):
                return

            log.warning(
                "[%s:%s] Reached hard %ss cap for %s/%s; concluding gracefully.",
                log_tag,
                clean_sid,
                round(end_sec, 1),
                tenant_id,
                username,
            )
            db.exam_sessions.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
                {"$set": {"ended_reason": "time_limit_cutoff"}},
            )
            try:
                await send_bot_chat_notice(
                    tenant_id,
                    username,
                    f"⏰ {prov_label} time limit reached ({default_end} minutes). Saving your displayed question answers and closing the meeting now.",
                )
            except Exception:
                pass

            await stop_bot_worker_session(tenant_id, username)
            # Give orchestrator a brief window to flush final question transcript & completed callback
            for _ in range(12):
                cur = db.exam_sessions.find_one(
                    {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
                    {"_id": 0, "status": 1},
                )
                if cur and cur.get("status") in ("completed", "terminated", "abandoned", "ended"):
                    break
                await asyncio.sleep(0.5)

            end_exam_session(
                db=db,
                tenant_id=tenant_id,
                username=username,
                session_id=clean_sid,
                completed=True,
                termination_reason="",
                log_detail=f"Interview gracefully auto-concluded by {default_end}-minute {prov_label} duration guard.",
                ended_reason="time_limit_cutoff",
            )
            if callable(on_finalize_eval) and getattr(db, "submissions", None) is not None:
                has_subs = _col_count(
                    db.submissions,
                    {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
                ) > 0
                if has_subs:
                    try:
                        maybe_coro = on_finalize_eval(tenant_id, username, clean_sid)
                        if asyncio.iscoroutine(maybe_coro):
                            await maybe_coro
                    except Exception as eval_exc:
                        log.warning("[%s:%s] Final evaluation dispatch failed: %s", log_tag, clean_sid, eval_exc)

            if not is_meet:
                target_mid = str(meeting_id or sess2.get("meeting_id") or "").strip()
                target_hid = str(host_user_id or sess2.get("zoom_host_user_id") or "").strip()
                if target_mid:
                    await end_zoom_meeting(target_mid)
                release_zoom_host_lock(db, host_user_id=target_hid, session_id=clean_sid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("[%s:%s] Guard error: %s", log_tag, clean_sid, exc)
        finally:
            _zoom_guard_tasks.pop(clean_sid, None)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(_guard_runner(), name=f"zoom-guard-{clean_sid}")
    _zoom_guard_tasks[clean_sid] = task
    return task


async def end_zoom_meeting(meeting_id: str) -> bool:
    """Force-end an active Zoom meeting via PUT /v2/meetings/{meetingId}/status (action='end')."""
    clean_id = re.sub(r"\D+", "", str(meeting_id or "")) or str(meeting_id or "").strip()
    if not clean_id or not is_zoom_oauth_configured():
        return False
    try:
        token = await _get_zoom_access_token()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.put(
                f"https://api.zoom.us/v2/meetings/{quote(clean_id, safe='')}/status",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"action": "end"},
            )
        if resp.status_code in (200, 204):
            log.info("[Zoom] Ended Zoom meeting %s via API.", clean_id)
            return True
        if resp.status_code in (400, 404):
            log.debug("[Zoom] End meeting %s returned %s: %s", clean_id, resp.status_code, resp.text[:160])
            return False
        log.warning("[Zoom] End meeting %s failed (%s): %s", clean_id, resp.status_code, resp.text[:200])
    except Exception as exc:
        log.warning("[Zoom] Exception ending Zoom meeting %s: %s", clean_id, exc)
    return False


async def exchange_google_meet_access_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> tuple[str, int]:
    """Exchange Google OAuth refresh token for a Workspace Meet REST access token."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        t_resp = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    if t_resp.status_code != 200:
        raise RuntimeError(f"Google OAuth refresh failed ({t_resp.status_code}): {t_resp.text[:200]}")
    t_data = t_resp.json()
    token = t_data.get("access_token") or ""
    if not token:
        raise RuntimeError("Google OAuth returned no access_token.")
    return token, int(t_data.get("expires_in") or 3600)


async def exchange_teams_access_token(
    tenant_id: str,
    client_id: str,
    client_secret: str,
) -> tuple[str, int]:
    """Request a Microsoft Entra client-credentials token for Microsoft Graph."""
    token_url = f"https://login.microsoftonline.com/{quote(tenant_id, safe='')}/oauth2/v2.0/token"
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": "https://graph.microsoft.com/.default",
            },
        )
    if resp.status_code != 200:
        raise RuntimeError(f"Microsoft Entra OAuth failed ({resp.status_code}): {resp.text[:220]}")
    data = resp.json()
    token = data.get("access_token") or ""
    if not token:
        raise RuntimeError("Microsoft Entra OAuth returned no access_token.")
    return token, int(data.get("expires_in") or 3600)


async def create_open_google_meet(topic: str = "Technical Interview") -> Dict[str, Any]:
    """Create an OPEN Google Meet space via Workspace Meet REST API v2."""
    eff = get_effective_settings()
    cid = (eff.get("google_meet_client_id") or "").strip()
    csec = (eff.get("google_meet_client_secret") or "").strip()
    rtok = (eff.get("google_meet_refresh_token") or "").strip()
    if not (cid and csec and rtok):
        raise ValueError("Google Meet API credentials are not configured.")

    now = time.time()
    cache_key = f"{cid}:{rtok[:10]}"
    if _meet_token_cache["key"] == cache_key and _meet_token_cache["token"] and now < _meet_token_cache["expires_at"]:
        token = _meet_token_cache["token"]
    else:
        token, exp_sec = await exchange_google_meet_access_token(cid, csec, rtok)
        _meet_token_cache.update({"key": cache_key, "token": token, "expires_at": now + max(60, exp_sec - 180)})

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            "https://meet.googleapis.com/v2/spaces",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"config": {"accessType": "OPEN", "entryPointAccess": "ALL", "moderation": "OFF"}},
        )
        if resp.status_code == 400 and "moderation" in resp.text.lower():
            resp = await client.post(
                "https://meet.googleapis.com/v2/spaces",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"config": {"accessType": "OPEN", "entryPointAccess": "ALL"}},
            )
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"Google Meet create space failed ({resp.status_code}): {resp.text[:250]}")

    data = resp.json()
    uri = data.get("meetingUri") or ""
    return {
        "provider": "google_meet",
        "meeting_id": data.get("meetingCode") or uri.split("meet.google.com/")[-1].strip("/"),
        "join_url": uri,
        "topic": topic,
    }


async def create_teams_meeting(
    *,
    topic: str = "Technical Interview",
    start_time: Optional[str] = None,
    duration_minutes: int = 60,
) -> Dict[str, Any]:
    """Create an anonymous-open Microsoft Teams meeting via Microsoft Graph onlineMeetings API."""
    eff = get_effective_settings()
    tid = (eff.get("teams_tenant_id") or "").strip()
    cid = (eff.get("teams_client_id") or "").strip()
    csec = (eff.get("teams_client_secret") or "").strip()
    organizer_id = (eff.get("teams_organizer_user_id") or "").strip()
    if not (tid and cid and csec and organizer_id):
        raise ValueError("Microsoft Teams Graph API credentials are not configured.")

    now = time.time()
    cache_key = f"{tid}:{cid}"
    if _teams_token_cache["key"] == cache_key and _teams_token_cache["token"] and now < _teams_token_cache["expires_at"]:
        token = _teams_token_cache["token"]
    else:
        token, exp_sec = await exchange_teams_access_token(tid, cid, csec)
        _teams_token_cache.update({"key": cache_key, "token": token, "expires_at": now + max(60, exp_sec - 180)})

    start_dt = datetime.now(timezone.utc)
    if start_time:
        try:
            parsed = datetime.fromisoformat(start_time.strip().replace("Z", "+00:00"))
            start_dt = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    end_dt = start_dt + timedelta(minutes=max(15, int(duration_minutes or 60)))

    graph_url = f"https://graph.microsoft.com/v1.0/users/{quote(organizer_id, safe='')}/onlineMeetings"
    payload: Dict[str, Any] = {
        "subject": topic,
        "startDateTime": start_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endDateTime": end_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "lobbyBypassSettings": {
            "scope": "everyone",
            "isDialInBypassEnabled": True,
        },
        "allowedPresenters": "everyone",
    }

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            graph_url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
        )
    if resp.status_code not in (200, 201):
        hint = (
            " (Ensure Entra app has OnlineMeetings.ReadWrite.All Admin Consent and CsApplicationAccessPolicy is granted to the organizer user.)"
            if resp.status_code == 403
            else ""
        )
        raise RuntimeError(f"Teams meeting creation failed ({resp.status_code}): {resp.text[:220]}{hint}")

    data = resp.json()
    join_url = (data.get("joinWebUrl") or data.get("joinUrl") or "").strip()
    return {
        "provider": "teams",
        "meeting_id": str(data.get("id") or ""),
        "join_url": join_url,
        "topic": topic,
    }


async def launch_bot_worker_session(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch an interview session to the isolated bot-worker microservice."""
    url = f"{settings.bot_worker_url}/sessions/launch"
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                json=payload,
                headers={"X-Bot-Secret": bot_internal_secret()},
            )
        if resp.status_code >= 400:
            return {"dispatched": False, "error": f"Bot worker returned HTTP {resp.status_code}: {resp.text[:200]}"}
        return {"dispatched": True, **(resp.json() if resp.content else {})}
    except Exception as exc:
        log.warning("Bot worker launch unreachable (%s): %s", url, exc)
        return {"dispatched": False, "error": str(exc)}


async def stop_bot_worker_session(tenant_id: str, username: str) -> bool:
    """Ask bot-worker to abort and leave a candidate's meeting immediately."""
    url = f"{settings.bot_worker_url}/sessions/{quote(tenant_id)}/{quote(username)}/stop"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, headers={"X-Bot-Secret": bot_internal_secret()})
        return resp.status_code < 400
    except Exception:
        return False


async def send_bot_chat_notice(tenant_id: str, username: str, message: str) -> Dict[str, Any]:
    """Send an instant proctor message to the candidate inside Zoom/Meet/Teams chat via bot-worker."""
    url = f"{settings.bot_worker_url}/sessions/{quote(tenant_id)}/{quote(username)}/chat"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                url,
                json={"message": message},
                headers={"X-Bot-Secret": bot_internal_secret()},
            )
        if resp.status_code < 400:
            return {"sent": True, **(resp.json() if resp.content else {})}
        return {"sent": False, "error": resp.text[:160]}
    except Exception as exc:
        return {"sent": False, "error": str(exc)}


async def sync_bot_pool_max_concurrent(max_concurrent: int) -> bool:
    """Push updated BOT_MAX_CONCURRENT to running bot-worker without restart."""
    url = f"{settings.bot_worker_url}/pool/config"
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.post(
                url,
                json={"max_concurrent": max(1, min(5000, int(max_concurrent)))},
                headers={"X-Bot-Secret": bot_internal_secret()},
            )
        return resp.status_code < 400
    except Exception:
        return False


async def send_bot_webrtc_signal(tenant_id: str, username: str, signal: Dict[str, Any]) -> bool:
    """Relay an Admin WebRTC intercom signal to an active meeting bot session."""
    url = f"{settings.bot_worker_url}/sessions/{quote(tenant_id)}/{quote(username)}/webrtc-signal"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                url,
                json={"signal": signal},
                headers={"X-Bot-Secret": bot_internal_secret()},
            )
        return resp.status_code < 400
    except Exception:
        return False


async def test_google_meet_bot_session_via_worker(storage_state: Dict[str, Any]) -> Dict[str, Any]:
    """Ask bot-worker to verify a Playwright Google Meet storage_state JSON against meet.google.com."""
    url = f"{settings.bot_worker_url}/google-meet/test-session"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                json={"storage_state": storage_state},
                headers={"X-Bot-Secret": bot_internal_secret()},
            )
    except Exception as exc:
        raise RuntimeError(f"Bot Worker (7501) is not reachable: {exc}")
    data: Dict[str, Any] = {}
    try:
        data = resp.json() if resp.content else {}
    except Exception:
        data = {}
    if resp.status_code >= 400:
        raise RuntimeError(str(data.get("detail") or f"Bot worker returned HTTP {resp.status_code}"))
    return data
