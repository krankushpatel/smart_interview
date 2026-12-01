"""Modular timetable & exam-window service (Org Global -> Group -> Student Override)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from app.services.settings_resolver import get_org_exam_settings


def _parse_iso_utc(value: str, label: str) -> datetime:
    try:
        cleaned = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} datetime format.",
        )


def save_timetable(
    db: Any,
    tenant_id: str,
    target_id: str,
    start_time: str,
    end_time: str,
    topics: List[str],
    is_active: bool = True,
    conferencing_provider: Optional[str] = None,
    meeting_link: str = "",
    meeting_id: str = "",
    zoom_passcode: str = "",
    zoom_host_url: str = "",
    auto_create_room: bool = False,
) -> Dict[str, Any]:
    """Validate and save a schedule in MongoDB for a student, group, or global target."""
    start_dt = _parse_iso_utc(start_time, "start_time")
    end_dt = _parse_iso_utc(end_time, "end_time")
    now_utc = datetime.now(timezone.utc)

    # Allow 2-minute tolerance for clock skew / submission latency
    if start_dt < now_utc - timedelta(minutes=2):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start date & time cannot be in the past.",
        )
    if end_dt <= start_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="End date & time must be after start date & time.",
        )

    org_settings = get_org_exam_settings(db, tenant_id)
    provider = (conferencing_provider or org_settings.get("conferencing_provider") or "web_portal").strip()
    if provider not in {"web_portal", "zoom", "google_meet", "teams"}:
        provider = "web_portal"

    link = (meeting_link or "").strip()
    effective_auto_create = False
    if provider == "web_portal":
        link = ""
    elif not link:
        if auto_create_room:
            effective_auto_create = True
        else:
            link_key = {
                "zoom": "zoom_meeting_link",
                "google_meet": "google_meet_link",
                "teams": "teams_meeting_link",
            }.get(provider, "")
            link = (org_settings.get(link_key) or "").strip()
            if not link:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Please provide a {provider.replace('_', ' ').title()} link, configure Platform Auto-Create, or save a permanent link in Company Settings.",
                )

    now_iso = now_utc.isoformat()
    doc = {
        "tenant_id": tenant_id,
        "target_id": target_id,
        "start_time": start_dt.isoformat(),
        "end_time": end_dt.isoformat(),
        "topics": [t.strip() for t in topics if t.strip()],
        "is_active": is_active,
        "conferencing_provider": provider,
        "meeting_link": link,
        "meeting_id": "" if effective_auto_create else (meeting_id or "").strip(),
        "zoom_passcode": "" if effective_auto_create else (zoom_passcode or "").strip(),
        "zoom_host_url": "" if effective_auto_create else (zoom_host_url or "").strip(),
        "auto_create_room": effective_auto_create,
        "updated_at": now_iso,
    }
    db.timetables.update_one(
        {"tenant_id": tenant_id, "target_id": target_id},
        {"$set": doc, "$setOnInsert": {"created_at": now_iso}},
        upsert=True,
    )
    # If target_id is a group, update last_scheduled_at on db.batches
    db.batches.update_one(
        {"tenant_id": tenant_id, "group_id": target_id},
        {"$set": {"last_scheduled_at": now_iso, "updated_at": now_iso}},
    )
    return doc


def delete_timetable(db: Any, tenant_id: str, target_id: str) -> bool:
    """Delete a student, group, or global timetable entry."""
    res = db.timetables.delete_one({"tenant_id": tenant_id, "target_id": target_id})
    return res.deleted_count > 0


def resolve_student_timetable(
    db: Any,
    tenant_id: str,
    student_doc: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Resolve effective schedule for a student:
    1. Student-specific override (target_id = username)
    2. Group schedule (target_id = group_id)
    3. Organization global schedule (target_id = 'global')
    """
    username = student_doc.get("username")
    group_id = student_doc.get("group_id")

    schedule = None
    source: Optional[str] = None

    if username:
        schedule = db.timetables.find_one({"tenant_id": tenant_id, "target_id": username}, {"_id": 0})
        if schedule:
            source = "student"

    if not schedule and group_id:
        schedule = db.timetables.find_one({"tenant_id": tenant_id, "target_id": group_id}, {"_id": 0})
        if schedule:
            source = "group"

    if not schedule:
        schedule = db.timetables.find_one({"tenant_id": tenant_id, "target_id": "global"}, {"_id": 0})
        if schedule:
            source = "global"

    if not schedule:
        return {
            "has_schedule": False,
            "can_take_exam": False,
            "source": None,
            "schedule": None,
            "message": "No exam schedule assigned yet.",
        }

    if not schedule.get("is_active", True):
        return {
            "has_schedule": True,
            "can_take_exam": False,
            "source": source,
            "schedule": schedule,
            "message": "Exam schedule is currently inactive.",
        }

    start_dt = _parse_iso_utc(schedule["start_time"], "start_time")
    end_dt = _parse_iso_utc(schedule["end_time"], "end_time")
    now_utc = datetime.now(timezone.utc)

    if now_utc < start_dt:
        return {
            "has_schedule": True,
            "can_take_exam": False,
            "source": source,
            "schedule": schedule,
            "message": "Exam window has not started yet.",
        }
    if now_utc > end_dt:
        return {
            "has_schedule": True,
            "can_take_exam": False,
            "source": source,
            "schedule": schedule,
            "message": "Exam window has ended.",
        }

    return {
        "has_schedule": True,
        "can_take_exam": True,
        "source": source,
        "schedule": schedule,
        "message": "Exam window is active.",
    }
