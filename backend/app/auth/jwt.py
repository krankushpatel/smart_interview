"""JWT creation and strict verification utilities (multi-tenant + session-bound)."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from jose import JWTError, jwt

from app.config import settings


def create_access_token(data: Dict[str, Any], expires_minutes: Optional[int] = None) -> str:
    to_encode = data.copy()
    to_encode.pop("purpose", None)
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=expires_minutes or settings.jwt_expire_minutes)
    to_encode.update({"exp": expire, "iat": now})
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        if payload.get("purpose") == "media":
            return None
        if (
            not payload.get("sub")
            or not payload.get("role")
            or not payload.get("sid")
            or not payload.get("tenant_id")
        ):
            return None
        return payload
    except JWTError:
        return None


def create_media_token(data: Dict[str, Any], expires_minutes: Optional[int] = None) -> str:
    """Mint a scoped token strictly restricted to authorized /uploads media retrieval."""
    to_encode = {
        "sub": str(data.get("sub") or ""),
        "role": str(data.get("role") or ""),
        "tenant_id": str(data.get("tenant_id") or ""),
        "sid": str(data.get("sid") or ""),
        "purpose": "media",
    }
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=expires_minutes or settings.jwt_expire_minutes)
    to_encode.update({"exp": expire, "iat": now})
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_media_token(token: str) -> Optional[Dict[str, Any]]:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
        if payload.get("purpose") != "media":
            return None
        if (
            not payload.get("sub")
            or not payload.get("role")
            or not payload.get("tenant_id")
        ):
            return None
        return payload
    except JWTError:
        return None
