"""Tenant-isolated real-time push manager for Admin Live Tracking (/ws/admin/live-exams)."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
from fastapi import WebSocket


def _tid(tenant_id: str) -> str:
    return (tenant_id or "default").strip().lower()


def is_visible_in_live_tracking(doc: Dict[str, Any]) -> bool:
    """Show web portal exams immediately, but hide external meeting rooms until student clicks Join or enters interview."""
    mode = str(doc.get("mode") or "web_portal").strip().lower()
    if mode == "web_portal":
        return True
    if doc.get("candidate_join_clicked"):
        return True
    return str(doc.get("bot_status") or "").strip().lower() == "in_progress"


class AdminLiveWsManager:
    def __init__(self) -> None:
        self.connections: Dict[str, List[WebSocket]] = {}
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None

    def _build_payload(self, db: Any, tenant_id: str, *, run_cleanup: bool = True) -> Dict[str, Any]:
        from app.services.exam_session_service import cleanup_stale_live_exams

        tid = _tid(tenant_id)
        if run_cleanup:
            try:
                cleanup_stale_live_exams(db, tenant_id=tid, notify_admin=False)
            except Exception:
                pass
        raw_exams = list(db.live_exams.find({"tenant_id": tid, "is_live": True}, {"_id": 0}))
        exams = [e for e in raw_exams if is_visible_in_live_tracking(e)]
        return {"type": "live_exams_update", "tenant_id": tid, "count": len(exams), "exams": exams}

    async def connect(self, websocket: WebSocket, tenant_id: str, db: Any = None) -> None:
        await websocket.accept()
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        k = _tid(tenant_id)
        conns = self.connections.setdefault(k, [])
        if websocket not in conns:
            conns.append(websocket)
        if db is not None:
            try:
                payload = await asyncio.to_thread(self._build_payload, db, k)
                await websocket.send_json(payload)
            except Exception:
                pass

    def disconnect(self, websocket: WebSocket, tenant_id: str) -> None:
        k = _tid(tenant_id)
        conns = self.connections.get(k)
        if conns and websocket in conns:
            conns.remove(websocket)
            if not conns:
                del self.connections[k]

    async def _push_payload(self, key: str, payload: Dict[str, Any]) -> None:
        conns = self.connections.get(key)
        if not conns:
            return
        dead: List[WebSocket] = []
        for ws in list(conns):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, key)

    async def broadcast_live_exams(self, db: Any, tenant_id: str) -> None:
        k = _tid(tenant_id)
        if not self.connections.get(k):
            return
        payload = await asyncio.to_thread(self._build_payload, db, k)
        await self._push_payload(k, payload)

    def schedule_broadcast(self, db: Any, tenant_id: str) -> None:
        """Thread-safe / sync-safe trigger to push live exam list updates to connected org admins."""
        k = _tid(tenant_id)
        if not self.connections.get(k):
            return
        payload = self._build_payload(db, k, run_cleanup=False)
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None

        if cur_loop and cur_loop.is_running():
            cur_loop.create_task(self._push_payload(k, payload))
        elif self._main_loop and self._main_loop.is_running():
            asyncio.run_coroutine_threadsafe(self._push_payload(k, payload), self._main_loop)


admin_ws_manager = AdminLiveWsManager()
