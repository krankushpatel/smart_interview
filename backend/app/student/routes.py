"""Protected student routes (JWT + student role required)."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field

from app.auth.dependencies import is_tenant_active, require_student
from app.config import settings
from app.db import get_db
from app.services.email_service import send_booking_confirmation_email_async, send_report_email_async
from app.services.evaluation_service import run_session_ai_evaluation_task
from app.services.exam_session_service import (
    end_exam_session,
    start_exam_session,
    submit_question_answer,
    touch_live_exam_heartbeat,
)
from app.services.face_service import register_student_face, verify_student_face
from app.services.media_utils import finalize_recording_file
from app.services.platform_settings import get_effective_settings
from app.services.proctoring_service import record_proctor_event
from app.services.question_service import select_interview_questions_for_student
from app.services.settings_resolver import (
    get_org_exam_settings,
    normalize_org_timetable,
    resolve_effective_student_settings,
)
from app.services.speaker_monitor_service import enroll_student_voice
from app.services.timetable_service import (
    book_student_timetable_slot,
    get_available_slots_for_date,
    get_configured_student_modes,
    resolve_student_timetable,
)
from app.services.voice_check_service import (
    VoiceCheckNetworkError,
    transcribe_voice_check_with_deepgram,
    verify_and_enroll_voice_sample,
    verify_voice_check_transcript,
)
from app.meetings.routes import build_meeting_session_state, prepare_and_dispatch_meeting

router = APIRouter(dependencies=[Depends(require_student)])


class RegisterFacePayload(BaseModel):
    face_descriptor: Optional[List[float]] = None
    face_descriptors: Optional[List[List[float]]] = None
    face_photo_b64: Optional[str] = None


class VerifyFacePayload(BaseModel):
    face_descriptor: Optional[List[float]] = None
    session_id: Optional[str] = None
    context: str = "pre_exam"
    snapshot_b64: Optional[str] = None
    confirm_strike: bool = True


class StartExamPayload(BaseModel):
    total_questions: int = 10
    assigned_questions: Optional[List[Dict[str, Any]]] = None


class StudentBookSlotPayload(BaseModel):
    conferencing_provider: str = Field(..., max_length=32)
    start_time: str = Field(..., max_length=64)
    end_time: str = Field(..., max_length=64)


class SubmitAnswerPayload(BaseModel):
    session_id: str
    question_id: int
    question_text: str = ""
    question_category: str = "General"
    answer: str = ""
    answered_count: int = 1
    next_question_index: int = 1
    question_order: Optional[int] = None


class ProctorEventPayload(BaseModel):
    session_id: str
    event_type: str
    detail: str = ""
    event_id: Optional[str] = None
    snapshot_b64: Optional[str] = None


class EndExamPayload(BaseModel):
    session_id: str
    completed: bool = True
    termination_reason: str = ""


class HeartbeatPayload(BaseModel):
    session_id: Optional[str] = None


@router.get("/me")
def student_profile(student: dict = Depends(require_student)):
    """Return authenticated student profile along with resolved Org -> Group -> Student exam settings & schedule."""
    db = get_db()
    effective = resolve_effective_student_settings(
        db,
        student["tenant_id"],
        group_id=student.get("group_id"),
        student_doc=student,
    )
    effective_schedule = resolve_student_timetable(db, student["tenant_id"], student)
    return {
        "success": True,
        "student": student,
        "effective_settings": effective,
        "effective_schedule": effective_schedule,
    }


@router.get("/exam-status")
def student_exam_status(student: dict = Depends(require_student)):
    """Check pre-exam eligibility: termination, attempts, schedule window, and Face ID status."""
    db = get_db()
    tid = student["tenant_id"]
    fresh = db.users.find_one(
        {"tenant_id": tid, "username": student["username"], "role": "student"},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
    ) or student

    effective = resolve_effective_student_settings(db, tid, group_id=fresh.get("group_id"), student_doc=fresh)
    sched = resolve_student_timetable(db, tid, fresh)
    org_settings = get_org_exam_settings(db, tid)
    org_tt = normalize_org_timetable(org_settings.get("org_timetable"))
    configured_modes = get_configured_student_modes(db, tid)

    attempts_taken = int(fresh.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", fresh.get("max_attempts", 3)))
    is_terminated = bool(fresh.get("is_terminated", False))
    tenant_ok = is_tenant_active(db, tid)

    is_eligible = True
    block_reason = ""
    if not tenant_ok:
        is_eligible = False
        block_reason = "This organization is currently inactive. Interviews are disabled."
    elif is_terminated:
        is_eligible = False
        block_reason = fresh.get("termination_reason") or "Your account has been terminated. Contact your administrator."
    elif attempts_taken >= max_attempts:
        is_eligible = False
        block_reason = f"All exam attempts used ({attempts_taken}/{max_attempts}). Contact your administrator."
    elif not sched.get("can_take_exam"):
        is_eligible = False
        block_reason = sched.get("message") or "No active exam schedule right now."

    sel_mode = sched.get("schedule_selection_mode", org_settings.get("schedule_selection_mode", "admin"))
    slot_state = sched.get("slot_state", "no_timetable")
    needs_slot_selection = bool(
        tenant_ok
        and not is_terminated
        and attempts_taken < max_attempts
        and sel_mode == "student"
        and slot_state == "no_timetable"
    )

    return {
        "success": True,
        "is_eligible": is_eligible,
        "block_reason": block_reason,
        "attempts_taken": attempts_taken,
        "max_attempts": max_attempts,
        "is_terminated": is_terminated,
        "face_registered": bool(fresh.get("face_registered", False)),
        "face_photo_path": fresh.get("face_photo_path") or "",
        "student": fresh,
        "effective_settings": effective,
        "effective_schedule": sched,
        "schedule_selection_mode": sel_mode,
        "slot_state": slot_state,
        "needs_slot_selection": needs_slot_selection,
        "configured_modes": configured_modes,
        "org_timetable": org_tt,
    }


@router.get("/slot-options")
def student_slot_options(
    date: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
    student: dict = Depends(require_student),
):
    """Fetch configured exam modes and available dates/slots for authenticated student self-booking."""
    db = get_db()
    tid = student["tenant_id"]
    fresh = db.users.find_one(
        {"tenant_id": tid, "username": student["username"], "role": "student"},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
    ) or student
    sched = resolve_student_timetable(db, tid, fresh)
    org_settings = get_org_exam_settings(db, tid)
    org_tt = normalize_org_timetable(org_settings.get("org_timetable"))
    modes = get_configured_student_modes(db, tid)
    mode_ids = {m["id"] for m in modes}
    chosen_provider = (provider or (modes[0]["id"] if modes else "web_portal")).strip()
    if chosen_provider not in mode_ids:
        chosen_provider = modes[0]["id"] if modes else "web_portal"

    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(org_tt.get("timezone") or "Asia/Kolkata")
    except Exception:
        tz = timezone(timedelta(hours=5, minutes=30))
    target_date = (date or "").strip() or datetime.now(tz).date().isoformat()
    availability = get_available_slots_for_date(db, tid, chosen_provider, target_date)
    return {
        "success": True,
        "schedule_selection_mode": sched.get("schedule_selection_mode", "admin"),
        "slot_state": sched.get("slot_state", "no_timetable"),
        "schedule": sched.get("schedule"),
        "message": sched.get("message") or "",
        "modes": modes,
        "org_timetable": org_tt,
        "availability": availability,
    }


@router.post("/book-slot")
def student_book_slot(
    body: StudentBookSlotPayload,
    background_tasks: BackgroundTasks,
    student: dict = Depends(require_student),
):
    """Book a self-selected interview slot on the student portal and email confirmation."""
    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    if not is_tenant_active(db, tid):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This organization is currently inactive. Interviews are disabled.",
        )
    fresh = db.users.find_one(
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"_id": 0, "password_hash": 0},
    )
    if not fresh:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student account not found.")
    if fresh.get("is_terminated"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=fresh.get("termination_reason") or "Account terminated.",
        )
    effective = resolve_effective_student_settings(db, tid, group_id=fresh.get("group_id"), student_doc=fresh)
    attempts_taken = int(fresh.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", fresh.get("max_attempts", 3)))
    if attempts_taken >= max_attempts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"All exam attempts used ({attempts_taken}/{max_attempts}).",
        )

    doc = book_student_timetable_slot(
        db,
        tid,
        fresh,
        conferencing_provider=body.conferencing_provider,
        start_time=body.start_time,
        end_time=body.end_time,
    )
    background_tasks.add_task(send_booking_confirmation_email_async, db, tid, fresh, doc)
    return {"success": True, "schedule": doc}


@router.post("/register-face")
def student_register_face(body: RegisterFacePayload, student: dict = Depends(require_student)):
    db = get_db()
    res = register_student_face(
        db,
        student["tenant_id"],
        student["username"],
        face_descriptor=body.face_descriptor,
        face_descriptors=body.face_descriptors,
        face_photo_b64=body.face_photo_b64,
    )
    return {"success": True, **res}


@router.post("/enroll-voice")
async def student_enroll_voice(
    audio: UploadFile = File(...),
    session_id: str = Form(""),
    spoken_transcript: str = Form(""),
    student_name: str = Form(""),
    is_mobile: bool = Form(False),
    stt_source: str = Form(""),
    student: dict = Depends(require_student),
):
    """Verify required Voice Check phrase (with Deepgram fallback/check) and enroll candidate voiceprint."""
    raw = await audio.read()
    eff_name = (student_name or student.get("name") or student.get("username") or "").strip()
    return await verify_and_enroll_voice_sample(
        db=get_db(),
        tenant_id=student["tenant_id"],
        username=student["username"],
        audio_bytes=raw,
        student_name=eff_name,
        session_id=session_id,
        spoken_transcript=spoken_transcript,
        is_mobile=bool(is_mobile),
        stt_source=stt_source,
        require_enrolled=False,
        get_settings_fn=get_effective_settings,
        transcribe_fn=transcribe_voice_check_with_deepgram,
        enroll_fn=enroll_student_voice,
    )


@router.post("/verify-face")
def student_verify_face(
    body: VerifyFacePayload,
    background_tasks: BackgroundTasks,
    student: dict = Depends(require_student),
):
    db = get_db()
    org = get_org_exam_settings(db, student["tenant_id"])
    max_w = int(org.get("max_warnings", 5))
    res = verify_student_face(
        db,
        student["tenant_id"],
        student["username"],
        face_descriptor=body.face_descriptor,
        session_id=body.session_id,
        context=body.context,
        snapshot_b64=body.snapshot_b64,
        max_warnings=max_w,
        confirm_strike=body.confirm_strike,
    )
    if res.get("should_terminate") and body.session_id:
        end_exam_session(
            db,
            student["tenant_id"],
            student["username"],
            body.session_id,
            completed=False,
            termination_reason=f"Exceeded maximum proctoring warnings ({max_w}) - Face Identity Mismatch",
        )
        background_tasks.add_task(
            run_session_ai_evaluation_task,
            student["tenant_id"],
            student["username"],
            body.session_id,
        )
    return {"success": True, **res}


@router.get("/exam-questions")
def get_student_exam_questions(student: dict = Depends(require_student)):
    """Select interview questions for the authenticated student using Group -> Org -> Category rules."""
    db = get_db()
    effective = resolve_effective_student_settings(
        db,
        student["tenant_id"],
        group_id=student.get("group_id"),
        student_doc=student,
    )
    result = select_interview_questions_for_student(db, student["tenant_id"], student, effective)
    return {"success": True, **result}


@router.post("/start-exam")
def student_start_exam(body: StartExamPayload, student: dict = Depends(require_student)):
    from app.services.exam_session_service import assert_no_other_active_device

    db = get_db()
    auth_sid = str(student.get("session_id") or "").strip()
    assert_no_other_active_device(db, student["tenant_id"], student["username"], auth_sid=auth_sid)
    res = start_exam_session(
        db,
        student["tenant_id"],
        student["username"],
        body.total_questions,
        assigned_questions=body.assigned_questions,
        active_device_sid=auth_sid,
    )
    return {"success": True, **res}


@router.post("/submit-answer")
def student_submit_answer(body: SubmitAnswerPayload, student: dict = Depends(require_student)):
    db = get_db()
    res = submit_question_answer(
        db=db,
        tenant_id=student["tenant_id"],
        username=student["username"],
        session_id=body.session_id,
        question_id=body.question_id,
        question_text=body.question_text,
        question_category=body.question_category,
        answer=body.answer,
        answered_count=body.answered_count,
        next_question_index=body.next_question_index,
        question_order=body.question_order,
    )
    return {"success": True, **res}


@router.post("/proctor-event")
def student_proctor_event(
    body: ProctorEventPayload,
    background_tasks: BackgroundTasks,
    student: dict = Depends(require_student),
):
    db = get_db()
    org = get_org_exam_settings(db, student["tenant_id"])
    max_w = int(org.get("max_warnings", 5))
    res = record_proctor_event(
        db=db,
        tenant_id=student["tenant_id"],
        username=student["username"],
        session_id=body.session_id,
        event_type=body.event_type,
        detail=body.detail,
        event_id=body.event_id,
        snapshot_b64=body.snapshot_b64,
        max_warnings=max_w,
    )
    if res.get("should_terminate"):
        end_exam_session(
            db,
            student["tenant_id"],
            student["username"],
            body.session_id,
            completed=False,
            termination_reason=f"Exceeded maximum proctoring warnings ({max_w})",
        )
        background_tasks.add_task(
            run_session_ai_evaluation_task,
            student["tenant_id"],
            student["username"],
            body.session_id,
        )
    return {"success": True, **res}


@router.post("/heartbeat")
def student_heartbeat(body: HeartbeatPayload, student: dict = Depends(require_student)):
    db = get_db()
    res = touch_live_exam_heartbeat(db, student["tenant_id"], student["username"], body.session_id)
    return {"success": True, **res}


@router.post("/end-exam")
def student_end_exam(
    body: EndExamPayload,
    background_tasks: BackgroundTasks,
    student: dict = Depends(require_student),
):
    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    exit_detail = "" if (body.completed or body.termination_reason) else "Candidate exited exam early."
    res = end_exam_session(
        db=db,
        tenant_id=tid,
        username=uname,
        session_id=body.session_id,
        completed=body.completed,
        termination_reason=body.termination_reason,
        log_detail=exit_detail,
    )
    sub_count = db.submissions.count_documents(
        {"tenant_id": tid, "username": uname, "session_id": body.session_id}
    )
    eval_status = "none"
    if sub_count > 0:
        existing = db.evaluations.find_one(
            {"tenant_id": tid, "username": uname, "session_id": body.session_id},
            {"_id": 0, "status": 1, "done": 1},
        )
        if existing and existing.get("status") == "done" and existing.get("done"):
            eval_status = "done"
        elif existing and existing.get("status") == "processing":
            eval_status = "processing"
        else:
            eval_status = "queued"
            db.evaluations.update_one(
                {"tenant_id": tid, "username": uname, "session_id": body.session_id},
                {
                    "$set": {
                        "tenant_id": tid,
                        "username": uname,
                        "session_id": body.session_id,
                        "status": "queued",
                        "done": False,
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "error": None,
                    }
                },
                upsert=True,
            )
            background_tasks.add_task(run_session_ai_evaluation_task, tid, uname, body.session_id)
    return {"success": True, "evaluation_status": eval_status, **res}


@router.get("/evaluation/{session_id}")
def student_get_evaluation(session_id: str, student: dict = Depends(require_student)):
    """Poll AI evaluation status and final score/summary for a student's own session."""
    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    sess = db.exam_sessions.find_one(
        {"tenant_id": tid, "username": uname, "session_id": session_id},
        {"_id": 0, "session_id": 1},
    )
    ev = db.evaluations.find_one(
        {"tenant_id": tid, "username": uname, "session_id": session_id},
        {"_id": 0},
    )
    if not ev and not sess:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam session not found.")
    if not ev:
        return {"success": True, "session_id": session_id, "status": "not_started", "done": False}
    return {
        "success": True,
        "session_id": session_id,
        "status": ev.get("status", "not_started"),
        "done": bool(ev.get("done", False)),
        "error": ev.get("error"),
        "final_result": ev.get("final_result"),
        "questions": ev.get("questions") or [],
        "behavior_analysis": ev.get("behavior_analysis"),
        "needs_human_review": bool(ev.get("needs_human_review", False)),
    }


@router.post("/launch-meeting")
async def student_launch_meeting(student: dict = Depends(require_student)):
    """Enforce Checks 1-3 + schedule, dispatch isolated bot-worker if needed, and return meeting URL."""
    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    fresh = db.users.find_one(
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"_id": 0, "password_hash": 0},
    )
    if not fresh:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student account not found.")

    effective = resolve_effective_student_settings(db, tid, group_id=fresh.get("group_id"), student_doc=fresh)
    sched = resolve_student_timetable(db, tid, fresh)

    if fresh.get("is_terminated"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=fresh.get("termination_reason") or "Account terminated.",
        )

    attempts_taken = int(fresh.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", fresh.get("max_attempts", 3)))
    if attempts_taken >= max_attempts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"All exam attempts used ({attempts_taken}/{max_attempts}).",
        )

    if not sched.get("can_take_exam"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=sched.get("message") or "No active exam schedule right now.",
        )

    if not fresh.get("face_registered"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Face ID registration is required before starting your exam.",
        )

    res = await prepare_and_dispatch_meeting(
        db=db,
        tenant_id=tid,
        username=uname,
        student_doc=fresh,
        effective=effective,
        sched_info=sched,
    )
    return {"success": True, **res}


@router.get("/meeting-session-status/{session_id}")
def student_meeting_session_status(session_id: str, student: dict = Depends(require_student)):
    """Poll room readiness & live technical interruption state from the student companion view."""
    db = get_db()
    return {
        "success": True,
        **build_meeting_session_state(db, student["tenant_id"], student["username"], session_id),
    }


@router.post("/meeting-join-clicked/{session_id}")
def student_meeting_join_clicked(session_id: str, student: dict = Depends(require_student)):
    """Mark that the candidate explicitly clicked Join Meeting so Admin Live Tracking displays the session."""
    from datetime import datetime, timezone
    from app.realtime.admin_ws_manager import admin_ws_manager

    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    now = datetime.now(timezone.utc).isoformat()
    res = db.live_exams.update_one(
        {"tenant_id": tid, "username": uname, "session_id": session_id, "is_live": True},
        {"$set": {"candidate_join_clicked": True, "candidate_join_clicked_at": now, "updated_at": now}},
    )
    if res.matched_count:
        admin_ws_manager.schedule_broadcast(db, tid)
    return {"success": True, "marked": bool(res.matched_count)}


@router.post("/send-report")
async def student_send_report(
    username: str = Form(""),
    pdf_report: UploadFile = File(...),
    student: dict = Depends(require_student),
):
    """Email the downloaded PDF evaluation report to the authenticated student's registered email."""
    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    if username and username.strip() != uname:
        raise HTTPException(status_code=403, detail="Cannot email report for another user")

    user = db.users.find_one(
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"_id": 0, "email": 1, "name": 1},
    )
    if not user:
        raise HTTPException(status_code=404, detail="Student not found")

    student_email = (user.get("email") or "").strip()
    if not student_email:
        raise HTTPException(status_code=400, detail="No registered email address found for this user")

    tenant_doc = db.tenants.find_one({"tenant_id": tid}, {"_id": 0, "org_name": 1, "name": 1}) or {}
    org_name = tenant_doc.get("org_name") or tenant_doc.get("name") or ""

    pdf_content = await pdf_report.read()
    dispatched = await send_report_email_async(
        to_email=student_email,
        name=user.get("name") or uname,
        pdf_bytes=pdf_content,
        filename=pdf_report.filename or f"Report_{uname}.pdf",
        org_name=org_name,
    )
    if not dispatched:
        raise HTTPException(status_code=500, detail="Report downloaded, but failed to send email.")

    return {"success": True, "message": "Report emailed successfully!"}


MAX_RECORDING_BYTES = 250 * 1024 * 1024  # 250 MB safety cap


async def _save_student_recording(
    *,
    db,
    tenant_id: str,
    username: str,
    session_id: str,
    duration_sec: int,
    video: UploadFile,
    kind: str,
) -> dict:
    clean_sid = "".join(c for c in (session_id or "") if c.isalnum() or c in ("_", "-"))
    if not clean_sid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid session_id.")

    sess = await asyncio.to_thread(
        db.exam_sessions.find_one,
        {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
        {"_id": 0, "session_id": 1},
    )
    if not sess:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Exam session not found.")

    raw = await video.read()
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded recording is empty.")
    if len(raw) > MAX_RECORDING_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Recording exceeds 250 MB limit.")

    ext = Path(video.filename or "recording.webm").suffix.lower()
    if ext not in (".webm", ".mp4", ".mkv", ".ogg"):
        ext = ".webm"

    safe_user = "".join(c for c in username if c.isalnum() or c in ("_", "-", ".")) or "student"
    prefix = "screen" if kind == "screen" else "cam"
    rec_dir = settings.uploads_dir / "recordings" / tenant_id
    out_name = f"{prefix}_{safe_user}_{clean_sid}{ext}"
    out_path = rec_dir / out_name

    def _write_recording_bytes() -> None:
        rec_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)

    await asyncio.to_thread(_write_recording_bytes)

    rel_path = f"recordings/{tenant_id}/{out_name}"
    cam_fallback_rel = f"recordings/{tenant_id}/cam_{safe_user}_{clean_sid}{ext}" if kind == "screen" else None
    meta = await asyncio.to_thread(
        finalize_recording_file,
        settings.uploads_dir,
        rel_path,
        reported_duration_sec=duration_sec,
        audio_source_rel=cam_fallback_rel,
    )
    final_dur = meta["duration_sec"]
    size_mb = meta["size_mb"] or round(len(raw) / (1024 * 1024), 2)
    now = datetime.now(timezone.utc).isoformat()
    col_name = "screen_recordings" if kind == "screen" else "exam_recordings"

    await asyncio.to_thread(
        db[col_name].update_one,
        {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
        {
            "$set": {
                "tenant_id": tenant_id,
                "username": username,
                "session_id": clean_sid,
                "video_file": rel_path,
                "duration_sec": final_dur,
                "size_mb": size_mb,
                "has_audio": meta["has_audio"],
                "seekable_fixed": meta["seekable_fixed"],
                "submitted_at": now,
            }
        },
        upsert=True,
    )

    sub_patch = (
        {"has_screen": True, "screen_file": rel_path}
        if kind == "screen"
        else {"has_video": True, "video_file": rel_path}
    )
    await asyncio.to_thread(
        db.submissions.update_many,
        {"tenant_id": tenant_id, "username": username, "session_id": clean_sid},
        {"$set": sub_patch},
    )
    return {"video_file": rel_path, "size_mb": size_mb, "duration_sec": final_dur, "has_audio": meta["has_audio"]}


@router.post("/upload-recording")
async def student_upload_camera_recording(
    session_id: str = Form(...),
    duration_sec: int = Form(0),
    video: UploadFile = File(...),
    student: dict = Depends(require_student),
):
    """Save recorded student webcam+audio WebM for this attempt."""
    db = get_db()
    res = await _save_student_recording(
        db=db,
        tenant_id=student["tenant_id"],
        username=student["username"],
        session_id=session_id,
        duration_sec=duration_sec,
        video=video,
        kind="camera",
    )
    return {"success": True, **res}


@router.post("/upload-screen-recording")
async def student_upload_screen_recording(
    session_id: str = Form(...),
    duration_sec: int = Form(0),
    video: UploadFile = File(...),
    student: dict = Depends(require_student),
):
    """Save recorded student screen-share WebM for this attempt."""
    db = get_db()
    res = await _save_student_recording(
        db=db,
        tenant_id=student["tenant_id"],
        username=student["username"],
        session_id=session_id,
        duration_sec=duration_sec,
        video=video,
        kind="screen",
    )
    return {"success": True, **res}
