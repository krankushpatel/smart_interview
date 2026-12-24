"""Super Admin routes: Demo Requests management + Company/Institution Tenant creation."""
import html
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from bson import ObjectId
import httpx
from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field, field_validator

from app.auth.dependencies import require_super_admin
from app.auth.password import hash_password
from app.config import ROOT_DIR, settings
from app.db import get_db
from app.services.email_service import is_smtp_configured, send_email_async
from app.services.exam_session_service import end_exam_session
from app.services.media_utils import remove_upload_file, save_validated_avatar
from app.services.meeting_service import (
    exchange_google_meet_access_token,
    exchange_teams_access_token,
    release_stale_zoom_host_locks,
    stop_bot_worker_session,
    sync_existing_zoom_users,
    test_google_meet_bot_session_via_worker,
)
from app.services.platform_settings import (
    PlatformSettingsPayload,
    add_google_meet_bot_session,
    build_secrets_status,
    delete_google_meet_bot_session,
    get_effective_settings,
    get_google_meet_storage_state_by_id,
    mask_google_meet_bot_sessions,
    mask_platform_settings,
    resolve_secret_override,
    reveal_platform_secret,
    save_platform_settings,
)

router = APIRouter(dependencies=[Depends(require_super_admin)])

TENANT_RE = re.compile(r"^[a-z0-9_-]{2,40}$")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{2,64}$")
EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


def _normalize_demo_status(raw_status: Any) -> str:
    val = str(raw_status or "pending").strip().lower()
    if val == "converted":
        return "contacted"
    return val or "pending"


class UpdateDemoStatusRequest(BaseModel):
    status: Literal["pending", "contacted", "rejected", "archived"]

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, v: Any) -> str:
        return _normalize_demo_status(v)


class ReplyDemoRequest(BaseModel):
    subject: str = Field(..., min_length=2, max_length=200)
    message: str = Field(..., min_length=2, max_length=5000)
    mark_contacted: bool = True

    @field_validator("subject", "message")
    @classmethod
    def clean_required_text(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if len(cleaned) < 2:
            raise ValueError("Field must contain at least 2 non-whitespace characters")
        return cleaned


class CreateTenantRequest(BaseModel):
    tenant_id: str = Field(..., min_length=2, max_length=40)
    org_name: str = Field(..., min_length=2, max_length=120)
    org_type: Literal["company", "college", "institute", "other"] = "company"
    admin_username: str = Field(..., min_length=2, max_length=64)
    admin_name: str = Field(..., min_length=2, max_length=100)
    admin_email: str = Field(..., min_length=5, max_length=160)
    admin_password: str = Field(..., min_length=6, max_length=128)
    max_concurrent_bots: int = Field(default=5, ge=1, le=5000)

    @field_validator("tenant_id")
    @classmethod
    def validate_tenant(cls, v: str) -> str:
        cleaned = v.strip().lower()
        reserved = {"default", settings.super_admin_tenant_id}
        if cleaned in reserved or not TENANT_RE.match(cleaned):
            raise ValueError(
                f"Organization ID must be 2-40 lowercase letters, numbers, _ or - (cannot use reserved ID '{cleaned}')"
            )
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


class UpdateTenantRequest(BaseModel):
    org_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    org_type: Optional[Literal["company", "college", "institute", "other"]] = None
    max_concurrent_bots: Optional[int] = Field(default=None, ge=1, le=5000)
    is_active: Optional[bool] = None
    admin_username: Optional[str] = Field(default=None, min_length=2, max_length=64)
    admin_name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    admin_email: Optional[str] = Field(default=None, min_length=5, max_length=160)
    admin_password: Optional[str] = Field(default=None, max_length=128)

    @field_validator("org_name", "admin_name")
    @classmethod
    def clean_optional_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Name must be at least 2 characters")
        return cleaned

    @field_validator("admin_username")
    @classmethod
    def validate_optional_username(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not USERNAME_RE.match(cleaned):
            raise ValueError("Admin username contains invalid characters")
        return cleaned

    @field_validator("admin_email")
    @classmethod
    def validate_optional_email(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not EMAIL_RE.match(cleaned):
            raise ValueError("Invalid admin email address")
        return cleaned

    @field_validator("admin_password")
    @classmethod
    def validate_optional_password(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        if len(v) < 6:
            raise ValueError("Admin password must be at least 6 characters")
        return v


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(val or "")


def _serialize_tenant(doc: Dict[str, Any], admin_user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    adm = admin_user or {}
    return {
        **doc,
        "admin_name": doc.get("admin_name") or adm.get("name") or doc.get("org_name") or "",
        "admin_username": doc.get("admin_username") or adm.get("username") or "",
        "admin_email": doc.get("admin_email") or adm.get("email") or "",
        "admin_photo_path": str(doc.get("admin_photo_path") or adm.get("admin_photo_path") or ""),
        "is_active": doc.get("is_active", True) is not False,
        "created_at": _iso(doc.get("created_at")),
        "updated_at": _iso(doc.get("updated_at")),
    }


def _find_editable_tenant_and_admin(db: Any, tenant_id: str):
    tid = tenant_id.strip().lower()
    if not tid or tid in {"default", settings.super_admin_tenant_id}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot edit reserved system tenant")

    existing = db.tenants.find_one({"tenant_id": tid})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")

    old_admin_username = str(existing.get("admin_username") or "").strip()
    admin_user = None
    if old_admin_username:
        admin_user = db.users.find_one({"tenant_id": tid, "username": old_admin_username, "role": "admin"})
    if not admin_user:
        admin_user = db.users.find_one({"tenant_id": tid, "role": "admin"})
        if admin_user:
            old_admin_username = str(admin_user.get("username") or "").strip()
    return tid, existing, admin_user, old_admin_username


@router.get("/stats")
async def get_super_admin_stats():
    """Return lightweight live platform metrics for Super Admin Overview."""
    db = get_db()
    now = datetime.now(timezone.utc)
    active_sessions = db.sessions.find(
        {"is_revoked": False, "expires_at": {"$gt": now}, "role": {"$ne": "super_admin"}},
        {"_id": 0, "tenant_id": 1, "username": 1},
    )
    active_users = len({(doc.get("tenant_id", "default"), doc.get("username", "")) for doc in active_sessions})
    return {"success": True, "active_users": active_users}


def _compute_bot_quota_state(db: Any, exclude_tenant_id: Optional[str] = None) -> Dict[str, Any]:
    """Compute global pool limit, quota mode, active tenant allotted sum, and remaining bot slots."""
    eff = get_effective_settings()
    ps_coll = getattr(db, "platform_settings", None)
    ps_doc = (
        ps_coll.find_one({"_id": "global"}, {"_id": 0, "bot_max_concurrent": 1, "bot_quota_mode": 1})
        if ps_coll is not None
        else None
    )
    raw_pool = (ps_doc or {}).get("bot_max_concurrent")
    if raw_pool is None:
        raw_pool = eff.get("bot_max_concurrent")
    try:
        pool_max = max(1, int(raw_pool or 5))
    except (TypeError, ValueError):
        pool_max = 5

    raw_mode = (ps_doc or {}).get("bot_quota_mode") or eff.get("bot_quota_mode") or "shared"
    quota_mode = "strict" if str(raw_mode).strip().lower() == "strict" else "shared"

    excl = (exclude_tenant_id or "").strip().lower()
    active_orgs = 0
    total_allotted = 0
    other_allotted = 0
    tenants_coll = getattr(db, "tenants", None)
    if tenants_coll is not None:
        for doc in tenants_coll.find({}, {"_id": 0, "tenant_id": 1, "is_active": 1, "max_concurrent_bots": 1}):
            if doc.get("is_active", True) is False:
                continue
            active_orgs += 1
            bots = max(0, int(doc.get("max_concurrent_bots") or 0))
            total_allotted += bots
            if not excl or str(doc.get("tenant_id") or "").strip().lower() != excl:
                other_allotted += bots

    return {
        "pool_max_concurrent": pool_max,
        "quota_mode": quota_mode,
        "active_organizations": active_orgs,
        "total_allotted_bots": total_allotted,
        "other_allotted_bots": other_allotted,
        "remaining_bots": max(0, pool_max - other_allotted),
        "remaining_total_bots": max(0, pool_max - total_allotted),
        "over_allotted_bots": max(0, total_allotted - pool_max),
    }


def _validate_bot_allotment(
    db: Any,
    requested_bots: int,
    *,
    is_active: bool = True,
    exclude_tenant_id: Optional[str] = None,
) -> None:
    """Enforce single-org sanity cap and, in strict mode, total allotted <= global pool."""
    if not is_active:
        return
    quota = _compute_bot_quota_state(db, exclude_tenant_id=exclude_tenant_id)
    pool_max = quota["pool_max_concurrent"]
    other_allotted = quota["other_allotted_bots"]
    if requested_bots > pool_max:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot allot {requested_bots} bot(s) to a single organization because Global Max Concurrent Bots "
                f"is {pool_max}. Increase Global Max Concurrent Bots in Platform Settings first."
            ),
        )
    if quota["quota_mode"] == "strict" and other_allotted + requested_bots > pool_max:
        remaining = quota["remaining_bots"]
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Strict Quota Mode: cannot allot {requested_bots} bot(s); only {remaining} bot(s) remaining in the "
                f"global pool of {pool_max} ({other_allotted} allotted to other active organization(s)). "
                f"Switch to Shared Pool mode, increase Global Max Concurrent Bots, or lower the allotment."
            ),
        )


@router.get("/bots/summary")
async def get_bots_summary():
    """Return active live bot sessions vs total allotted bots across active organizations."""
    db = get_db()
    quota = _compute_bot_quota_state(db)
    pool_max = quota["pool_max_concurrent"]
    active_orgs = quota["active_organizations"]
    total_allotted = quota["total_allotted_bots"]

    worker_online = False
    active_bots = 0
    active_by_tenant: Dict[str, int] = {}
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(f"{settings.bot_worker_url}/pool/status")
        if resp.status_code == 200:
            data = resp.json() or {}
            worker_online = True
            active_bots = int(data.get("active_sessions") or 0)
            pool_max = int(data.get("max_concurrent") or pool_max)
            for s in (data.get("sessions") or []):
                if isinstance(s, dict):
                    stid = str(s.get("tenant_id") or "").strip().lower()
                    if stid:
                        active_by_tenant[stid] = active_by_tenant.get(stid, 0) + 1
    except Exception:
        worker_online = False

    if not worker_online:
        active_bots = db.live_exams.count_documents({"is_live": True, "mode": {"$ne": "web_portal"}})

    return {
        "success": True,
        "active_bots": active_bots,
        "total_allotted_bots": total_allotted,
        "pool_max_concurrent": pool_max,
        "quota_mode": quota["quota_mode"],
        "remaining_allotted_bots": max(0, quota["pool_max_concurrent"] - total_allotted),
        "over_allotted_bots": quota["over_allotted_bots"],
        "active_organizations": active_orgs,
        "active_by_tenant": active_by_tenant,
        "worker_online": worker_online,
    }


@router.get("/demo-requests")
async def list_demo_requests():
    """List all Book a Demo requests newest-first."""
    db = get_db()
    rows = []
    for doc in db.demo_requests.find({}).sort("created_at", -1):
        rows.append({
            "id": str(doc["_id"]),
            "name": doc.get("name", ""),
            "email": doc.get("email", ""),
            "description": doc.get("description", ""),
            "status": _normalize_demo_status(doc.get("status", "pending")),
            "created_at": _iso(doc.get("created_at")),
            "updated_at": _iso(doc.get("updated_at")),
            "last_replied_at": _iso(doc.get("last_replied_at")),
            "replies": doc.get("replies") or [],
        })
    return {"success": True, "requests": rows}


class BulkDeleteDemoRequestsPayload(BaseModel):
    request_ids: List[str] = Field(..., min_length=1, max_length=200)


@router.patch("/demo-requests/{request_id}")
async def update_demo_request_status(request_id: str, body: UpdateDemoStatusRequest):
    """Update status of a pending demo request (one-way once finalized)."""
    db = get_db()
    try:
        oid = ObjectId(request_id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid request ID")

    doc = db.demo_requests.find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo request not found")

    existing_status = _normalize_demo_status(doc.get("status") or "pending")
    if existing_status != "pending" and body.status != existing_status:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Demo request status is already finalized and cannot be changed.",
        )

    db.demo_requests.update_one(
        {"_id": oid},
        {"$set": {"status": body.status, "updated_at": datetime.now(timezone.utc)}},
    )
    return {"success": True, "status": body.status}


@router.post("/demo-requests/bulk-delete")
async def bulk_delete_rejected_demo_requests(body: BulkDeleteDemoRequestsPayload):
    """Delete selected demo requests (strictly restricted to rejected requests)."""
    db = get_db()
    oids: List[ObjectId] = []
    for raw_id in body.request_ids:
        try:
            oids.append(ObjectId(str(raw_id).strip()))
        except Exception:
            continue
    if not oids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No valid request IDs provided.")

    deleted_count = 0
    for oid in oids:
        doc = db.demo_requests.find_one({"_id": oid})
        if not doc:
            continue
        if _normalize_demo_status(doc.get("status") or "pending") != "rejected":
            continue
        res = db.demo_requests.delete_one({"_id": oid})
        if getattr(res, "deleted_count", getattr(res, "matched_count", 0)) > 0:
            deleted_count += 1
    return {"success": True, "deleted_count": deleted_count}


@router.post("/demo-requests/{request_id}/reply")
async def reply_to_demo_request(
    request_id: str,
    body: ReplyDemoRequest,
    admin: dict = Depends(require_super_admin),
):
    """Send an email reply directly to a Book a Demo requester via centralized SMTP."""
    db = get_db()
    try:
        oid = ObjectId(request_id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid request ID")

    doc = db.demo_requests.find_one({"_id": oid})
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo request not found")

    to_email = (doc.get("email") or "").strip()
    if not to_email or not EMAIL_RE.match(to_email):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Requester does not have a valid email address")

    if not is_smtp_configured():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Centralized SMTP is not configured. Configure SMTP settings in the Settings tab first.",
        )

    eff = get_effective_settings()
    app_name = (eff.get("app_name") or settings.app_name or "AI Interview Platform").strip()
    reply_to = (eff.get("demo_notify_email") or eff.get("from_email") or eff.get("smtp_user") or "").strip()
    escaped_msg = html.escape(body.message).replace("\r\n", "\n").replace("\n", "<br/>")
    html_body = f"""<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;background:#f8fafc;margin:0;padding:20px;color:#1e293b;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 4px 16px rgba(0,0,0,0.06);">
    <div style="background:#2563eb;color:#ffffff;padding:20px 24px;">
      <div style="font-size:12px;letter-spacing:0.06em;text-transform:uppercase;opacity:0.9;">{html.escape(app_name)}</div>
      <h1 style="margin:6px 0 0;font-size:18px;font-weight:700;">{html.escape(body.subject)}</h1>
    </div>
    <div style="padding:24px;font-size:14px;line-height:1.65;color:#1e293b;">
      {escaped_msg}
    </div>
    <div style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:14px 24px;font-size:12px;color:#64748b;">
      Sent by {html.escape(app_name)} Team
    </div>
  </div>
</body>
</html>"""

    sent = await send_email_async(
        to_email,
        body.subject,
        body.message,
        html_body=html_body,
        sender_display=app_name,
        reply_to=reply_to,
    )
    if not sent:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to send email via SMTP. Check your SMTP credentials and try again.",
        )

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    reply_entry: Dict[str, Any] = {
        "subject": body.subject,
        "message": body.message,
        "sent_at": now_iso,
        "sent_by": admin.get("username", "superadmin"),
    }
    existing_status = _normalize_demo_status(doc.get("status") or "pending")
    next_status = (
        "contacted"
        if (body.mark_contacted and existing_status == "pending")
        else existing_status
    )
    replies_list: List[Dict[str, Any]] = list(doc.get("replies") or [])
    replies_list.append(reply_entry)

    db.demo_requests.update_one(
        {"_id": oid},
        {
            "$set": {
                "status": next_status,
                "replies": replies_list,
                "last_replied_at": now_iso,
                "updated_at": now,
            }
        },
    )

    return {
        "success": True,
        "status": next_status,
        "reply": reply_entry,
        "replies": replies_list,
        "last_replied_at": now_iso,
    }


@router.get("/tenants")
async def list_tenants():
    """List all created companies / colleges."""
    db = get_db()
    admin_by_tenant: Dict[str, Dict[str, Any]] = {}
    for u in db.users.find(
        {"role": "admin"},
        {"_id": 0, "tenant_id": 1, "username": 1, "name": 1, "email": 1, "admin_photo_path": 1},
    ):
        tid_key = str(u.get("tenant_id") or "").strip().lower()
        if tid_key and tid_key not in {"default", settings.super_admin_tenant_id} and tid_key not in admin_by_tenant:
            admin_by_tenant[tid_key] = u

    tenants = []
    for doc in db.tenants.find({}, {"_id": 0}).sort("created_at", -1):
        tid_key = str(doc.get("tenant_id") or "").strip().lower()
        tenants.append(_serialize_tenant(doc, admin_by_tenant.get(tid_key)))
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

    _validate_bot_allotment(db, body.max_concurrent_bots, is_active=True)

    tenant_doc = {
        "tenant_id": body.tenant_id,
        "org_name": body.org_name.strip(),
        "org_type": body.org_type,
        "admin_username": body.admin_username,
        "admin_name": body.admin_name.strip(),
        "admin_email": body.admin_email,
        "admin_photo_path": "",
        "max_concurrent_bots": body.max_concurrent_bots,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    }
    db.tenants.insert_one(tenant_doc)

    db.users.insert_one({
        "tenant_id": body.tenant_id,
        "username": body.admin_username,
        "name": body.admin_name.strip(),
        "email": body.admin_email,
        "admin_photo_path": "",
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
            "admin_name": tenant_doc["admin_name"],
            "admin_email": body.admin_email,
            "admin_photo_path": "",
            "max_concurrent_bots": body.max_concurrent_bots,
            "is_active": True,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        },
    }


@router.patch("/tenants/{tenant_id}")
async def update_tenant(tenant_id: str, body: UpdateTenantRequest):
    """Update organization details, bot limit, admin credentials, or active status."""
    db = get_db()
    tid, existing, admin_user, old_admin_username = _find_editable_tenant_and_admin(db, tenant_id)
    now = datetime.now(timezone.utc)

    was_active = existing.get("is_active", True) is not False
    next_is_active = body.is_active if body.is_active is not None else was_active
    next_bots = (
        int(body.max_concurrent_bots)
        if body.max_concurrent_bots is not None
        else max(1, int(existing.get("max_concurrent_bots") or 1))
    )
    if next_is_active and (body.max_concurrent_bots is not None or (not was_active and next_is_active)):
        _validate_bot_allotment(db, next_bots, is_active=True, exclude_tenant_id=tid)

    tenant_updates: Dict[str, Any] = {"updated_at": now}
    admin_updates: Dict[str, Any] = {"updated_at": now.isoformat()}

    if body.org_name is not None:
        tenant_updates["org_name"] = body.org_name
    if body.org_type is not None:
        tenant_updates["org_type"] = body.org_type
    if body.max_concurrent_bots is not None:
        tenant_updates["max_concurrent_bots"] = body.max_concurrent_bots
    if body.is_active is not None:
        tenant_updates["is_active"] = body.is_active
    if body.admin_name is not None:
        tenant_updates["admin_name"] = body.admin_name
        admin_updates["name"] = body.admin_name
    if body.admin_email is not None:
        tenant_updates["admin_email"] = body.admin_email
        admin_updates["email"] = body.admin_email

    revoke_admin_sessions = False
    if body.admin_username is not None and body.admin_username != old_admin_username:
        if db.users.find_one({"tenant_id": tid, "username": body.admin_username}):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Admin username already exists in this organization",
            )
        tenant_updates["admin_username"] = body.admin_username
        admin_updates["username"] = body.admin_username
        revoke_admin_sessions = True

    if body.admin_password is not None:
        admin_updates["password_hash"] = hash_password(body.admin_password)
        revoke_admin_sessions = True

    db.tenants.update_one({"tenant_id": tid}, {"$set": tenant_updates})
    if admin_user and len(admin_updates) > 1:
        db.users.update_one(
            {"tenant_id": tid, "username": old_admin_username, "role": "admin"},
            {"$set": admin_updates},
        )
        if revoke_admin_sessions:
            db.sessions.update_many(
                {"tenant_id": tid, "username": old_admin_username, "is_revoked": False},
                {"$set": {"is_revoked": True}},
            )

    next_is_active = body.is_active if body.is_active is not None else (existing.get("is_active", True) is not False)
    if next_is_active is False:
        db.sessions.update_many(
            {"tenant_id": tid, "is_revoked": False},
            {"$set": {"is_revoked": True}},
        )
        live_rows = list(db.live_exams.find({"tenant_id": tid, "is_live": True}, {"_id": 0, "username": 1, "session_id": 1}))
        for row in live_rows:
            uname = str(row.get("username") or "").strip()
            sid = str(row.get("session_id") or "").strip()
            if uname:
                await stop_bot_worker_session(tid, uname)
            if uname and sid:
                end_exam_session(
                    db,
                    tid,
                    uname,
                    sid,
                    completed=False,
                    termination_reason="Organization deactivated by platform administrator.",
                )
            elif uname:
                db.live_exams.update_many(
                    {"tenant_id": tid, "username": uname, "is_live": True},
                    {"$set": {"is_live": False, "status": "terminated", "updated_at": now.isoformat()}},
                )

    updated = db.tenants.find_one({"tenant_id": tid}, {"_id": 0}) or {}
    return {
        "success": True,
        "tenant": _serialize_tenant(updated, admin_user),
    }


def _set_tenant_admin_photo(db: Any, tid: str, photo_path: str) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    db.tenants.update_one(
        {"tenant_id": tid},
        {"$set": {"admin_photo_path": photo_path, "updated_at": now}},
    )
    db.users.update_many(
        {"tenant_id": tid, "role": "admin"},
        {"$set": {"admin_photo_path": photo_path, "updated_at": now.isoformat()}},
    )
    updated = db.tenants.find_one({"tenant_id": tid}, {"_id": 0}) or {}
    adm = db.users.find_one({"tenant_id": tid, "role": "admin"}, {"_id": 0})
    return _serialize_tenant(updated, adm)


@router.post("/tenants/{tenant_id}/admin-photo")
async def upload_tenant_admin_photo(
    tenant_id: str,
    file: UploadFile = File(...),
):
    """Upload or replace the organization head/admin profile photo."""
    db = get_db()
    tid, existing, admin_user, _ = _find_editable_tenant_and_admin(db, tenant_id)
    content = await file.read()
    rel_path = save_validated_avatar(settings.uploads_dir, tid, file.filename or "avatar.png", content)

    old_path = str(existing.get("admin_photo_path") or (admin_user.get("admin_photo_path") if admin_user else "") or "").strip()
    if old_path:
        remove_upload_file(settings.uploads_dir, old_path)

    tenant = _set_tenant_admin_photo(db, tid, rel_path)
    return {"success": True, "admin_photo_path": rel_path, "tenant": tenant}


@router.delete("/tenants/{tenant_id}/admin-photo")
async def delete_tenant_admin_photo(tenant_id: str):
    """Remove the organization head/admin profile photo."""
    db = get_db()
    tid, existing, admin_user, _ = _find_editable_tenant_and_admin(db, tenant_id)
    old_path = str(existing.get("admin_photo_path") or (admin_user.get("admin_photo_path") if admin_user else "") or "").strip()
    if old_path:
        remove_upload_file(settings.uploads_dir, old_path)

    tenant = _set_tenant_admin_photo(db, tid, "")
    return {"success": True, "admin_photo_path": "", "tenant": tenant}


@router.get("/settings")
async def get_settings():
    """Return effective platform settings with secrets masked and safe status flags."""
    eff = get_effective_settings()
    return {
        "success": True,
        "settings": mask_platform_settings(eff),
        "secrets_status": build_secrets_status(eff),
    }


@router.get("/settings/secret-reveal/{secret_key}")
async def reveal_setting_secret(secret_key: str):
    """Return one saved secret value for an authenticated Super Admin clicking Reveal."""
    return {"success": True, **reveal_platform_secret(secret_key)}


@router.put("/settings")
async def update_settings(
    body: PlatformSettingsPayload,
    admin: dict = Depends(require_super_admin),
):
    """Save platform settings to MongoDB and API keys to root .env."""
    from app.services.meeting_service import sync_bot_pool_max_concurrent

    db = get_db()
    quota = _compute_bot_quota_state(db)
    requested_pool = int(body.bot_max_concurrent or 5)
    target_mode = "strict" if str(getattr(body, "bot_quota_mode", "shared") or "shared").strip().lower() == "strict" else "shared"
    if target_mode == "strict" and requested_pool < quota["total_allotted_bots"]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot use Strict Quota Mode with Global Max Concurrent Bots = {requested_pool} because active "
                f"organizations currently have {quota['total_allotted_bots']} allotted bot(s). "
                f"Switch to Shared Pool mode, increase Global Max Concurrent Bots, or lower organization bot allotments first."
            ),
        )

    saved = save_platform_settings(body, updated_by=admin.get("username", "superadmin"))
    await sync_bot_pool_max_concurrent(int(saved.get("bot_max_concurrent") or 5))
    return {
        "success": True,
        "settings": mask_platform_settings(saved),
        "secrets_status": build_secrets_status(saved),
        "message": "Platform settings and API keys saved successfully.",
    }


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
    zoom_client_secret: str = Field(default="", max_length=200)


class GoogleMeetTestPayload(BaseModel):
    google_meet_client_id: str = Field(..., min_length=5, max_length=200)
    google_meet_client_secret: str = Field(default="", max_length=200)
    google_meet_refresh_token: str = Field(default="", max_length=400)


class TeamsTestPayload(BaseModel):
    teams_tenant_id: str = Field(..., min_length=4, max_length=120)
    teams_client_id: str = Field(..., min_length=4, max_length=120)
    teams_client_secret: str = Field(default="", max_length=250)
    teams_organizer_user_id: str = Field(default="", max_length=180)


class SmtpTestPayload(BaseModel):
    smtp_host: str = Field(default="smtp.gmail.com", min_length=2, max_length=120)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = Field(..., min_length=3, max_length=160)
    smtp_password: str = Field(default="", max_length=200)
    from_email: str = Field(default="", max_length=160)
    test_to_email: str = Field(default="", max_length=160)


@router.post("/smtp/test")
async def test_smtp_settings(body: SmtpTestPayload):
    """Verify centralized SMTP credentials and optionally send a verification email."""
    from app.services.email_service import test_smtp_connection

    eff = get_effective_settings()
    pwd = resolve_secret_override(body.smtp_password, eff.get("smtp_password"))
    if len(pwd) < 2:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="SMTP password is not configured.")
    try:
        return await test_smtp_connection(
            smtp_host=body.smtp_host,
            smtp_port=body.smtp_port,
            smtp_user=body.smtp_user,
            smtp_password=pwd,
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
    eff = get_effective_settings()
    secret = resolve_secret_override(body.zoom_client_secret, eff.get("zoom_client_secret"))
    if len(secret) < 2:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Zoom Client Secret is not configured.")
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            res = await client.post(
                "https://zoom.us/oauth/token",
                params={"grant_type": "account_credentials", "account_id": body.zoom_account_id.strip()},
                auth=(body.zoom_client_id.strip(), secret),
            )
        if res.status_code == 200 and res.json().get("access_token"):
            return {"success": True, "message": f"Connected! Account: {body.zoom_account_id.strip()}"}
        detail = res.json().get("reason") or res.json().get("error") or f"HTTP {res.status_code}"
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Zoom auth failed: {detail}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Zoom connection error: {exc}")


@router.get("/zoom/hosts")
async def list_zoom_hosts_pool():
    """Return current Zoom host pool status, lock states, and 24-hour meeting quotas."""
    db = get_db()
    release_stale_zoom_host_locks(db)
    hosts_col = getattr(db, "zoom_hosts", None)
    rows: List[Dict[str, Any]] = []
    if hosts_col is not None:
        for doc in hosts_col.find({}, {"_id": 0}):
            locked_dt = doc.get("locked_at")
            rows.append(
                {
                    "zoom_user_id": doc.get("zoom_user_id") or "",
                    "email": doc.get("email") or "",
                    "user_type": int(doc.get("user_type") or 1),
                    "is_active": bool(doc.get("is_active", True)),
                    "is_in_use": bool(doc.get("is_in_use", False)),
                    "locked_at": locked_dt.isoformat() if isinstance(locked_dt, datetime) else (str(locked_dt) if locked_dt else None),
                    "daily_meetings_created": int(doc.get("daily_meetings_created") or 0),
                    "source": doc.get("source") or "synced",
                }
            )
    rows.sort(key=lambda r: (0 if r["is_in_use"] else 1, r["daily_meetings_created"], r["email"]))
    in_use_cnt = sum(1 for r in rows if r["is_in_use"])
    return {
        "success": True,
        "total": len(rows),
        "in_use": in_use_cnt,
        "free": len(rows) - in_use_cnt,
        "hosts": rows,
    }


@router.post("/zoom/sync-hosts")
async def sync_zoom_hosts_endpoint():
    """Import active Zoom account users into db.zoom_hosts via GET /v2/users."""
    db = get_db()
    try:
        res = await sync_existing_zoom_users(db)
        return {
            "success": True,
            "message": f"Synced {res['synced']} active Zoom user(s) ({res['total_hosts']} total in pool).",
            **res,
        }
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Zoom user sync failed: {exc}")


@router.post("/google-meet/test")
async def test_google_meet_connection(body: GoogleMeetTestPayload):
    """Verify Google Workspace Meet REST OAuth credentials."""
    eff = get_effective_settings()
    secret = resolve_secret_override(body.google_meet_client_secret, eff.get("google_meet_client_secret"))
    refresh_tok = resolve_secret_override(body.google_meet_refresh_token, eff.get("google_meet_refresh_token"))
    if len(secret) < 2:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Google Meet Client Secret is not configured.")
    if len(refresh_tok) < 5:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Google Meet Refresh Token is not configured.")
    try:
        await exchange_google_meet_access_token(body.google_meet_client_id.strip(), secret, refresh_tok)
        return {"success": True, "message": "Connected! Google Meet OAuth token verified."}
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Google Meet connection failed: {exc}")


@router.post("/google-meet/bot-sessions")
async def upload_google_meet_bot_session(
    file: UploadFile = File(...),
    admin: dict = Depends(require_super_admin),
):
    """Upload and validate a Playwright storage_state .json file for Google Meet bots."""
    raw_name = Path(file.filename or "google_meet_session.json").name
    if not raw_name.lower().endswith(".json"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please upload a valid .json session file.")
    content = await file.read()
    if len(content) > 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Session JSON file must be under 1MB.")
    try:
        parsed_json = json.loads(content.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON file syntax.")

    created = add_google_meet_bot_session(
        parsed_json,
        label=raw_name,
        uploaded_by=admin.get("username", "superadmin"),
    )
    eff = get_effective_settings()
    return {
        "success": True,
        "session": created,
        "sessions": mask_google_meet_bot_sessions(),
        "secrets_status": build_secrets_status(eff),
    }


@router.delete("/google-meet/bot-sessions/{session_id}")
async def remove_google_meet_bot_session(
    session_id: str,
    admin: dict = Depends(require_super_admin),
):
    """Delete one stored Google Meet bot session (or 'all') from platform settings."""
    remaining = delete_google_meet_bot_session(session_id, updated_by=admin.get("username", "superadmin"))
    eff = get_effective_settings()
    return {
        "success": True,
        "sessions": remaining,
        "secrets_status": build_secrets_status(eff),
    }


@router.post("/google-meet/bot-sessions/test")
async def test_google_meet_bot_session_endpoint(
    body: Optional[Dict[str, Any]] = Body(default=None),
):
    """Verify an uploaded Google Meet Playwright session against live meet.google.com via bot-worker."""
    sid = str((body or {}).get("session_id") or "").strip() or None
    state = get_google_meet_storage_state_by_id(sid)
    if not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No Google Meet bot session JSON uploaded yet.",
        )
    try:
        res = await test_google_meet_bot_session_via_worker(state)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Google Meet bot session test failed: {exc}")
    if not res.get("signed_in"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(res.get("message") or "Session is expired or not signed into Google Meet. Re-upload a fresh session JSON."),
        )
    return {
        "success": True,
        "signed_in": True,
        "message": str(res.get("message") or "Signed in! Google Meet session is active."),
    }


@router.post("/teams/test")
async def test_teams_connection(body: TeamsTestPayload):
    """Verify Microsoft Entra ID client-credentials & Graph token for Microsoft Teams Auto-Create."""
    eff = get_effective_settings()
    secret = resolve_secret_override(body.teams_client_secret, eff.get("teams_client_secret"))
    organizer_id = body.teams_organizer_user_id.strip() or str(eff.get("teams_organizer_user_id") or "").strip()
    if len(secret) < 4:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Teams Client Secret is not configured.")
    if not organizer_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Teams Organizer User ID / Email is required.")
    try:
        await exchange_teams_access_token(body.teams_tenant_id.strip(), body.teams_client_id.strip(), secret)
        return {
            "success": True,
            "message": f"Connected! Entra token verified for organizer: {organizer_id}",
        }
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Teams connection failed: {exc}")
