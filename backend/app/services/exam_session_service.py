"""Modular exam session lifecycle helpers (start, answer submit, end, and live tracking sync)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException, status

from app.realtime.admin_ws_manager import admin_ws_manager
from app.services.settings_resolver import resolve_effective_student_settings
from app.services.timetable_service import resolve_student_timetable


def start_exam_session(
    db: Any,
    tenant_id: str,
    username: str,
    total_questions: int,
    *,
    meeting_url: str = "",
    meeting_id: str = "",
    room_key: str = "",
) -> Dict[str, Any]:
    """Verify eligibility, increment attempts_taken, and register active live_exams + exam_sessions rows."""
    user = db.users.find_one({"tenant_id": tenant_id, "username": username, "role": "student"}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")
    if user.get("is_terminated"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account terminated.")
    if not user.get("face_registered"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Face ID must be registered first.")

    effective = resolve_effective_student_settings(db, tenant_id, group_id=user.get("group_id"), student_doc=user)
    sched = resolve_student_timetable(db, tenant_id, user)
    if not sched.get("can_take_exam"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=sched.get("message") or "Outside scheduled exam window.")

    attempts_taken = int(user.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", user.get("max_attempts", 3)))
    if attempts_taken >= max_attempts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"All exam attempts used ({attempts_taken}/{max_attempts}).",
        )

    now = datetime.now(timezone.utc).isoformat()
    new_attempt = attempts_taken + 1
    session_id = f"sess_{uuid.uuid4().hex[:12]}"

    db.users.update_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"$set": {"attempts_taken": new_attempt, "updated_at": now}},
    )

    session_doc = {
        "tenant_id": tenant_id,
        "username": username,
        "session_id": session_id,
        "attempt_number": new_attempt,
        "total_questions": total_questions,
        "status": "started",
        "meeting_url": meeting_url,
        "meeting_id": meeting_id,
        "room_key": room_key,
        "voice_embedding": user.get("voice_embedding") or [],
        "started_at": now,
    }
    db.exam_sessions.insert_one(session_doc)

    live_doc = {
        "tenant_id": tenant_id,
        "username": username,
        "student_name": user.get("name") or username,
        "session_id": session_id,
        "is_live": True,
        "status": "active",
        "mode": (sched.get("schedule") or {}).get("conferencing_provider", "web_portal"),
        "meeting_url": meeting_url,
        "meeting_id": meeting_id,
        "room_key": room_key,
        "question_index": 1,
        "answered_count": 0,
        "total_questions": max(1, total_questions),
        "warnings": 0,
        "identity_status": "verified",
        "voice_status": "verified" if user.get("voice_registered") else "pending",
        "audio_alert": "",
        "started_at": now,
        "updated_at": now,
    }
    db.live_exams.update_one(
        {"tenant_id": tenant_id, "username": username},
        {
            "$set": live_doc,
            "$unset": {"terminated_at": "", "termination_reason": "", "bot_status": ""},
        },
        upsert=True,
    )

    db.session_logs.insert_one(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": session_id,
            "action": "exam_started",
            "details": f"Started attempt #{new_attempt} with {total_questions} question(s).",
            "timestamp": now,
        }
    )
    admin_ws_manager.schedule_broadcast(db, tenant_id)

    return {
        "session_id": session_id,
        "attempt_number": new_attempt,
        "max_attempts": max_attempts,
        "effective_settings": effective,
    }


def submit_question_answer(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    question_id: int,
    question_text: str,
    question_category: str,
    answer: str,
    answered_count: int,
    next_question_index: int,
) -> Dict[str, Any]:
    """Persist a single question's response to db.submissions and update live_exams progress."""
    session = db.exam_sessions.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0, "attempt_number": 1},
    )
    user = db.users.find_one({"tenant_id": tenant_id, "username": username}, {"_id": 0, "name": 1}) or {}
    now = datetime.now(timezone.utc).isoformat()

    sub_doc = {
        "tenant_id": tenant_id,
        "username": username,
        "student_name": user.get("name") or username,
        "session_id": session_id,
        "attempt_number": (session or {}).get("attempt_number", 1),
        "question_id": question_id,
        "question_text": question_text,
        "question_category": question_category or "General",
        "answer": answer.strip(),
        "decision": "Pending Evaluation",
        "submitted_at": now,
    }
    db.submissions.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id, "question_id": question_id},
        {"$set": sub_doc},
        upsert=True,
    )

    db.live_exams.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"$set": {"answered_count": answered_count, "question_index": next_question_index, "updated_at": now}},
    )
    admin_ws_manager.schedule_broadcast(db, tenant_id)
    return {"saved": True, "submitted_at": now}


def end_exam_session(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    completed: bool = True,
    termination_reason: str = "",
) -> Dict[str, Any]:
    """Finalize exam_sessions, close live_exams entry, and mark termination if applicable."""
    now = datetime.now(timezone.utc).isoformat()
    final_status = "completed" if completed else ("terminated" if termination_reason else "abandoned")

    db.exam_sessions.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"$set": {"status": final_status, "ended_at": now, "termination_reason": termination_reason}},
    )
    db.live_exams.update_many(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"$set": {"is_live": False, "status": final_status, "updated_at": now}},
    )
    if termination_reason:
        db.users.update_one(
            {"tenant_id": tenant_id, "username": username, "role": "student"},
            {"$set": {"is_terminated": True, "termination_reason": termination_reason, "terminated_at": now}},
        )

    db.session_logs.insert_one(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": session_id,
            "action": f"exam_{final_status}",
            "details": termination_reason or "Candidate finished exam submission.",
            "timestamp": now,
        }
    )
    admin_ws_manager.schedule_broadcast(db, tenant_id)
    return {"status": final_status, "ended_at": now}
