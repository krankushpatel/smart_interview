"""Authentication routes (/auth/login, /auth/me, /auth/logout) with multi-tenant session IDs."""
import asyncio
import re
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from app.auth.dependencies import get_current_user, hash_user_agent, is_tenant_active
from app.auth.jwt import create_access_token, create_media_token, decode_access_token
from app.auth.password import verify_password
from app.config import settings
from app.db import get_db
from app.services.platform_settings import get_effective_settings

router = APIRouter()

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{2,64}$")
TENANT_RE = re.compile(r"^[a-zA-Z0-9_-]{2,40}$")
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 5


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)
    tenant_id: str = Field(default="default", min_length=2, max_length=40)

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        cleaned = v.strip()
        if not USERNAME_RE.match(cleaned):
            raise ValueError("Username contains invalid characters")
        return cleaned

    @field_validator("tenant_id")
    @classmethod
    def validate_tenant(cls, v: str) -> str:
        cleaned = (v or "default").strip().lower()
        if not TENANT_RE.match(cleaned):
            raise ValueError("Organization ID contains invalid characters")
        return cleaned


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response):
    """Authenticate tenant user, create server-side session_id, and issue bound JWT."""
    db = get_db()
    now = datetime.now(timezone.utc)

    # 1. Brute-force protection
    attempt_doc = db.login_attempts.find_one({"tenant_id": body.tenant_id, "username": body.username})
    if attempt_doc and attempt_doc.get("count", 0) >= MAX_FAILED_ATTEMPTS:
        exp = attempt_doc.get("expires_at")
        exp_utc = exp if (isinstance(exp, datetime) and exp.tzinfo) else (exp.replace(tzinfo=timezone.utc) if isinstance(exp, datetime) else now)
        if exp_utc > now:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Try again in a few minutes.",
            )

    # 2. Verify credentials within tenant (offload CPU-bound bcrypt so event loop stays responsive)
    user = db.users.find_one({"tenant_id": body.tenant_id, "username": body.username})
    password_ok = (
        await asyncio.to_thread(verify_password, body.password, user.get("password_hash", ""))
        if user
        else False
    )
    if not user or not password_ok:
        db.login_attempts.update_one(
            {"tenant_id": body.tenant_id, "username": body.username},
            {
                "$inc": {"count": 1},
                "$set": {"expires_at": now + timedelta(minutes=LOCKOUT_MINUTES)},
            },
            upsert=True,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    if user.get("is_active") is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled",
        )

    if user.get("role") != "super_admin" and not is_tenant_active(db, body.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is inactive. Please contact the platform administrator.",
        )

    # Clear failed attempt counter on success
    db.login_attempts.delete_one({"tenant_id": body.tenant_id, "username": body.username})

    # 3. Create server-side Session ID (bound to User-Agent)
    role = user.get("role", "student")
    if role == "student":
        from app.services.exam_session_service import assert_no_other_active_device
        # Block a second login while a live exam on another device has a fresh heartbeat (< 60s).
        assert_no_other_active_device(db, body.tenant_id, user["username"], auth_sid="", stale_sec=60)

    session_id = secrets.token_urlsafe(32)
    expires_at = now + timedelta(minutes=settings.jwt_expire_minutes)
    single_session = bool(
        role == "student"
        or get_effective_settings().get("single_session_per_user", settings.single_session_per_user)
    )
    if single_session:
        db.sessions.update_many(
            {"tenant_id": body.tenant_id, "username": user["username"], "is_revoked": False},
            {"$set": {"is_revoked": True}},
        )

    db.sessions.insert_one({
        "session_id": session_id,
        "tenant_id": body.tenant_id,
        "username": user["username"],
        "role": user.get("role", "student"),
        "user_agent_hash": hash_user_agent(request),
        "ip_address": request.client.host if request.client else "",
        "is_revoked": False,
        "created_at": now,
        "expires_at": expires_at,
    })

    # 4. Issue JWT bound to session_id + tenant_id
    role = user.get("role", "student")
    access_token = create_access_token(
        data={
            "sub": user["username"],
            "role": role,
            "tenant_id": body.tenant_id,
            "sid": session_id,
        }
    )

    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        samesite="lax",
        max_age=settings.jwt_expire_minutes * 60,
    )

    media_token = create_media_token(
        {
            "sub": user["username"],
            "role": role,
            "tenant_id": body.tenant_id,
            "sid": session_id,
        }
    )

    return {
        "success": True,
        "username": user["username"],
        "name": user.get("name", user["username"]),
        "role": role,
        "tenant_id": body.tenant_id,
        "email": user.get("email", ""),
        "admin_photo_path": str(user.get("admin_photo_path") or ""),
        "session_id": session_id,
        "access_token": access_token,
        "media_token": media_token,
        "token_type": "bearer",
    }


@router.post("/logout")
async def logout(request: Request, response: Response, current_user: dict = Depends(get_current_user)):
    """Revoke server-side session_id immediately without wiping another tab's cookie."""
    db = get_db()
    sid = current_user.get("session_id")
    if sid:
        await asyncio.to_thread(db.sessions.update_one, {"session_id": sid}, {"$set": {"is_revoked": True}})
    if current_user.get("role") == "student":
        from app.services.exam_session_service import abandon_active_portal_sessions

        await asyncio.to_thread(
            abandon_active_portal_sessions,
            db,
            current_user["tenant_id"],
            current_user["username"],
            reason="Candidate logged out during exam.",
        )
    cookie_tok = (request.cookies.get("access_token") or "").strip()
    if cookie_tok:
        cookie_payload = decode_access_token(cookie_tok)
        if not cookie_payload or str(cookie_payload.get("sid") or "").strip() == str(sid or "").strip():
            response.delete_cookie("access_token")
    return {"success": True, "message": "Session revoked"}


@router.get("/me")
async def me(current_user: dict = Depends(get_current_user)):
    """Verify current JWT and active server-side session."""
    return {"authenticated": True, "user": current_user}


@router.get("/media-token")
async def issue_media_token(current_user: dict = Depends(get_current_user)):
    """Issue a scoped short-lived token for authenticated /uploads image/video tags."""
    tok = create_media_token(
        {
            "sub": current_user["username"],
            "role": current_user.get("role", "student"),
            "tenant_id": current_user["tenant_id"],
            "sid": current_user.get("session_id", ""),
        }
    )
    return {"media_token": tok}
