"""Modular Question Bank service (single create, update, delete, image upload, and bulk import)."""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from app.config import settings
from app.services.spreadsheet_utils import parse_spreadsheet_rows

MAX_QUESTION_IMAGE_BYTES = 1 * 1024 * 1024  # 1 MB
ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png"}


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
    db.questions.insert_one(doc)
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
    cat = (category or "").strip() or "General"
    cls = (class_name or "").strip() or "General"
    diff = (difficulty or "Medium").strip().capitalize()
    if diff not in {"Easy", "Medium", "Hard"}:
        diff = "Medium"

    db.categories.update_one({"tenant_id": tenant_id, "name": cat}, {"$setOnInsert": {"tenant_id": tenant_id, "name": cat}}, upsert=True)
    db.classes.update_one({"tenant_id": tenant_id, "name": cls}, {"$setOnInsert": {"tenant_id": tenant_id, "name": cls}}, upsert=True)

    set_fields = {
        "question": q_text,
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
    db.questions.update_one({"tenant_id": tenant_id, "question_id": question_id}, {"$set": set_fields})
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


def bulk_import_questions_records(
    db: Any,
    tenant_id: str,
    raw_bytes: bytes,
    filename: str,
    group_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Bulk import questions from CSV or Excel (.xlsx), optionally scoped to a Group."""
    rows = parse_spreadsheet_rows(raw_bytes, filename)
    created, errors = 0, []
    for idx, row in enumerate(rows, start=2):
        q_text = row.get("question") or row.get("question text") or ""
        if len(q_text.strip()) < 5:
            errors.append(f"Row {idx}: question text too short")
            continue
        cat = row.get("category") or "General"
        diff = row.get("difficulty") or "Medium"
        cls = row.get("class_name") or row.get("class") or row.get("subject") or "General"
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
            errors.append(f"Row {idx}: {exc.detail}")

    return {"success": True, "created": created, "errors": errors}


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

    for q in db.questions.find({"tenant_id": tenant_id}, {"_id": 0, "category": 1, "class_name": 1, "group_id": 1}):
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


def select_interview_questions_for_student(
    db: Any,
    tenant_id: str,
    student_doc: Dict[str, Any],
    effective_settings: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Phase 6 Question Selection Engine:
    - Individual (group_id=None): Org-Wide questions (filtered by student preferred_categories if set).
    - Group with NO selected_categories ([]): Group's own questions only; fallback to Org-Wide if Group has 0.
    - Group WITH selected_categories: Mix Group + Org-Wide questions matching active categories (Group prioritized).
    """
    group_id = student_doc.get("group_id") or None
    total_questions = max(1, int(effective_settings.get("total_questions", 10)))
    group_cats = [c.strip() for c in (effective_settings.get("selected_categories") or []) if c.strip()]
    student_cats = [c.strip() for c in (student_doc.get("preferred_categories") or []) if c.strip()]

    if group_cats and student_cats:
        overlap = [c for c in student_cats if c in group_cats]
        active_categories = overlap if overlap else student_cats
    else:
        active_categories = student_cats or group_cats

    cat_filter = {"category": {"$in": active_categories}} if active_categories else {}

    if not group_id:
        pool = list(db.questions.find({"tenant_id": tenant_id, "group_id": None, **cat_filter}, {"_id": 0}))
        random.shuffle(pool)
        selected = pool[:total_questions]
        selection_mode = "individual_org_wide"
        total_available = len(pool)
    elif not active_categories:
        group_pool = list(db.questions.find({"tenant_id": tenant_id, "group_id": group_id}, {"_id": 0}))
        if group_pool:
            random.shuffle(group_pool)
            selected = group_pool[:total_questions]
            selection_mode = "group_only"
            total_available = len(group_pool)
        else:
            org_pool = list(db.questions.find({"tenant_id": tenant_id, "group_id": None}, {"_id": 0}))
            random.shuffle(org_pool)
            selected = org_pool[:total_questions]
            selection_mode = "org_fallback"
            total_available = len(org_pool)
    else:
        group_pool = list(db.questions.find({"tenant_id": tenant_id, "group_id": group_id, **cat_filter}, {"_id": 0}))
        org_pool = list(db.questions.find({"tenant_id": tenant_id, "group_id": None, **cat_filter}, {"_id": 0}))
        random.shuffle(group_pool)
        random.shuffle(org_pool)
        combined = group_pool + org_pool
        selected = combined[:total_questions]
        selection_mode = "group_and_org_by_category"
        total_available = len(combined)

    return {
        "questions": [_sanitize_for_student(q) for q in selected],
        "total_available": total_available,
        "selection_mode": selection_mode,
        "active_categories": active_categories,
    }
