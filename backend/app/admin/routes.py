"""Protected Company / College Admin routes (strictly tenant-isolated by JWT tenant_id)."""
import asyncio
import csv
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from app.auth.dependencies import require_admin
from app.auth.password import hash_password
from app.config import settings
from app.db import get_db
from app.services.email_service import (
    is_smtp_configured,
    send_email_async,
    send_schedule_email_async,
    send_student_credentials_email_async,
)
from app.services.evaluation_service import (
    force_terminate_live_exam,
    get_attempt_full_details,
    re_evaluate_attempt,
)
from app.services.meeting_service import (
    create_open_google_meet,
    create_zoom_meeting,
    is_google_meet_api_configured,
    is_teams_api_configured,
    is_zoom_oauth_configured,
    send_bot_chat_notice,
    stop_bot_worker_session,
)
from app.services.settings_resolver import get_org_exam_settings
from app.services.question_service import (
    DifficultyCountsPayload,
    bulk_import_questions_records,
    create_question_record,
    delete_question_record,
    get_question_availability_counts,
    get_scoped_category_metadata,
    save_question_image,
    update_question_record,
)
from app.services.student_service import (
    bulk_import_students_records,
    create_student_record,
    delete_student_record,
    get_student_full_profile,
    update_student_record,
)
from app.services.template_service import get_template_path
from app.services.timetable_service import (
    delete_timetable as delete_timetable_record,
    save_timetable as save_timetable_record,
)

router = APIRouter(dependencies=[Depends(require_admin)])

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{2,64}$")
EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


class CreateStudentRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=160)
    group_id: Optional[str] = Field(default=None, max_length=64)
    send_email: bool = False

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not EMAIL_RE.match(cleaned):
            raise ValueError("Invalid email address")
        return cleaned


class UpdateStudentRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    email: Optional[str] = Field(default=None, min_length=5, max_length=160)
    max_attempts: Optional[int] = Field(default=None, ge=1, le=20)
    is_terminated: Optional[bool] = None
    reset_face_id: bool = False
    reset_voice_id: bool = False
    reset_attempts: bool = False
    group_id: Optional[str] = Field(default=None, max_length=64)
    preferred_categories: Optional[List[str]] = None
    total_questions: Optional[int] = Field(default=None, ge=1, le=100)
    difficulty_counts: Optional[DifficultyCountsPayload] = None
    clear_question_override: bool = False

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not EMAIL_RE.match(cleaned):
            raise ValueError("Invalid email address")
        return cleaned


class QuestionAvailabilityPayload(BaseModel):
    group_id: Optional[str] = Field(default=None, max_length=64)
    selected_categories: List[str] = Field(default_factory=list)
    student_username: Optional[str] = Field(default=None, max_length=64)


class QuestionPayload(BaseModel):
    question: str = Field(..., min_length=5, max_length=2000)
    category: str = Field(default="General", min_length=1, max_length=80)
    difficulty: Literal["Easy", "Medium", "Hard"] = "Medium"
    keywords: List[str] = Field(default_factory=list)
    class_name: str = Field(default="General", max_length=80)
    hide_from_student: bool = False
    send_text_only_to_ai: bool = False


class NamePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


class TimetablePayload(BaseModel):
    target_id: str = Field(default="global", min_length=1, max_length=64)
    start_time: str = Field(..., min_length=5, max_length=64)
    end_time: str = Field(..., min_length=5, max_length=64)
    topics: List[str] = Field(default_factory=list)
    is_active: bool = True
    conferencing_provider: Optional[Literal["web_portal", "zoom", "google_meet", "teams"]] = None
    meeting_link: str = Field(default="", max_length=500)
    use_auto_create_room: Optional[bool] = None
    send_email: bool = False


class BulkTimetablePayload(BaseModel):
    usernames: List[str] = Field(..., min_length=1, max_length=200)
    start_time: str = Field(..., min_length=5, max_length=64)
    end_time: str = Field(..., min_length=5, max_length=64)
    topics: List[str] = Field(default_factory=list)
    is_active: bool = True
    conferencing_provider: Optional[Literal["web_portal", "zoom", "google_meet", "teams"]] = None
    meeting_link: str = Field(default="", max_length=500)
    use_auto_create_room: Optional[bool] = None
    send_email: bool = False


class TenantExamSettingsPayload(BaseModel):
    conferencing_provider: Literal["web_portal", "zoom", "google_meet", "teams"] = "web_portal"
    zoom_meeting_link: str = Field(default="", max_length=400)
    google_meet_link: str = Field(default="", max_length=400)
    teams_meeting_link: str = Field(default="", max_length=400)
    question_timer_sec: int = Field(default=300, ge=30, le=3600)
    allow_typing: bool = True
    max_attempts_default: int = Field(default=3, ge=1, le=20)
    max_warnings: int = Field(default=5, ge=1, le=20)
    pass_score_threshold: int = Field(default=55, ge=1, le=100)
    excellent_score_threshold: int = Field(default=70, ge=1, le=100)
    record_camera: bool = False
    record_screen: bool = False


@router.get("/me")
def admin_profile(admin: dict = Depends(require_admin)):
    db = get_db()
    photo_path = str(admin.get("admin_photo_path") or "").strip()
    if not photo_path and admin.get("tenant_id"):
        tenant_doc = db.tenants.find_one({"tenant_id": admin["tenant_id"]}, {"_id": 0, "admin_photo_path": 1}) or {}
        photo_path = str(tenant_doc.get("admin_photo_path") or "").strip()
    return {"success": True, "admin": {**admin, "admin_photo_path": photo_path}}


def _compute_grade_breakdown(db: Any, tid: str) -> Dict[str, Any]:
    """Aggregate per-candidate latest graded or terminated outcome against org thresholds."""
    org_settings = get_org_exam_settings(db, tid)
    pass_th = int(org_settings.get("pass_score_threshold", 55))
    exc_th = max(pass_th + 1, int(org_settings.get("excellent_score_threshold", 70)))

    counts = {
        "excellent": 0,
        "pass": 0,
        "needs_review": 0,
        "flagged_terminated": 0,
    }

    students = list(
        db.users.find(
            {"tenant_id": tid, "role": "student"},
            {"_id": 0, "username": 1},
        )
    )
    student_names = {str(s.get("username") or "").strip() for s in students if s.get("username")}
    if not student_names:
        return {
            **counts,
            "total_graded": 0,
            "pass_threshold": pass_th,
            "excellent_threshold": exc_th,
        }

    exam_sessions_coll = getattr(db, "exam_sessions", None)
    evals_coll = getattr(db, "evaluations", None)

    latest_sess_by_user: Dict[str, Dict[str, Any]] = {}
    if exam_sessions_coll is not None:
        for s in exam_sessions_coll.find(
            {"tenant_id": tid},
            {"_id": 0, "username": 1, "session_id": 1, "status": 1, "score": 1, "decision": 1, "started_at": 1, "ended_at": 1},
        ):
            uname = str(s.get("username") or "").strip()
            st = str(s.get("status") or "").strip().lower()
            if uname not in student_names or st not in ("completed", "terminated"):
                continue
            ts = str(s.get("ended_at") or s.get("started_at") or "")
            prev = latest_sess_by_user.get(uname)
            prev_ts = str((prev or {}).get("ended_at") or (prev or {}).get("started_at") or "")
            if prev is None or ts >= prev_ts:
                latest_sess_by_user[uname] = s

    eval_by_sid: Dict[str, Dict[str, Any]] = {}
    latest_eval_by_user: Dict[str, Dict[str, Any]] = {}
    if evals_coll is not None:
        for ev in evals_coll.find(
            {"tenant_id": tid},
            {"_id": 0, "username": 1, "session_id": 1, "status": 1, "done": 1, "final_result": 1, "evaluated_at": 1, "started_at": 1},
        ):
            uname = str(ev.get("username") or "").strip()
            if uname not in student_names:
                continue
            if str(ev.get("status") or "").lower() != "done" and not ev.get("done"):
                continue
            sid = str(ev.get("session_id") or "").strip()
            if sid:
                eval_by_sid[sid] = ev
            ts = str(ev.get("evaluated_at") or ev.get("started_at") or "")
            prev = latest_eval_by_user.get(uname)
            prev_ts = str((prev or {}).get("evaluated_at") or (prev or {}).get("started_at") or "")
            if prev is None or ts >= prev_ts:
                latest_eval_by_user[uname] = ev

    for uname in student_names:
        sess = latest_sess_by_user.get(uname)
        if sess and str(sess.get("status") or "").lower() == "terminated":
            counts["flagged_terminated"] += 1
            continue

        sid = str((sess or {}).get("session_id") or "").strip()
        ev = eval_by_sid.get(sid) if sid else None
        if ev is None and sess is None:
            ev = latest_eval_by_user.get(uname)
        if sess is None and ev is None:
            continue

        fr = (ev or {}).get("final_result") or {}
        decision = str(fr.get("decision") or (sess or {}).get("decision") or "").strip()
        grade = str(fr.get("grade") or "").strip()
        raw_score = fr.get("adjusted_score")
        if raw_score is None and sess is not None:
            raw_score = sess.get("score")

        if decision == "Needs Review" or grade in ("Pending", "Incomplete"):
            counts["needs_review"] += 1
            continue

        try:
            score_val = float(raw_score) if raw_score is not None else None
        except (TypeError, ValueError):
            score_val = None

        if score_val is not None:
            if score_val >= exc_th:
                counts["excellent"] += 1
            elif score_val >= pass_th:
                counts["pass"] += 1
            else:
                counts["needs_review"] += 1
        elif decision == "Selected":
            counts["pass"] += 1
        else:
            counts["needs_review"] += 1

    total_graded = sum(counts.values())
    return {
        **counts,
        "total_graded": total_graded,
        "pass_threshold": pass_th,
        "excellent_threshold": exc_th,
    }


@router.get("/dashboard-stats")
def dashboard_stats(admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    subs = list(db.submissions.find({"tenant_id": tid}, {"_id": 0, "score": 1}))
    scores = [float(s["score"]) for s in subs if isinstance(s.get("score"), (int, float))]
    avg_score = round(sum(scores) / len(scores), 2) if scores else 0
    return {
        "success": True,
        "tenant_id": tid,
        "total_students": db.users.count_documents({"tenant_id": tid, "role": "student"}),
        "total_groups": db.batches.count_documents({"tenant_id": tid}),
        "total_questions": db.questions.count_documents({"tenant_id": tid}),
        "total_categories": db.categories.count_documents({"tenant_id": tid}),
        "total_classes": db.classes.count_documents({"tenant_id": tid}),
        "total_submissions": len(subs),
        "active_exams": db.live_exams.count_documents({"tenant_id": tid, "is_live": True}),
        "average_score": avg_score,
        "grade_breakdown": _compute_grade_breakdown(db, tid),
    }


# ─── STUDENTS (Tenant-Isolated) ─────────────────────────────────────────────
@router.get("/students")
def list_students(admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    students = list(
        db.users.find(
            {"tenant_id": tid, "role": "student"},
            {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
        ).sort("created_at", -1)
    )
    return {"success": True, "tenant_id": tid, "students": students}


def _resolve_org_email_meta(db, tid: str, admin: dict) -> tuple[str, str]:
    tenant_doc = db.tenants.find_one({"tenant_id": tid}, {"_id": 0, "org_name": 1, "name": 1, "admin_email": 1}) or {}
    org_name = tenant_doc.get("org_name") or tenant_doc.get("name") or tid
    reply_to = (admin.get("email") or tenant_doc.get("admin_email") or "").strip()
    return org_name, reply_to


@router.post("/students", status_code=status.HTTP_201_CREATED)
async def create_student(body: CreateStudentRequest, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    doc, raw_password = create_student_record(
        db=db,
        tenant_id=tid,
        name=body.name,
        email=body.email,
        group_id=body.group_id.strip() if body.group_id else None,
    )

    email_sent = False
    if body.send_email and doc.get("email"):
        org_name, reply_to = _resolve_org_email_meta(db, tid, admin)
        email_sent = await send_student_credentials_email_async(
            to_email=doc["email"],
            candidate_name=doc.get("name") or doc["username"],
            org_name=org_name,
            tenant_id=tid,
            username=doc["username"],
            raw_password=raw_password,
            group_name=doc.get("group_name") or "Individual",
            reply_to=reply_to,
        )

    return {
        "success": True,
        "student": doc,
        "generated_credentials": {"username": doc["username"], "password": raw_password},
        "email_sent": email_sent,
    }


@router.get("/students/{username}/profile")
def get_student_profile(username: str, admin: dict = Depends(require_admin)):
    db = get_db()
    data = get_student_full_profile(db, admin["tenant_id"], username)
    return {"success": True, **data}


@router.put("/students/{username}")
def update_student(username: str, body: UpdateStudentRequest, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    updated = update_student_record(
        db=db,
        tenant_id=tid,
        username=username,
        name=body.name,
        email=body.email,
        max_attempts=body.max_attempts,
        is_terminated=body.is_terminated,
        reset_face_id=body.reset_face_id,
        reset_voice_id=body.reset_voice_id,
        reset_attempts=body.reset_attempts,
        group_id_provided="group_id" in body.model_fields_set,
        group_id=body.group_id.strip() if body.group_id else None,
        preferred_categories=body.preferred_categories,
        total_questions_provided="total_questions" in body.model_fields_set,
        total_questions=body.total_questions,
        difficulty_counts=body.difficulty_counts.model_dump() if body.difficulty_counts is not None else None,
        clear_question_override=body.clear_question_override,
    )
    return {"success": True, "student": updated}


@router.post("/students/{username}/reset")
def reset_student_attempts(username: str, admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    res = db.users.update_one(
        {"tenant_id": tid, "username": username, "role": "student"},
        {"$set": {"attempts_taken": 0, "is_terminated": False, "termination_reason": "", "terminated_at": ""}},
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found in your organization")
    return {"success": True, "message": f"Reset attempts for {username}"}


@router.delete("/students/{username}")
def delete_student(username: str, admin: dict = Depends(require_admin)):
    db = get_db()
    delete_student_record(db, admin["tenant_id"], username)
    return {"success": True, "message": f"Deleted student {username}"}


# ─── QUESTIONS (Tenant-Isolated) ────────────────────────────────────────────
@router.get("/questions")
def list_questions(
    group_id: Optional[str] = Query(default=None, max_length=64),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    tid = admin["tenant_id"]
    query: dict = {"tenant_id": tid}
    if group_id is not None and group_id.strip():
        gid = group_id.strip()
        query["group_id"] = None if gid == "__org__" else gid
    questions = list(db.questions.find(query, {"_id": 0}).sort("question_id", 1))
    return {"success": True, "questions": questions}


@router.post("/questions", status_code=status.HTTP_201_CREATED)
async def create_question(
    question: str = Form(...),
    category: str = Form(default="General"),
    difficulty: str = Form(default="Medium"),
    class_name: str = Form(default="General"),
    group_id: Optional[str] = Form(default=None),
    keywords: str = Form(default=""),
    hide_from_student: bool = Form(default=False),
    send_text_only_to_ai: bool = Form(default=False),
    image: Optional[UploadFile] = File(default=None),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    tid = admin["tenant_id"]
    image_url = None
    if image and image.filename:
        image_url = save_question_image(tid, image.filename, await image.read())

    doc = create_question_record(
        db=db,
        tenant_id=tid,
        question=question,
        category=category,
        difficulty=difficulty,
        class_name=class_name,
        group_id=group_id,
        keywords=[k.strip() for k in keywords.split(",") if k.strip()],
        hide_from_student=hide_from_student,
        send_text_only_to_ai=send_text_only_to_ai,
        image_url=image_url,
    )
    return {"success": True, "question": doc}


@router.put("/questions/{question_id}")
async def update_question(
    question_id: int,
    question: str = Form(...),
    category: str = Form(default="General"),
    difficulty: str = Form(default="Medium"),
    class_name: str = Form(default="General"),
    group_id: Optional[str] = Form(default=None),
    keywords: str = Form(default=""),
    hide_from_student: bool = Form(default=False),
    send_text_only_to_ai: bool = Form(default=False),
    clear_image: bool = Form(default=False),
    image: Optional[UploadFile] = File(default=None),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    tid = admin["tenant_id"]
    image_url = None
    if image and image.filename:
        image_url = save_question_image(tid, image.filename, await image.read())

    updated = update_question_record(
        db=db,
        tenant_id=tid,
        question_id=question_id,
        question=question,
        category=category,
        difficulty=difficulty,
        class_name=class_name,
        group_id=group_id,
        keywords=[k.strip() for k in keywords.split(",") if k.strip()],
        hide_from_student=hide_from_student,
        send_text_only_to_ai=send_text_only_to_ai,
        image_url=image_url,
        clear_image=clear_image,
    )
    return {"success": True, "question": updated}


@router.delete("/questions/{question_id}")
def delete_question(question_id: int, admin: dict = Depends(require_admin)):
    db = get_db()
    delete_question_record(db, admin["tenant_id"], question_id)
    return {"success": True}


@router.post("/questions/availability")
def question_availability(body: QuestionAvailabilityPayload, admin: dict = Depends(require_admin)):
    """Return available question counts (total, easy/L1, medium/L2, hard/L3) for the chosen categories & scope."""
    db = get_db()
    tid = admin["tenant_id"]
    gid = body.group_id.strip() if body.group_id else None
    clean_cats = [c.strip() for c in body.selected_categories if c and c.strip()]

    group_cats: Optional[List[str]] = None
    student_cats: Optional[List[str]] = None
    if body.student_username:
        stu = db.users.find_one({"tenant_id": tid, "username": body.student_username.strip(), "role": "student"}, {"_id": 0, "group_id": 1})
        if stu and stu.get("group_id") and not gid:
            gid = stu["group_id"]
        if gid:
            grp = db.batches.find_one({"tenant_id": tid, "group_id": gid}, {"_id": 0, "settings": 1})
            group_cats = ((grp or {}).get("settings") or {}).get("selected_categories") or []
        student_cats = clean_cats

    counts = get_question_availability_counts(
        db,
        tid,
        group_id=gid,
        selected_categories=clean_cats if not body.student_username else None,
        group_categories=group_cats,
        student_categories=student_cats,
    )
    return {"success": True, **counts}


# ─── CATEGORIES & CLASSES (Tenant-Isolated) ─────────────────────────────────
@router.get("/categories")
def list_categories(admin: dict = Depends(require_admin)):
    db = get_db()
    rows = [d["name"] for d in db.categories.find({"tenant_id": admin["tenant_id"]}, {"_id": 0, "name": 1}).sort("name", 1)]
    return {"success": True, "categories": rows}


@router.get("/categories/scoped")
def list_scoped_categories(
    group_id: Optional[str] = Query(default=None, max_length=64),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    items = get_scoped_category_metadata(db, admin["tenant_id"], group_id=group_id.strip() if group_id else None)
    return {"success": True, "categories": items}


@router.post("/categories", status_code=status.HTTP_201_CREATED)
def add_category(body: NamePayload, admin: dict = Depends(require_admin)):
    db = get_db()
    name = body.name.strip()
    db.categories.update_one(
        {"tenant_id": admin["tenant_id"], "name": name},
        {"$setOnInsert": {"tenant_id": admin["tenant_id"], "name": name}},
        upsert=True,
    )
    return {"success": True, "name": name}


@router.delete("/categories/{name}")
def delete_category(name: str, admin: dict = Depends(require_admin)):
    db = get_db()
    db.categories.delete_one({"tenant_id": admin["tenant_id"], "name": name})
    return {"success": True}


@router.get("/classes")
def list_classes(admin: dict = Depends(require_admin)):
    db = get_db()
    rows = [d["name"] for d in db.classes.find({"tenant_id": admin["tenant_id"]}, {"_id": 0, "name": 1}).sort("name", 1)]
    return {"success": True, "classes": rows}


@router.post("/classes", status_code=status.HTTP_201_CREATED)
def add_class(body: NamePayload, admin: dict = Depends(require_admin)):
    db = get_db()
    name = body.name.strip()
    db.classes.update_one(
        {"tenant_id": admin["tenant_id"], "name": name},
        {"$setOnInsert": {"tenant_id": admin["tenant_id"], "name": name}},
        upsert=True,
    )
    return {"success": True, "name": name}


# ─── TIMETABLE & TENANT EXAM SETTINGS ───────────────────────────────────────
@router.get("/timetable")
def get_timetables(admin: dict = Depends(require_admin)):
    db = get_db()
    rows = list(db.timetables.find({"tenant_id": admin["tenant_id"]}, {"_id": 0}))
    return {"success": True, "timetables": rows}


@router.get("/timetable/{target_id}")
def get_single_timetable(target_id: str, admin: dict = Depends(require_admin)):
    db = get_db()
    row = db.timetables.find_one({"tenant_id": admin["tenant_id"], "target_id": target_id}, {"_id": 0})
    return {"success": True, "timetable": row}


async def _save_and_dispatch_timetable_target(
    *,
    db,
    tid: str,
    admin: dict,
    target_id: str,
    start_time: str,
    end_time: str,
    topics: List[str],
    is_active: bool,
    conferencing_provider: Optional[str],
    meeting_link: str,
    send_email: bool,
    use_auto_create_room: Optional[bool] = None,
) -> dict:
    import asyncio

    org_settings = get_org_exam_settings(db, tid)
    provider = (conferencing_provider or org_settings.get("conferencing_provider") or "web_portal").strip()

    explicit_link = (meeting_link or "").strip()
    can_auto = (
        (provider == "zoom" and is_zoom_oauth_configured())
        or (provider == "google_meet" and is_google_meet_api_configured())
        or (provider == "teams" and is_teams_api_configured())
    )
    want_auto = (
        bool(can_auto and not explicit_link)
        if use_auto_create_room is None
        else bool(use_auto_create_room and can_auto and not explicit_link)
    )

    doc = save_timetable_record(
        db=db,
        tenant_id=tid,
        target_id=target_id,
        start_time=start_time,
        end_time=end_time,
        topics=topics,
        is_active=is_active,
        conferencing_provider=provider,
        meeting_link=explicit_link,
        auto_create_room=want_auto,
    )
    auto_created_meeting = bool(doc.get("auto_create_room"))

    emails_sent = 0
    recipients_count = 0
    smtp_ready = is_smtp_configured()
    if send_email and target_id != "global":
        tenant_doc = db.tenants.find_one({"tenant_id": tid}, {"_id": 0, "org_name": 1, "name": 1, "admin_email": 1}) or {}
        org_name = tenant_doc.get("org_name") or tenant_doc.get("name") or tid
        reply_to = (admin.get("email") or tenant_doc.get("admin_email") or "").strip()

        student_doc = db.users.find_one(
            {"tenant_id": tid, "username": target_id, "role": "student"},
            {"_id": 0, "username": 1, "name": 1, "email": 1, "face_registered": 1},
        )
        recipients = [student_doc] if student_doc else list(
            db.users.find(
                {"tenant_id": tid, "group_id": target_id, "role": "student"},
                {"_id": 0, "username": 1, "name": 1, "email": 1, "face_registered": 1},
            )
        )
        recipients_count = len([r for r in recipients if r and r.get("email")])
        tasks = [
            send_schedule_email_async(
                to_email=r["email"],
                candidate_name=r.get("name") or r.get("username") or target_id,
                org_name=org_name,
                start_time=doc["start_time"],
                end_time=doc["end_time"],
                provider=doc["conferencing_provider"],
                meeting_link=doc.get("meeting_link", ""),
                topics=doc.get("topics", []),
                tenant_id=tid,
                username=r.get("username") or target_id,
                face_registered=bool(r.get("face_registered", False)),
                meeting_id=doc.get("meeting_id", ""),
                passcode=doc.get("zoom_passcode", ""),
                reply_to=reply_to,
            )
            for r in recipients
            if r and r.get("email")
        ]
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            emails_sent = sum(1 for res in results if res is True)

    return {
        "timetable": doc,
        "emails_sent": emails_sent,
        "recipients_count": recipients_count,
        "smtp_configured": smtp_ready,
        "auto_created_meeting": auto_created_meeting,
    }


@router.post("/timetable")
async def save_timetable(body: TimetablePayload, admin: dict = Depends(require_admin)):
    db = get_db()
    res = await _save_and_dispatch_timetable_target(
        db=db,
        tid=admin["tenant_id"],
        admin=admin,
        target_id=body.target_id.strip(),
        start_time=body.start_time,
        end_time=body.end_time,
        topics=body.topics,
        is_active=body.is_active,
        conferencing_provider=body.conferencing_provider,
        meeting_link=body.meeting_link,
        send_email=body.send_email,
        use_auto_create_room=body.use_auto_create_room,
    )
    return {"success": True, **res}


@router.post("/timetable/bulk-set")
async def bulk_set_timetables(body: BulkTimetablePayload, admin: dict = Depends(require_admin)):
    """Schedule multiple selected individual students in the admin's organization at once."""
    db = get_db()
    tid = admin["tenant_id"]
    clean_usernames = list(dict.fromkeys(u.strip() for u in body.usernames if u and u.strip()))
    if not clean_usernames:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one username is required.")

    scheduled: List[str] = []
    failed: List[dict] = []
    total_emails = 0
    total_recipients = 0
    smtp_ready = is_smtp_configured()

    for uname in clean_usernames:
        exists = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 1})
        if not exists:
            failed.append({"username": uname, "reason": "Student not found in your organization"})
            continue
        try:
            res = await _save_and_dispatch_timetable_target(
                db=db,
                tid=tid,
                admin=admin,
                target_id=uname,
                start_time=body.start_time,
                end_time=body.end_time,
                topics=body.topics,
                is_active=body.is_active,
                conferencing_provider=body.conferencing_provider,
                meeting_link=body.meeting_link,
                send_email=body.send_email,
                use_auto_create_room=body.use_auto_create_room,
            )
        except HTTPException as exc:
            failed.append({"username": uname, "reason": str(exc.detail or f"HTTP {exc.status_code}")})
            continue
        except Exception as exc:
            failed.append({"username": uname, "reason": str(exc)})
            continue
        scheduled.append(uname)
        total_emails += int(res.get("emails_sent") or 0)
        total_recipients += int(res.get("recipients_count") or 0)

    return {
        "success": len(scheduled) > 0,
        "scheduled_count": len(scheduled),
        "scheduled": scheduled,
        "failed": failed,
        "emails_sent": total_emails,
        "recipients_count": total_recipients,
        "smtp_configured": smtp_ready,
    }


@router.delete("/timetable/{target_id}")
@router.delete("/timetable/{target_id}")
def remove_timetable(target_id: str, admin: dict = Depends(require_admin)):
    db = get_db()
    delete_timetable_record(db, admin["tenant_id"], target_id)
    return {"success": True}


def _default_tenant_exam_settings() -> dict:
    return {
        "conferencing_provider": "web_portal",
        "zoom_meeting_link": "",
        "google_meet_link": "",
        "teams_meeting_link": "",
        "question_timer_sec": settings.default_question_timer_sec,
        "allow_typing": True,
        "max_attempts_default": 3,
        "max_warnings": settings.default_max_warnings,
        "pass_score_threshold": settings.exam_pass_score_threshold,
        "excellent_score_threshold": settings.exam_excellent_score_threshold,
        "record_camera": False,
        "record_screen": False,
    }


@router.get("/exam-settings")
def get_tenant_exam_settings(admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    defaults = _default_tenant_exam_settings()
    doc = db.tenant_settings.find_one({"tenant_id": tid}, {"_id": 0, "tenant_id": 0, "updated_at": 0})
    if doc:
        defaults.update(doc)
    return {
        "success": True,
        "settings": defaults,
        "capabilities": {
            "zoom_auto": is_zoom_oauth_configured(),
            "google_meet_auto": is_google_meet_api_configured(),
            "teams_auto": is_teams_api_configured(),
            "smtp_configured": is_smtp_configured(),
        },
    }


@router.put("/exam-settings")
def save_tenant_exam_settings(body: TenantExamSettingsPayload, admin: dict = Depends(require_admin)):
    if body.excellent_score_threshold < body.pass_score_threshold:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Excellent score threshold must be >= Pass score threshold",
        )
    db = get_db()
    tid = admin["tenant_id"]
    data = body.model_dump()
    db.tenant_settings.update_one(
        {"tenant_id": tid},
        {"$set": {**data, "tenant_id": tid, "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )
    return {"success": True, "settings": data, "message": "Organization exam settings saved."}


@router.delete("/exam-settings")
def reset_tenant_exam_settings(admin: dict = Depends(require_admin)):
    """Reset organization settings back to platform defaults."""
    db = get_db()
    db.tenant_settings.delete_one({"tenant_id": admin["tenant_id"]})
    return {
        "success": True,
        "settings": _default_tenant_exam_settings(),
        "message": "Settings reset to platform defaults.",
    }


# ─── SUBMISSIONS & LIVE TRACKING (Tenant-Isolated) ──────────────────────────
@router.get("/submissions")
def list_submissions(admin: dict = Depends(require_admin)):
    db = get_db()
    rows = list(db.submissions.find({"tenant_id": admin["tenant_id"]}, {"_id": 0}).sort("submitted_at", -1))
    return {"success": True, "submissions": rows}


@router.get("/live-exams")
def list_live_exams(admin: dict = Depends(require_admin)):
    from app.services.exam_session_service import cleanup_stale_live_exams

    db = get_db()
    tid = admin["tenant_id"]
    cleanup_stale_live_exams(db, tenant_id=tid, notify_admin=False)
    rows = list(db.live_exams.find({"tenant_id": tid, "is_live": True}, {"_id": 0}))
    return {"success": True, "exams": rows}


@router.get("/live-exams/{username}/logs")
def get_live_exam_logs(
    username: str,
    session_id: Optional[str] = Query(default=None),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    tid = admin["tenant_id"]
    target_sid = (session_id or "").strip()
    if not target_sid:
        live = db.live_exams.find_one(
            {"tenant_id": tid, "username": username, "is_live": True},
            {"_id": 0, "session_id": 1},
        )
        target_sid = str((live or {}).get("session_id") or "").strip()
    if not target_sid:
        return {"success": True, "logs": []}

    proctoring = list(
        db.proctoring_logs.find(
            {"tenant_id": tid, "username": username, "session_id": target_sid},
            {"_id": 0},
        )
        .sort("timestamp", -1)
        .limit(50)
    )
    return {"success": True, "logs": proctoring}


@router.post("/live-exams/{username}/terminate")
async def terminate_live_exam(username: str, admin: dict = Depends(require_admin)):
    from app.realtime.webrtc_signaling import signaling_manager

    db = get_db()
    await asyncio.to_thread(force_terminate_live_exam, db, admin["tenant_id"], username)
    await stop_bot_worker_session(admin["tenant_id"], username)
    await signaling_manager.unregister_bot(admin["tenant_id"], username)
    return {"success": True, "message": f"Terminated live exam for {username}"}


@router.post("/live-exams/{username}/talk-message")
async def send_live_proctor_message(
    username: str,
    message: str = Form(...),
    admin: dict = Depends(require_admin),
):
    """Send an instant proctor message to a live candidate (bot chat + WebRTC intercom notification)."""
    from app.realtime.webrtc_signaling import signaling_manager

    clean = message.strip()
    if not clean:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message cannot be empty.")

    tid = admin["tenant_id"]
    bot_res = await send_bot_chat_notice(tid, username, f"[Proctor] {clean}")
    await signaling_manager.relay_from_admin(tid, username, {"type": "proctor-message", "message": clean})
    return {"success": True, "bot_sent": bool(bot_res.get("sent"))}


@router.get("/attempts/{username}/{session_id}")
def get_attempt_preview(username: str, session_id: str, admin: dict = Depends(require_admin)):
    db = get_db()
    details = get_attempt_full_details(db, admin["tenant_id"], username, session_id)
    return {"success": True, **details}


@router.post("/evaluation/re-evaluate")
async def re_evaluate_student_attempt(
    username: str = Form(...),
    session_id: str = Form(...),
    admin: dict = Depends(require_admin),
):
    db = get_db()
    updated = await re_evaluate_attempt(db, admin["tenant_id"], username.strip(), session_id.strip())
    return {"success": True, "evaluation": updated}


# ─── BULK IMPORT (CSV / Excel for Students & Questions, Tenant-Isolated) ─────
@router.get("/bulk-import/templates/{kind}")
def download_bulk_template(
    kind: Literal["students", "questions"],
    admin: dict = Depends(require_admin),
):
    path = get_template_path(kind)
    return FileResponse(
        path=str(path),
        filename=f"{kind}_import_template.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/bulk-import/students")
async def bulk_import_students(
    file: UploadFile = File(...),
    group_id: Optional[str] = Query(default=None, max_length=64),
    send_email: bool = Query(default=True),
    admin: dict = Depends(require_admin),
):
    raw_bytes = await file.read()
    db = get_db()
    tid = admin["tenant_id"]
    res = await asyncio.to_thread(
        bulk_import_students_records,
        db=db,
        tenant_id=tid,
        raw_bytes=raw_bytes,
        filename=file.filename or "students.csv",
        group_id=group_id.strip() if group_id else None,
        include_created=send_email,
    )

    created_students = res.pop("created_students", [])
    emails_sent = 0
    smtp_ready = is_smtp_configured()
    if send_email and smtp_ready and created_students:
        org_name, reply_to = await asyncio.to_thread(_resolve_org_email_meta, db, tid, admin)
        sem = asyncio.Semaphore(10)

        async def _send_one(item: dict) -> bool:
            doc = item["doc"]
            if not doc.get("email"):
                return False
            async with sem:
                return await send_student_credentials_email_async(
                    to_email=doc["email"],
                    candidate_name=doc.get("name") or doc["username"],
                    org_name=org_name,
                    tenant_id=tid,
                    username=doc["username"],
                    raw_password=item["raw_password"],
                    group_name=doc.get("group_name") or "Individual",
                    reply_to=reply_to,
                )

        results = await asyncio.gather(*[_send_one(item) for item in created_students], return_exceptions=True)
        emails_sent = sum(1 for ok in results if ok is True)

    res["emails_sent"] = emails_sent
    res["smtp_configured"] = smtp_ready
    return res


@router.post("/bulk-import/questions")
async def bulk_import_questions(
    file: UploadFile = File(...),
    group_id: Optional[str] = Query(default=None, max_length=64),
    admin: dict = Depends(require_admin),
):
    raw_bytes = await file.read()
    db = get_db()
    return await asyncio.to_thread(
        bulk_import_questions_records,
        db=db,
        tenant_id=admin["tenant_id"],
        raw_bytes=raw_bytes,
        filename=file.filename or "questions.csv",
        group_id=group_id.strip() if group_id else None,
    )
