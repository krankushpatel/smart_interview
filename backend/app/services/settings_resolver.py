"""Effective settings resolver: Organization Defaults -> Group Override -> Student Override."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.services.question_service import normalize_difficulty_counts

_TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

DEFAULT_ORG_TIMETABLE: Dict[str, Any] = {
    "timezone": "Asia/Kolkata",
    "working_days": [0, 1, 2, 3, 4, 5],  # Monday-Saturday (0=Mon .. 6=Sun)
    "start_time": "09:00",
    "end_time": "18:00",
    "advance_booking_days": 15,
    "portal_max_duration_minutes": 180,
    "slot_gap_minutes": 5,
}


def _hhmm_to_minutes(raw: Any, fallback_min: int) -> int:
    txt = str(raw or "").strip()
    m = _TIME_HHMM_RE.match(txt)
    if not m:
        return fallback_min
    return int(m.group(1)) * 60 + int(m.group(2))


def normalize_org_timetable(raw: Any) -> Dict[str, Any]:
    """Normalize organization office/college timetable configuration with safe defaults."""
    src = raw if isinstance(raw, dict) else {}
    raw_days = src.get("working_days")
    days: List[int] = []
    if isinstance(raw_days, list):
        seen = set()
        for d in raw_days:
            try:
                di = int(d)
            except (TypeError, ValueError):
                continue
            if 0 <= di <= 6 and di not in seen:
                seen.add(di)
                days.append(di)
    if not days:
        days = list(DEFAULT_ORG_TIMETABLE["working_days"])
    days.sort()

    start_str = str(src.get("start_time") or DEFAULT_ORG_TIMETABLE["start_time"]).strip()
    end_str = str(src.get("end_time") or DEFAULT_ORG_TIMETABLE["end_time"]).strip()
    start_min = _hhmm_to_minutes(start_str, 9 * 60)
    end_min = _hhmm_to_minutes(end_str, 18 * 60)
    if not _TIME_HHMM_RE.match(start_str):
        start_str = DEFAULT_ORG_TIMETABLE["start_time"]
    if not _TIME_HHMM_RE.match(end_str):
        end_str = DEFAULT_ORG_TIMETABLE["end_time"]
    if end_min <= start_min:
        start_str = DEFAULT_ORG_TIMETABLE["start_time"]
        end_str = DEFAULT_ORG_TIMETABLE["end_time"]

    try:
        adv_days = int(src.get("advance_booking_days") or DEFAULT_ORG_TIMETABLE["advance_booking_days"])
    except (TypeError, ValueError):
        adv_days = DEFAULT_ORG_TIMETABLE["advance_booking_days"]
    adv_days = max(1, min(60, adv_days))

    try:
        portal_max = int(src.get("portal_max_duration_minutes") or DEFAULT_ORG_TIMETABLE["portal_max_duration_minutes"])
    except (TypeError, ValueError):
        portal_max = DEFAULT_ORG_TIMETABLE["portal_max_duration_minutes"]
    portal_max = max(30, min(360, portal_max))

    try:
        gap_min = int(
            src.get("slot_gap_minutes")
            if src.get("slot_gap_minutes") is not None
            else DEFAULT_ORG_TIMETABLE["slot_gap_minutes"]
        )
    except (TypeError, ValueError):
        gap_min = DEFAULT_ORG_TIMETABLE["slot_gap_minutes"]
    gap_min = max(0, min(30, gap_min))

    tz = str(src.get("timezone") or DEFAULT_ORG_TIMETABLE["timezone"]).strip() or "Asia/Kolkata"

    return {
        "timezone": tz,
        "working_days": days,
        "start_time": start_str,
        "end_time": end_str,
        "advance_booking_days": adv_days,
        "portal_max_duration_minutes": portal_max,
        "slot_gap_minutes": gap_min,
    }


DEFAULT_ORG_EXAM_SETTINGS: Dict[str, Any] = {
    "conferencing_provider": "web_portal",
    "zoom_meeting_link": "",
    "google_meet_link": "",
    "teams_meeting_link": "",
    "schedule_selection_mode": "admin",
    "org_timetable": dict(DEFAULT_ORG_TIMETABLE),
    "question_timer_sec": 300,
    "allow_typing": True,
    "max_attempts_default": 3,
    "total_questions": 10,
    "max_warnings": 5,
    "pass_score_threshold": 55,
    "excellent_score_threshold": 70,
    "record_camera": False,
    "record_screen": False,
}


def get_org_exam_settings(db: Any, tenant_id: str) -> Dict[str, Any]:
    """Return Organization-level exam settings merged with platform defaults."""
    ts_col = getattr(db, "tenant_settings", None) if db is not None else None
    saved = (ts_col.find_one({"tenant_id": tenant_id}, {"_id": 0}) or {}) if ts_col is not None else {}
    merged = {**DEFAULT_ORG_EXAM_SETTINGS, **saved}
    mode = str(merged.get("schedule_selection_mode") or "admin").strip().lower()
    merged["schedule_selection_mode"] = "student" if mode == "student" else "admin"
    merged["org_timetable"] = normalize_org_timetable(saved.get("org_timetable") or merged.get("org_timetable"))
    return merged


def resolve_effective_student_settings(
    db: Any,
    tenant_id: str,
    group_id: Optional[str] = None,
    student_doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Resolve effective settings for a student or group context:
    Organization Settings -> Group Settings (only if in that group) -> Student Override.
    """
    org = get_org_exam_settings(db, tenant_id)
    effective: Dict[str, Any] = {
        "allow_typing": bool(org.get("allow_typing", True)),
        "question_timer_sec": int(org.get("question_timer_sec", 300)),
        "total_questions": int(org.get("total_questions", 10)),
        "max_attempts": int(org.get("max_attempts_default", 3)),
        "max_warnings": int(org.get("max_warnings", 5)),
        "record_camera": bool(org.get("record_camera", False)),
        "record_screen": bool(org.get("record_screen", False)),
        "selected_categories": [],
        "difficulty_counts": {"Easy": 0, "Medium": 0, "Hard": 0},
        "has_student_question_override": False,
        "has_student_timer_override": False,
        "source": "organization",
    }

    if group_id:
        group_doc = db.batches.find_one({"tenant_id": tenant_id, "group_id": group_id}, {"_id": 0, "settings": 1})
        g_settings = (group_doc or {}).get("settings")
        if isinstance(g_settings, dict) and g_settings:
            effective["source"] = "group"
            if "allow_typing" in g_settings:
                effective["allow_typing"] = bool(g_settings["allow_typing"])
            if isinstance(g_settings.get("question_timer_sec"), int):
                effective["question_timer_sec"] = g_settings["question_timer_sec"]
            if isinstance(g_settings.get("total_questions"), int):
                effective["total_questions"] = g_settings["total_questions"]
            if isinstance(g_settings.get("max_attempts"), int):
                effective["max_attempts"] = g_settings["max_attempts"]
            if isinstance(g_settings.get("selected_categories"), list):
                effective["selected_categories"] = list(g_settings["selected_categories"])
            if isinstance(g_settings.get("difficulty_counts"), dict):
                effective["difficulty_counts"] = normalize_difficulty_counts(g_settings["difficulty_counts"])

    if student_doc:
        if isinstance(student_doc.get("max_attempts"), int):
            effective["max_attempts"] = student_doc["max_attempts"]
        if isinstance(student_doc.get("question_timer_sec"), int) and 30 <= student_doc["question_timer_sec"] <= 3600:
            effective["question_timer_sec"] = int(student_doc["question_timer_sec"])
            effective["has_student_timer_override"] = True
        if isinstance(student_doc.get("total_questions"), int) and student_doc["total_questions"] >= 1:
            effective["total_questions"] = int(student_doc["total_questions"])
            effective["has_student_question_override"] = True
        if isinstance(student_doc.get("difficulty_counts"), dict):
            effective["difficulty_counts"] = normalize_difficulty_counts(student_doc["difficulty_counts"])
            effective["has_student_question_override"] = True

    return effective
