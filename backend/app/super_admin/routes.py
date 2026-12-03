"""Super Admin routes: Demo Requests management + Company/Institution Tenant creation."""
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from bson import ObjectId
import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field, field_validator

from app.auth.dependencies import require_super_admin
from app.auth.password import hash_password
from app.config import ROOT_DIR, settings
from app.db import get_db
from app.services.platform_settings import (
    PlatformSettingsPayload,
    get_effective_settings,
    save_platform_settings,
)

router = APIRouter(dependencies=[Depends(require_super_admin)])

TENANT_RE = re.compile(r"^[a-z0-9_-]{2,40}$")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{2,64}$")
EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


class UpdateDemoStatusRequest(BaseModel):
    status: Literal["pending", "contacted", "converted", "archived"]


class CreateTenantRequest(BaseModel):
    tenant_id: str = Field(..., min_length=2, max_length=40)
    org_name: str = Field(..., min_length=2, max_length=120)
    org_type: Literal["company", "college", "institute", "other"] = "company"
    admin_username: str = Field(..., min_length=2, max_length=64)
    admin_name: str = Field(..., min_length=2, max_length=100)
    admin_email: str = Field(..., min_length=5, max_length=160)
    admin_password: str = Field(..., min_length=6, max_length=128)
    max_concurrent_bots: int = Field(default=5, ge=1, le=50)

    @field_validator("tenant_id")
    @classmethod
    def validate_tenant(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned == "default" or not TENANT_RE.match(cleaned):
            raise ValueError("Organization ID must be 2-40 lowercase letters, numbers, _ or - (not 'default')")
        return cleaned

    @field_validator("admin_username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        cleaned = v.strip()
        if not USERNAME_RE.match(cleaned):
            raise ValueError("Admin username contains invalid characters")
        return cleaned

    @field_validator("admin_email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not EMAIL_RE.match(cleaned):
            raise ValueError("Invalid admin email address")
        return cleaned


@router.get("/demo-requests")
async def list_demo_requests():
    """List all Book a Demo requests newest-first."""
    db = get_db()
    rows = []
    for doc in db.demo_requests.find({}).sort("created_at", -1):
        created = doc.get("created_at")
        rows.append({
            "id": str(doc["_id"]),
            "name": doc.get("name", ""),
            "email": doc.get("email", ""),
            "description": doc.get("description", ""),
            "status": doc.get("status", "pending"),
            "created_at": created.isoformat() if isinstance(created, datetime) else str(created or ""),
        })
    return {"success": True, "requests": rows}


@router.patch("/demo-requests/{request_id}")
async def update_demo_request_status(request_id: str, body: UpdateDemoStatusRequest):
    """Update status of a demo request."""
    db = get_db()
    try:
        oid = ObjectId(request_id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid request ID")

    res = db.demo_requests.update_one({"_id": oid}, {"$set": {"status": body.status}})
    if res.matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo request not found")
    return {"success": True, "status": body.status}


@router.get("/tenants")
async def list_tenants():
    """List all created companies / colleges."""
    db = get_db()
    tenants = []
    for doc in db.tenants.find({}, {"_id": 0}).sort("created_at", -1):
        created = doc.get("created_at")
        tenants.append({
            **doc,
            "created_at": created.isoformat() if isinstance(created, datetime) else str(created or ""),
        })
    return {"success": True, "tenants": tenants}


@router.post("/tenants", status_code=status.HTTP_201_CREATED)
async def create_tenant(body: CreateTenantRequest):
    """Create a new Company / College tenant and its isolated Admin login."""
    db = get_db()
    now = datetime.now(timezone.utc)

    if db.tenants.find_one({"tenant_id": body.tenant_id}):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Organization ID already exists")

    if db.users.find_one({"tenant_id": body.tenant_id, "username": body.admin_username}):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Admin username already exists in this organization")

    tenant_doc = {
        "tenant_id": body.tenant_id,
        "org_name": body.org_name.strip(),
        "org_type": body.org_type,
        "admin_username": body.admin_username,
        "admin_email": body.admin_email,
        "max_concurrent_bots": body.max_concurrent_bots,
        "is_active": True,
        "created_at": now,
    }
    db.tenants.insert_one(tenant_doc)

    db.users.insert_one({
        "tenant_id": body.tenant_id,
        "username": body.admin_username,
        "name": body.admin_name.strip(),
        "email": body.admin_email,
        "role": "admin",
        "password_hash": hash_password(body.admin_password),
        "is_active": True,
        "created_at": now.isoformat(),
    })

    return {
        "success": True,
        "tenant": {
            "tenant_id": body.tenant_id,
            "org_name": tenant_doc["org_name"],
            "org_type": body.org_type,
            "admin_username": body.admin_username,
            "admin_email": body.admin_email,
            "max_concurrent_bots": body.max_concurrent_bots,
        },
    }


@router.get("/settings")
async def get_settings():
    """Return effective platform settings and API keys for Super Admin."""
    eff = get_effective_settings()
    return {
        "success": True,
        "settings": eff,
        "secrets_status": {
            "gemini_api_key": bool(eff.get("gemini_api_key")),
            "openrouter_api_key": bool(eff.get("openrouter_api_key")),
            "deepgram_api_key": bool(eff.get("deepgram_api_key")),
            "smtp_configured": bool(eff.get("smtp_user") and eff.get("smtp_password")),
            "zoom_configured": bool(eff.get("zoom_account_id") and eff.get("zoom_client_id") and eff.get("zoom_client_secret")),
            "zoom_video_sdk_configured": bool(
                (eff.get("zoom_video_sdk_key") and eff.get("zoom_video_sdk_secret"))
                or (eff.get("zoom_client_id") and eff.get("zoom_client_secret"))
            ),
            "google_meet_configured": bool(eff.get("google_meet_client_id") and eff.get("google_meet_client_secret") and eff.get("google_meet_refresh_token")),
            "ngrok_configured": bool(eff.get("public_base_url") or eff.get("ngrok_domain")),
        },
    }


@router.put("/settings")
async def update_settings(
    body: PlatformSettingsPayload,
    admin: dict = Depends(require_super_admin),
):
    """Save platform settings to MongoDB and API keys to root .env."""
    from app.services.meeting_service import sync_bot_pool_max_concurrent

    saved = save_platform_settings(body, updated_by=admin.get("username", "superadmin"))
    await sync_bot_pool_max_concurrent(int(saved.get("bot_max_concurrent") or 5))
    return {"success": True, "settings": saved, "message": "Platform settings and API keys saved successfully."}


@router.post("/logo")
async def upload_brand_logo(
    file: UploadFile = File(...),
    admin: dict = Depends(require_super_admin),
):
    """Upload a new global brand logo, delete the previous logo file, and update APP_LOGO_PATH."""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".svg"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PNG, JPG, WEBP, or SVG logo files are allowed",
        )

    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Logo file must be under 5MB")

    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(file.filename or "logo.png").name)
    brand_dir = ROOT_DIR / "frontend" / "src" / "assets" / "brand"
    brand_dir.mkdir(parents=True, exist_ok=True)

    # Delete all previous logo files in brand_dir so old logo is removed
    for old_file in brand_dir.iterdir():
        if old_file.is_file():
            old_file.unlink(missing_ok=True)

    (brand_dir / safe_name).write_bytes(content)
    rel_path = f"assets/brand/{safe_name}"

    # Update .env and os.environ
    env_path = ROOT_DIR / ".env"
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines:
            if line.startswith("APP_LOGO_PATH="):
                out.append(f"APP_LOGO_PATH={rel_path}")
            elif line.startswith("APP_FAVICON_PATH="):
                out.append(f"APP_FAVICON_PATH={rel_path}")
            else:
                out.append(line)
        env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.environ["APP_LOGO_PATH"] = rel_path
    os.environ["APP_FAVICON_PATH"] = rel_path

    # Update MongoDB platform_settings override
    db = get_db()
    db.platform_settings.update_one(
        {"_id": "global"},
        {"$set": {"app_logo_path": rel_path, "updated_by": admin.get("username", "superadmin"), "updated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )

    return {"success": True, "filename": safe_name, "logo_path": rel_path}


class ZoomTestPayload(BaseModel):
    zoom_account_id: str = Field(..., min_length=2, max_length=120)
    zoom_client_id: str = Field(..., min_length=2, max_length=120)
    zoom_client_secret: str = Field(..., min_length=2, max_length=200)


class SmtpTestPayload(BaseModel):
    smtp_host: str = Field(default="smtp.gmail.com", min_length=2, max_length=120)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = Field(..., min_length=3, max_length=160)
    smtp_password: str = Field(..., min_length=2, max_length=200)
    from_email: str = Field(default="", max_length=160)
    test_to_email: str = Field(default="", max_length=160)


@router.post("/smtp/test")
async def test_smtp_settings(body: SmtpTestPayload):
    """Verify centralized SMTP credentials and optionally send a verification email."""
    from app.services.email_service import test_smtp_connection

    try:
        return await test_smtp_connection(
            smtp_host=body.smtp_host,
            smtp_port=body.smtp_port,
            smtp_user=body.smtp_user,
            smtp_password=body.smtp_password,
            from_email=body.from_email,
            to_email=body.test_to_email,
        )
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"SMTP failed: {exc}")


@router.get("/ngrok/status")
async def get_ngrok_status():
    """Check local Ngrok agent API (127.0.0.1:4040) and return resolved PUBLIC_BASE_URL."""
    from app.services.platform_settings import get_public_base_url

    eff = get_effective_settings()
    configured_url = get_public_base_url()
    tunnels = []
    online = False
    active_https_url = ""
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            res = await client.get("http://127.0.0.1:4040/api/tunnels")
        if res.status_code == 200:
            online = True
            for t in (res.json() or {}).get("tunnels") or []:
                pub = t.get("public_url") or ""
                if pub:
                    tunnels.append(pub)
                    if pub.startswith("https://") and not active_https_url:
                        active_https_url = pub
    except Exception:
        pass
    return {
        "success": True,
        "tunnel_online": online,
        "active_url": active_https_url or (tunnels[0] if tunnels else ""),
        "configured_public_url": configured_url,
        "ngrok_domain": eff.get("ngrok_domain", ""),
        "tunnels": tunnels,
    }


@router.post("/zoom/test")
async def test_zoom_connection(body: ZoomTestPayload):
    """Verify Zoom Server-to-Server OAuth credentials."""
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            res = await client.post(
                "https://zoom.us/oauth/token",
                params={"grant_type": "account_credentials", "account_id": body.zoom_account_id.strip()},
                auth=(body.zoom_client_id.strip(), body.zoom_client_secret.strip()),
            )
        if res.status_code == 200 and res.json().get("access_token"):
            return {"success": True, "message": f"Connected! Account: {body.zoom_account_id.strip()}"}
        detail = res.json().get("reason") or res.json().get("error") or f"HTTP {res.status_code}"
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Zoom auth failed: {detail}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Zoom connection error: {exc}")
