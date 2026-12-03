"""Tenant-isolated Groups (Batches) routes for Company / College Admins."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.auth.dependencies import require_admin
from app.db import get_db
from app.services.question_service import DifficultyCountsPayload, validate_question_distribution
from app.services.settings_resolver import resolve_effective_student_settings
from app.services.student_service import delete_student_record, ensure_unique_email_in_scope

router = APIRouter(dependencies=[Depends(require_admin)])


class GroupPayload(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    description: str = Field(default="", max_length=300)
    topics: List[str] = Field(default_factory=list)


class GroupSettingsPayload(BaseModel):
    allow_typing: bool = True
    question_timer_sec: int = Field(default=300, ge=30, le=3600)
    total_questions: int = Field(default=10, ge=1, le=100)
    max_attempts: int = Field(default=3, ge=1, le=20)
    selected_categories: List[str] = Field(default_factory=list)
    difficulty_counts: DifficultyCountsPayload = Field(default_factory=DifficultyCountsPayload)


class GroupMembersPayload(BaseModel):
    usernames: List[str] = Field(..., min_length=1)


@router.get("/batches")
async def list_groups(admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    groups = list(db.batches.find({"tenant_id": tid}, {"_id": 0}).sort("created_at", -1))
    for g in groups:
        g["student_count"] = len(g.get("students") or [])
    return {"success": True, "groups": groups}


@router.post("/batches", status_code=status.HTTP_201_CREATED)
async def create_group(body: GroupPayload, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    clean_name = body.name.strip()
    if db.batches.find_one({"tenant_id": tid, "name": clean_name}, {"_id": 1}):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Group name already exists in your organization")

    now = datetime.now(timezone.utc).isoformat()
    doc = {
        "tenant_id": tid,
        "group_id": f"grp_{uuid.uuid4().hex[:10]}",
        "name": clean_name,
        "description": body.description.strip(),
        "topics": [t.strip() for t in body.topics if t.strip()],
        "students": [],
        "created_at": now,
        "updated_at": now,
    }
    db.batches.insert_one(doc)
    doc.pop("_id", None)
    doc["student_count"] = 0
    return {"success": True, "group": doc}


@router.put("/batches/{group_id}")
async def update_group(group_id: str, body: GroupPayload, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    clean_name = body.name.strip()
    existing = db.batches.find_one({"tenant_id": tid, "group_id": group_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

    conflict = db.batches.find_one({"tenant_id": tid, "name": clean_name, "group_id": {"$ne": group_id}}, {"_id": 1})
    if conflict:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Another group already uses this name")

    now = datetime.now(timezone.utc).isoformat()
    topics = [t.strip() for t in body.topics if t.strip()]
    db.batches.update_one(
        {"tenant_id": tid, "group_id": group_id},
        {"$set": {"name": clean_name, "description": body.description.strip(), "topics": topics, "updated_at": now}},
    )
    if existing["name"] != clean_name:
        db.users.update_many(
            {"tenant_id": tid, "group_id": group_id, "role": "student"},
            {"$set": {"group_name": clean_name, "updated_at": now}},
        )

    updated = db.batches.find_one({"tenant_id": tid, "group_id": group_id}, {"_id": 0})
    if updated:
        updated["student_count"] = len(updated.get("students") or [])
    return {"success": True, "group": updated}


@router.put("/batches/{group_id}/settings")
async def update_group_settings(group_id: str, body: GroupSettingsPayload, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    existing_group = db.batches.find_one({"tenant_id": tid, "group_id": group_id}, {"_id": 0, "group_id": 1, "settings": 1})
    if existing_group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

    old_effective = resolve_effective_student_settings(db, tid, group_id=group_id)
    old_max = old_effective["max_attempts"]

    clean_cats = [c.strip() for c in body.selected_categories if c.strip()]
    dc = validate_question_distribution(
        db,
        tid,
        group_id=group_id,
        selected_categories=clean_cats,
        total_questions=body.total_questions,
        difficulty_counts=body.difficulty_counts.model_dump(),
    )

    now = datetime.now(timezone.utc).isoformat()
    settings_doc = {
        "allow_typing": body.allow_typing,
        "question_timer_sec": body.question_timer_sec,
        "total_questions": body.total_questions,
        "max_attempts": body.max_attempts,
        "selected_categories": clean_cats,
        "difficulty_counts": dc,
    }
    db.batches.update_one(
        {"tenant_id": tid, "group_id": group_id},
        {"$set": {"settings": settings_doc, "updated_at": now}},
    )
    # Sync existing members who were at the previous default (or lower), preserving manual +1 boosts
    db.users.update_many(
        {
            "tenant_id": tid,
            "group_id": group_id,
            "role": "student",
            "$or": [{"max_attempts": old_max}, {"max_attempts": {"$lt": body.max_attempts}}],
        },
        {"$set": {"max_attempts": body.max_attempts, "updated_at": now}},
    )
    return {"success": True, "settings": settings_doc}


@router.delete("/batches/{group_id}/settings")
async def reset_group_settings(group_id: str, admin: dict = Depends(require_admin)):
    """Remove group-level override so the group inherits Organization Settings."""
    db = get_db()
    tid = admin["tenant_id"]
    res = db.batches.update_one(
        {"tenant_id": tid, "group_id": group_id},
        {"$unset": {"settings": ""}, "$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    return {"success": True}


@router.delete("/batches/{group_id}")
async def delete_group(
    group_id: str,
    delete_students: bool = Query(default=False),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    tid = admin["tenant_id"]
    res = db.batches.delete_one({"tenant_id": tid, "group_id": group_id})
    if res.deleted_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

    db.timetables.delete_many({"tenant_id": tid, "target_id": group_id})

    if delete_students:
        member_usernames = [
            u["username"]
            for u in db.users.find(
                {"tenant_id": tid, "group_id": group_id, "role": "student"},
                {"_id": 0, "username": 1},
            )
        ]
        for uname in member_usernames:
            delete_student_record(db, tid, uname)
        return {
            "success": True,
            "deleted_students": len(member_usernames),
            "message": f"Group and {len(member_usernames)} student(s) deleted",
        }

    now = datetime.now(timezone.utc).isoformat()
    db.users.update_many(
        {"tenant_id": tid, "group_id": group_id, "role": "student"},
        {"$set": {"group_id": None, "group_name": None, "updated_at": now}},
    )
    return {"success": True, "deleted_students": 0, "message": "Group deleted; member students moved to Individual"}


@router.post("/batches/{group_id}/members")
async def add_members_to_group(group_id: str, body: GroupMembersPayload, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    group = db.batches.find_one({"tenant_id": tid, "group_id": group_id}, {"_id": 0})
    if not group:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

    now = datetime.now(timezone.utc).isoformat()
    usernames = [u.strip() for u in body.usernames if u.strip()]
    if not usernames:
        return {"success": True, "added": 0}

    # Verify per-group email uniqueness across selected students and existing group members
    candidates = list(
        db.users.find(
            {"tenant_id": tid, "username": {"$in": usernames}, "role": "student"},
            {"_id": 0, "username": 1, "email": 1},
        )
    )
    seen_emails = set()
    for c in candidates:
        em = (c.get("email") or "").strip().lower()
        if em in seen_emails:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Duplicate email '{em}' among selected students for this group.",
            )
        seen_emails.add(em)
        ensure_unique_email_in_scope(db, tid, em, group_id, exclude_username=c["username"])

    db.batches.update_many(
        {"tenant_id": tid, "group_id": {"$ne": group_id}, "students": {"$in": usernames}},
        {"$pullAll": {"students": usernames}, "$set": {"updated_at": now}},
    )
    db.users.update_many(
        {
            "tenant_id": tid,
            "username": {"$in": usernames},
            "role": "student",
            "group_id": {"$ne": group_id},
        },
        {
            "$set": {"group_id": group_id, "group_name": group["name"], "updated_at": now},
            "$unset": {"total_questions": "", "difficulty_counts": ""},
        },
    )
    db.users.update_many(
        {"tenant_id": tid, "username": {"$in": usernames}, "role": "student"},
        {"$set": {"group_id": group_id, "group_name": group["name"], "updated_at": now}},
    )
    db.batches.update_one(
        {"tenant_id": tid, "group_id": group_id},
        {"$addToSet": {"students": {"$each": usernames}}, "$set": {"updated_at": now}},
    )
    eff = resolve_effective_student_settings(db, tid, group_id=group_id)
    if eff.get("source") == "group":
        org_default = resolve_effective_student_settings(db, tid, group_id=None)["max_attempts"]
        db.users.update_many(
            {
                "tenant_id": tid,
                "username": {"$in": usernames},
                "role": "student",
                "$or": [{"max_attempts": org_default}, {"max_attempts": {"$lt": eff["max_attempts"]}}],
            },
            {"$set": {"max_attempts": eff["max_attempts"], "updated_at": now}},
        )
    return {"success": True, "added": len(usernames)}


@router.delete("/batches/{group_id}/members/{username}")
async def remove_member_from_group(group_id: str, username: str, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    now = datetime.now(timezone.utc).isoformat()
    db.batches.update_one(
        {"tenant_id": tid, "group_id": group_id},
        {"$pull": {"students": username}, "$set": {"updated_at": now}},
    )
    db.users.update_one(
        {"tenant_id": tid, "username": username, "group_id": group_id, "role": "student"},
        {"$set": {"group_id": None, "group_name": None, "updated_at": now}},
    )
    return {"success": True}
