"""Protected student routes (JWT + student role required)."""
from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel

from app.auth.dependencies import require_student
from app.db import get_db
from app.services.email_service import send_report_email_async
from app.services.evaluation_service import run_session_ai_evaluation_task
from app.services.exam_session_service import end_exam_session, start_exam_session, submit_question_answer
from app.services.face_service import register_student_face, verify_student_face
from app.services.proctoring_service import record_proctor_event
from app.services.question_service import select_interview_questions_for_student
from app.services.settings_resolver import resolve_effective_student_settings, get_org_exam_settings
from app.services.timetable_service import resolve_student_timetable
from app.meetings.routes import prepare_and_dispatch_meeting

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


class StartExamPayload(BaseModel):
    total_questions: int = 10


class SubmitAnswerPayload(BaseModel):
    session_id: str
    question_id: int
    question_text: str = ""
    question_category: str = "General"
    answer: str = ""
    answered_count: int = 1
    next_question_index: int = 1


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


@router.get("/me")
async def student_profile(student: dict = Depends(require_student)):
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
async def student_exam_status(student: dict = Depends(require_student)):
    """Check pre-exam eligibility: termination, attempts, schedule window, and Face ID status."""
    db = get_db()
    tid = student["tenant_id"]
    fresh = db.users.find_one(
        {"tenant_id": tid, "username": student["username"], "role": "student"},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0},
    ) or student

    effective = resolve_effective_student_settings(db, tid, group_id=fresh.get("group_id"), student_doc=fresh)
    sched = resolve_student_timetable(db, tid, fresh)

    attempts_taken = int(fresh.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", fresh.get("max_attempts", 3)))
    is_terminated = bool(fresh.get("is_terminated", False))

    is_eligible = True
    block_reason = ""
    if is_terminated:
        is_eligible = False
        block_reason = fresh.get("termination_reason") or "Your account has been terminated. Contact your administrator."
    elif attempts_taken >= max_attempts:
        is_eligible = False
        block_reason = f"All exam attempts used ({attempts_taken}/{max_attempts}). Contact your administrator."
    elif not sched.get("can_take_exam"):
        is_eligible = False
        block_reason = sched.get("message") or "No active exam schedule right now."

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
    }


@router.post("/register-face")
async def student_register_face(body: RegisterFacePayload, student: dict = Depends(require_student)):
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


@router.post("/verify-face")
async def student_verify_face(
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
async def get_student_exam_questions(student: dict = Depends(require_student)):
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
async def student_start_exam(body: StartExamPayload, student: dict = Depends(require_student)):
    db = get_db()
    res = start_exam_session(db, student["tenant_id"], student["username"], body.total_questions)
    return {"success": True, **res}


@router.post("/submit-answer")
async def student_submit_answer(body: SubmitAnswerPayload, student: dict = Depends(require_student)):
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
    )
    return {"success": True, **res}


@router.post("/proctor-event")
async def student_proctor_event(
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


@router.post("/end-exam")
async def student_end_exam(
    body: EndExamPayload,
    background_tasks: BackgroundTasks,
    student: dict = Depends(require_student),
):
    db = get_db()
    tid = student["tenant_id"]
    uname = student["username"]
    res = end_exam_session(
        db=db,
        tenant_id=tid,
        username=uname,
        session_id=body.session_id,
        completed=body.completed,
        termination_reason=body.termination_reason,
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
async def student_get_evaluation(session_id: str, student: dict = Depends(require_student)):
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
