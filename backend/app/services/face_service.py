"""Real 128-D Face ID registration, verification, and evidence capture service."""
from __future__ import annotations

import base64
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status

from app.config import settings
from app.services.proctoring_service import record_proctor_event


def _save_face_photo(tenant_id: str, username: str, photo_b64: str) -> str:
    raw_b64 = photo_b64.split(",", 1)[1] if "," in photo_b64 else photo_b64
    try:
        raw = base64.b64decode(raw_b64)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid face photo encoding.")
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Face photo exceeds 2 MB limit.")

    target_dir = settings.uploads_dir / "faces" / tenant_id
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_user = "".join(c for c in username if c.isalnum() or c in ("_", "-", "."))
    out_name = f"{safe_user}_face.jpg"
    (target_dir / out_name).write_bytes(raw)
    return f"/uploads/faces/{tenant_id}/{out_name}"


def _normalize_descriptor(vec: List[float]) -> List[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0:
        return list(vec)
    return [v / norm for v in vec]


def _is_collapsed_descriptor(vec: List[float]) -> bool:
    if len(vec) != 128:
        return True
    normed = _normalize_descriptor(vec)
    spread = max(normed) - min(normed)
    return spread < 0.05


def _validate_descriptor(descriptor: Optional[List[float]]) -> List[float]:
    if not descriptor or len(descriptor) != 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="face_descriptor must contain 128 finite float values.",
        )
    cleaned: List[float] = []
    for val in descriptor:
        fv = float(val)
        if not math.isfinite(fv):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Non-finite float in face_descriptor.")
        cleaned.append(fv)
    normed = _normalize_descriptor(cleaned)
    if _is_collapsed_descriptor(normed):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid collapsed face descriptor - face recognition model may not have loaded cleanly.",
        )
    return normed


def register_student_face(
    db: Any,
    tenant_id: str,
    username: str,
    face_descriptor: Optional[List[float]] = None,
    face_descriptors: Optional[List[List[float]]] = None,
    face_photo_b64: Optional[str] = None,
) -> Dict[str, Any]:
    """Save a student's one-time Face ID 128-D templates and reference photo in MongoDB."""
    student = db.users.find_one({"tenant_id": tenant_id, "username": username, "role": "student"}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    cleaned_desc: List[float] = _validate_descriptor(face_descriptor) if face_descriptor else []
    templates: List[List[float]] = []
    if face_descriptors:
        templates = [_validate_descriptor(t) for t in face_descriptors if t]
    elif cleaned_desc:
        templates = [cleaned_desc]

    if not cleaned_desc and templates:
        cleaned_desc = templates[0]

    photo_path = student.get("face_photo_path") or ""
    if face_photo_b64:
        photo_path = _save_face_photo(tenant_id, username, face_photo_b64)

    if not cleaned_desc and not photo_path:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Provide 128-D face descriptor or photo.")

    now = datetime.now(timezone.utc).isoformat()
    db.users.update_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {
            "$set": {
                "face_registered": True,
                "face_descriptor": cleaned_desc,
                "face_descriptors": templates,
                "face_photo_path": photo_path,
                "face_registered_at": now,
                "updated_at": now,
            }
        },
    )
    return {
        "face_registered": True,
        "has_descriptor": len(cleaned_desc) == 128,
        "templates_count": len(templates),
        "face_photo_path": photo_path,
        "face_registered_at": now,
    }


def verify_student_face(
    db: Any,
    tenant_id: str,
    username: str,
    face_descriptor: Optional[List[float]] = None,
    *,
    session_id: Optional[str] = None,
    context: str = "pre_exam",
    snapshot_b64: Optional[str] = None,
    max_warnings: int = 5,
    confirm_strike: bool = True,
) -> Dict[str, Any]:
    """Verify live 128-D face descriptor against stored templates and log continuous proctoring events."""
    student = db.users.find_one({"tenant_id": tenant_id, "username": username, "role": "student"}, {"_id": 0})
    if not student or not student.get("face_registered"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Face ID is not registered yet.")

    templates: List[List[float]] = []
    saw_invalid_template = False

    def _collect_template(raw_vec: Any) -> None:
        nonlocal saw_invalid_template
        if not isinstance(raw_vec, list) or len(raw_vec) != 128:
            return
        try:
            vec = [float(v) for v in raw_vec]
        except (TypeError, ValueError):
            saw_invalid_template = True
            return
        if not all(math.isfinite(v) for v in vec) or _is_collapsed_descriptor(vec):
            saw_invalid_template = True
            return
        templates.append(_normalize_descriptor(vec))

    _collect_template(student.get("face_descriptor"))
    for t in (student.get("face_descriptors") or []):
        _collect_template(t)

    if not templates:
        if saw_invalid_template:
            return {
                "matched": False,
                "distance": None,
                "threshold": settings.face_match_threshold_pre_exam,
                "identity_status": "mismatch",
                "reason": "Registered Face ID is corrupted. Please ask your administrator to reset and re-register Face ID.",
            }
        # Legacy enrollment without 128-D descriptor
        return {"matched": bool(face_descriptor), "distance": None, "threshold": None, "identity_status": "verified"}

    threshold = (
        settings.face_match_threshold_continuous
        if context == "continuous"
        else settings.face_match_threshold_pre_exam
    )
    soft_threshold = round(threshold + 0.08, 4)
    if not face_descriptor or len(face_descriptor) != 128:
        return {
            "matched": False,
            "distance": None,
            "threshold": threshold,
            "identity_status": "mismatch",
            "reason": "No face detected in camera frame.",
        }

    live = _validate_descriptor(face_descriptor)
    min_dist = min(
        math.sqrt(sum((a - b) ** 2 for a, b in zip(tmpl, live)))
        for tmpl in templates
    )
    matched = min_dist < threshold
    borderline = (not matched) and (min_dist < soft_threshold)
    identity_status = "verified" if matched else ("borderline" if borderline else "mismatch")

    if not session_id and borderline:
        return {
            "matched": False,
            "borderline": True,
            "distance": round(min_dist, 4),
            "threshold": threshold,
            "soft_threshold": soft_threshold,
            "identity_status": "borderline",
            "reason": "Face almost matched (possible glasses or lighting change). Please adjust lighting or briefly remove glasses and retry.",
        }

    if session_id:
        detail = f"context={context}, distance={min_dist:.4f}, threshold={threshold}"
        if matched:
            db.live_exams.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"$set": {"identity_status": "verified", "updated_at": datetime.now(timezone.utc).isoformat()}},
            )
        else:
            if not confirm_strike:
                return {
                    "matched": False,
                    "borderline": borderline,
                    "distance": round(min_dist, 4),
                    "threshold": threshold,
                    "soft_threshold": soft_threshold,
                    "identity_status": identity_status,
                    "strike_deferred": True,
                }
            proctor_res = record_proctor_event(
                db=db,
                tenant_id=tenant_id,
                username=username,
                session_id=session_id,
                event_type="face_mismatch",
                detail=detail,
                snapshot_b64=snapshot_b64,
                max_warnings=max_warnings,
            )
            return {
                "matched": False,
                "distance": round(min_dist, 4),
                "threshold": threshold,
                "identity_status": "mismatch",
                "warnings": proctor_res.get("warnings"),
                "should_terminate": proctor_res.get("should_terminate", False),
            }

    return {
        "matched": matched,
        "distance": round(min_dist, 4),
        "threshold": threshold,
        "identity_status": identity_status,
    }
