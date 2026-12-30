"""Modular student lifecycle helpers (strictly MongoDB-backed and tenant-isolated)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status

from app.auth.password import hash_password
from app.config import settings
from app.services.evaluation_service import summarize_attempt_questions
from app.services.question_service import (
    get_question_availability_counts,
    get_scoped_category_metadata,
    normalize_difficulty_counts,
    validate_question_distribution,
)
from app.services.settings_resolver import resolve_effective_student_settings
from app.services.spreadsheet_utils import parse_spreadsheet_rows
from app.services.timetable_service import (
    consume_student_slot_on_attempt_end,
    release_slot_locks_for_target,
    resolve_student_timetable,
)

USERNAME_CLEAN_RE = re.compile(r"[^a-zA-Z0-9_.-]")
TERMINAL_EMPTY_SESSION_STATUSES = ("completed", "terminated", "abandoned", "ended")


def resolve_attempt_platform(sess: Optional[Dict[str, Any]], subs: Optional[List[Dict[str, Any]]] = None) -> str:
    """Resolve canonical exam platform ('web_portal', 'zoom', 'google_meet', 'teams') for an attempt."""
    s = sess or {}
    sub_list = subs or []
    raw = str(
        s.get("mode")
        or s.get("conferencing_provider")
        or (sub_list[0].get("mode") if sub_list else "")
        or ""
    ).strip().lower()
    if raw in ("zoom", "zoom_meeting"):
        return "zoom"
    if raw in ("google_meet", "meet", "gmeet"):
        return "google_meet"
    if raw in ("teams", "microsoft_teams", "ms_teams"):
        return "teams"
    if raw in ("web_portal", "web", "portal", "chrome"):
        return "web_portal"

    meeting_url = str(s.get("meeting_url") or "").strip().lower()
    if "zoom.us" in meeting_url:
        return "zoom"
    if "meet.google.com" in meeting_url:
        return "google_meet"
    if "teams.microsoft.com" in meeting_url or "teams.live.com" in meeting_url:
        return "teams"
    return "web_portal"


def parse_attempt_number(raw_num: Any) -> Optional[int]:
    """Return raw_num as a positive int (>= 1), or None if absent/invalid."""
    try:
        val = int(raw_num) if raw_num is not None else None
    except (TypeError, ValueError):
        return None
    return val if val is not None and val >= 1 else None


def should_include_attempt_session(
    sess: Optional[Dict[str, Any]],
    has_submissions: bool,
    has_done_eval: bool,
) -> bool:
    """Return True if an attempt session belongs in All Submissions and Student Profile history."""
    if has_submissions or has_done_eval:
        return True
    if not sess or sess.get("attempt_refunded"):
        return False
    status_val = str(sess.get("status") or "").strip().lower()
    return status_val in TERMINAL_EMPTY_SESSION_STATUSES


def resolve_user_attempt_numbers(entries: List[Dict[str, Any]]) -> Dict[str, int]:
    """Resolve canonical 1-based attempt numbers per session for a single student.

    Uses stored distinct positive attempt_numbers when all included sessions have one;
    otherwise falls back to 1..N ordering by (start_ts, session_id).
    """
    if not entries:
        return {}
    explicit_nums = [e.get("raw_num") for e in entries]
    if all(n is not None for n in explicit_nums) and len(explicit_nums) == len(set(explicit_nums)):
        return {str(e["session_id"]): int(e["raw_num"]) for e in entries}

    ordered = sorted(entries, key=lambda e: (str(e.get("start_ts") or ""), str(e["session_id"])))
    return {str(e["session_id"]): idx for idx, e in enumerate(ordered, start=1)}


def generate_unique_username(db: Any, tenant_id: str, full_name: str) -> str:
    """Generate a unique username within the organization from the student's name."""
    first_token = (full_name or "").strip().split()[0] if (full_name or "").strip() else "student"
    base = USERNAME_CLEAN_RE.sub("", first_token) or "student"
    if len(base) < 2:
        base = f"{base}user"
    base = base[:48]

    candidate = base
    counter = 1
    while db.users.find_one({"tenant_id": tenant_id, "username": candidate}, {"_id": 1}):
        candidate = f"{base}{counter}"
        counter += 1
    return candidate


def get_tenant_default_max_attempts(db: Any, tenant_id: str) -> int:
    """Read the organization's default max attempts from tenant_settings (fallback 3)."""
    ts_coll = getattr(db, "tenant_settings", None)
    doc = ts_coll.find_one({"tenant_id": tenant_id}, {"_id": 0, "max_attempts_default": 1}) if ts_coll is not None else None
    val = doc.get("max_attempts_default") if doc else None
    return int(val) if isinstance(val, int) and 1 <= val <= 20 else 3


def apply_student_attempt_defaults(student: Dict[str, Any], default_max_attempts: int = 3) -> Dict[str, Any]:
    """Ensure student response dicts always carry numeric attempts_taken and max_attempts."""
    raw_taken = student.get("attempts_taken")
    try:
        student["attempts_taken"] = max(0, int(raw_taken)) if raw_taken is not None else 0
    except (TypeError, ValueError):
        student["attempts_taken"] = 0

    raw_max = student.get("max_attempts")
    try:
        parsed_max = int(raw_max) if raw_max is not None else 0
    except (TypeError, ValueError):
        parsed_max = 0
    student["max_attempts"] = parsed_max if parsed_max >= 1 else max(1, int(default_max_attempts or 3))
    return student


def ensure_unique_email_in_scope(
    db: Any,
    tenant_id: str,
    email: str,
    group_id: Optional[str],
    exclude_username: Optional[str] = None,
) -> None:
    """Ensure only one student per email exists inside a given group (or Individual scope)."""
    clean_email = email.strip().lower()
    query: Dict[str, Any] = {
        "tenant_id": tenant_id,
        "role": "student",
        "email": clean_email,
        "group_id": group_id,
    }
    if exclude_username:
        query["username"] = {"$ne": exclude_username}

    if db.users.find_one(query, {"_id": 1}):
        scope_msg = "this group" if group_id else "Individual students"
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A student with email '{clean_email}' already exists in {scope_msg}.",
        )


def create_student_record(
    db: Any,
    tenant_id: str,
    name: str,
    email: str,
    group_id: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Create a student in MongoDB with auto-generated credentials and optional group link."""
    clean_name = name.strip()
    clean_email = email.strip().lower()
    if len(clean_name) < 2:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Student name must be at least 2 characters")

    group_doc: Optional[Dict[str, Any]] = None
    target_gid = group_id.strip() if group_id else None
    if target_gid:
        group_doc = db.batches.find_one({"tenant_id": tenant_id, "group_id": target_gid}, {"_id": 0})
        if not group_doc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target group not found in your organization")

    ensure_unique_email_in_scope(db, tenant_id, clean_email, group_doc["group_id"] if group_doc else None)

    username = generate_unique_username(db, tenant_id, clean_name)
    raw_password = f"{username}@123"
    now = datetime.now(timezone.utc).isoformat()

    target_group_id = group_doc["group_id"] if group_doc else None
    effective = resolve_effective_student_settings(db, tenant_id, group_id=target_group_id)

    doc: Dict[str, Any] = {
        "tenant_id": tenant_id,
        "username": username,
        "name": clean_name,
        "email": clean_email,
        "role": "student",
        "group_id": target_group_id,
        "group_name": group_doc["name"] if group_doc else None,
        "max_attempts": effective["max_attempts"],
        "attempts_taken": 0,
        "is_terminated": False,
        "face_registered": False,
        "face_descriptor": [],
        "is_active": True,
        "password_hash": hash_password(raw_password),
        "created_at": now,
    }
    db.users.insert_one(doc)

    if group_doc:
        db.batches.update_one(
            {"tenant_id": tenant_id, "group_id": group_doc["group_id"]},
            {"$addToSet": {"students": username}, "$set": {"updated_at": now}},
        )

    doc.pop("password_hash", None)
    doc.pop("_id", None)
    return doc, raw_password


def update_student_record(
    db: Any,
    tenant_id: str,
    username: str,
    *,
    name: Optional[str] = None,
    email: Optional[str] = None,
    max_attempts: Optional[int] = None,
    is_terminated: Optional[bool] = None,
    reset_face_id: bool = False,
    reset_voice_id: bool = False,
    reset_attempts: bool = False,
    group_id_provided: bool = False,
    group_id: Optional[str] = None,
    preferred_categories: Optional[List[str]] = None,
    total_questions_provided: bool = False,
    total_questions: Optional[int] = None,
    difficulty_counts: Optional[Dict[str, Any]] = None,
    clear_question_override: bool = False,
    question_timer_sec: Optional[int] = None,
    clear_timer_override: bool = False,
) -> Dict[str, Any]:
    """Update a student's profile, group assignment, attempts, or Face ID state in MongoDB."""
    existing = db.users.find_one({"tenant_id": tenant_id, "username": username, "role": "student"}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found in your organization")

    now = datetime.now(timezone.utc).isoformat()
    set_fields: Dict[str, Any] = {"updated_at": now}

    if name is not None and name.strip():
        set_fields["name"] = name.strip()
    target_email = email.strip().lower() if (email is not None and email.strip()) else existing.get("email", "")
    target_gid = (group_id.strip() if group_id else None) if group_id_provided else existing.get("group_id")
    if (email is not None and email.strip()) or group_id_provided:
        ensure_unique_email_in_scope(db, tenant_id, target_email, target_gid, exclude_username=username)
    if email is not None and email.strip():
        set_fields["email"] = target_email
    if max_attempts is not None:
        taken = max(0, int(existing.get("attempts_taken") or 0))
        min_allowed = 1 if reset_attempts else max(1, taken)
        if max_attempts < min_allowed or max_attempts > 20:
            if not reset_attempts and max_attempts < taken:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Max attempts cannot be less than attempts already taken ({taken}).",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Max attempts must be between 1 and 20.",
            )
        set_fields["max_attempts"] = max_attempts
    if is_terminated is not None:
        set_fields["is_terminated"] = is_terminated
        if not is_terminated:
            set_fields["termination_reason"] = ""
            set_fields["terminated_at"] = ""
    if reset_attempts:
        set_fields["attempts_taken"] = 0
        set_fields["is_terminated"] = False
        set_fields["termination_reason"] = ""
        set_fields["terminated_at"] = ""
        consume_student_slot_on_attempt_end(db, tenant_id, username, session_id="admin_reset")
    elif max_attempts is not None and int(max_attempts) > int(existing.get("max_attempts") or 0):
        # If previous student slot was missed/expired and admin grants another attempt, allow fresh slot booking.
        tt_col = getattr(db, "timetables", None)
        cur_tt = tt_col.find_one({"tenant_id": tenant_id, "target_id": username}, {"_id": 0, "booked_by": 1, "slot_status": 1, "end_time": 1}) if tt_col is not None else None
        if cur_tt and str(cur_tt.get("booked_by") or "") == "student":
            st = str(cur_tt.get("slot_status") or "active").lower()
            is_expired = False
            if cur_tt.get("end_time"):
                try:
                    dt_e = datetime.fromisoformat(str(cur_tt["end_time"]).replace("Z", "+00:00"))
                    if dt_e.tzinfo is None:
                        dt_e = dt_e.replace(tzinfo=timezone.utc)
                    is_expired = datetime.now(timezone.utc) > dt_e.astimezone(timezone.utc)
                except Exception:
                    pass
            if st == "missed" or (st == "active" and is_expired):
                consume_student_slot_on_attempt_end(db, tenant_id, username, session_id="admin_attempt_increase")
    if reset_face_id:
        if existing.get("face_photo_path"):
            _remove_student_upload_file(existing["face_photo_path"])
        set_fields["face_registered"] = False
        set_fields["face_descriptor"] = []
        set_fields["face_descriptors"] = []
        set_fields["face_photo_path"] = ""
        set_fields["face_registered_at"] = ""
    unset_fields: Dict[str, Any] = {}
    if reset_voice_id:
        set_fields["voice_registered"] = False
        set_fields["voice_registered_at"] = ""
        unset_fields["voice_embedding"] = ""
        unset_fields["voice_pass_nonce"] = ""
    if preferred_categories is not None:
        set_fields["preferred_categories"] = [c.strip() for c in preferred_categories if c.strip()]

    if clear_timer_override:
        unset_fields["question_timer_sec"] = ""
    elif question_timer_sec is not None:
        if int(question_timer_sec) < 30 or int(question_timer_sec) > 3600:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Question timer must be between 30 and 3600 seconds.",
            )
        set_fields["question_timer_sec"] = int(question_timer_sec)

    if clear_question_override:
        unset_fields["total_questions"] = ""
        unset_fields["difficulty_counts"] = ""
    elif (total_questions_provided and total_questions is not None) or difficulty_counts is not None:
        eff_now = resolve_effective_student_settings(db, tenant_id, group_id=target_gid, student_doc=existing)
        next_total = int(total_questions) if (total_questions_provided and total_questions is not None) else int(eff_now.get("total_questions", 10))
        next_dc = normalize_difficulty_counts(difficulty_counts if difficulty_counts is not None else eff_now.get("difficulty_counts"))
        next_stu_cats = set_fields["preferred_categories"] if preferred_categories is not None else (existing.get("preferred_categories") or [])
        grp_cats = eff_now.get("selected_categories") or []
        validate_question_distribution(
            db,
            tenant_id,
            group_id=target_gid,
            group_categories=grp_cats if target_gid else None,
            student_categories=next_stu_cats,
            total_questions=next_total,
            difficulty_counts=next_dc,
        )
        if total_questions_provided and total_questions is not None:
            set_fields["total_questions"] = next_total
        if difficulty_counts is not None:
            set_fields["difficulty_counts"] = next_dc

    if group_id_provided:
        old_gid = existing.get("group_id")
        if old_gid and old_gid != group_id:
            db.batches.update_one(
                {"tenant_id": tenant_id, "group_id": old_gid},
                {"$pull": {"students": username}, "$set": {"updated_at": now}},
            )
        if group_id:
            target_group = db.batches.find_one({"tenant_id": tenant_id, "group_id": group_id}, {"_id": 0})
            if not target_group:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target group not found")
            set_fields["group_id"] = target_group["group_id"]
            set_fields["group_name"] = target_group["name"]
            db.batches.update_one(
                {"tenant_id": tenant_id, "group_id": target_group["group_id"]},
                {"$addToSet": {"students": username}, "$set": {"updated_at": now}},
            )
            if (
                old_gid != target_group["group_id"]
                and not (total_questions_provided and total_questions is not None)
                and difficulty_counts is None
            ):
                unset_fields["total_questions"] = ""
                unset_fields["difficulty_counts"] = ""
        else:
            set_fields["group_id"] = None
            set_fields["group_name"] = None

    update_ops: Dict[str, Any] = {"$set": set_fields}
    if unset_fields:
        update_ops["$unset"] = unset_fields
    db.users.update_one({"tenant_id": tenant_id, "username": username, "role": "student"}, update_ops)
    if "name" in set_fields:
        new_name = set_fields["name"]
        for col_name in ("submissions", "exam_sessions", "evaluations", "live_exams"):
            coll = getattr(db, col_name, None)
            if coll is not None:
                coll.update_many({"tenant_id": tenant_id, "username": username}, {"$set": {"student_name": new_name}})
        tt_col = getattr(db, "timetables", None)
        if tt_col is not None:
            tt_col.update_many(
                {"tenant_id": tenant_id, "target_id": username, "target_type": "student"},
                {"$set": {"target_label": new_name}},
            )
    if reset_attempts:
        _clear_student_exam_records(db, tenant_id, username)
    updated = db.users.find_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
    )
    if updated:
        apply_student_attempt_defaults(updated, get_tenant_default_max_attempts(db, tenant_id))
    return updated or {}


def _remove_student_upload_file(file_ref: Optional[str]) -> None:
    """Safely delete a student media/face file if it resides inside uploads_dir."""
    if not file_ref:
        return
    cleaned = file_ref.strip()
    if cleaned.startswith("/uploads/"):
        cleaned = cleaned[len("/uploads/"):]
    cleaned = cleaned.lstrip("/\\")
    if not cleaned:
        return
    base = settings.uploads_dir.resolve()
    target = (base / cleaned).resolve()
    if str(target).startswith(str(base)) and target.exists() and target.is_file():
        target.unlink(missing_ok=True)


def _clear_student_exam_records(db: Any, tenant_id: str, username: str) -> None:
    """Remove all exam sessions, submissions, evaluations, logs, and media files for a student."""
    files_to_remove: List[str] = []
    for col_name in ("submissions", "exam_recordings", "screen_recordings", "exam_sessions", "proctoring_evidence"):
        coll = getattr(db, col_name, None)
        if coll is None:
            continue
        for doc in coll.find({"tenant_id": tenant_id, "username": username}, {"_id": 0}):
            for fkey in ("video_file", "screen_file", "audio_file", "image_url", "camera_image_path"):
                if isinstance(doc.get(fkey), str):
                    files_to_remove.append(doc[fkey])

    for fpath in files_to_remove:
        _remove_student_upload_file(fpath)

    for col_name in (
        "exam_sessions",
        "live_exams",
        "proctoring_logs",
        "proctoring_evidence",
        "submissions",
        "evaluations",
        "session_logs",
        "exam_recordings",
        "screen_recordings",
    ):
        coll = getattr(db, col_name, None)
        if coll is None:
            continue
        if hasattr(coll, "delete_many"):
            coll.delete_many({"tenant_id": tenant_id, "username": username})
        elif hasattr(coll, "delete_one"):
            while True:
                del_res = coll.delete_one({"tenant_id": tenant_id, "username": username})
                if not (getattr(del_res, "deleted_count", 0) or getattr(del_res, "matched_count", 0)):
                    break


def delete_student_record(db: Any, tenant_id: str, username: str) -> None:
    """Delete a student and ALL associated MongoDB records and uploaded media files."""
    existing = db.users.find_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"_id": 0, "username": 1, "face_photo_path": 1, "face_image_url": 1},
    )
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found in your organization")

    for key in ("face_photo_path", "face_image_url"):
        if existing.get(key):
            _remove_student_upload_file(existing[key])

    _clear_student_exam_records(db, tenant_id, username)

    # Wipe remaining account/schedule/auth records for this student within the organization
    db.users.delete_one({"tenant_id": tenant_id, "username": username, "role": "student"})
    db.batches.update_many({"tenant_id": tenant_id, "students": username}, {"$pull": {"students": username}})
    release_slot_locks_for_target(db, tenant_id, username)
    db.timetables.delete_many({"tenant_id": tenant_id, "target_id": username})
    db.sessions.delete_many({"tenant_id": tenant_id, "username": username})
    db.login_attempts.delete_many({"tenant_id": tenant_id, "username": username})


_EXAM_RECORD_COLLECTIONS = (
    "exam_sessions",
    "live_exams",
    "proctoring_logs",
    "proctoring_evidence",
    "submissions",
    "evaluations",
    "session_logs",
    "exam_recordings",
    "screen_recordings",
)
_MEDIA_RECORD_COLLECTIONS = (
    "submissions",
    "exam_recordings",
    "screen_recordings",
    "exam_sessions",
    "proctoring_evidence",
)


def bulk_delete_student_records(db: Any, tenant_id: str, usernames: List[str]) -> Dict[str, List[str]]:
    """Delete multiple students and their records in batches (with fallback for minimal mock DBs)."""
    seen = set()
    cleaned: List[str] = []
    for raw in usernames:
        uname = str(raw or "").strip()
        if uname and uname not in seen:
            seen.add(uname)
            cleaned.append(uname)

    if not cleaned:
        return {"deleted_usernames": [], "not_found": []}

    # Simple unit-test DB doubles lack PyMongo's Database.client and $in operator support.
    if not hasattr(db, "client"):
        deleted_usernames: List[str] = []
        not_found: List[str] = []
        for uname in cleaned:
            try:
                delete_student_record(db, tenant_id, uname)
                deleted_usernames.append(uname)
            except HTTPException as exc:
                if exc.status_code == status.HTTP_404_NOT_FOUND:
                    not_found.append(uname)
                    continue
                raise
        return {"deleted_usernames": deleted_usernames, "not_found": not_found}

    deleted_set = set()
    deleted_usernames = []
    for start in range(0, len(cleaned), 500):
        batch = cleaned[start:start + 500]
        existing_rows = list(
            db.users.find(
                {"tenant_id": tenant_id, "username": {"$in": batch}, "role": "student"},
                {"_id": 0, "username": 1, "face_photo_path": 1, "face_image_url": 1},
            )
        )
        if not existing_rows:
            continue

        found_batch: List[str] = []
        for row in existing_rows:
            uname = str(row.get("username") or "").strip()
            if not uname:
                continue
            found_batch.append(uname)
            deleted_set.add(uname)
            for key in ("face_photo_path", "face_image_url"):
                if row.get(key):
                    _remove_student_upload_file(row[key])

        if not found_batch:
            continue
        deleted_usernames.extend(found_batch)

        for col_name in _MEDIA_RECORD_COLLECTIONS:
            coll = getattr(db, col_name, None)
            if coll is None:
                continue
            for doc in coll.find({"tenant_id": tenant_id, "username": {"$in": found_batch}}, {"_id": 0}):
                for fkey in ("video_file", "screen_file", "audio_file", "image_url", "camera_image_path"):
                    if isinstance(doc.get(fkey), str):
                        _remove_student_upload_file(doc[fkey])

        for col_name in _EXAM_RECORD_COLLECTIONS:
            coll = getattr(db, col_name, None)
            if coll is not None:
                coll.delete_many({"tenant_id": tenant_id, "username": {"$in": found_batch}})

        db.users.delete_many({"tenant_id": tenant_id, "username": {"$in": found_batch}, "role": "student"})
        db.batches.update_many({"tenant_id": tenant_id, "students": {"$in": found_batch}}, {"$pull": {"students": {"$in": found_batch}}})
        slot_locks = getattr(db, "slot_locks", None)
        if slot_locks is not None:
            slot_locks.delete_many({"tenant_id": tenant_id, "target_id": {"$in": found_batch}})
        db.timetables.delete_many({"tenant_id": tenant_id, "target_id": {"$in": found_batch}})
        db.sessions.delete_many({"tenant_id": tenant_id, "username": {"$in": found_batch}})
        db.login_attempts.delete_many({"tenant_id": tenant_id, "username": {"$in": found_batch}})

    not_found = [u for u in cleaned if u not in deleted_set]
    return {"deleted_usernames": deleted_usernames, "not_found": not_found}


def get_student_full_profile(db: Any, tenant_id: str, username: str) -> Dict[str, Any]:
    """Fetch a student's complete profile, schedule, attempt history, and org categories."""
    student = db.users.find_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"_id": 0, "password_hash": 0, "face_descriptor": 0, "face_descriptors": 0, "voice_embedding": 0},
    )
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found in your organization")

    resolved_tt = resolve_student_timetable(db, tenant_id, student)
    schedule = resolved_tt.get("schedule")
    if schedule:
        schedule = {
            **schedule,
            "source": resolved_tt.get("source") or schedule.get("source"),
            "slot_state": resolved_tt.get("slot_state") or schedule.get("slot_status") or "active",
            "booked_by": resolved_tt.get("booked_by") or schedule.get("booked_by") or "admin",
        }

    raw_subs = list(
        db.submissions.find({"tenant_id": tenant_id, "username": username}, {"_id": 0}).sort("submitted_at", -1)
    )
    evals_by_sid = {
        e["session_id"]: e
        for e in db.evaluations.find({"tenant_id": tenant_id, "username": username}, {"_id": 0})
        if e.get("session_id")
    }
    sessions_by_sid = {
        s["session_id"]: s
        for s in db.exam_sessions.find({"tenant_id": tenant_id, "username": username}, {"_id": 0})
        if s.get("session_id")
    }
    proctor_counts: Dict[str, int] = {}
    proctor_coll = getattr(db, "proctoring_logs", None)
    if proctor_coll is not None:
        for pl in proctor_coll.find(
            {"tenant_id": tenant_id, "username": username},
            {"_id": 0, "session_id": 1},
        ):
            psid = str(pl.get("session_id") or "").strip()
            if psid:
                proctor_counts[psid] = proctor_counts.get(psid, 0) + 1

    grouped_subs: Dict[str, List[Dict[str, Any]]] = {}
    for sub in raw_subs:
        sid = sub.get("session_id") or "default"
        grouped_subs.setdefault(sid, []).append(sub)

    all_sids = list(
        dict.fromkeys(list(sessions_by_sid.keys()) + list(grouped_subs.keys()) + list(evals_by_sid.keys()))
    )
    included_items: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []
    number_entries: List[Dict[str, Any]] = []
    for sid in all_sids:
        sess = sessions_by_sid.get(sid) or {}
        ev = evals_by_sid.get(sid) or {}
        subs = grouped_subs.get(sid) or []
        has_done_eval = bool(ev) and (str(ev.get("status") or "").strip().lower() == "done" or bool(ev.get("done")))
        if not should_include_attempt_session(sess, has_submissions=bool(subs), has_done_eval=has_done_eval):
            continue

        scored_vals = [float(s["score"]) for s in subs if isinstance(s.get("score"), (int, float))]
        avg_sub = round(sum(scored_vals) / len(scored_vals), 1) if scored_vals else None
        fin = ev.get("final_result") or {}
        score_val = (
            fin.get("adjusted_score")
            if fin.get("adjusted_score") is not None
            else (sess.get("score") if sess.get("score") is not None else avg_sub)
        )
        decision_val = (
            fin.get("decision")
            or sess.get("decision")
            or (subs[0].get("decision") if subs else None)
            or sess.get("status")
        )
        q_summary = summarize_attempt_questions(subs, ev, sess)["summary"]
        started_ts = (
            sess.get("started_at")
            or (subs[-1].get("submitted_at") if subs else None)
            or sess.get("ended_at")
            or ev.get("evaluated_at")
            or ""
        )
        submitted_ts = (
            ev.get("evaluated_at")
            or (subs[0].get("submitted_at") if subs else None)
            or sess.get("ended_at")
            or sess.get("started_at")
        )
        raw_num = parse_attempt_number(
            sess.get("attempt_number")
            if sess.get("attempt_number") is not None
            else (subs[-1].get("attempt_number") if subs else None)
        )
        number_entries.append(
            {
                "session_id": sid,
                "raw_num": raw_num,
                "start_ts": str(
                    sess.get("started_at")
                    or sess.get("ended_at")
                    or (subs[-1].get("submitted_at") if subs else "")
                    or ""
                ),
            }
        )
        platform_val = resolve_attempt_platform(sess, subs)
        included_items.append(
            (
                str(started_ts),
                {
                    "session_id": sid,
                    "attempt_number": 0,
                    "mode": platform_val,
                    "platform": platform_val,
                    "score": score_val,
                    "decision": decision_val,
                    "evaluation_status": ev.get("status") or sess.get("evaluation_status") or ("done" if fin else "pending"),
                    "status": str(sess.get("status") or "").strip().lower(),
                    "termination_reason": str(sess.get("termination_reason") or "").strip(),
                    "questions_answered": len(subs),
                    "total_questions": q_summary["total_questions"],
                    "questions_attempted": q_summary["attempted_count"],
                    "questions_skipped": q_summary["skipped_count"],
                    "proctoring_count": proctor_counts.get(sid, 0),
                    "submitted_at": submitted_ts,
                },
                {"start_ts": str(started_ts)},
            )
        )

    resolved_nums = resolve_user_attempt_numbers(number_entries)
    for _, entry, _ in included_items:
        entry["attempt_number"] = resolved_nums.get(str(entry["session_id"]), 1)

    included_items.sort(
        key=lambda item: (int(item[1]["attempt_number"]), item[0], str(item[1]["session_id"])),
        reverse=True,
    )
    history: List[Dict[str, Any]] = [entry for _, entry, _ in included_items]
    category_options = get_scoped_category_metadata(db, tenant_id, group_id=student.get("group_id"))
    categories = [c["name"] for c in category_options]

    # Filter out any preferred_categories that were completely deleted from db.categories
    existing_cat_names = {
        d["name"] for d in db.categories.find({"tenant_id": tenant_id}, {"_id": 0, "name": 1})
    }
    if student.get("preferred_categories"):
        student["preferred_categories"] = [
            c for c in student["preferred_categories"] if c in existing_cat_names or c in categories
        ]

    effective = resolve_effective_student_settings(
        db,
        tenant_id,
        group_id=student.get("group_id"),
        student_doc=student,
    )
    apply_student_attempt_defaults(student, int(effective.get("max_attempts") or get_tenant_default_max_attempts(db, tenant_id)))
    availability = get_question_availability_counts(
        db,
        tenant_id,
        group_id=student.get("group_id"),
        group_categories=effective.get("selected_categories") if student.get("group_id") else None,
        student_categories=student.get("preferred_categories") or [],
    )

    return {
        "profile": student,
        "schedule": schedule,
        "schedule_state": resolved_tt.get("slot_state", "no_timetable"),
        "schedule_selection_mode": resolved_tt.get("schedule_selection_mode", "admin"),
        "history": history,
        "available_categories": categories,
        "category_options": category_options,
        "effective_settings": effective,
        "question_availability": availability,
    }


def bulk_import_students_records(
    db: Any,
    tenant_id: str,
    raw_bytes: bytes,
    filename: str,
    group_id: Optional[str] = None,
    include_created: bool = False,
) -> Dict[str, Any]:
    """Bulk import students from CSV or Excel (.xlsx), optionally auto-assigning to a group."""
    rows = parse_spreadsheet_rows(raw_bytes, filename)

    created, skipped, errors = 0, 0, []
    created_students: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows, start=2):
        name = row.get("name") or row.get("full name") or row.get("student name") or ""
        email = (row.get("email") or row.get("email id") or "").strip().lower()
        if len(name.strip()) < 2 or "@" not in email:
            errors.append(f"Row {idx}: valid name and email are required")
            continue
        try:
            doc, raw_password = create_student_record(
                db=db,
                tenant_id=tenant_id,
                name=name,
                email=email,
                group_id=group_id,
            )
            created += 1
            if include_created:
                created_students.append({"doc": doc, "raw_password": raw_password})
        except HTTPException as exc:
            if exc.status_code == status.HTTP_409_CONFLICT:
                skipped += 1
            else:
                errors.append(f"Row {idx}: {exc.detail}")

    res: Dict[str, Any] = {"success": True, "created": created, "skipped": skipped, "errors": errors}
    if include_created:
        res["created_students"] = created_students
    return res
