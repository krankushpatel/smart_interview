"""FIFO meeting-slot queue service when all Zoom hosts or link-pool rooms are full."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

QUEUE_STALE_HEARTBEAT_SEC = 90


def _parse_iso(raw: Any) -> Optional[datetime]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _col_or_fallback(db: Any):
    col = getattr(db, "meeting_queue", None) if db is not None else None
    return col


def _mem_rows(db: Any) -> List[Dict[str, Any]]:
    if db is None:
        return []
    return db.__dict__.setdefault("_mem_meeting_queue", [])


def _iter_active_scope_rows(db: Any, scope: str, now_utc: datetime) -> List[Dict[str, Any]]:
    col = _col_or_fallback(db)
    raw_rows = list(col.find({"status": "queued", "scope": scope}, {"_id": 0})) if col is not None else [
        dict(r) for r in _mem_rows(db) if r.get("status") == "queued" and r.get("scope") == scope
    ]
    active: List[Dict[str, Any]] = []
    for row in raw_rows:
        hb = _parse_iso(row.get("updated_at") or row.get("queued_at"))
        if hb is not None and (now_utc - hb).total_seconds() > QUEUE_STALE_HEARTBEAT_SEC:
            if col is not None:
                col.update_one(
                    {"tenant_id": row.get("tenant_id"), "username": row.get("username"), "queue_id": row.get("queue_id")},
                    {"$set": {"status": "expired", "updated_at": now_utc.isoformat()}},
                )
            else:
                for mem in _mem_rows(db):
                    if mem.get("queue_id") == row.get("queue_id"):
                        mem["status"] = "expired"
            continue
        active.append(row)
    active.sort(key=lambda r: (str(r.get("queued_at") or ""), str(r.get("queue_id") or "")))
    return active


def enqueue_or_refresh_candidate(
    db: Any,
    *,
    tenant_id: str,
    username: str,
    provider: str,
    scope: str,
    reason: str = "",
) -> Dict[str, Any]:
    """Place candidate into FIFO queue without consuming an attempt, preserving existing queue position."""
    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    col = _col_or_fallback(db)

    existing: Optional[Dict[str, Any]] = None
    if col is not None:
        existing = col.find_one(
            {"tenant_id": tenant_id, "username": username, "status": "queued"},
            {"_id": 0},
        )
    else:
        for row in _mem_rows(db):
            if row.get("tenant_id") == tenant_id and row.get("username") == username and row.get("status") == "queued":
                existing = row
                break

    if existing and existing.get("queue_id") and existing.get("scope") == scope:
        queue_id = str(existing["queue_id"])
        queued_at = str(existing.get("queued_at") or now_iso)
    else:
        queue_id = f"q_{secrets.token_hex(6)}"
        queued_at = now_iso

    doc = {
        "tenant_id": tenant_id,
        "username": username,
        "queue_id": queue_id,
        "provider": provider,
        "scope": scope,
        "status": "queued",
        "reason": reason,
        "queued_at": queued_at,
        "updated_at": now_iso,
    }
    if col is not None:
        col.update_one(
            {"tenant_id": tenant_id, "username": username},
            {"$set": doc},
            upsert=True,
        )
    else:
        mem = _mem_rows(db)
        mem[:] = [
            r for r in mem
            if not (r.get("tenant_id") == tenant_id and r.get("username") == username)
        ]
        mem.append(doc)

    active = _iter_active_scope_rows(db, scope, now_utc)
    pos = 1
    for idx, item in enumerate(active, start=1):
        if item.get("queue_id") == queue_id:
            pos = idx
            break
    return {
        "queue_id": queue_id,
        "queue_position": pos,
        "queue_total": max(1, len(active)),
        "scope": scope,
        "reason": reason,
    }


def get_queue_entry(db: Any, *, tenant_id: str, username: str, queue_id: str) -> Optional[Dict[str, Any]]:
    col = _col_or_fallback(db)
    if col is not None:
        return col.find_one(
            {"tenant_id": tenant_id, "username": username, "queue_id": queue_id},
            {"_id": 0},
        )
    for row in _mem_rows(db):
        if row.get("tenant_id") == tenant_id and row.get("username") == username and row.get("queue_id") == queue_id:
            return dict(row)
    return None


def touch_queue_heartbeat(db: Any, *, tenant_id: str, username: str, queue_id: str) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    col = _col_or_fallback(db)
    if col is not None:
        col.update_one(
            {"tenant_id": tenant_id, "username": username, "queue_id": queue_id, "status": "queued"},
            {"$set": {"updated_at": now_iso}},
        )
    else:
        for row in _mem_rows(db):
            if (
                row.get("tenant_id") == tenant_id
                and row.get("username") == username
                and row.get("queue_id") == queue_id
                and row.get("status") == "queued"
            ):
                row["updated_at"] = now_iso


def get_queue_position(db: Any, *, queue_id: str, scope: str) -> tuple[int, int]:
    now_utc = datetime.now(timezone.utc)
    active = _iter_active_scope_rows(db, scope, now_utc)
    for idx, item in enumerate(active, start=1):
        if item.get("queue_id") == queue_id:
            return idx, len(active)
    return max(1, len(active)), max(1, len(active))


def is_candidate_head_of_queue(db: Any, *, queue_id: str, scope: str) -> bool:
    pos, _ = get_queue_position(db, queue_id=queue_id, scope=scope)
    return pos == 1


def mark_candidate_promoted(
    db: Any,
    *,
    tenant_id: str,
    username: str,
    queue_id: str = "",
    promoted_session_id: str = "",
    promoted_redirect_url: str = "",
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    col = _col_or_fallback(db)
    filt: Dict[str, Any] = {"tenant_id": tenant_id, "username": username}
    if queue_id:
        filt["queue_id"] = queue_id
    upd = {
        "$set": {
            "status": "promoted" if promoted_redirect_url else "dispatched",
            "promoted_session_id": promoted_session_id,
            "promoted_redirect_url": promoted_redirect_url,
            "updated_at": now_iso,
        }
    }
    if col is not None:
        col.update_one(filt, upd)
    else:
        for row in _mem_rows(db):
            if row.get("tenant_id") == tenant_id and row.get("username") == username and (not queue_id or row.get("queue_id") == queue_id):
                row.update(upd["$set"])
