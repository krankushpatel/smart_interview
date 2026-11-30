"""Authentication routes (/auth/login, /auth/me, /auth/logout) with multi-tenant session IDs."""
import re
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from app.auth.dependencies import get_current_user, hash_user_agent
from app.auth.jwt import create_access_token
from app.auth.password import verify_password
from app.config import settings
from app.db import get_db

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

    # 2. Verify credentials within tenant
    user = db.users.find_one({"tenant_id": body.tenant_id, "username": body.username})
    if not user or not verify_password(body.password, user.get("password_hash", "")):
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

    # Clear failed attempt counter on success
    db.login_attempts.delete_one({"tenant_id": body.tenant_id, "username": body.username})

    # 3. Create server-side Session ID (bound to User-Agent)
    session_id = secrets.token_urlsafe(32)
    expires_at = now + timedelta(minutes=settings.jwt_expire_minutes)
    if settings.single_session_per_user:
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

    return {
        "success": True,
        "username": user["username"],
        "name": user.get("name", user["username"]),
        "role": role,
        "tenant_id": body.tenant_id,
        "email": user.get("email", ""),
        "session_id": session_id,
        "access_token": access_token,
        "token_type": "bearer",
    }


@router.post("/logout")
async def logout(response: Response, current_user: dict = Depends(get_current_user)):
    """Revoke server-side session_id immediately so captured tokens cannot be reused."""
    db = get_db()
    sid = current_user.get("session_id")
    if sid:
        db.sessions.update_one({"session_id": sid}, {"$set": {"is_revoked": True}})
    response.delete_cookie("access_token")
    return {"success": True, "message": "Session revoked"}


@router.get("/me")
async def me(current_user: dict = Depends(get_current_user)):
    """Verify current JWT and active server-side session."""
    return {"authenticated": True, "user": current_user}
