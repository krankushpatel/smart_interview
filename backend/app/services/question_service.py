"""Modular Question Bank service (single create, update, delete, image upload, and bulk import)."""
from __future__ import annotations

import random
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.config import settings
from app.services.spreadsheet_utils import parse_spreadsheet_rows

MAX_QUESTION_IMAGE_BYTES = 1 * 1024 * 1024  # 1 MB
ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
DIFFICULTY_LEVELS = ("Easy", "Medium", "Hard")


class DifficultyCountsPayload(BaseModel):
    Easy: int = Field(default=0, ge=0, le=100)
    Medium: int = Field(default=0, ge=0, le=100)
    Hard: int = Field(default=0, ge=0, le=100)


def normalize_difficulty_counts(raw: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """Normalize Easy/Medium/Hard (L1/L2/L3) counts safely into non-negative integers."""
    if not isinstance(raw, dict):
        return {"Easy": 0, "Medium": 0, "Hard": 0}

    def _nonneg(val: Any) -> int:
        try:
            return max(0, min(100, int(val or 0)))
        except (TypeError, ValueError):
            return 0

    return {
        "Easy": _nonneg(raw.get("Easy") if "Easy" in raw else raw.get("easy", raw.get("l1", 0))),
        "Medium": _nonneg(raw.get("Medium") if "Medium" in raw else raw.get("medium", raw.get("l2", 0))),
        "Hard": _nonneg(raw.get("Hard") if "Hard" in raw else raw.get("hard", raw.get("l3", 0))),
    }


def save_question_image(tenant_id: str, filename: str, raw_bytes: bytes) -> str:
    """Validate and save a question image (max 1 MB, JPG/PNG) and return its public /uploads path."""
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only JPG and PNG images are allowed.")
    if len(raw_bytes) > MAX_QUESTION_IMAGE_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Image size exceeds 1 MB limit.")

    target_dir = settings.uploads_dir / "questions" / tenant_id
    target_dir.mkdir(parents=True, exist_ok=True)
    out_name = f"q_{uuid.uuid4().hex[:12]}{ext}"
    (target_dir / out_name).write_bytes(raw_bytes)
    return f"/uploads/questions/{tenant_id}/{out_name}"


def _remove_upload_file(public_path: Optional[str]) -> None:
    """Safely delete a file under uploads_dir from its /uploads/... URL path."""
    if not public_path or not public_path.startswith("/uploads/"):
        return
    rel = public_path[len("/uploads/"):].lstrip("/\\")
    base = settings.uploads_dir.resolve()
    target = (base / rel).resolve()
    if str(target).startswith(str(base)) and target.exists() and target.is_file():
        target.unlink(missing_ok=True)


def normalize_question_text(question: str) -> str:
    """Normalize question text for organization-wide duplicate detection."""
    return " ".join((question or "").strip().lower().split())


def _format_question_location(doc: Dict[str, Any]) -> str:
    if doc.get("group_id"):
        label = doc.get("group_name") or doc.get("group_id")
        return f"Group '{label}'"
    return "Org-Wide Question Bank"


def _find_duplicate_question(
    db: Any,
    tenant_id: str,
    q_norm: str,
    exclude_question_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    base_filter: Dict[str, Any] = {"tenant_id": tenant_id}
    if exclude_question_id is not None:
        base_filter["question_id"] = {"$ne": exclude_question_id}

    existing = db.questions.find_one(
        {**base_filter, "question_norm": q_norm},
        {"_id": 0, "question_id": 1, "question": 1, "group_id": 1, "group_name": 1},
    )
    if existing:
        return existing

    if not q_norm:
        return None
    ws_pattern = r"^\s*" + r"\s+".join(re.escape(part) for part in q_norm.split(" ")) + r"\s*$"
    return db.questions.find_one(
        {**base_filter, "question": {"$regex": ws_pattern, "$options": "i"}},
        {"_id": 0, "question_id": 1, "question": 1, "group_id": 1, "group_name": 1},
    )


def _ensure_unique_question_in_org(
    db: Any,
    tenant_id: str,
    q_norm: str,
    exclude_question_id: Optional[int] = None,
) -> None:
    dup = _find_duplicate_question(db, tenant_id, q_norm, exclude_question_id=exclude_question_id)
    if dup:
        location = _format_question_location(dup)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Duplicate question: already exists in {location} (Question #{dup.get('question_id')}).",
        )


def _resolve_group(db: Any, tenant_id: str, group_id: Optional[str]) -> Optional[Dict[str, Any]]:
    gid = (group_id or "").strip()
    if not gid:
        return None
    group_doc = db.batches.find_one({"tenant_id": tenant_id, "group_id": gid}, {"_id": 0, "group_id": 1, "name": 1})
    if not group_doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target group not found in your organization.")
    return group_doc


def create_question_record(
    db: Any,
    tenant_id: str,
    *,
    question: str,
    category: str = "General",
    difficulty: str = "Medium",
    class_name: str = "General",
    group_id: Optional[str] = None,
    keywords: Optional[List[str]] = None,
    hide_from_student: bool = False,
    send_text_only_to_ai: bool = False,
    image_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a question in MongoDB with optional Group, Class/Subject, Category, and Image."""
    q_text = (question or "").strip()
    if len(q_text) < 5:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Question text must be at least 5 characters.")

    if hide_from_student and not image_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Hide question text from student requires uploading an image.",
        )

    group_doc = _resolve_group(db, tenant_id, group_id)
    q_norm = normalize_question_text(q_text)
    _ensure_unique_question_in_org(db, tenant_id, q_norm)

    cat = (category or "").strip() or "General"
    cls = (class_name or "").strip() or "General"
    diff = (difficulty or "Medium").strip().capitalize()
    if diff not in {"Easy", "Medium", "Hard"}:
        diff = "Medium"

    db.categories.update_one({"tenant_id": tenant_id, "name": cat}, {"$setOnInsert": {"tenant_id": tenant_id, "name": cat}}, upsert=True)
    db.classes.update_one({"tenant_id": tenant_id, "name": cls}, {"$setOnInsert": {"tenant_id": tenant_id, "name": cls}}, upsert=True)

    last = db.questions.find_one({"tenant_id": tenant_id}, sort=[("question_id", -1)])
    next_id = (last["question_id"] + 1) if last and "question_id" in last else 1

    doc: Dict[str, Any] = {
        "tenant_id": tenant_id,
        "question_id": next_id,
        "question": q_text,
        "question_norm": q_norm,
        "category": cat,
        "difficulty": diff,
        "class_name": cls,
        "group_id": group_doc["group_id"] if group_doc else None,
        "group_name": group_doc["name"] if group_doc else None,
        "keywords": [k.strip() for k in (keywords or []) if k.strip()],
        "image_url": image_url,
        "hide_from_student": bool(hide_from_student),
        "send_text_only_to_ai": bool(send_text_only_to_ai),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        db.questions.insert_one(doc)
    except DuplicateKeyError:
        _ensure_unique_question_in_org(db, tenant_id, q_norm)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate question or ID conflict. Please retry.",
        )
    doc.pop("_id", None)
    return doc


def update_question_record(
    db: Any,
    tenant_id: str,
    question_id: int,
    *,
    question: str,
    category: str = "General",
    difficulty: str = "Medium",
    class_name: str = "General",
    group_id: Optional[str] = None,
    keywords: Optional[List[str]] = None,
    hide_from_student: bool = False,
    send_text_only_to_ai: bool = False,
    image_url: Optional[str] = None,
    clear_image: bool = False,
) -> Dict[str, Any]:
    """Update an existing question in MongoDB."""
    existing = db.questions.find_one({"tenant_id": tenant_id, "question_id": question_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")

    q_text = (question or "").strip()
    if len(q_text) < 5:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Question text must be at least 5 characters.")

    final_image = None if clear_image else (image_url if image_url is not None else existing.get("image_url"))
    if hide_from_student and not final_image:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Hide question text from student requires an image.",
        )

    group_doc = _resolve_group(db, tenant_id, group_id)
    q_norm = normalize_question_text(q_text)
    _ensure_unique_question_in_org(db, tenant_id, q_norm, exclude_question_id=question_id)

    cat = (category or "").strip() or "General"
    cls = (class_name or "").strip() or "General"
    diff = (difficulty or "Medium").strip().capitalize()
    if diff not in {"Easy", "Medium", "Hard"}:
        diff = "Medium"

    db.categories.update_one({"tenant_id": tenant_id, "name": cat}, {"$setOnInsert": {"tenant_id": tenant_id, "name": cat}}, upsert=True)
    db.classes.update_one({"tenant_id": tenant_id, "name": cls}, {"$setOnInsert": {"tenant_id": tenant_id, "name": cls}}, upsert=True)

    set_fields = {
        "question": q_text,
        "question_norm": q_norm,
        "category": cat,
        "difficulty": diff,
        "class_name": cls,
        "group_id": group_doc["group_id"] if group_doc else None,
        "group_name": group_doc["name"] if group_doc else None,
        "keywords": [k.strip() for k in (keywords or []) if k.strip()],
        "image_url": final_image,
        "hide_from_student": bool(hide_from_student),
        "send_text_only_to_ai": bool(send_text_only_to_ai),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    update_doc: Dict[str, Any] = {"$set": set_fields}
    if group_doc:
        update_doc["$pull"] = {"excluded_group_ids": group_doc["group_id"]}

    try:
        db.questions.update_one({"tenant_id": tenant_id, "question_id": question_id}, update_doc)
    except DuplicateKeyError:
        _ensure_unique_question_in_org(db, tenant_id, q_norm, exclude_question_id=question_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate question in this organization.",
        )
    old_img = existing.get("image_url")
    if old_img and old_img != final_image:
        if db.questions.count_documents({"tenant_id": tenant_id, "image_url": old_img}) == 0:
            _remove_upload_file(old_img)
    return db.questions.find_one({"tenant_id": tenant_id, "question_id": question_id}, {"_id": 0}) or {}


def delete_question_record(db: Any, tenant_id: str, question_id: int) -> None:
    """Delete a question, its physical image (if unreferenced), and orphaned category/class."""
    existing = db.questions.find_one({"tenant_id": tenant_id, "question_id": question_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")

    db.questions.delete_one({"tenant_id": tenant_id, "question_id": question_id})

    old_img = existing.get("image_url")
    if old_img and db.questions.count_documents({"tenant_id": tenant_id, "image_url": old_img}) == 0:
        _remove_upload_file(old_img)

    cat = (existing.get("category") or "").strip()
    if cat and cat != "General":
        if db.questions.count_documents({"tenant_id": tenant_id, "category": cat}) == 0:
            db.categories.delete_one({"tenant_id": tenant_id, "name": cat})

    cls = (existing.get("class_name") or "").strip()
    if cls and cls != "General":
        if db.questions.count_documents({"tenant_id": tenant_id, "class_name": cls}) == 0:
            db.classes.delete_one({"tenant_id": tenant_id, "name": cls})


def remove_question_from_group(db: Any, tenant_id: str, question_id: int, group_id: str) -> Dict[str, Any]:
    """
    Remove a question from a specific group without deleting it from the Question Bank.
    If the question was directly assigned to that group, revert it to Org-Wide; in all cases,
    record the group in excluded_group_ids so org-wide inclusion/fallback also excludes it for that group.
    """
    existing = db.questions.find_one({"tenant_id": tenant_id, "question_id": question_id}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found.")

    group_doc = _resolve_group(db, tenant_id, group_id)
    if not group_doc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Valid group_id is required.")

    gid = group_doc["group_id"]
    set_fields: Dict[str, Any] = {"updated_at": datetime.now(timezone.utc).isoformat()}
    if existing.get("group_id") == gid:
        set_fields["group_id"] = None
        set_fields["group_name"] = None

    db.questions.update_one(
        {"tenant_id": tenant_id, "question_id": question_id},
        {
            "$set": set_fields,
            "$addToSet": {"excluded_group_ids": gid},
        },
    )
    return db.questions.find_one({"tenant_id": tenant_id, "question_id": question_id}, {"_id": 0}) or {}


def bulk_import_questions_records(
    db: Any,
    tenant_id: str,
    raw_bytes: bytes,
    filename: str,
    group_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Bulk import questions from CSV or Excel (.xlsx), enforcing org-wide uniqueness."""
    rows = parse_spreadsheet_rows(raw_bytes, filename)
    created = 0
    skipped = 0
    errors: List[str] = []
    skipped_reasons: List[str] = []
    seen_norms_in_file: Dict[str, int] = {}

    for idx, row in enumerate(rows, start=2):
        q_text = (row.get("question") or row.get("question text") or "").strip()
        if len(q_text) < 5:
            errors.append(f"Row {idx}: Question text is required and must be at least 5 characters.")
            continue

        q_norm = normalize_question_text(q_text)
        if q_norm in seen_norms_in_file:
            skipped += 1
            skipped_reasons.append(f"Row {idx}: Skipped duplicate of row {seen_norms_in_file[q_norm]} in this file.")
            continue
        seen_norms_in_file[q_norm] = idx

        cat = (row.get("category") or "General").strip() or "General"
        diff = (row.get("difficulty") or "Medium").strip() or "Medium"
        cls = (row.get("class_name") or row.get("class") or row.get("subject") or "General").strip() or "General"
        kws = [k.strip() for k in (row.get("keywords") or "").split(",") if k.strip()]
        try:
            create_question_record(
                db=db,
                tenant_id=tenant_id,
                question=q_text,
                category=cat,
                difficulty=diff,
                class_name=cls,
                group_id=group_id,
                keywords=kws,
            )
            created += 1
        except HTTPException as exc:
            if exc.status_code == status.HTTP_409_CONFLICT:
                skipped += 1
                skipped_reasons.append(f"Row {idx}: {exc.detail}")
            else:
                errors.append(f"Row {idx}: {exc.detail}")
        except Exception as exc:
            errors.append(f"Row {idx}: {str(exc)}")

    return {
        "success": True,
        "total": len(rows),
        "created": created,
        "skipped": skipped,
        "failed": len(errors),
        "skipped_reasons": skipped_reasons,
        "errors": errors,
    }


def get_scoped_category_metadata(
    db: Any,
    tenant_id: str,
    group_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Return categories scoped to Individual (org-wide only) or a specific Group (group + org-wide),
    along with the Class / Subject names each category belongs to.
    """
    cat_classes: Dict[str, set] = {}
    cat_groups: Dict[str, set] = {}

    for q in db.questions.find(
        {"tenant_id": tenant_id},
        {"_id": 0, "category": 1, "class_name": 1, "group_id": 1, "excluded_group_ids": 1},
    ):
        if group_id and group_id in (q.get("excluded_group_ids") or []):
            continue
        cat = (q.get("category") or "General").strip()
        cls = (q.get("class_name") or "General").strip()
        gid = q.get("group_id") or None
        cat_classes.setdefault(cat, set()).add(cls)
        cat_groups.setdefault(cat, set()).add(gid)

    all_db_cats = [d["name"] for d in db.categories.find({"tenant_id": tenant_id}, {"_id": 0, "name": 1})]
    for cat in all_db_cats:
        if cat not in cat_groups:
            cat_classes.setdefault(cat, {"General"})
            cat_groups.setdefault(cat, {None})

    result: List[Dict[str, Any]] = []
    for cat in sorted(cat_groups.keys(), key=str.lower):
        gids = cat_groups[cat]
        is_org_wide = None in gids
        in_target_group = bool(group_id and group_id in gids)

        if group_id:
            if not (is_org_wide or in_target_group):
                continue
        else:
            if not is_org_wide:
                continue

        result.append(
            {
                "name": cat,
                "class_names": sorted(cat_classes.get(cat) or {"General"}, key=str.lower),
                "is_org_wide": is_org_wide,
                "in_group": in_target_group,
            }
        )
    return result


def _sanitize_for_student(q: Dict[str, Any]) -> Dict[str, Any]:
    """Strip hidden question text before sending to the student client."""
    hide = bool(q.get("hide_from_student", False))
    return {
        "question_id": q["question_id"],
        "question": "" if hide else q.get("question", ""),
        "category": q.get("category", "General"),
        "difficulty": q.get("difficulty", "Medium"),
        "class_name": q.get("class_name", "General"),
        "image_url": q.get("image_url"),
        "hide_from_student": hide,
    }


def _collect_scoped_question_pool(
    db: Any,
    tenant_id: str,
    *,
    group_id: Optional[str] = None,
    group_categories: Optional[List[str]] = None,
    student_categories: Optional[List[str]] = None,
    shuffle: bool = False,
) -> Dict[str, Any]:
    """
    Shared Group/Individual/Category question pool resolver used by both
    DB availability counting and interview question selection.
    """
    gid = (group_id or "").strip() or None
    group_cats = [c.strip() for c in (group_categories or []) if c and c.strip()]
    student_cats = [c.strip() for c in (student_categories or []) if c and c.strip()]

    if group_cats and student_cats:
        overlap = [c for c in student_cats if c in group_cats]
        active_categories = overlap if overlap else student_cats
    else:
        active_categories = student_cats or group_cats

    cat_filter = {"category": {"$in": active_categories}} if active_categories else {}

    if not gid:
        pool = list(db.questions.find({"tenant_id": tenant_id, "group_id": None, **cat_filter}, {"_id": 0}))
        if shuffle:
            random.shuffle(pool)
        selection_mode = "individual_org_wide"
    elif not active_categories:
        group_pool = list(
            db.questions.find(
                {"tenant_id": tenant_id, "group_id": gid, "excluded_group_ids": {"$ne": gid}},
                {"_id": 0},
            )
        )
        if group_pool:
            if shuffle:
                random.shuffle(group_pool)
            pool = group_pool
            selection_mode = "group_only"
        else:
            org_pool = list(
                db.questions.find(
                    {"tenant_id": tenant_id, "group_id": None, "excluded_group_ids": {"$ne": gid}},
                    {"_id": 0},
                )
            )
            if shuffle:
                random.shuffle(org_pool)
            pool = org_pool
            selection_mode = "org_fallback"
    else:
        group_pool = list(
            db.questions.find(
                {"tenant_id": tenant_id, "group_id": gid, "excluded_group_ids": {"$ne": gid}, **cat_filter},
                {"_id": 0},
            )
        )
        org_pool = list(
            db.questions.find(
                {"tenant_id": tenant_id, "group_id": None, "excluded_group_ids": {"$ne": gid}, **cat_filter},
                {"_id": 0},
            )
        )
        if shuffle:
            random.shuffle(group_pool)
            random.shuffle(org_pool)
        seen_norms = set()
        pool = []
        for q in group_pool + org_pool:
            q_norm = q.get("question_norm") or normalize_question_text(q.get("question", ""))
            if q_norm and q_norm in seen_norms:
                continue
            if q_norm:
                seen_norms.add(q_norm)
            pool.append(q)
        selection_mode = "group_and_org_by_category"

    return {
        "pool": pool,
        "selection_mode": selection_mode,
        "active_categories": active_categories,
    }


def _normalized_q_difficulty(q: Dict[str, Any]) -> str:
    diff = (q.get("difficulty") or "Medium").strip().capitalize()
    return diff if diff in DIFFICULTY_LEVELS else "Medium"


def get_question_availability_counts(
    db: Any,
    tenant_id: str,
    *,
    group_id: Optional[str] = None,
    selected_categories: Optional[List[str]] = None,
    group_categories: Optional[List[str]] = None,
    student_categories: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Return available question counts (total, easy/L1, medium/L2, hard/L3) for the active scope & categories."""
    if group_id and student_categories is None and group_categories is None:
        grp_cats = selected_categories
        stu_cats = None
    elif not group_id and student_categories is None and group_categories is None:
        grp_cats = None
        stu_cats = selected_categories
    else:
        grp_cats = group_categories
        stu_cats = student_categories

    resolved = _collect_scoped_question_pool(
        db,
        tenant_id,
        group_id=group_id,
        group_categories=grp_cats,
        student_categories=stu_cats,
        shuffle=False,
    )
    counts = {"Easy": 0, "Medium": 0, "Hard": 0}
    for q in resolved["pool"]:
        counts[_normalized_q_difficulty(q)] += 1

    return {
        "total": len(resolved["pool"]),
        "easy": counts["Easy"],
        "medium": counts["Medium"],
        "hard": counts["Hard"],
        "selection_mode": resolved["selection_mode"],
        "active_categories": resolved["active_categories"],
    }


def validate_question_distribution(
    db: Any,
    tenant_id: str,
    *,
    group_id: Optional[str] = None,
    selected_categories: Optional[List[str]] = None,
    group_categories: Optional[List[str]] = None,
    student_categories: Optional[List[str]] = None,
    total_questions: int = 10,
    difficulty_counts: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """Ensure L1+L2+L3 distribution does not conflict with total_questions or exceed DB availability."""
    dc = normalize_difficulty_counts(difficulty_counts)
    level_sum = dc["Easy"] + dc["Medium"] + dc["Hard"]
    if level_sum <= 0:
        return dc

    if level_sum != total_questions:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Conflict: L1 ({dc['Easy']}) + L2 ({dc['Medium']}) + L3 ({dc['Hard']}) = {level_sum} "
                f"does not match Total Questions ({total_questions}). Update Total Questions or adjust L1/L2/L3 counts."
            ),
        )

    avail = get_question_availability_counts(
        db,
        tenant_id,
        group_id=group_id,
        selected_categories=selected_categories,
        group_categories=group_categories,
        student_categories=student_categories,
    )
    checks = (
        ("L1 (Easy)", "Easy", "easy"),
        ("L2 (Medium)", "Medium", "medium"),
        ("L3 (Hard)", "Hard", "hard"),
    )
    for label, dc_key, avail_key in checks:
        if dc[dc_key] > avail[avail_key]:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Requested {label} = {dc[dc_key]}, but only {avail[avail_key]} {dc_key} question(s) "
                    f"are available in database for the selected categories."
                ),
            )
    return dc


def select_interview_questions_for_student(
    db: Any,
    tenant_id: str,
    student_doc: Dict[str, Any],
    effective_settings: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Phase 6 Question Selection Engine with L1 (Easy), L2 (Medium), L3 (Hard) level distribution:
    - Individual (group_id=None): Org-Wide questions (filtered by student preferred_categories if set).
    - Group with NO selected_categories ([]): Group's own questions only; fallback to Org-Wide if Group has 0.
    - Group WITH selected_categories: Mix Group + Org-Wide questions matching active categories (Group prioritized).
    """
    group_id = student_doc.get("group_id") or None
    total_questions = max(1, int(effective_settings.get("total_questions", 10)))
    resolved = _collect_scoped_question_pool(
        db,
        tenant_id,
        group_id=group_id,
        group_categories=effective_settings.get("selected_categories"),
        student_categories=student_doc.get("preferred_categories"),
        shuffle=True,
    )
    pool = resolved["pool"]
    dc = normalize_difficulty_counts(effective_settings.get("difficulty_counts"))
    req_e, req_m, req_h = dc["Easy"], dc["Medium"], dc["Hard"]

    if req_e + req_m + req_h > 0:
        buckets: Dict[str, List[Dict[str, Any]]] = {"Easy": [], "Medium": [], "Hard": []}
        for q in pool:
            buckets[_normalized_q_difficulty(q)].append(q)

        selected: List[Dict[str, Any]] = []
        picked_ids = set()
        for level, limit in (("Easy", req_e), ("Medium", req_m), ("Hard", req_h)):
            for q in buckets[level][:limit]:
                selected.append(q)
                picked_ids.add(q.get("question_id"))

        # Graceful fallback if questions were deleted after configuration
        target_len = min(total_questions, len(pool))
        if len(selected) < target_len:
            for q in pool:
                if q.get("question_id") not in picked_ids:
                    selected.append(q)
                    picked_ids.add(q.get("question_id"))
                if len(selected) >= target_len:
                    break
        random.shuffle(selected)
    else:
        selected = pool[:total_questions]

    return {
        "questions": [_sanitize_for_student(q) for q in selected],
        "total_available": len(pool),
        "selection_mode": resolved["selection_mode"],
        "active_categories": resolved["active_categories"],
        "difficulty_counts": dc,
    }
