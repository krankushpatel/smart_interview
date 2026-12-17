"""Modular timetable & exam-window service (Org/Group/Student + Student Self-Scheduling)."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from pymongo.errors import DuplicateKeyError

from app.services.meeting_service import (
    is_google_meet_api_configured,
    is_teams_api_configured,
    is_zoom_oauth_configured,
)
from app.services.settings_resolver import get_org_exam_settings, normalize_org_timetable

EXCLUSIVE_SLOT_DURATION_MINUTES: Dict[str, int] = {
    "zoom": 40,
    "google_meet": 55,
}
UNLIMITED_CONCURRENT_MODES = frozenset({"web_portal", "teams"})
ALL_MODES = frozenset({"web_portal", "zoom", "google_meet", "teams"})
DAY_NAMES_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _get_tz(tz_name: str = "Asia/Kolkata"):
    clean = str(tz_name or "Asia/Kolkata").strip() or "Asia/Kolkata"
    try:
        return ZoneInfo(clean)
    except Exception:
        return timezone(timedelta(hours=5, minutes=30))


def parse_meeting_links_input(
    meeting_link: str = "",
    meeting_links: Optional[List[str]] = None,
) -> List[str]:
    """Parse one or multiple meeting URLs (newline/comma/semicolon separated) into a deduplicated pool."""
    raw_items: List[str] = []
    if meeting_links:
        raw_items.extend(str(item or "").strip() for item in meeting_links)
    if meeting_link and meeting_link.strip():
        raw_items.extend(re.split(r"[\r\n,;]+", meeting_link.strip()))
    seen: set[str] = set()
    cleaned: List[str] = []
    for item in raw_items:
        u = item.strip()
        if not u or u in seen:
            continue
        seen.add(u)
        cleaned.append(u)
    return cleaned


def _parse_iso_utc(value: str, label: str) -> datetime:
    try:
        cleaned = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {label} datetime format.",
        )


def _safe_dt(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return _parse_iso_utc(str(raw), "timestamp")
    except Exception:
        return None


def _locks_col(db: Any):
    return getattr(db, "timetable_slot_locks", None) if db is not None else None


def _mem_locks(db: Any) -> List[Dict[str, Any]]:
    if db is None:
        return []
    return db.__dict__.setdefault("_mem_timetable_slot_locks", [])


def _find_locks(db: Any, tenant_id: str, provider: Optional[str] = None) -> List[Dict[str, Any]]:
    col = _locks_col(db)
    query: Dict[str, Any] = {"tenant_id": tenant_id}
    if provider:
        query["provider"] = provider
    if col is not None:
        return list(col.find(query, {"_id": 0}))
    return [
        dict(row)
        for row in _mem_locks(db)
        if row.get("tenant_id") == tenant_id and (not provider or row.get("provider") == provider)
    ]


def release_slot_locks_for_target(db: Any, tenant_id: str, target_id: str) -> None:
    """Release any exclusive slot locks owned by a student/target."""
    if not target_id:
        return
    col = _locks_col(db)
    if col is not None:
        if hasattr(col, "delete_many"):
            col.delete_many({"tenant_id": tenant_id, "username": target_id})
        elif hasattr(col, "delete_one"):
            while col.delete_one({"tenant_id": tenant_id, "username": target_id}).deleted_count > 0:
                pass
    else:
        mem = _mem_locks(db)
        mem[:] = [
            row
            for row in mem
            if not (row.get("tenant_id") == tenant_id and row.get("username") == target_id)
        ]


def _claim_slot_lock(
    db: Any,
    *,
    tenant_id: str,
    provider: str,
    slot_start_utc: datetime,
    slot_end_utc: datetime,
    username: str,
    source: str = "student",
) -> str:
    """Atomically claim an exclusive slot key (tenant_id, provider, slot_start)."""
    slot_key = slot_start_utc.astimezone(timezone.utc).isoformat()
    doc = {
        "tenant_id": tenant_id,
        "provider": provider,
        "slot_start": slot_key,
        "slot_end": slot_end_utc.astimezone(timezone.utc).isoformat(),
        "username": username,
        "source": source,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    col = _locks_col(db)
    if col is not None:
        existing = col.find_one(
            {"tenant_id": tenant_id, "provider": provider, "slot_start": slot_key},
            {"_id": 0, "username": 1},
        )
        if existing:
            if existing.get("username") == username:
                return slot_key
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This slot is full. Please choose another available slot.",
            )
        try:
            col.insert_one(doc)
        except DuplicateKeyError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This slot is full. Please choose another available slot.",
            )
        return slot_key

    mem = _mem_locks(db)
    for row in mem:
        if row.get("tenant_id") == tenant_id and row.get("provider") == provider and row.get("slot_start") == slot_key:
            if row.get("username") == username:
                return slot_key
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This slot is full. Please choose another available slot.",
            )
    mem.append(doc)
    return slot_key


def _resolve_provider_connection(
    db: Any,
    tenant_id: str,
    conferencing_provider: Optional[str] = None,
    meeting_link: str = "",
    meeting_links: Optional[List[str]] = None,
    auto_create_room: bool = False,
    *,
    allow_auto_fallback: bool = False,
) -> Tuple[str, str, List[str], bool]:
    org_settings = get_org_exam_settings(db, tenant_id)
    provider = (conferencing_provider or org_settings.get("conferencing_provider") or "web_portal").strip()
    if provider not in ALL_MODES:
        provider = "web_portal"

    parsed_links = parse_meeting_links_input(meeting_link, meeting_links)
    link = parsed_links[0] if parsed_links else ""
    effective_auto_create = False
    if provider == "web_portal":
        return "web_portal", "", [], False

    if link:
        return provider, link, parsed_links, False

    can_auto = (
        (provider == "zoom" and is_zoom_oauth_configured())
        or (provider == "google_meet" and is_google_meet_api_configured())
        or (provider == "teams" and is_teams_api_configured())
    )
    if auto_create_room or (allow_auto_fallback and can_auto and not (org_settings.get({"zoom": "zoom_meeting_link", "google_meet": "google_meet_link", "teams": "teams_meeting_link"}.get(provider, "")) or "").strip()):
        return provider, "", [], True

    link_key = {
        "zoom": "zoom_meeting_link",
        "google_meet": "google_meet_link",
        "teams": "teams_meeting_link",
    }.get(provider, "")
    link = (org_settings.get(link_key) or "").strip() if link_key else ""
    if not link:
        if allow_auto_fallback and can_auto:
            return provider, "", [], True
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Please provide a {provider.replace('_', ' ').title()} link, configure Platform Auto-Create, or save a permanent link in Company Settings.",
        )
    parsed_links = parse_meeting_links_input(link)
    return provider, link, parsed_links, effective_auto_create


def get_configured_student_modes(db: Any, tenant_id: str) -> List[Dict[str, Any]]:
    """Return exam modes available for student selection based on organization & platform config."""
    org_settings = get_org_exam_settings(db, tenant_id)
    tt = normalize_org_timetable(org_settings.get("org_timetable"))
    gap = int(tt.get("slot_gap_minutes", 5))

    portal_slot_min = min(60, int(tt.get("portal_max_duration_minutes", 60)))
    modes: List[Dict[str, Any]] = [
        {
            "id": "web_portal",
            "label": "Chrome (Web Portal)",
            "exclusive": False,
            "unlimited": True,
            "slot_minutes": portal_slot_min,
            "max_duration_minutes": portal_slot_min,
            "gap_minutes": 0,
        }
    ]
    if (org_settings.get("zoom_meeting_link") or "").strip() or is_zoom_oauth_configured():
        modes.append(
            {
                "id": "zoom",
                "label": "Zoom Meeting",
                "exclusive": True,
                "unlimited": False,
                "slot_minutes": EXCLUSIVE_SLOT_DURATION_MINUTES["zoom"],
                "meeting_limit_minutes": 35,
                "gap_minutes": gap,
            }
        )
    if (org_settings.get("google_meet_link") or "").strip() or is_google_meet_api_configured():
        modes.append(
            {
                "id": "google_meet",
                "label": "Google Meet",
                "exclusive": True,
                "unlimited": False,
                "slot_minutes": EXCLUSIVE_SLOT_DURATION_MINUTES["google_meet"],
                "meeting_limit_minutes": 55,
                "gap_minutes": gap,
            }
        )
    if is_teams_api_configured():
        modes.append(
            {
                "id": "teams",
                "label": "Microsoft Teams",
                "exclusive": False,
                "unlimited": True,
                "slot_minutes": portal_slot_min,
                "max_duration_minutes": portal_slot_min,
                "gap_minutes": 0,
            }
        )
    return modes


def _collect_exclusive_busy_intervals(
    db: Any,
    tenant_id: str,
    provider: str,
    *,
    exclude_username: Optional[str] = None,
) -> List[Tuple[datetime, datetime, str]]:
    """Collect all active/reserved (start_utc, end_utc, owner) intervals for Zoom or Google Meet."""
    intervals: List[Tuple[datetime, datetime, str]] = []
    if db is None:
        return intervals

    for row in db.timetables.find({"tenant_id": tenant_id}, {"_id": 0}):
        tid = str(row.get("target_id") or "").strip()
        if not tid or tid == "global" or tid.startswith("grp_"):
            continue
        if exclude_username and tid == exclude_username:
            continue
        if str(row.get("conferencing_provider") or "").strip() != provider:
            continue
        if not row.get("is_active", True):
            continue
        if str(row.get("slot_status") or "active").strip().lower() in ("consumed", "missed", "cancelled"):
            continue
        s_dt = _safe_dt(row.get("start_time"))
        e_dt = _safe_dt(row.get("end_time"))
        if s_dt and e_dt and e_dt > s_dt:
            intervals.append((s_dt, e_dt, tid))

    for lk in _find_locks(db, tenant_id, provider):
        owner = str(lk.get("username") or "").strip()
        if exclude_username and owner == exclude_username:
            continue
        s_dt = _safe_dt(lk.get("slot_start"))
        e_dt = _safe_dt(lk.get("slot_end"))
        if s_dt and e_dt and e_dt > s_dt:
            intervals.append((s_dt, e_dt, owner))

    return intervals


def _has_overlap(intervals: List[Tuple[datetime, datetime, str]], start_dt: datetime, end_dt: datetime) -> bool:
    for b_start, b_end, _ in intervals:
        if b_start < end_dt and b_end > start_dt:
            return True
    return False


def _parse_hhmm(raw: str) -> Tuple[int, int]:
    h_s, m_s = raw.split(":", 1)
    return int(h_s), int(m_s)


def _format_local_12h(dt_local: datetime) -> str:
    return dt_local.strftime("%I:%M %p").lstrip("0") or dt_local.strftime("%I:%M %p")


def get_available_slots_for_date(
    db: Any,
    tenant_id: str,
    provider: str,
    target_date_str: str,
    *,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Return fixed grid slots (Zoom/Meet) or window bounds (Chrome/Teams) for a local IST date."""
    org_settings = get_org_exam_settings(db, tenant_id)
    tt = normalize_org_timetable(org_settings.get("org_timetable"))
    tz = _get_tz(tt["timezone"])
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_local = now.astimezone(tz)
    today_local = now_local.date()
    adv_days = int(tt["advance_booking_days"])
    max_date = today_local + timedelta(days=adv_days)

    try:
        target_date = date.fromisoformat((target_date_str or "").strip())
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid date format. Use YYYY-MM-DD.")

    clean_provider = (provider or "web_portal").strip()
    configured_ids = {m["id"] for m in get_configured_student_modes(db, tenant_id)}
    if clean_provider not in configured_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Exam mode '{clean_provider}' is not configured for this organization.",
        )

    in_date_range = today_local <= target_date <= max_date
    is_working_day = target_date.weekday() in set(tt["working_days"])

    open_h, open_m = _parse_hhmm(tt["start_time"])
    close_h, close_m = _parse_hhmm(tt["end_time"])
    open_local = datetime(target_date.year, target_date.month, target_date.day, open_h, open_m, tzinfo=tz)
    close_local = datetime(target_date.year, target_date.month, target_date.day, close_h, close_m, tzinfo=tz)

    base_meta: Dict[str, Any] = {
        "date": target_date.isoformat(),
        "day_name": DAY_NAMES_SHORT[target_date.weekday()],
        "timezone": tt["timezone"],
        "min_date": today_local.isoformat(),
        "max_date": max_date.isoformat(),
        "working_days": tt["working_days"],
        "in_date_range": in_date_range,
        "is_working_day": is_working_day,
        "window_start": tt["start_time"],
        "window_end": tt["end_time"],
        "window_start_label": _format_local_12h(open_local),
        "window_end_label": _format_local_12h(close_local),
        "provider": clean_provider,
    }

    if not in_date_range or not is_working_day:
        reason = (
            f"Bookings are only allowed from {today_local.isoformat()} to {max_date.isoformat()}."
            if not in_date_range
            else f"{DAY_NAMES_SHORT[target_date.weekday()]} is not a working day in organization timetable."
        )
        return {
            **base_meta,
            "unlimited": clean_provider in UNLIMITED_CONCURRENT_MODES,
            "slots": [],
            "message": reason,
        }

    is_unlimited = clean_provider in UNLIMITED_CONCURRENT_MODES
    slot_minutes = (
        min(60, int(tt.get("portal_max_duration_minutes") or 60))
        if is_unlimited
        else EXCLUSIVE_SLOT_DURATION_MINUTES[clean_provider]
    )
    gap_minutes = 0 if is_unlimited else int(tt["slot_gap_minutes"])
    busy = [] if is_unlimited else _collect_exclusive_busy_intervals(db, tenant_id, clean_provider)

    slots: List[Dict[str, Any]] = []
    cursor = open_local
    while cursor + timedelta(minutes=slot_minutes) <= close_local:
        slot_end_local = cursor + timedelta(minutes=slot_minutes)
        slot_start_utc = cursor.astimezone(timezone.utc)
        slot_end_utc = slot_end_local.astimezone(timezone.utc)
        is_past = slot_start_utc < (now - timedelta(minutes=2))
        is_full = False if is_unlimited else _has_overlap(busy, slot_start_utc, slot_end_utc)
        slots.append(
            {
                "slot_key": slot_start_utc.isoformat(),
                "date": target_date.isoformat(),
                "start_time": slot_start_utc.isoformat(),
                "end_time": slot_end_utc.isoformat(),
                "start_label": _format_local_12h(cursor),
                "end_label": _format_local_12h(slot_end_local),
                "duration_minutes": slot_minutes,
                "is_full": is_full,
                "is_past": is_past,
                "available": (not is_full) and (not is_past),
            }
        )
        cursor = slot_end_local + timedelta(minutes=gap_minutes)

    return {
        **base_meta,
        "unlimited": is_unlimited,
        "slot_minutes": slot_minutes,
        "gap_minutes": gap_minutes,
        "max_duration_minutes": slot_minutes,
        "slots": slots,
        "message": (
            "Unlimited concurrent interviews per 1-hour slot within company timetable hours."
            if is_unlimited
            else ""
        ),
    }


def book_student_timetable_slot(
    db: Any,
    tenant_id: str,
    student_doc: Dict[str, Any],
    *,
    conferencing_provider: str,
    start_time: str,
    end_time: str,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Validate and atomically book a student's chosen timetable slot inside org timetable rules."""
    username = str(student_doc.get("username") or "").strip()
    if not username:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid student record.")

    org_settings = get_org_exam_settings(db, tenant_id)
    if org_settings.get("schedule_selection_mode") != "student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Self-scheduling is disabled. Schedules are assigned by your administrator.",
        )

    existing_stu = db.timetables.find_one({"tenant_id": tenant_id, "target_id": username}, {"_id": 0})
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if existing_stu:
        ex_status = str(existing_stu.get("slot_status") or "active").strip().lower()
        ex_by = str(existing_stu.get("booked_by") or "admin").strip().lower()
        ex_end = _safe_dt(existing_stu.get("end_time"))
        if ex_by == "admin" and existing_stu.get("is_active", True) and ex_end and now <= ex_end:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Your schedule was assigned by your administrator and cannot be changed.",
            )
        if ex_status == "missed" or (
            ex_by == "student" and ex_status == "active" and ex_end is not None and now > ex_end
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your previous scheduled slot was missed. Please contact your company/organization.",
            )
        if ex_status == "active" and ex_end is not None and now <= ex_end:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You already have an active scheduled slot. Contact your administrator to reschedule.",
            )

    clean_provider = (conferencing_provider or "web_portal").strip()
    configured_ids = {m["id"] for m in get_configured_student_modes(db, tenant_id)}
    if clean_provider not in configured_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Selected exam mode '{clean_provider}' is not configured for your organization.",
        )

    start_dt = _parse_iso_utc(start_time, "start_time")
    end_dt = _parse_iso_utc(end_time, "end_time")
    if end_dt <= start_dt:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="End time must be after start time.")
    if start_dt < now - timedelta(minutes=2):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Start date & time cannot be in the past.")

    tt = normalize_org_timetable(org_settings.get("org_timetable"))
    tz = _get_tz(tt["timezone"])
    start_local = start_dt.astimezone(tz)
    end_local = end_dt.astimezone(tz)
    if start_local.date() != end_local.date():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Interview slot start and end must fall on the same date within company timetable hours.",
        )

    avail_info = get_available_slots_for_date(db, tenant_id, clean_provider, start_local.date().isoformat(), now_utc=now)
    if not avail_info.get("in_date_range") or not avail_info.get("is_working_day"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=avail_info.get("message") or "Selected date is outside the company timetable.",
        )

    open_h, open_m = _parse_hhmm(tt["start_time"])
    close_h, close_m = _parse_hhmm(tt["end_time"])
    open_local = datetime(start_local.year, start_local.month, start_local.day, open_h, open_m, tzinfo=tz)
    close_local = datetime(start_local.year, start_local.month, start_local.day, close_h, close_m, tzinfo=tz)
    if start_local < open_local or end_local > close_local:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Selected time must be between {avail_info['window_start_label']} and {avail_info['window_end_label']} ({tt['timezone']}).",
        )

    locked_keys: List[str] = []
    if clean_provider in EXCLUSIVE_SLOT_DURATION_MINUTES:
        matched_slot = None
        for sl in avail_info.get("slots") or []:
            if sl["start_time"] == start_dt.isoformat() and sl["end_time"] == end_dt.isoformat():
                matched_slot = sl
                break
        if matched_slot is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please choose one of the listed fixed interview slots.",
            )
        if matched_slot["is_past"]:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected slot has already passed.")
        if matched_slot["is_full"]:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This slot is full. Please choose another available slot.",
            )
        busy = _collect_exclusive_busy_intervals(db, tenant_id, clean_provider, exclude_username=username)
        if _has_overlap(busy, start_dt, end_dt):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This slot is full. Please choose another available slot.",
            )
        release_slot_locks_for_target(db, tenant_id, username)
        locked_keys.append(
            _claim_slot_lock(
                db,
                tenant_id=tenant_id,
                provider=clean_provider,
                slot_start_utc=start_dt,
                slot_end_utc=end_dt,
                username=username,
                source="student",
            )
        )
    else:
        dur_min = (end_dt - start_dt).total_seconds() / 60.0
        max_dur = min(60, int(tt.get("portal_max_duration_minutes") or 60))
        if dur_min < 15:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Slot duration must be at least 15 minutes.")
        if dur_min > max_dur:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Maximum allowed duration per slot is {max_dur} minutes (1 hour).",
            )
        release_slot_locks_for_target(db, tenant_id, username)

    provider, link, parsed_links, effective_auto = _resolve_provider_connection(
        db,
        tenant_id,
        clean_provider,
        allow_auto_fallback=True,
    )

    topics: List[str] = []
    if student_doc.get("group_id"):
        grp = db.batches.find_one({"tenant_id": tenant_id, "group_id": student_doc["group_id"]}, {"_id": 0, "topics": 1})
        if grp and isinstance(grp.get("topics"), list):
            topics = [str(t).strip() for t in grp["topics"] if str(t).strip()]

    now_iso = now.isoformat()
    reminder_required = bool((start_dt - now) > timedelta(days=3))
    reminder_send_at = (start_dt - timedelta(days=3)).isoformat() if reminder_required else ""
    doc = {
        "tenant_id": tenant_id,
        "target_id": username,
        "start_time": start_dt.isoformat(),
        "end_time": end_dt.isoformat(),
        "topics": topics,
        "is_active": True,
        "conferencing_provider": provider,
        "meeting_link": link,
        "meeting_links": [] if effective_auto else parsed_links,
        "meeting_id": "",
        "zoom_passcode": "",
        "zoom_host_url": "",
        "auto_create_room": effective_auto,
        "booked_by": "student",
        "slot_status": "active",
        "locked_slot_keys": locked_keys,
        "overflow_reserved": False,
        "reminder_required": reminder_required,
        "reminder_send_at": reminder_send_at,
        "reminder_sent": False,
        "reminder_sent_at": "",
        "updated_at": now_iso,
    }
    db.timetables.update_one(
        {"tenant_id": tenant_id, "target_id": username},
        {"$set": doc, "$setOnInsert": {"created_at": now_iso}},
        upsert=True,
    )
    return doc


def check_and_reserve_late_join(
    db: Any,
    tenant_id: str,
    student_doc: Dict[str, Any],
    sched_info: Dict[str, Any],
    *,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Enforce 10-minute late-join protection for exclusive Zoom/Meet student-booked slots:
    - If now <= start + 10 min (or already extended/reusable live session), allow normally.
    - If now > start + 10 min and next grid slot is booked, block + mark missed + flag email notice.
    - If now > start + 10 min and next grid slot is empty, reserve next slot to prevent clash.
    """
    schedule = (sched_info or {}).get("schedule") or {}
    username = str(student_doc.get("username") or "").strip()
    provider = str(schedule.get("conferencing_provider") or "web_portal").strip()
    booked_by = str(schedule.get("booked_by") or "admin").strip().lower()

    if booked_by != "student" or provider not in EXCLUSIVE_SLOT_DURATION_MINUTES:
        return {"allowed": True, "overflow_reserved": False, "schedule": schedule}
    if schedule.get("overflow_reserved"):
        return {"allowed": True, "overflow_reserved": True, "schedule": schedule}

    # If the student already has an active live session for this attempt, let them re-open/resume it.
    live_col = getattr(db, "live_exams", None)
    if live_col is not None:
        active_live = live_col.find_one({"tenant_id": tenant_id, "username": username, "is_live": True}, {"_id": 0, "session_id": 1})
        if active_live:
            return {"allowed": True, "overflow_reserved": False, "schedule": schedule}

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start_dt = _safe_dt(schedule.get("start_time"))
    end_dt = _safe_dt(schedule.get("end_time"))
    if not start_dt or not end_dt:
        return {"allowed": True, "overflow_reserved": False, "schedule": schedule}

    if now <= start_dt + timedelta(minutes=10):
        return {"allowed": True, "overflow_reserved": False, "schedule": schedule}

    org_settings = get_org_exam_settings(db, tenant_id)
    tt = normalize_org_timetable(org_settings.get("org_timetable"))
    gap_min = int(tt.get("slot_gap_minutes", 5))
    slot_len = EXCLUSIVE_SLOT_DURATION_MINUTES[provider]
    next_start = end_dt + timedelta(minutes=gap_min)
    next_end = next_start + timedelta(minutes=slot_len)

    def _deny_conflict() -> Dict[str, Any]:
        now_iso = now.isoformat()
        db.timetables.update_one(
            {"tenant_id": tenant_id, "target_id": username},
            {"$set": {"slot_status": "missed", "updated_at": now_iso}},
        )
        release_slot_locks_for_target(db, tenant_id, username)
        return {
            "allowed": False,
            "notify_late_conflict": True,
            "next_slot_start": next_start.isoformat(),
            "message": (
                "We have another interview scheduled in the upcoming slot and your 10-minute start window has passed. "
                "Please contact your company/organization to reschedule."
            ),
        }

    busy = _collect_exclusive_busy_intervals(db, tenant_id, provider, exclude_username=username)
    if _has_overlap(busy, next_start, next_end):
        return _deny_conflict()

    try:
        lock_key = _claim_slot_lock(
            db,
            tenant_id=tenant_id,
            provider=provider,
            slot_start_utc=next_start,
            slot_end_utc=next_end,
            username=username,
            source="student_overflow",
        )
    except HTTPException:
        return _deny_conflict()

    existing_keys = list(schedule.get("locked_slot_keys") or [])
    if lock_key not in existing_keys:
        existing_keys.append(lock_key)
    now_iso = now.isoformat()
    db.timetables.update_one(
        {"tenant_id": tenant_id, "target_id": username},
        {
            "$set": {
                "end_time": next_end.isoformat(),
                "overflow_reserved": True,
                "locked_slot_keys": existing_keys,
                "updated_at": now_iso,
            }
        },
    )
    updated_sched = {
        **schedule,
        "end_time": next_end.isoformat(),
        "overflow_reserved": True,
        "locked_slot_keys": existing_keys,
        "updated_at": now_iso,
    }
    return {"allowed": True, "overflow_reserved": True, "schedule": updated_sched}


def consume_student_slot_on_attempt_end(
    db: Any,
    tenant_id: str,
    username: str,
    *,
    session_id: str = "",
) -> None:
    """Mark a student's active slot consumed and release future exclusive locks after an attempt."""
    if not username or db is None:
        return
    release_slot_locks_for_target(db, tenant_id, username)
    tt_col = getattr(db, "timetables", None)
    if tt_col is None:
        return
    row = tt_col.find_one({"tenant_id": tenant_id, "target_id": username}, {"_id": 0})
    if not row:
        return
    org_settings = get_org_exam_settings(db, tenant_id)
    if str(row.get("booked_by") or "").strip().lower() == "student" or org_settings.get("schedule_selection_mode") == "student":
        tt_col.update_one(
            {"tenant_id": tenant_id, "target_id": username},
            {
                "$set": {
                    "slot_status": "consumed",
                    "consumed_by_session_id": session_id,
                    "locked_slot_keys": [],
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            },
        )


def restore_student_slot_on_refund(
    db: Any,
    tenant_id: str,
    username: str,
    *,
    session_id: str = "",
) -> None:
    """Restore a student-booked slot if their attempt was refunded due to a pre-exam bot crash."""
    if not username or db is None:
        return
    tt_col = getattr(db, "timetables", None)
    if tt_col is None:
        return
    row = tt_col.find_one({"tenant_id": tenant_id, "target_id": username}, {"_id": 0})
    if not row:
        return
    if str(row.get("slot_status") or "").lower() != "consumed":
        return
    if session_id and row.get("consumed_by_session_id") not in (None, "", session_id):
        return
    end_dt = _safe_dt(row.get("end_time"))
    if end_dt is None or datetime.now(timezone.utc) > end_dt:
        return
    provider = str(row.get("conferencing_provider") or "web_portal").strip()
    reclaimed_keys: List[str] = []
    if provider in EXCLUSIVE_SLOT_DURATION_MINUTES:
        s_dt = _safe_dt(row.get("start_time"))
        if s_dt:
            try:
                reclaimed_keys.append(
                    _claim_slot_lock(
                        db,
                        tenant_id=tenant_id,
                        provider=provider,
                        slot_start_utc=s_dt,
                        slot_end_utc=end_dt,
                        username=username,
                        source=str(row.get("booked_by") or "student"),
                    )
                )
            except HTTPException:
                return
    tt_col.update_one(
        {"tenant_id": tenant_id, "target_id": username},
        {
            "$set": {
                "slot_status": "active",
                "consumed_by_session_id": "",
                "locked_slot_keys": reclaimed_keys,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        },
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
    meeting_links: Optional[List[str]] = None,
    meeting_id: str = "",
    zoom_passcode: str = "",
    zoom_host_url: str = "",
    auto_create_room: bool = False,
) -> Dict[str, Any]:
    """Validate and save an admin-assigned schedule in MongoDB for a student, group, or global target."""
    start_dt = _parse_iso_utc(start_time, "start_time")
    end_dt = _parse_iso_utc(end_time, "end_time")
    now_utc = datetime.now(timezone.utc)

    # Allow 2-minute tolerance for clock skew / submission latency, and allow editing already-started active schedules
    existing_sched = db.timetables.find_one({"tenant_id": tenant_id, "target_id": target_id}, {"_id": 0, "start_time": 1})
    existing_start_dt = _parse_iso_utc(existing_sched["start_time"], "existing_start_time") if existing_sched and existing_sched.get("start_time") else None
    keeping_started_window = bool(existing_start_dt is not None and start_dt >= existing_start_dt)
    if not keeping_started_window and start_dt < now_utc - timedelta(minutes=2):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start date & time cannot be in the past.",
        )
    if end_dt <= start_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="End date & time must be after start date & time.",
        )

    provider, link, parsed_links, effective_auto_create = _resolve_provider_connection(
        db,
        tenant_id,
        conferencing_provider,
        meeting_link,
        meeting_links,
        auto_create_room,
    )

    is_individual_student = target_id != "global" and not target_id.startswith("grp_")
    locked_keys: List[str] = []
    if is_individual_student:
        release_slot_locks_for_target(db, tenant_id, target_id)
        if is_active and provider in EXCLUSIVE_SLOT_DURATION_MINUTES:
            locked_keys.append(
                _claim_slot_lock(
                    db,
                    tenant_id=tenant_id,
                    provider=provider,
                    slot_start_utc=start_dt,
                    slot_end_utc=end_dt,
                    username=target_id,
                    source="admin",
                )
            )

    now_iso = now_utc.isoformat()
    is_individual_target = bool(target_id and target_id != "global" and not target_id.startswith("grp_"))
    rem_req = bool(is_active and is_individual_target and (start_dt - now_utc) > timedelta(days=3))
    rem_at = (start_dt - timedelta(days=3)).isoformat() if rem_req else ""
    doc = {
        "tenant_id": tenant_id,
        "target_id": target_id,
        "start_time": start_dt.isoformat(),
        "end_time": end_dt.isoformat(),
        "topics": [t.strip() for t in topics if t.strip()],
        "is_active": is_active,
        "conferencing_provider": provider,
        "meeting_link": link,
        "meeting_links": [] if effective_auto_create else parsed_links,
        "meeting_id": "" if effective_auto_create else (meeting_id or "").strip(),
        "zoom_passcode": "" if effective_auto_create else (zoom_passcode or "").strip(),
        "zoom_host_url": "" if effective_auto_create else (zoom_host_url or "").strip(),
        "auto_create_room": effective_auto_create,
        "booked_by": "admin",
        "slot_status": "active",
        "locked_slot_keys": locked_keys,
        "overflow_reserved": False,
        "reminder_required": rem_req,
        "reminder_send_at": rem_at,
        "reminder_sent": False,
        "reminder_sent_at": "",
        "updated_at": now_iso,
    }
    db.timetables.update_one(
        {"tenant_id": tenant_id, "target_id": target_id},
        {"$set": doc, "$setOnInsert": {"created_at": now_iso}},
        upsert=True,
    )
    # If target_id is a group, update last_scheduled_at on db.batches and clear stale member overrides
    batch_res = db.batches.update_one(
        {"tenant_id": tenant_id, "group_id": target_id},
        {"$set": {"last_scheduled_at": now_iso, "updated_at": now_iso}},
    )
    is_group_target = bool(getattr(batch_res, "matched_count", 0)) or target_id.startswith("grp_")
    if is_group_target and bool(is_active):
        members = list(
            db.users.find(
                {"tenant_id": tenant_id, "group_id": target_id, "role": "student"},
                {"_id": 0, "username": 1},
            )
        )
        member_usernames = [str(m.get("username") or "").strip() for m in members if m and m.get("username")]
        for uname in member_usernames:
            release_slot_locks_for_target(db, tenant_id, uname)
        if member_usernames:
            if hasattr(db.timetables, "delete_many"):
                db.timetables.delete_many({"tenant_id": tenant_id, "target_id": {"$in": member_usernames}})
            elif hasattr(db.timetables, "delete_one"):
                for uname in member_usernames:
                    db.timetables.delete_one({"tenant_id": tenant_id, "target_id": uname})
            else:
                for uname in member_usernames:
                    db.timetables.update_one(
                        {"tenant_id": tenant_id, "target_id": uname},
                        {"$set": {"is_active": False}},
                    )
    return doc


def delete_timetable(db: Any, tenant_id: str, target_id: str) -> bool:
    """Delete a student, group, or global timetable entry and release any exclusive slot locks."""
    release_slot_locks_for_target(db, tenant_id, target_id)
    res = db.timetables.delete_one({"tenant_id": tenant_id, "target_id": target_id})
    return res.deleted_count > 0


def resolve_student_timetable(
    db: Any,
    tenant_id: str,
    student_doc: Dict[str, Any],
    *,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Resolve effective schedule for a student:
    - In 'admin' mode: Student Override -> Group Schedule -> Org Global Schedule.
    - In 'student' mode: Student's booked slot or Admin individual override only.
    """
    username = student_doc.get("username")
    group_id = student_doc.get("group_id")
    org_settings = get_org_exam_settings(db, tenant_id)
    selection_mode = str(org_settings.get("schedule_selection_mode") or "admin").strip().lower()
    now_utc = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

    def _is_active_not_expired(doc: Optional[Dict[str, Any]]) -> bool:
        if not doc or not doc.get("is_active", True):
            return False
        if str(doc.get("slot_status") or "active").strip().lower() in ("consumed", "missed", "cancelled"):
            return False
        end_dt = _safe_dt(doc.get("end_time"))
        return bool(end_dt and now_utc <= end_dt)

    stu_sched = db.timetables.find_one({"tenant_id": tenant_id, "target_id": username}, {"_id": 0}) if username else None

    if selection_mode == "student":
        if not stu_sched:
            return {
                "has_schedule": False,
                "can_take_exam": False,
                "source": None,
                "slot_state": "no_timetable",
                "schedule_selection_mode": "student",
                "schedule": None,
                "message": "No timetable is selected, please select the timetable.",
            }

        slot_status = str(stu_sched.get("slot_status") or "active").strip().lower()
        booked_by = str(stu_sched.get("booked_by") or "admin").strip().lower()

        if slot_status == "consumed":
            return {
                "has_schedule": False,
                "can_take_exam": False,
                "source": "student",
                "slot_state": "no_timetable",
                "schedule_selection_mode": "student",
                "schedule": None,
                "message": "Please select the timetable according to your availability for the next attempt.",
            }
        if slot_status == "missed":
            return {
                "has_schedule": True,
                "can_take_exam": False,
                "source": "student",
                "slot_state": "missed",
                "booked_by": booked_by,
                "schedule_selection_mode": "student",
                "schedule": stu_sched,
                "message": "Your scheduled interview slot was missed. Please contact your company/organization.",
            }
        if not stu_sched.get("is_active", True):
            return {
                "has_schedule": True,
                "can_take_exam": False,
                "source": "student",
                "slot_state": "inactive",
                "booked_by": booked_by,
                "schedule_selection_mode": "student",
                "schedule": stu_sched,
                "message": "Exam schedule is currently inactive.",
            }

        start_dt = _parse_iso_utc(stu_sched["start_time"], "start_time")
        end_dt = _parse_iso_utc(stu_sched["end_time"], "end_time")
        if now_utc < start_dt:
            return {
                "has_schedule": True,
                "can_take_exam": False,
                "source": "student",
                "slot_state": "upcoming",
                "booked_by": booked_by,
                "schedule_selection_mode": "student",
                "schedule": stu_sched,
                "message": "Exam window has not started yet.",
            }
        if now_utc > end_dt:
            if booked_by == "student":
                return {
                    "has_schedule": True,
                    "can_take_exam": False,
                    "source": "student",
                    "slot_state": "missed",
                    "booked_by": "student",
                    "schedule_selection_mode": "student",
                    "schedule": stu_sched,
                    "message": "Your scheduled interview slot was missed. Please contact your company/organization.",
                }
            return {
                "has_schedule": True,
                "can_take_exam": False,
                "source": "student",
                "slot_state": "ended",
                "booked_by": booked_by,
                "schedule_selection_mode": "student",
                "schedule": stu_sched,
                "message": "Exam window has ended.",
            }

        return {
            "has_schedule": True,
            "can_take_exam": True,
            "source": "student",
            "slot_state": "active",
            "booked_by": booked_by,
            "schedule_selection_mode": "student",
            "schedule": stu_sched,
            "message": "Exam window is active.",
        }

    # Classic 'admin' schedule selection mode
    schedule = None
    source: Optional[str] = None
    grp_sched = db.timetables.find_one({"tenant_id": tenant_id, "target_id": group_id}, {"_id": 0}) if group_id else None
    glb_sched = db.timetables.find_one({"tenant_id": tenant_id, "target_id": "global"}, {"_id": 0})

    if stu_sched:
        stu_end_dt = _safe_dt(stu_sched.get("end_time"))
        stu_expired_or_inactive = (
            (not stu_sched.get("is_active", True))
            or str(stu_sched.get("slot_status") or "active").lower() in ("consumed", "missed", "cancelled")
            or (stu_end_dt is not None and now_utc > stu_end_dt)
        )
        stu_ts = _safe_dt(stu_sched.get("updated_at") or stu_sched.get("created_at"))
        grp_ts = _safe_dt(grp_sched.get("updated_at") or grp_sched.get("created_at")) if grp_sched else None

        if _is_active_not_expired(grp_sched) and (
            stu_expired_or_inactive or (grp_ts is not None and stu_ts is not None and grp_ts > stu_ts)
        ):
            schedule = grp_sched
            source = "group"
        elif stu_expired_or_inactive and _is_active_not_expired(glb_sched):
            schedule = glb_sched
            source = "global"
        else:
            schedule = stu_sched
            source = "student"
    elif grp_sched:
        schedule = grp_sched
        source = "group"
    elif glb_sched:
        schedule = glb_sched
        source = "global"

    if not schedule:
        return {
            "has_schedule": False,
            "can_take_exam": False,
            "source": None,
            "slot_state": "no_timetable",
            "schedule_selection_mode": "admin",
            "schedule": None,
            "message": "No exam schedule assigned yet.",
        }

    if not schedule.get("is_active", True):
        return {
            "has_schedule": True,
            "can_take_exam": False,
            "source": source,
            "slot_state": "inactive",
            "schedule_selection_mode": "admin",
            "schedule": schedule,
            "message": "Exam schedule is currently inactive.",
        }

    start_dt = _parse_iso_utc(schedule["start_time"], "start_time")
    end_dt = _parse_iso_utc(schedule["end_time"], "end_time")

    if now_utc < start_dt:
        return {
            "has_schedule": True,
            "can_take_exam": False,
            "source": source,
            "slot_state": "upcoming",
            "schedule_selection_mode": "admin",
            "schedule": schedule,
            "message": "Exam window has not started yet.",
        }
    if now_utc > end_dt:
        return {
            "has_schedule": True,
            "can_take_exam": False,
            "source": source,
            "slot_state": "ended",
            "schedule_selection_mode": "admin",
            "schedule": schedule,
            "message": "Exam window has ended.",
        }

    return {
        "has_schedule": True,
        "can_take_exam": True,
        "source": source,
        "slot_state": "active",
        "schedule_selection_mode": "admin",
        "schedule": schedule,
        "message": "Exam window is active.",
    }
