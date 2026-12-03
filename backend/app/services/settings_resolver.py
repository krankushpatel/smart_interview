"""Effective settings resolver: Organization Defaults -> Group Override -> Student Override."""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.services.question_service import normalize_difficulty_counts


DEFAULT_ORG_EXAM_SETTINGS: Dict[str, Any] = {
    "conferencing_provider": "web_portal",
    "zoom_meeting_link": "",
    "google_meet_link": "",
    "teams_meeting_link": "",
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
    saved = db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0}) or {}
    merged = {**DEFAULT_ORG_EXAM_SETTINGS, **saved}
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
        if isinstance(student_doc.get("total_questions"), int) and student_doc["total_questions"] >= 1:
            effective["total_questions"] = int(student_doc["total_questions"])
            effective["has_student_question_override"] = True
        if isinstance(student_doc.get("difficulty_counts"), dict):
            effective["difficulty_counts"] = normalize_difficulty_counts(student_doc["difficulty_counts"])
            effective["has_student_question_override"] = True

    return effective
