"""Modular exam session lifecycle helpers (start, answer submit, end, and live tracking sync)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException, status

from app.auth.dependencies import is_tenant_active
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.services.settings_resolver import resolve_effective_student_settings
from app.services.timetable_service import (
    check_and_reserve_late_join,
    consume_student_slot_on_attempt_end,
    resolve_student_timetable,
    restore_student_slot_on_refund,
)


def _count_session_submissions(db: Any, tenant_id: str, username: str, session_id: str) -> int:
    """Count submissions for a session using count_documents when present or find() on lightweight test doubles."""
    col = getattr(db, "submissions", None)
    if col is None:
        return 0
    filt = {"tenant_id": tenant_id, "username": username, "session_id": session_id}
    cnt_fn = getattr(col, "count_documents", None)
    if callable(cnt_fn):
        return int(cnt_fn(filt))
    return len(list(col.find(filt, {"_id": 1})))


def is_live_exam_heartbeat_fresh(live_doc: Optional[Dict[str, Any]], stale_sec: int = 60) -> bool:
    """Return True if a live exam document had a heartbeat within stale_sec seconds."""
    if not live_doc or not live_doc.get("is_live"):
        return False
    raw_ts = str(live_doc.get("updated_at") or live_doc.get("started_at") or "").strip()
    if not raw_ts:
        return False
    try:
        ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - ts).total_seconds()
        return age < stale_sec
    except (TypeError, ValueError):
        return False


def assert_no_other_active_device(
    db: Any,
    tenant_id: str,
    username: str,
    auth_sid: str = "",
    stale_sec: int = 60,
) -> None:
    """Block a second device from starting/joining while an active interview has a fresh heartbeat."""
    live = db.live_exams.find_one(
        {"tenant_id": tenant_id, "username": username, "is_live": True},
        {"_id": 0, "active_device_sid": 1, "mode": 1, "updated_at": 1, "started_at": 1, "is_live": 1},
    )
    if not live:
        return
    bound_sid = str(live.get("active_device_sid") or "").strip()
    if not bound_sid:
        return
    if auth_sid and bound_sid == auth_sid:
        return
    if is_live_exam_heartbeat_fresh(live, stale_sec=stale_sec):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Your interview is already running on another device. Please continue there, or wait 60 seconds after closing it to resume here.",
        )


def start_exam_session(
    db: Any,
    tenant_id: str,
    username: str,
    total_questions: int,
    *,
    meeting_url: str = "",
    meeting_id: str = "",
    room_key: str = "",
    is_auto_created: bool = False,
    zoom_host_user_id: str = "",
    assigned_questions: Optional[list] = None,
    defer_attempt_count: bool = False,
    active_device_sid: str = "",
) -> Dict[str, Any]:
    """Verify eligibility, optionally increment attempts_taken, and register active live_exams + exam_sessions rows."""
    if not is_tenant_active(db, tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is currently inactive. Interviews cannot be started.",
        )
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

    late_res = check_and_reserve_late_join(db, tenant_id, user, sched)
    if not late_res.get("allowed"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=late_res.get("message") or "Late arrival window expired because another interview is scheduled next.",
        )
    if late_res.get("schedule"):
        sched = {**sched, "schedule": late_res["schedule"]}

    attempts_taken = int(user.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", user.get("max_attempts", 3)))
    if attempts_taken >= max_attempts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"All exam attempts used ({attempts_taken}/{max_attempts}).",
        )

    now = datetime.now(timezone.utc).isoformat()
    if defer_attempt_count:
        claimed_user = db.users.find_one(
            {
                "tenant_id": tenant_id,
                "username": username,
                "role": "student",
                "is_terminated": {"$ne": True},
                "attempts_taken": {"$lt": max_attempts},
            },
            {"_id": 0},
        )
    else:
        claimed_user = db.users.find_one_and_update(
            {
                "tenant_id": tenant_id,
                "username": username,
                "role": "student",
                "is_terminated": {"$ne": True},
                "attempts_taken": {"$lt": max_attempts},
            },
            {"$inc": {"attempts_taken": 1}, "$set": {"updated_at": now}},
        )
    if not claimed_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"All exam attempts used ({attempts_taken}/{max_attempts}).",
        )
    # Mark any uncommitted zero-submission prior sessions refunded before superseding so retries never inflate attempt numbers
    for prior_started in list(
        db.exam_sessions.find(
            {"tenant_id": tenant_id, "username": username, "status": "started"},
            {"_id": 0, "session_id": 1, "attempt_committed": 1},
        )
    ):
        prior_sid = str(prior_started.get("session_id") or "").strip()
        if prior_sid and prior_started.get("attempt_committed", True) is False:
            refund_failed_attempt_if_eligible(
                db,
                tenant_id,
                username,
                prior_sid,
                reason="Superseded before interview began.",
                failure_code="superseded",
            )
    # Close any prior unfinished portal/meeting sessions so late callbacks or tabs cannot clash
    db.exam_sessions.update_many(
        {"tenant_id": tenant_id, "username": username, "status": "started"},
        {"$set": {"status": "abandoned", "ended_at": now, "termination_reason": "Superseded by new session"}},
    )
    screen_manager.clear_user_frames(tenant_id, username)

    # Keep attempt_number monotonically increasing even after admin resets attempts_taken to 0
    # so historical Attempt 1, Attempt 2, ... records are never overwritten or duplicated.
    max_prior_attempt = 0
    for prev_sess in db.exam_sessions.find(
        {"tenant_id": tenant_id, "username": username},
        {"_id": 0, "attempt_number": 1, "status": 1, "attempt_refunded": 1},
    ):
        prev_status = str(prev_sess.get("status") or "").strip().lower()
        if prev_status in ("completed", "terminated") or not prev_sess.get("attempt_refunded"):
            try:
                num = int(prev_sess.get("attempt_number") or 0)
            except (TypeError, ValueError):
                num = 0
            if num > max_prior_attempt:
                max_prior_attempt = num

    new_attempt = max(
        attempts_taken + 1,
        max_prior_attempt + 1,
    )
    session_id = f"sess_{uuid.uuid4().hex[:12]}"

    compact_assigned = [
        {
            "question_id": int(q.get("question_id")),
            "question": str(q.get("question") or ""),
            "category": str(q.get("category") or "General"),
        }
        for q in (assigned_questions or [])
        if isinstance(q, dict) and q.get("question_id") is not None
    ]

    session_mode = (
        str((sched.get("schedule") or {}).get("conferencing_provider") or "web_portal").strip()
        or "web_portal"
    )

    session_doc = {
        "tenant_id": tenant_id,
        "username": username,
        "session_id": session_id,
        "attempt_number": new_attempt,
        "total_questions": total_questions,
        "assigned_questions": compact_assigned,
        "status": "started",
        "mode": session_mode,
        "meeting_url": meeting_url,
        "meeting_id": meeting_id,
        "room_key": room_key,
        "is_auto_created": is_auto_created,
        "zoom_host_user_id": zoom_host_user_id,
        "attempt_committed": not defer_attempt_count,
        "deferred_attempt": bool(defer_attempt_count),
        "attempt_refunded": False,
        "voice_embedding": user.get("voice_embedding") or [],
        "active_device_sid": active_device_sid or "",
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
        "mode": session_mode,
        "active_device_sid": active_device_sid or "",
        "meeting_url": meeting_url,
        "meeting_id": meeting_id,
        "room_key": room_key,
        "is_auto_created": is_auto_created,
        "zoom_host_user_id": zoom_host_user_id,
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
            "$unset": {
                "terminated_at": "",
                "termination_reason": "",
                "bot_status": "",
                "bot_error": "",
                "failure_reason": "",
                "failure_code": "",
            },
        },
        upsert=True,
    )

    db.session_logs.insert_one(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": session_id,
            "action": "exam_started",
            "details": f"Started attempt {new_attempt} with {total_questions} question(s).",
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
    question_order: Optional[int] = None,
    allow_finalized_flush: bool = False,
) -> Dict[str, Any]:
    """Persist a single question's response to db.submissions and update live_exams progress."""
    session = db.exam_sessions.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0, "attempt_number": 1, "status": 1},
    )
    sess_status = (session or {}).get("status")
    is_finalized = sess_status in ("completed", "terminated", "abandoned", "ended")
    if session and is_finalized and not allow_finalized_flush:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Exam session has already {sess_status}.",
        )
    user = db.users.find_one({"tenant_id": tenant_id, "username": username}, {"_id": 0, "name": 1}) or {}
    now = datetime.now(timezone.utc).isoformat()
    cleaned_answer = answer.strip()
    if not cleaned_answer:
        existing_sub = db.submissions.find_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id, "question_id": question_id},
            {"_id": 0, "answer": 1},
        )
        if existing_sub and str(existing_sub.get("answer") or "").strip():
            cleaned_answer = str(existing_sub["answer"]).strip()

    resolved_order = (
        int(question_order)
        if question_order is not None and int(question_order) > 0
        else (int(answered_count) if answered_count and int(answered_count) > 0 else None)
    )
    sub_doc = {
        "tenant_id": tenant_id,
        "username": username,
        "student_name": user.get("name") or username,
        "session_id": session_id,
        "attempt_number": (session or {}).get("attempt_number", 1),
        "question_id": question_id,
        **({"question_order": resolved_order} if resolved_order is not None else {}),
        "question_text": question_text,
        "question_category": question_category or "General",
        "answer": cleaned_answer,
        "decision": "Pending Evaluation",
        "submitted_at": now,
    }
    db.submissions.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id, "question_id": question_id},
        {"$set": sub_doc},
        upsert=True,
    )

    if not is_finalized:
        db.live_exams.update_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"$set": {"answered_count": answered_count, "question_index": next_question_index, "updated_at": now}},
        )
        admin_ws_manager.schedule_broadcast(db, tenant_id)
    return {"saved": True, "submitted_at": now}


_FINAL_SESSION_STATUSES = frozenset({"completed", "terminated", "abandoned", "ended"})


def end_exam_session(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    completed: bool = True,
    termination_reason: str = "",
    *,
    log_detail: str = "",
    notify_admin: bool = True,
    ended_reason: str = "",
) -> Dict[str, Any]:
    """Finalize exam_sessions, close live_exams entry, and mark termination if applicable."""
    now = datetime.now(timezone.utc).isoformat()
    existing = db.exam_sessions.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0, "status": 1, "ended_at": 1, "zoom_host_user_id": 1, "meeting_id": 1, "attempt_committed": 1},
    )
    if completed or termination_reason:
        commit_session_attempt_if_needed(
            db,
            tenant_id,
            username,
            session_id,
            reason="Session completed or terminated.",
        )
    host_to_release = str((existing or {}).get("zoom_host_user_id") or "").strip()
    if not host_to_release and getattr(db, "live_exams", None) is not None:
        live_ref = db.live_exams.find_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0, "zoom_host_user_id": 1},
        )
        host_to_release = str((live_ref or {}).get("zoom_host_user_id") or "").strip()

    from app.services.meeting_service import cancel_zoom_duration_guard, release_zoom_host_lock

    cancel_zoom_duration_guard(session_id)

    if existing and existing.get("status") in _FINAL_SESSION_STATUSES:
        cur_status = str(existing["status"])
        db.live_exams.update_many(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id, "is_live": True},
            {"$set": {"is_live": False, "status": cur_status, "updated_at": now}},
        )
        release_zoom_host_lock(db, host_user_id=host_to_release, session_id=session_id)
        screen_manager.clear_user_frames(tenant_id, username)
        if notify_admin:
            admin_ws_manager.schedule_broadcast(db, tenant_id)
        return {"status": cur_status, "ended_at": existing.get("ended_at") or now, "already_ended": True}

    final_status = "completed" if completed else ("terminated" if termination_reason else "abandoned")
    resolved_ended_reason = (ended_reason or "").strip() or (
        "completed" if completed else ("terminated" if termination_reason else "early_exit")
    )

    if existing is not None:
        claimed = db.exam_sessions.find_one_and_update(
            {
                "tenant_id": tenant_id,
                "username": username,
                "session_id": session_id,
                "status": existing.get("status"),
            },
            {
                "$set": {
                    "status": final_status,
                    "ended_at": now,
                    "termination_reason": termination_reason,
                    "ended_reason": resolved_ended_reason,
                }
            },
        )
        if not claimed:
            latest = db.exam_sessions.find_one(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"_id": 0, "status": 1, "ended_at": 1},
            ) or {}
            cur_status = str(latest.get("status") or final_status)
            db.live_exams.update_many(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id, "is_live": True},
                {"$set": {"is_live": False, "status": cur_status, "updated_at": now}},
            )
            release_zoom_host_lock(db, host_user_id=host_to_release, session_id=session_id)
            screen_manager.clear_user_frames(tenant_id, username)
            if notify_admin:
                admin_ws_manager.schedule_broadcast(db, tenant_id)
            return {"status": cur_status, "ended_at": latest.get("ended_at") or now, "already_ended": True}
    else:
        db.exam_sessions.update_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {
                "$set": {
                    "status": final_status,
                    "ended_at": now,
                    "termination_reason": termination_reason,
                    "ended_reason": resolved_ended_reason,
                }
            },
        )
    db.live_exams.update_many(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"$set": {"is_live": False, "status": final_status, "updated_at": now}},
    )
    release_zoom_host_lock(db, host_user_id=host_to_release, session_id=session_id)
    should_consume_slot = bool(
        completed
        or termination_reason
        or (existing.get("attempt_committed", True) if existing else True)
        or _count_session_submissions(db, tenant_id, username, session_id) > 0
    )
    if should_consume_slot:
        consume_student_slot_on_attempt_end(db, tenant_id, username, session_id=session_id)
    screen_manager.clear_user_frames(tenant_id, username)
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
            "details": log_detail or termination_reason or (
                "Candidate finished exam submission."
                if final_status == "completed"
                else "Candidate left or disconnected from exam before submitting."
            ),
            "timestamp": now,
        }
    )
    if notify_admin:
        admin_ws_manager.schedule_broadcast(db, tenant_id)
    return {"status": final_status, "ended_at": now}


def touch_live_exam_heartbeat(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Refresh updated_at on an active live_exams row so active candidates are never reaped as stale."""
    now = datetime.now(timezone.utc).isoformat()
    query: Dict[str, Any] = {"tenant_id": tenant_id, "username": username, "is_live": True}
    clean_sid = (session_id or "").strip()
    if clean_sid:
        query["session_id"] = clean_sid
    res = db.live_exams.update_one(query, {"$set": {"updated_at": now}})
    if res.matched_count > 0:
        return {"active": True, "updated_at": now}
    if clean_sid:
        sess = db.exam_sessions.find_one(
            {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
            {"_id": 0, "status": 1, "termination_reason": 1},
        )
        if sess:
            return {
                "active": False,
                "status": sess.get("status") or "ended",
                "termination_reason": sess.get("termination_reason") or "",
            }
    return {"active": False, "status": "ended"}


def abandon_active_portal_sessions(
    db: Any,
    tenant_id: str,
    username: str,
    *,
    reason: str = "Candidate logged out during exam.",
    notify_admin: bool = True,
) -> int:
    """Close any active web_portal live_exams entries for a student who explicitly logged out/quit."""
    rows = list(
        db.live_exams.find(
            {"tenant_id": tenant_id, "username": username, "is_live": True},
            {"_id": 0, "session_id": 1, "mode": 1},
        )
    )
    closed = 0
    for row in rows:
        mode = str(row.get("mode") or "web_portal").strip().lower()
        if mode != "web_portal":
            continue
        sid = str(row.get("session_id") or "").strip()
        if sid:
            end_exam_session(
                db,
                tenant_id,
                username,
                sid,
                completed=False,
                termination_reason="",
                log_detail=reason,
                notify_admin=False,
            )
        else:
            now = datetime.now(timezone.utc).isoformat()
            db.live_exams.update_one(
                {"tenant_id": tenant_id, "username": username, "is_live": True},
                {"$set": {"is_live": False, "status": "abandoned", "updated_at": now}},
            )
            screen_manager.clear_user_frames(tenant_id, username)
        closed += 1
    if notify_admin and closed > 0:
        admin_ws_manager.schedule_broadcast(db, tenant_id)
    return closed


def _age_seconds(raw_ts: Any, now_utc: datetime) -> Optional[float]:
    raw = str(raw_ts or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now_utc - dt.astimezone(timezone.utc)).total_seconds())
    except Exception:
        return None


def cleanup_stale_live_exams(
    db: Any,
    tenant_id: Optional[str] = None,
    *,
    portal_stale_seconds: int = 90,
    meeting_stale_hours: int = 3,
    notify_admin: bool = True,
) -> int:
    """Auto-close phantom/abandoned live_exams entries whose candidate disconnected or timed out."""
    query: Dict[str, Any] = {"is_live": True}
    if tenant_id:
        query["tenant_id"] = tenant_id.strip().lower()

    rows = list(db.live_exams.find(query, {"_id": 0}))
    if not rows:
        return 0

    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    active_keys = screen_manager.active_portal_keys()
    closed = 0
    touched_tenants: set[str] = set()

    for row in rows:
        tid = str(row.get("tenant_id") or "").strip().lower()
        uname = str(row.get("username") or "").strip()
        sid = str(row.get("session_id") or "").strip()
        mode = str(row.get("mode") or "web_portal").strip().lower()
        age_sec = _age_seconds(row.get("updated_at") or row.get("started_at"), now_utc)
        room_key = f"{tid or 'default'}::{uname.lower()}"

        should_close = False
        close_note = ""
        if mode == "web_portal":
            if room_key not in active_keys and age_sec is not None and age_sec >= portal_stale_seconds:
                should_close = True
                close_note = "Auto-closed disconnected web_portal session (candidate inactive/closed tab)."
        else:
            bot_st = str(row.get("bot_status") or "").strip().lower()
            if bot_st in ("failed", "aborted", "no_show", "unavailable"):
                should_close = True
                close_note = f"Auto-closed meeting session with terminal bot status ({bot_st})."
            elif age_sec is not None and age_sec >= meeting_stale_hours * 3600:
                should_close = True
                close_note = "Auto-closed expired meeting session."

        if not should_close:
            continue

        if sid:
            end_exam_session(
                db,
                tid,
                uname,
                sid,
                completed=False,
                termination_reason="",
                log_detail=close_note,
                notify_admin=False,
            )
        else:
            db.live_exams.update_one(
                {"tenant_id": tid, "username": uname, "is_live": True},
                {"$set": {"is_live": False, "status": "abandoned", "updated_at": now_iso}},
            )
            screen_manager.clear_user_frames(tid, uname)
        closed += 1
        touched_tenants.add(tid)

    if notify_admin and closed > 0:
        for tid in touched_tenants:
            admin_ws_manager.schedule_broadcast(db, tid)
    return closed


def commit_session_attempt_if_needed(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    *,
    reason: str = "",
) -> bool:
    """Atomically increment attempts_taken once when a deferred meeting session actually enters live interview."""
    sid = (session_id or "").strip()
    if not sid:
        return False
    now = datetime.now(timezone.utc).isoformat()
    claimed = db.exam_sessions.find_one_and_update(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": sid,
            "attempt_committed": False,
            "attempt_refunded": {"$ne": True},
        },
        {
            "$set": {
                "attempt_committed": True,
                "committed_at": now,
                "updated_at": now,
            }
        },
    )
    if not claimed:
        return False

    db.users.find_one_and_update(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"$inc": {"attempts_taken": 1}, "$set": {"updated_at": now}},
    )
    db.session_logs.insert_one(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": sid,
            "action": "attempt_committed",
            "details": reason.strip() or "Candidate entered live interview; attempt counted.",
            "timestamp": now,
        }
    )
    admin_ws_manager.schedule_broadcast(db, tenant_id)
    return True


def refund_failed_attempt_if_eligible(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    *,
    reason: str = "",
    failure_code: str = "",
) -> bool:
    """Atomically refund attempts_taken (if committed) and restore booked slot when a session fails before any answer is saved."""
    sid = (session_id or "").strip()
    if not sid:
        return False
    if _count_session_submissions(db, tenant_id, username, sid) > 0:
        return False

    now = datetime.now(timezone.utc).isoformat()
    claimed = db.exam_sessions.find_one_and_update(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": sid,
            "status": {"$ne": "terminated"},
            "attempt_refunded": {"$ne": True},
        },
        {
            "$set": {
                "attempt_refunded": True,
                "failure_reason": reason.strip(),
                "failure_code": failure_code.strip(),
                "updated_at": now,
            }
        },
    )
    if not claimed:
        return False

    if claimed.get("attempt_committed", True):
        db.users.update_one(
            {"tenant_id": tenant_id, "username": username, "role": "student", "attempts_taken": {"$gt": 0}},
            {"$inc": {"attempts_taken": -1}},
        )
    restore_student_slot_on_refund(db, tenant_id, username, session_id=sid)
    db.session_logs.insert_one(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": sid,
            "action": "attempt_refunded",
            "details": reason.strip() or "Pre-interview bot entry failure; candidate attempt refunded.",
            "timestamp": now,
        }
    )
    return True
