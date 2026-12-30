"""Shared idempotent proctoring logger & violation strike tracker across Portal & Meetings."""
from __future__ import annotations

import base64
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings
from app.realtime.admin_ws_manager import admin_ws_manager

CRITICAL_PROCTOR_EVENTS = {
    "tab_switch",
    "fullscreen_exit",
    "devtools_attempt",
    "escape_key_exit",
    "multiple_faces_detected",
    "multiple_speakers_detected",
    "voice_mismatch",
    "split_screen_detected",
    "app_switcher_detected",
    "face_mismatch",
    "no_face_detected",
    "looking_away",
    "screenshot_attempt",
    "screen_share_stopped",
    "multiple_screens_detected",
}


def _save_evidence_snapshot(tenant_id: str, session_id: str, event_id: str, snapshot_b64: str) -> str:
    raw_b64 = snapshot_b64.split(",", 1)[1] if "," in snapshot_b64 else snapshot_b64
    raw = base64.b64decode(raw_b64)
    target_dir = settings.uploads_dir / "evidence" / tenant_id
    target_dir.mkdir(parents=True, exist_ok=True)
    rel_name = f"{session_id}_{event_id}.jpg"
    (target_dir / rel_name).write_bytes(raw)
    return f"evidence/{tenant_id}/{rel_name}"


def record_proctor_event(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    event_type: str,
    detail: str = "",
    event_id: Optional[str] = None,
    snapshot_b64: Optional[str] = None,
    max_warnings: int = 5,
) -> Dict[str, Any]:
    """Record a proctoring event idempotently, save snapshot if present, and track strike count."""
    eid = (event_id or "").strip() or uuid.uuid4().hex
    live_query: Dict[str, Any] = {"tenant_id": tenant_id, "username": username}
    if (session_id or "").strip():
        live_query["session_id"] = session_id.strip()

    existing = db.proctoring_logs.find_one({"tenant_id": tenant_id, "event_id": eid}, {"_id": 0})
    if existing:
        live = db.live_exams.find_one(live_query, {"_id": 0, "warnings": 1}) or {}
        warnings = int(live.get("warnings", 0))
        return {"duplicate": True, "warnings": warnings, "should_terminate": warnings >= max_warnings}

    if session_id:
        sess = db.exam_sessions.find_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0, "status": 1},
        )
        if sess and sess.get("status") in ("completed", "terminated", "abandoned", "ended"):
            live = db.live_exams.find_one(live_query, {"_id": 0, "warnings": 1}) or {}
            warnings = int(live.get("warnings", 0))
            return {"duplicate": False, "stale_session": True, "warnings": warnings, "should_terminate": False}

    live_before = db.live_exams.find_one(live_query, {"_id": 0, "warnings": 1}) or {}
    warnings_before = int(live_before.get("warnings", 0))
    if max_warnings > 0 and warnings_before >= max_warnings:
        return {
            "duplicate": False,
            "capped": True,
            "warnings": warnings_before,
            "max_warnings": max_warnings,
            "should_terminate": True,
        }

    now = datetime.now(timezone.utc).isoformat()
    db.proctoring_logs.insert_one(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": session_id,
            "event": event_type,
            "detail": detail,
            "event_id": eid,
            "timestamp": now,
        }
    )

    if snapshot_b64:
        try:
            rel_path = _save_evidence_snapshot(tenant_id, session_id, eid, snapshot_b64)
            db.proctoring_evidence.insert_one(
                {
                    "tenant_id": tenant_id,
                    "username": username,
                    "session_id": session_id,
                    "event_id": eid,
                    "event_name": event_type,
                    "camera_image_path": rel_path,
                    "timestamp": now,
                }
            )
        except Exception:
            pass

    is_critical = event_type in CRITICAL_PROCTOR_EVENTS
    live_update: Dict[str, Any] = {"$set": {"updated_at": now}}
    if is_critical:
        live_update["$inc"] = {"warnings": 1}
    if event_type == "face_mismatch":
        live_update["$set"]["identity_status"] = "mismatch"
    elif event_type == "no_face_detected":
        live_update["$set"]["identity_status"] = "pending"
    elif event_type == "voice_mismatch":
        live_update["$set"]["voice_status"] = "mismatch"
        live_update["$set"]["audio_alert"] = detail or "Speaker voice mismatch"
    elif event_type == "multiple_speakers_detected":
        live_update["$set"]["audio_alert"] = detail or "Multiple speakers detected"
    elif event_type == "multiple_screens_detected":
        live_update["$set"]["display_alert"] = detail or "External or secondary screen detected"

    db.live_exams.update_one(live_query, live_update)
    admin_ws_manager.schedule_broadcast(db, tenant_id)
    live = db.live_exams.find_one(live_query, {"_id": 0, "warnings": 1}) or {}
    warnings = int(live.get("warnings", 0))

    return {
        "duplicate": False,
        "warnings": warnings,
        "max_warnings": max_warnings,
        "should_terminate": warnings >= max_warnings,
    }
