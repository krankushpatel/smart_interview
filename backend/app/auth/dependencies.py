"""FastAPI dependencies for strict JWT, session-ID, multi-tenant, and role verification."""
import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from fastapi import Depends, HTTPException, Request, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.jwt import decode_access_token, decode_media_token
from app.db import get_db

bearer_scheme = HTTPBearer(auto_error=False)


def is_tenant_active(db: Any, tenant_id: str) -> bool:
    """Return False if a tenant organization exists in db.tenants and is marked inactive."""
    tid = (tenant_id or "").strip().lower()
    if not tid or tid == "default":
        return True
    tenants_coll = getattr(db, "tenants", None)
    if tenants_coll is None:
        return True
    tenant = tenants_coll.find_one({"tenant_id": tid}, {"_id": 0, "is_active": 1})
    if not tenant:
        return True
    return tenant.get("is_active") is not False


def hash_user_agent(request: Request) -> str:
    ua = (request.headers.get("user-agent") or "").strip()
    return hashlib.sha256(ua.encode("utf-8")).hexdigest()


def _extract_token(request: Request, credentials: HTTPAuthorizationCredentials | None) -> str | None:
    if credentials and credentials.scheme.lower() == "bearer" and credentials.credentials:
        return credentials.credentials
    cookie_token = request.cookies.get("access_token")
    return cookie_token or None


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Dict[str, Any]:
    """Verify JWT, validate active server-side session_id + User-Agent binding, and load tenant user."""
    token = _extract_token(request, credentials)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    username = str(payload["sub"]).strip()
    tenant_id = str(payload["tenant_id"]).strip()
    sid = str(payload["sid"]).strip()
    ua_hash = hash_user_agent(request)

    db = get_db()
    session = db.sessions.find_one({"session_id": sid, "tenant_id": tenant_id, "username": username})
    if not session or session.get("is_revoked"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    exp = session.get("expires_at")
    if isinstance(exp, datetime):
        exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        if exp_utc <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired",
                headers={"WWW-Authenticate": "Bearer"},
            )

    if session.get("user_agent_hash") and session["user_agent_hash"] != ua_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session device mismatch",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.users.find_one(
        {"tenant_id": tenant_id, "username": username},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
    )
    if not user or user.get("is_active") is False:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account not found or disabled",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.get("role") != "super_admin" and not is_tenant_active(db, tenant_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Organization is inactive or disabled",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user["session_id"] = sid
    return user


def resolve_media_user(request: Request) -> Dict[str, Any]:
    """Authenticate /uploads media access via Bearer/cookie JWT or scoped ?mt= media token."""
    auth_hdr = (request.headers.get("authorization") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        tok = auth_hdr[7:].strip()
        if tok:
            return get_current_user(request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=tok))
    if request.cookies.get("access_token"):
        return get_current_user(request, None)

    mt = (request.query_params.get("mt") or "").strip()
    if not mt:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    payload = decode_media_token(mt)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired media token")

    username = str(payload["sub"]).strip()
    tenant_id = str(payload["tenant_id"]).strip()
    sid = str(payload.get("sid") or "").strip()
    db = get_db()

    if sid:
        session = db.sessions.find_one({"session_id": sid, "tenant_id": tenant_id, "username": username})
        if not session or session.get("is_revoked"):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired or revoked")
        exp = session.get("expires_at")
        if isinstance(exp, datetime):
            exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
            if exp_utc <= datetime.now(timezone.utc):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")

    user = db.users.find_one(
        {"tenant_id": tenant_id, "username": username},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
    )
    if not user or user.get("is_active") is False:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account not found or disabled")

    if user.get("role") != "super_admin" and not is_tenant_active(db, tenant_id):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Organization is inactive or disabled")

    user["session_id"] = sid
    return user


def require_super_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if user.get("role") != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin privileges required",
        )
    return user


def require_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if user.get("role") not in ("admin", "super_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return user


def require_student(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if user.get("role") != "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Student privileges required",
        )
    return user


def verify_ws_access(
    websocket: WebSocket,
    *,
    tenant_id: str,
    username: str,
    allowed_roles: Tuple[str, ...],
) -> Optional[Dict[str, Any]]:
    """Authenticate a WebSocket handshake via ?token= or access_token cookie and enforce tenant/user scope."""
    token = (websocket.query_params.get("token") or "").strip() or (websocket.cookies.get("access_token") or "").strip()
    if not token:
        return None

    payload = decode_access_token(token)
    if not payload:
        return None

    uname = str(payload.get("sub") or "").strip()
    tid = str(payload.get("tenant_id") or "").strip()
    sid = str(payload.get("sid") or "").strip()
    if not (uname and tid and sid):
        return None

    db = get_db()
    session = db.sessions.find_one({"session_id": sid, "tenant_id": tid, "username": uname})
    if not session or session.get("is_revoked"):
        return None

    exp = session.get("expires_at")
    if isinstance(exp, datetime):
        exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        if exp_utc <= datetime.now(timezone.utc):
            return None

    user = db.users.find_one({"tenant_id": tid, "username": uname}, {"_id": 0, "password_hash": 0})
    if not user or user.get("is_active") is False:
        return None

    role = user.get("role")
    if role not in allowed_roles:
        return None

    user_tid = str(user.get("tenant_id") or tid).strip().lower()
    if role != "super_admin" and not is_tenant_active(db, user_tid):
        return None
    req_tid = (tenant_id or "").strip().lower() or user_tid
    if role != "super_admin" and user_tid != req_tid:
        return None
    if role == "student" and user.get("username") != username.strip():
        return None

    return user
