"""Zoom, Google Meet auto-provisioning, and Bot Worker HTTP bridge."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

import httpx

from app.config import settings
from app.services.platform_settings import get_effective_settings

log = logging.getLogger("interview_new.meeting_service")

_zoom_token_cache: Dict[str, Any] = {"key": "", "token": "", "expires_at": 0.0}
_meet_token_cache: Dict[str, Any] = {"key": "", "token": "", "expires_at": 0.0}
_teams_token_cache: Dict[str, Any] = {"key": "", "token": "", "expires_at": 0.0}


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


def generate_meeting_sdk_signature(
    *,
    meeting_number: str,
    role: int = 0,
    duration_seconds: int = 7200,
) -> Dict[str, Any]:
    """Generate a HS256 Zoom Meeting SDK / In-Client Web Signature."""
    from jose import jwt

    eff = get_effective_settings()
    client_id = (eff.get("zoom_client_id") or eff.get("zoom_video_sdk_key") or "zoom_client_dev").strip()
    client_secret = (eff.get("zoom_client_secret") or eff.get("zoom_video_sdk_secret") or settings.jwt_secret_key).strip()
    now = int(time.time())
    iat = now - 30
    exp = now + max(60, duration_seconds)

    payload = {
        "appKey": client_id,
        "sdkKey": client_id,
        "mn": meeting_number,
        "role": 1 if role == 1 else 0,
        "iat": iat,
        "exp": exp,
        "tokenExp": exp,
    }
    signature = jwt.encode(payload, client_secret, algorithm="HS256")
    return {
        "signature": signature,
        "sdk_key": client_id,
        "meeting_number": meeting_number,
        "role": payload["role"],
        "expires_at": exp,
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


async def create_zoom_meeting(
    *,
    topic: str,
    candidate_username: str = "",
    start_time: Optional[str] = None,
    duration_minutes: int = 60,
) -> Dict[str, Any]:
    """Create a Zoom scheduled meeting with join_before_host=True & waiting_room=False."""
    token = await _get_zoom_access_token()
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
            "https://api.zoom.us/v2/users/me/meetings",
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
                json={"max_concurrent": max(1, min(50, int(max_concurrent)))},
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
