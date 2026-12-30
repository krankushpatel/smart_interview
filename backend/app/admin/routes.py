"""Protected Company / College Admin routes (strictly tenant-isolated by JWT tenant_id)."""
import asyncio
import csv
import io
import math
import re
from datetime import datetime, timedelta, timezone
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
    summarize_attempt_questions,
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
from app.services.settings_resolver import (
    DEFAULT_ORG_TIMETABLE,
    get_org_exam_settings,
    normalize_org_timetable,
)
from app.services.question_service import (
    DifficultyCountsPayload,
    bulk_import_questions_records,
    create_question_record,
    delete_question_record,
    get_question_availability_counts,
    get_scoped_category_metadata,
    remove_question_from_group,
    save_question_image,
    update_question_record,
)
from app.services.spreadsheet_utils import ALLOWED_SPREADSHEET_EXTENSIONS
from app.services.student_service import (
    apply_student_attempt_defaults,
    bulk_delete_student_records,
    bulk_import_students_records,
    create_student_record,
    delete_student_record,
    get_student_full_profile,
    get_tenant_default_max_attempts,
    parse_attempt_number,
    resolve_attempt_platform,
    resolve_user_attempt_numbers,
    should_include_attempt_session,
    update_student_record,
)
from app.services.template_service import get_template_path
from app.services.timetable_service import (
    consume_student_slot_on_attempt_end,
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
    send_email: bool = True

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
    question_timer_sec: Optional[int] = Field(default=None, ge=30, le=3600)
    clear_timer_override: bool = False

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


class BulkDeleteStudentsRequest(BaseModel):
    usernames: List[str] = Field(..., min_length=1)


class TimetablePayload(BaseModel):
    target_id: str = Field(default="global", min_length=1, max_length=64)
    start_time: str = Field(..., min_length=5, max_length=64)
    end_time: str = Field(..., min_length=5, max_length=64)
    topics: List[str] = Field(default_factory=list)
    is_active: bool = True
    conferencing_provider: Optional[Literal["web_portal", "zoom", "google_meet", "teams"]] = None
    meeting_link: str = Field(default="", max_length=8000)
    meeting_links: Optional[List[str]] = None
    use_auto_create_room: Optional[bool] = None
    send_email: bool = False


class BulkTimetablePayload(BaseModel):
    usernames: List[str] = Field(..., min_length=1, max_length=200)
    start_time: str = Field(..., min_length=5, max_length=64)
    end_time: str = Field(..., min_length=5, max_length=64)
    topics: List[str] = Field(default_factory=list)
    is_active: bool = True
    conferencing_provider: Optional[Literal["web_portal", "zoom", "google_meet", "teams"]] = None
    meeting_link: str = Field(default="", max_length=8000)
    meeting_links: Optional[List[str]] = None
    use_auto_create_room: Optional[bool] = None
    send_email: bool = False


class OrgTimetablePayload(BaseModel):
    timezone: str = Field(default="Asia/Kolkata", min_length=2, max_length=64)
    working_days: List[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5])
    start_time: str = Field(default="09:00", min_length=5, max_length=5)
    end_time: str = Field(default="18:00", min_length=5, max_length=5)
    advance_booking_days: int = Field(default=15, ge=1, le=60)
    portal_max_duration_minutes: int = Field(default=60, ge=30, le=60)
    slot_gap_minutes: int = Field(default=5, ge=0, le=30)


class TenantExamSettingsPayload(BaseModel):
    conferencing_provider: Literal["web_portal", "zoom", "google_meet", "teams"] = "web_portal"
    zoom_meeting_link: str = Field(default="", max_length=400)
    google_meet_link: str = Field(default="", max_length=400)
    teams_meeting_link: str = Field(default="", max_length=400)
    schedule_selection_mode: Literal["admin", "student"] = "admin"
    org_timetable: OrgTimetablePayload = Field(default_factory=OrgTimetablePayload)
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


def _parse_attempt_filter(attempt: Any) -> Optional[int]:
    """Parse 'latest' (None) or a positive integer attempt filter; handle FastAPI Query defaults cleanly."""
    if attempt is None:
        return None
    if isinstance(attempt, bool):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="attempt must be 'latest' or a positive integer >= 1",
        )
    if isinstance(attempt, int):
        if attempt < 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="attempt must be 'latest' or a positive integer >= 1",
            )
        return attempt
    if not isinstance(attempt, str):
        return None
    raw = attempt.strip().lower()
    if raw in ("", "latest"):
        return None
    try:
        parsed = int(raw)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="attempt must be 'latest' or a positive integer >= 1",
        )
    if parsed < 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="attempt must be 'latest' or a positive integer >= 1",
        )
    return parsed


def _compute_grade_breakdown(db: Any, tid: str, attempt: Any = "latest") -> Dict[str, Any]:
    """Aggregate strictly 1 canonical attempt per candidate (latest or attempt N) and compute avg score."""
    target_attempt = _parse_attempt_filter(attempt)

    org_settings = get_org_exam_settings(db, tid)
    pass_th = int(org_settings.get("pass_score_threshold", 55))
    exc_th = max(pass_th + 1, int(org_settings.get("excellent_score_threshold", 70)))

    counts = {
        "excellent": 0,
        "pass": 0,
        "needs_review": 0,
        "flagged_terminated": 0,
    }

    def _empty_payload() -> Dict[str, Any]:
        selected_label: Any = "latest" if target_attempt is None else target_attempt
        empty_buckets: Dict[str, List[Dict[str, Any]]] = {k: [] for k in counts}
        return {
            **counts,
            "buckets": dict(counts),
            "bucket_candidates": empty_buckets,
            "bucketCandidates": {k: [] for k in counts},
            "total_graded": 0,
            "graded_candidates": 0,
            "gradedCandidates": 0,
            "avg_score": 0,
            "avgScore": 0,
            "has_graded_scores": False,
            "attempt": selected_label,
            "max_attempt": 0,
            "maxAttempt": 0,
            "pass_threshold": pass_th,
            "excellent_threshold": exc_th,
        }

    students = list(
        db.users.find(
            {"tenant_id": tid, "role": "student"},
            {"_id": 0, "username": 1, "name": 1},
        )
    )
    name_by_username: Dict[str, str] = {}
    student_names = set()
    for s in students:
        uname = str(s.get("username") or "").strip()
        if uname:
            student_names.add(uname)
            name_by_username[uname] = str(s.get("name") or uname).strip() or uname
    if not student_names:
        return _empty_payload()

    exam_sessions_coll = getattr(db, "exam_sessions", None)
    evals_coll = getattr(db, "evaluations", None)
    subs_coll = getattr(db, "submissions", None)

    subs_by_key: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
    if subs_coll is not None:
        for sub in subs_coll.find(
            {"tenant_id": tid},
            {"_id": 0, "username": 1, "session_id": 1, "score": 1},
        ):
            uname = str(sub.get("username") or "").strip()
            sid = str(sub.get("session_id") or "").strip()
            if uname in student_names and sid:
                subs_by_key.setdefault((uname, sid), []).append(sub)

    eval_by_sid: Dict[str, Dict[str, Any]] = {}
    evals_by_user: Dict[str, List[Dict[str, Any]]] = {}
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
            evals_by_user.setdefault(uname, []).append(ev)

    sessions_by_user: Dict[str, List[Dict[str, Any]]] = {}
    matched_sids_by_user: Dict[str, set] = {}
    if exam_sessions_coll is not None:
        for s in exam_sessions_coll.find(
            {"tenant_id": tid},
            {
                "_id": 0,
                "username": 1,
                "session_id": 1,
                "attempt_number": 1,
                "status": 1,
                "score": 1,
                "decision": 1,
                "total_questions": 1,
                "assigned_questions": 1,
                "ended_reason": 1,
                "mode": 1,
                "conferencing_provider": 1,
                "meeting_url": 1,
                "attempt_refunded": 1,
                "started_at": 1,
                "ended_at": 1,
            },
        ):
            uname = str(s.get("username") or "").strip()
            st = str(s.get("status") or "").strip().lower()
            if uname not in student_names or s.get("attempt_refunded") or st not in ("completed", "terminated", "abandoned", "ended"):
                continue
            sessions_by_user.setdefault(uname, []).append(s)
            sid = str(s.get("session_id") or "").strip()
            if sid:
                matched_sids_by_user.setdefault(uname, set()).add(sid)

    max_attempt = 0
    cand_attempts_by_user: Dict[str, List[Dict[str, Any]]] = {}

    for uname in student_names:
        raw_items: List[Dict[str, Any]] = []
        matched_sids = matched_sids_by_user.get(uname, set())

        for sess in sessions_by_user.get(uname, []):
            sid = str(sess.get("session_id") or "").strip()
            ev = eval_by_sid.get(sid) if sid else None
            raw_num = sess.get("attempt_number")
            try:
                parsed_num = int(raw_num) if raw_num is not None and int(raw_num) >= 1 else None
            except (TypeError, ValueError):
                parsed_num = None
            start_ts = str(sess.get("started_at") or "")
            end_ts = str(sess.get("ended_at") or (ev or {}).get("evaluated_at") or start_ts)
            raw_items.append(
                {
                    "raw_num": parsed_num,
                    "start_ts": start_ts,
                    "end_ts": end_ts,
                    "sid": sid,
                    "sess": sess,
                    "ev": ev,
                }
            )

        for ev in evals_by_user.get(uname, []):
            sid = str(ev.get("session_id") or "").strip()
            if sid and sid in matched_sids:
                continue
            start_ts = str(ev.get("started_at") or ev.get("evaluated_at") or "")
            end_ts = str(ev.get("evaluated_at") or start_ts)
            raw_items.append(
                {
                    "raw_num": None,
                    "start_ts": start_ts,
                    "end_ts": end_ts,
                    "sid": sid,
                    "sess": None,
                    "ev": ev,
                }
            )

        if not raw_items:
            continue

        explicit_nums = [it["raw_num"] for it in raw_items]
        has_distinct_explicit = (
            all(n is not None for n in explicit_nums)
            and len(explicit_nums) == len(set(explicit_nums))
        )
        if has_distinct_explicit:
            raw_items.sort(key=lambda it: (int(it["raw_num"]), it["end_ts"], it["sid"]))
            for it in raw_items:
                it["effective_attempt"] = int(it["raw_num"])
        else:
            raw_items.sort(key=lambda it: (it["start_ts"] or it["end_ts"], it["end_ts"], it["sid"]))
            for idx, it in enumerate(raw_items, start=1):
                it["effective_attempt"] = idx

        cand_max = max(int(it["effective_attempt"]) for it in raw_items)
        if cand_max > max_attempt:
            max_attempt = cand_max
        cand_attempts_by_user[uname] = raw_items

    # "latest" selects each candidate's own most recent attempt so earlier-attempt candidates are never omitted.
    selected_records: List[tuple[str, int, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]] = []
    if target_attempt is None:
        for uname, raw_items in cand_attempts_by_user.items():
            if raw_items:
                chosen = raw_items[-1]
                selected_records.append((uname, int(chosen["effective_attempt"]), chosen["sess"], chosen["ev"]))
    elif target_attempt >= 1:
        for uname, raw_items in cand_attempts_by_user.items():
            matched_for_n = [it for it in raw_items if it["effective_attempt"] == target_attempt]
            if matched_for_n:
                chosen = matched_for_n[-1]
                selected_records.append((uname, int(chosen["effective_attempt"]), chosen["sess"], chosen["ev"]))

    bucket_candidates: Dict[str, List[Dict[str, Any]]] = {k: [] for k in counts}
    slice_scores: List[float] = []
    for uname, eff_att, sess, ev in selected_records:
        sess_status = str((sess or {}).get("status") or "").strip().lower()
        fr = (ev or {}).get("final_result") or {}
        decision = str(fr.get("decision") or (sess or {}).get("decision") or "").strip()
        grade = str(fr.get("grade") or "").strip()
        sid = str((sess or {}).get("session_id") or (ev or {}).get("session_id") or "").strip()

        if sess_status == "terminated" or decision.lower() == "terminated":
            counts["flagged_terminated"] += 1
            bucket_candidates["flagged_terminated"].append(
                {
                    "username": uname,
                    "name": name_by_username.get(uname, uname),
                    "attempt_number": eff_att,
                    "score": None,
                    "status": "terminated",
                    "session_id": sid,
                }
            )
            continue

        raw_score = fr.get("adjusted_score")
        if raw_score is None and sess is not None:
            raw_score = sess.get("score")

        sess_subs = subs_by_key.get((uname, sid), []) if sid else []
        if raw_score is None and sess_subs:
            sub_scores = [float(sub["score"]) for sub in sess_subs if isinstance(sub.get("score"), (int, float))]
            if sub_scores:
                is_cutoff = str((sess or {}).get("ended_reason") or "").strip() == "time_limit_cutoff"
                if is_cutoff:
                    total_q = len(sub_scores)
                else:
                    try:
                        declared_total = int((sess or {}).get("total_questions") or 0)
                    except (TypeError, ValueError):
                        declared_total = 0
                    total_q = max(declared_total, len(sess_subs))
                raw_score = round(sum(sub_scores) / total_q, 1) if total_q > 0 else None
        elif raw_score is None and not sess_subs and ev is None:
            # Completed/abandoned attempt with 0 answers submitted -> 0%
            raw_score = 0.0

        try:
            parsed_score = float(raw_score) if raw_score is not None else None
            score_val = parsed_score if (parsed_score is not None and math.isfinite(parsed_score)) else None
        except (TypeError, ValueError):
            score_val = None

        bucket_key = "needs_review"
        if decision == "Needs Review" or grade in ("Pending", "Incomplete"):
            bucket_key = "needs_review"
            if score_val is not None and grade not in ("Pending", "Incomplete"):
                slice_scores.append(score_val)
        elif score_val is not None:
            slice_scores.append(score_val)
            if score_val >= exc_th:
                bucket_key = "excellent"
            elif score_val >= pass_th:
                bucket_key = "pass"
            else:
                bucket_key = "needs_review"
        elif decision == "Selected":
            bucket_key = "pass"
        else:
            bucket_key = "needs_review"

        counts[bucket_key] += 1
        bucket_candidates[bucket_key].append(
            {
                "username": uname,
                "name": name_by_username.get(uname, uname),
                "attempt_number": eff_att,
                "score": round(score_val, 1) if (score_val is not None and grade not in ("Pending", "Incomplete")) else None,
                "status": "completed",
                "session_id": sid,
            }
        )

    for bkey, items in bucket_candidates.items():
        items.sort(
            key=lambda c: (
                -(float(c["score"]) if c.get("score") is not None else -1.0),
                str(c.get("name") or "").lower(),
                str(c.get("username") or "").lower(),
            )
        )

    total_graded = sum(counts.values())
    avg_score = round(sum(slice_scores) / len(slice_scores), 1) if slice_scores else 0
    selected_label: Any = "latest" if target_attempt is None else target_attempt
    return {
        **counts,
        "buckets": dict(counts),
        "bucket_candidates": bucket_candidates,
        "bucketCandidates": bucket_candidates,
        "total_graded": total_graded,
        "graded_candidates": total_graded,
        "gradedCandidates": total_graded,
        "avg_score": avg_score,
        "avgScore": avg_score,
        "has_graded_scores": len(slice_scores) > 0,
        "attempt": selected_label,
        "max_attempt": max_attempt,
        "maxAttempt": max_attempt,
        "pass_threshold": pass_th,
        "excellent_threshold": exc_th,
    }


def _group_submissions_by_attempt(db: Any, tid: str) -> List[Dict[str, Any]]:
    """Group per-question submission docs into 1 record per (username, session_id) exam attempt."""
    subs_coll = getattr(db, "submissions", None)
    raw_subs = list(subs_coll.find({"tenant_id": tid}, {"_id": 0})) if subs_coll is not None else []

    users_by_uname: Dict[str, str] = {}
    users_coll = getattr(db, "users", None)
    if users_coll is not None:
        for u in users_coll.find({"tenant_id": tid, "role": "student"}, {"_id": 0, "username": 1, "name": 1}):
            uname = str(u.get("username") or "").strip()
            if uname:
                users_by_uname[uname] = str(u.get("name") or uname).strip() or uname

    sessions_by_key: Dict[tuple[str, str], Dict[str, Any]] = {}
    sessions_coll = getattr(db, "exam_sessions", None)
    if sessions_coll is not None:
        for sess in sessions_coll.find(
            {"tenant_id": tid},
            {
                "_id": 0,
                "username": 1,
                "session_id": 1,
                "attempt_number": 1,
                "status": 1,
                "score": 1,
                "decision": 1,
                "total_questions": 1,
                "assigned_questions": 1,
                "ended_reason": 1,
                "mode": 1,
                "conferencing_provider": 1,
                "meeting_url": 1,
                "attempt_refunded": 1,
                "started_at": 1,
                "ended_at": 1,
                "video_file": 1,
                "termination_reason": 1,
            },
        ):
            uname = str(sess.get("username") or "").strip()
            sid = str(sess.get("session_id") or "").strip()
            if uname and sid:
                sessions_by_key[(uname, sid)] = sess

    evals_by_key: Dict[tuple[str, str], Dict[str, Any]] = {}
    evals_coll = getattr(db, "evaluations", None)
    if evals_coll is not None:
        for ev in evals_coll.find(
            {"tenant_id": tid},
            {"_id": 0, "username": 1, "session_id": 1, "status": 1, "done": 1, "final_result": 1, "questions": 1, "evaluated_at": 1, "started_at": 1},
        ):
            uname = str(ev.get("username") or "").strip()
            sid = str(ev.get("session_id") or "").strip()
            if uname and sid and (str(ev.get("status") or "").lower() == "done" or ev.get("done")):
                evals_by_key[(uname, sid)] = ev

    proctor_counts_by_key: Dict[tuple[str, str], int] = {}
    proctor_coll = getattr(db, "proctoring_logs", None)
    if proctor_coll is not None:
        for pl in proctor_coll.find(
            {"tenant_id": tid},
            {"_id": 0, "username": 1, "session_id": 1},
        ):
            puname = str(pl.get("username") or "").strip()
            psid = str(pl.get("session_id") or "").strip()
            if puname and psid:
                proctor_counts_by_key[(puname, psid)] = proctor_counts_by_key.get((puname, psid), 0) + 1

    grouped_raw: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
    for sub in raw_subs:
        uname = str(sub.get("username") or "").strip()
        sid = str(sub.get("session_id") or "default").strip() or "default"
        grouped_raw.setdefault((uname, sid), []).append(sub)

    # Also include completed, terminated, and non-refunded abandoned/ended attempts even when 0 questions were answered
    for key, sess in sessions_by_key.items():
        if key in grouped_raw:
            continue
        if should_include_attempt_session(sess, has_submissions=False, has_done_eval=(key in evals_by_key)):
            ev = evals_by_key.get(key) or {}
            ev_qs = ev.get("questions")
            grouped_raw[key] = list(ev_qs) if isinstance(ev_qs, list) else []

    for key, ev in evals_by_key.items():
        if key not in grouped_raw:
            ev_qs = ev.get("questions")
            grouped_raw[key] = list(ev_qs) if isinstance(ev_qs, list) else []

    if not grouped_raw:
        return []

    # Resolve canonical sequential attempt_number per student across their included sessions
    resolved_attempt_num: Dict[tuple[str, str], int] = {}
    by_user_keys: Dict[str, List[tuple[str, str]]] = {}
    for key in grouped_raw.keys():
        by_user_keys.setdefault(key[0], []).append(key)

    for uname, keys in by_user_keys.items():
        number_entries: List[Dict[str, Any]] = []
        for key in keys:
            sid = key[1]
            sess = sessions_by_key.get(key) or {}
            subs = grouped_raw[key]
            earliest_sub = min((str(s.get("submitted_at") or "") for s in subs), default="")
            raw_num = parse_attempt_number(
                sess.get("attempt_number")
                if sess.get("attempt_number") is not None
                else (subs[0].get("attempt_number") if subs else None)
            )
            number_entries.append(
                {
                    "session_id": sid,
                    "raw_num": raw_num,
                    "start_ts": str(sess.get("started_at") or sess.get("ended_at") or earliest_sub or ""),
                }
            )
        for sid, num in resolve_user_attempt_numbers(number_entries).items():
            resolved_attempt_num[(uname, sid)] = num

    out: List[Dict[str, Any]] = []
    for key, subs in grouped_raw.items():
        uname, sid = key
        sess = sessions_by_key.get(key) or {}
        ev = evals_by_key.get(key) or {}
        fr = ev.get("final_result") or {}

        def _q_sort_key(item: Dict[str, Any]) -> tuple[int, str, int]:
            qo = item.get("question_order")
            try:
                order_val = int(qo) if qo is not None and int(qo) > 0 else 10**9
            except (TypeError, ValueError):
                order_val = 10**9
            try:
                qid_val = int(item.get("question_id") or 0)
            except (TypeError, ValueError):
                qid_val = 0
            return (order_val, str(item.get("submitted_at") or ""), qid_val)

        ordered_qs = sorted(subs, key=_q_sort_key)
        categories: List[str] = []
        seen_cats = set()
        first_video = str(sess.get("video_file") or "").strip()
        has_video = bool(first_video)
        latest_ts = str(sess.get("ended_at") or ev.get("evaluated_at") or sess.get("started_at") or "")
        q_scores: List[float] = []

        for q in ordered_qs:
            cat = str(q.get("question_category") or q.get("category") or "General").strip() or "General"
            if cat not in seen_cats:
                seen_cats.add(cat)
                categories.append(cat)
            vf = str(q.get("video_file") or "").strip()
            if vf or q.get("has_video"):
                has_video = True
                if vf and not first_video:
                    first_video = vf
            ts = str(q.get("submitted_at") or "")
            if ts > latest_ts:
                latest_ts = ts
            q_sc = q.get("score")
            if isinstance(q_sc, (int, float)):
                q_scores.append(float(q_sc))

        overall_score = fr.get("adjusted_score")
        if overall_score is None:
            overall_score = sess.get("score")
        if overall_score is None and q_scores:
            try:
                declared_total = int(sess.get("total_questions") or 0)
            except (TypeError, ValueError):
                declared_total = 0
            total_q = max(declared_total, len(ordered_qs))
            overall_score = round(sum(q_scores) / total_q, 1) if total_q > 0 else None
        if overall_score is None and len(ordered_qs) == 0:
            overall_score = 0.0

        first_q = ordered_qs[0] if ordered_qs else {}
        student_name = (
            users_by_uname.get(uname)
            or str(first_q.get("student_name") or "").strip()
            or uname
        )
        decision = str(
            fr.get("decision")
            or sess.get("decision")
            or first_q.get("decision")
            or ""
        ).strip()
        sess_status = str(sess.get("status") or "").strip().lower() or "completed"
        is_terminated = (sess_status == "terminated") or (decision.lower() == "terminated")
        q_summary = summarize_attempt_questions(ordered_qs, ev, sess)["summary"]
        platform_val = resolve_attempt_platform(sess, ordered_qs)

        out.append(
            {
                "session_id": sid,
                "username": uname,
                "student_name": student_name,
                "attempt_number": resolved_attempt_num.get(key, 1),
                "mode": platform_val,
                "platform": platform_val,
                "submitted_at": latest_ts,
                "score": overall_score,
                "decision": decision,
                "status": sess_status,
                "is_terminated": is_terminated,
                "termination_reason": str(sess.get("termination_reason") or "").strip(),
                "categories": categories,
                "question_category": categories[0] if categories else "",
                "question_count": len(ordered_qs),
                "total_questions": q_summary["total_questions"],
                "attempted_count": q_summary["attempted_count"],
                "skipped_count": q_summary["skipped_count"],
                "proctoring_count": proctor_counts_by_key.get(key, 0),
                "has_video": has_video,
                "video_file": first_video,
                "questions": ordered_qs,
            }
        )

    out.sort(key=lambda r: (str(r.get("submitted_at") or ""), int(r.get("attempt_number") or 0)), reverse=True)
    return out


@router.get("/dashboard-stats")
def dashboard_stats(
    admin: dict = Depends(require_admin),
    attempt: str = Query(default="latest"),
):
    db = get_db()
    tid = admin["tenant_id"]
    grouped_attempts = _group_submissions_by_attempt(db, tid)
    breakdown = _compute_grade_breakdown(db, tid, attempt=attempt)
    return {
        "success": True,
        "tenant_id": tid,
        "total_students": db.users.count_documents({"tenant_id": tid, "role": "student"}),
        "total_groups": db.batches.count_documents({"tenant_id": tid}),
        "total_questions": db.questions.count_documents({"tenant_id": tid}),
        "total_categories": db.categories.count_documents({"tenant_id": tid}),
        "total_classes": db.classes.count_documents({"tenant_id": tid}),
        "total_submissions": len(grouped_attempts),
        "active_exams": db.live_exams.count_documents({"tenant_id": tid, "is_live": True}),
        "average_score": breakdown["avg_score"],
        "avg_score": breakdown["avg_score"],
        "max_attempt": breakdown["max_attempt"],
        "attempt": breakdown["attempt"],
        "grade_breakdown": breakdown,
    }


# ─── STUDENTS (Tenant-Isolated) ─────────────────────────────────────────────
def _parse_iso_dt_safe(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _has_session_in_window(
    user_sessions: List[dict],
    start_dt: Optional[datetime],
    end_dt: Optional[datetime],
    *,
    finished_only: bool = False,
) -> bool:
    """Return True if a non-refunded exam session occurred within the scheduled slot window."""
    allowed_statuses = ("completed", "terminated", "ended") if finished_only else ("completed", "terminated", "started", "ended")
    low = (start_dt - timedelta(minutes=15)) if start_dt is not None else None
    high = (end_dt + timedelta(minutes=15)) if end_dt is not None else None
    for sess in user_sessions:
        if sess.get("attempt_refunded"):
            continue
        status_val = str(sess.get("status") or "").strip().lower()
        if status_val not in allowed_statuses:
            continue
        ts = _parse_iso_dt_safe(sess.get("started_at") or sess.get("ended_at"))
        if ts is None:
            continue
        if (low is None or ts >= low) and (high is None or ts <= high):
            return True
    return False


def _summarize_student_schedule(
    stu: dict,
    sched_by_target: Dict[str, dict],
    selection_mode: str,
    now_utc: datetime,
    user_sessions: Optional[List[dict]] = None,
) -> dict:
    uname = str(stu.get("username") or "").strip()
    gid = str(stu.get("group_id") or "").strip()
    stu_row = sched_by_target.get(uname)
    doc = stu_row
    if doc is None and selection_mode != "student":
        doc = (sched_by_target.get(gid) if gid else None) or sched_by_target.get("global")
    if not doc:
        return {
            "has_schedule": False,
            "slot_status": "no_timetable",
            "booked_by": "",
            "conferencing_provider": "",
            "start_time": "",
            "end_time": "",
            "is_active": False,
        }
    st = str(doc.get("slot_status") or "active").strip().lower()
    booked_by = str(doc.get("booked_by") or "admin").strip().lower()
    start_dt = _parse_iso_dt_safe(doc.get("start_time"))
    end_dt = _parse_iso_dt_safe(doc.get("end_time"))
    attempts_taken = int(stu.get("attempts_taken") or 0)
    sessions_list = user_sessions or []
    if st == "consumed":
        consumed_sid = str(doc.get("consumed_by_session_id") or "").strip()
        st = "completed" if (consumed_sid and consumed_sid != "admin_reset") else "no_timetable"
    elif st == "ended":
        st = "completed"
    elif st == "active" and not doc.get("is_active", True):
        st = "inactive"
    elif st == "active" and booked_by != "student" and attempts_taken > 0 and _has_session_in_window(
        sessions_list, start_dt, end_dt, finished_only=True
    ):
        st = "completed"
    elif st == "active" and end_dt is not None and now_utc > end_dt:
        if booked_by == "student":
            st = "missed"
        else:
            st = "completed" if _has_session_in_window(sessions_list, start_dt, end_dt) else "missed"
    return {
        "has_schedule": st not in ("no_timetable", "consumed"),
        "slot_status": st,
        "booked_by": booked_by,
        "conferencing_provider": str(doc.get("conferencing_provider") or "web_portal"),
        "start_time": str(doc.get("start_time") or ""),
        "end_time": str(doc.get("end_time") or ""),
        "is_active": bool(doc.get("is_active", True)),
    }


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
    default_max = get_tenant_default_max_attempts(db, tid)
    for stu in students:
        apply_student_attempt_defaults(stu, default_max)
    tt_col = getattr(db, "timetables", None)
    if tt_col is not None and students:
        tt_rows = list(tt_col.find({"tenant_id": tid}, {"_id": 0}))
        sched_by_target = {str(r.get("target_id") or "").strip(): r for r in tt_rows if r.get("target_id")}
        sessions_by_user: Dict[str, List[dict]] = {}
        sess_col = getattr(db, "exam_sessions", None)
        if sess_col is not None and tt_rows:
            for sdoc in sess_col.find(
                {"tenant_id": tid},
                {"_id": 0, "username": 1, "status": 1, "started_at": 1, "ended_at": 1, "attempt_refunded": 1},
            ):
                suname = str(sdoc.get("username") or "").strip()
                if suname and not sdoc.get("attempt_refunded"):
                    sessions_by_user.setdefault(suname, []).append(sdoc)
        org_settings = get_org_exam_settings(db, tid)
        sel_mode = str(org_settings.get("schedule_selection_mode") or "admin").strip().lower()
        now_utc = datetime.now(timezone.utc)
        for stu in students:
            uname = str(stu.get("username") or "").strip()
            stu["schedule_summary"] = _summarize_student_schedule(
                stu, sched_by_target, sel_mode, now_utc, sessions_by_user.get(uname, [])
            )
    return {"success": True, "tenant_id": tid, "students": students}


def _resolve_org_email_meta(db, tid: str, admin: dict) -> tuple[str, str]:
    tenant_doc = db.tenants.find_one({"tenant_id": tid}, {"_id": 0, "org_name": 1, "name": 1, "admin_email": 1}) or {}
    org_name = tenant_doc.get("org_name") or tenant_doc.get("name") or tid
    reply_to = (admin.get("email") or tenant_doc.get("admin_email") or "").strip()
    return org_name, reply_to


def _format_hhmm_12h(hhmm: str) -> str:
    try:
        h_s, m_s = str(hhmm or "09:00").split(":", 1)
        h, m = int(h_s), int(m_s)
        ampm = "AM" if h < 12 else "PM"
        h12 = h % 12 or 12
        return f"{h12}:{m:02d} {ampm}"
    except Exception:
        return str(hhmm or "")


def _resolve_org_schedule_email_context(db, tid: str) -> tuple[str, str]:
    org_settings = get_org_exam_settings(db, tid)
    mode = str(org_settings.get("schedule_selection_mode") or "admin").strip().lower()
    tt = normalize_org_timetable(org_settings.get("org_timetable"))
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    days_lbl = ", ".join(day_names[d] for d in tt.get("working_days", [0, 1, 2, 3, 4, 5]) if 0 <= int(d) <= 6)
    summary = f"{days_lbl}, {_format_hhmm_12h(tt.get('start_time', '09:00'))} - {_format_hhmm_12h(tt.get('end_time', '18:00'))} IST"
    return mode, summary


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
        sched_mode, tt_summary = _resolve_org_schedule_email_context(db, tid)
        email_sent = await send_student_credentials_email_async(
            to_email=doc["email"],
            candidate_name=doc.get("name") or doc["username"],
            org_name=org_name,
            tenant_id=tid,
            username=doc["username"],
            raw_password=raw_password,
            group_name=doc.get("group_name") or "Individual",
            reply_to=reply_to,
            schedule_selection_mode=sched_mode,
            org_timetable_summary=tt_summary,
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
        question_timer_sec=body.question_timer_sec,
        clear_timer_override=body.clear_timer_override,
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
    consume_student_slot_on_attempt_end(db, tid, username, session_id="admin_reset")
    return {"success": True, "message": f"Reset attempts for {username}"}


@router.post("/students/bulk-delete")
def bulk_delete_students(body: BulkDeleteStudentsRequest, admin: dict = Depends(require_admin)):
    """Permanently delete multiple students and their records within the admin's organization."""
    db = get_db()
    tid = admin["tenant_id"]
    if not any(str(raw or "").strip() for raw in body.usernames):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Select at least one student to delete.")

    result = bulk_delete_student_records(db, tid, body.usernames)
    return {
        "success": True,
        "deleted_count": len(result["deleted_usernames"]),
        "deleted_usernames": result["deleted_usernames"],
        "not_found": result["not_found"],
    }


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


class RemoveQuestionFromGroupPayload(BaseModel):
    group_id: str


@router.post("/questions/{question_id}/remove-from-group")
def remove_question_from_group_route(
    question_id: int,
    body: RemoveQuestionFromGroupPayload,
    admin: dict = Depends(require_admin),
):
    db = get_db()
    updated = remove_question_from_group(db, admin["tenant_id"], question_id, body.group_id)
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
    meeting_links: Optional[List[str]] = None,
    use_auto_create_room: Optional[bool] = None,
) -> dict:
    import asyncio

    org_settings = get_org_exam_settings(db, tid)
    provider = (conferencing_provider or org_settings.get("conferencing_provider") or "web_portal").strip()

    explicit_link = (meeting_link or "").strip()
    has_explicit_pool = bool(explicit_link or any(str(x or "").strip() for x in (meeting_links or [])))
    can_auto = (
        (provider == "zoom" and is_zoom_oauth_configured())
        or (provider == "google_meet" and is_google_meet_api_configured())
        or (provider == "teams" and is_teams_api_configured())
    )
    want_auto = (
        bool(can_auto and not has_explicit_pool)
        if use_auto_create_room is None
        else bool(use_auto_create_room and can_auto and not has_explicit_pool)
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
        meeting_links=meeting_links,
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
    tid = admin["tenant_id"]
    target_id = body.target_id.strip()
    if not target_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Target ID is required.")
    if target_id != "global":
        clean_group_id = target_id[6:].strip() if target_id.startswith("group:") else target_id
        student_exists = db.users.find_one({"tenant_id": tid, "username": target_id, "role": "student"}, {"_id": 1})
        group_exists = db.groups.find_one({"tenant_id": tid, "group_id": clean_group_id}, {"_id": 1}) if hasattr(db, "groups") else None
        if not student_exists and not group_exists:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target student or group not found in your organization.",
            )
    res = await _save_and_dispatch_timetable_target(
        db=db,
        tid=tid,
        admin=admin,
        target_id=target_id,
        start_time=body.start_time,
        end_time=body.end_time,
        topics=body.topics,
        is_active=body.is_active,
        conferencing_provider=body.conferencing_provider,
        meeting_link=body.meeting_link,
        meeting_links=body.meeting_links,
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
                meeting_links=body.meeting_links,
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
        "schedule_selection_mode": "admin",
        "org_timetable": dict(DEFAULT_ORG_TIMETABLE),
        "question_timer_sec": settings.default_question_timer_sec,
        "allow_typing": True,
        "max_attempts_default": 3,
        "max_warnings": settings.default_max_warnings,
        "pass_score_threshold": settings.exam_pass_score_threshold,
        "excellent_score_threshold": settings.exam_excellent_score_threshold,
        "record_camera": False,
        "record_screen": False,
    }


def _build_org_capabilities(org_settings: dict) -> dict:
    zoom_auto = is_zoom_oauth_configured()
    gmeet_auto = is_google_meet_api_configured()
    teams_auto = is_teams_api_configured()
    zoom_link = str(org_settings.get("zoom_meeting_link") or "").strip()
    gmeet_link = str(org_settings.get("google_meet_link") or "").strip()
    return {
        "zoom_auto": zoom_auto,
        "google_meet_auto": gmeet_auto,
        "teams_auto": teams_auto,
        "smtp_configured": is_smtp_configured(),
        "configured_modes": {
            "web_portal": True,
            "zoom": bool(zoom_link or zoom_auto),
            "google_meet": bool(gmeet_link or gmeet_auto),
            "teams": bool(teams_auto),
        },
    }


@router.get("/exam-settings")
def get_tenant_exam_settings(admin: dict = Depends(require_admin)):
    db = get_db()
    tid = admin["tenant_id"]
    defaults = _default_tenant_exam_settings()
    doc = db.tenant_settings.find_one({"tenant_id": tid}, {"_id": 0, "tenant_id": 0, "updated_at": 0})
    if doc:
        defaults.update(doc)
    defaults["teams_meeting_link"] = ""
    defaults["schedule_selection_mode"] = "student" if defaults.get("schedule_selection_mode") == "student" else "admin"
    defaults["org_timetable"] = normalize_org_timetable(defaults.get("org_timetable"))
    return {
        "success": True,
        "settings": defaults,
        "capabilities": _build_org_capabilities(defaults),
    }


@router.put("/exam-settings")
def save_tenant_exam_settings(body: TenantExamSettingsPayload, admin: dict = Depends(require_admin)):
    if body.excellent_score_threshold < body.pass_score_threshold:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Excellent score threshold must be >= Pass score threshold",
        )
    raw_tt = body.org_timetable.model_dump()
    if raw_tt.get("end_time", "") <= raw_tt.get("start_time", ""):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Company timetable closing time must be after opening time.",
        )
    db = get_db()
    tid = admin["tenant_id"]
    data = body.model_dump()
    data["teams_meeting_link"] = ""
    data["org_timetable"] = normalize_org_timetable(raw_tt)
    db.tenant_settings.update_one(
        {"tenant_id": tid},
        {"$set": {**data, "tenant_id": tid, "updated_at": datetime.now(timezone.utc).isoformat()}},
        upsert=True,
    )
    return {
        "success": True,
        "settings": data,
        "capabilities": _build_org_capabilities(data),
        "message": "Organization exam settings saved.",
    }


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
    grouped = _group_submissions_by_attempt(db, admin["tenant_id"])
    return {"success": True, "submissions": grouped}


@router.get("/live-exams")
def list_live_exams(admin: dict = Depends(require_admin)):
    from app.services.exam_session_service import cleanup_stale_live_exams
    from app.realtime.admin_ws_manager import is_visible_in_live_tracking

    db = get_db()
    tid = admin["tenant_id"]
    cleanup_stale_live_exams(db, tenant_id=tid, notify_admin=False)
    rows = [
        r for r in db.live_exams.find({"tenant_id": tid, "is_live": True}, {"_id": 0})
        if is_visible_in_live_tracking(r)
    ]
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
    sent_ws = await signaling_manager.deliver_chat_to_bot(tid, username, f"[Proctor] {clean}")
    bot_res = {"sent": True, "via": "ws"} if sent_ws else await send_bot_chat_notice(tid, username, f"[Proctor] {clean}")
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


def _validate_bulk_upload(filename: Optional[str], raw_bytes: bytes) -> str:
    clean_name = (filename or "").strip()
    lower = clean_name.lower()
    if not any(lower.endswith(ext) for ext in ALLOWED_SPREADSHEET_EXTENSIONS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Please upload a .csv or .xlsx file.",
        )
    if not raw_bytes or not raw_bytes.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )
    return clean_name


@router.post("/bulk-import/students")
async def bulk_import_students(
    file: UploadFile = File(...),
    group_id: Optional[str] = Query(default=None, max_length=64),
    send_email: bool = Query(default=True),
    admin: dict = Depends(require_admin),
):
    raw_bytes = await file.read()
    safe_filename = _validate_bulk_upload(file.filename, raw_bytes)
    db = get_db()
    tid = admin["tenant_id"]
    try:
        res = await asyncio.to_thread(
            bulk_import_students_records,
            db=db,
            tenant_id=tid,
            raw_bytes=raw_bytes,
            filename=safe_filename,
            group_id=group_id.strip() if group_id else None,
            include_created=send_email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    created_students = res.pop("created_students", [])
    emails_sent = 0
    smtp_ready = is_smtp_configured()
    if send_email and smtp_ready and created_students:
        org_name, reply_to = await asyncio.to_thread(_resolve_org_email_meta, db, tid, admin)
        sched_mode, tt_summary = await asyncio.to_thread(_resolve_org_schedule_email_context, db, tid)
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
                    schedule_selection_mode=sched_mode,
                    org_timetable_summary=tt_summary,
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
    safe_filename = _validate_bulk_upload(file.filename, raw_bytes)
    db = get_db()
    try:
        return await asyncio.to_thread(
            bulk_import_questions_records,
            db=db,
            tenant_id=admin["tenant_id"],
            raw_bytes=raw_bytes,
            filename=safe_filename,
            group_id=group_id.strip() if group_id else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
