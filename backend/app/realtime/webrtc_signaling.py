"""Tenant-isolated WebRTC P2P & 2-Way Intercom Signaling Manager."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple
from fastapi import WebSocket

from app.services.meeting_service import send_bot_webrtc_signal


def _key(tenant_id: str, username: str) -> str:
    return f"{(tenant_id or 'default').strip().lower()}::{(username or '').strip().lower()}"


class WebRtcSignalingManager:
    def __init__(self) -> None:
        self.students: Dict[str, WebSocket] = {}
        self.admins: Dict[str, List[WebSocket]] = {}
        self.bots: Dict[str, Tuple[str, str]] = {}
        self.intercom_students: Dict[str, WebSocket] = {}
        self.intercom_admins: Dict[str, List[WebSocket]] = {}

    async def register_intercom_student(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        await websocket.accept()
        k = _key(tenant_id, username)
        self.intercom_students[k] = websocket

    def unregister_intercom_student(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        k = _key(tenant_id, username)
        if self.intercom_students.get(k) == websocket:
            del self.intercom_students[k]

    async def register_intercom_admin(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        await websocket.accept()
        k = _key(tenant_id, username)
        viewers = self.intercom_admins.setdefault(k, [])
        if websocket not in viewers:
            viewers.append(websocket)

    def unregister_intercom_admin(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        k = _key(tenant_id, username)
        viewers = self.intercom_admins.get(k)
        if viewers and websocket in viewers:
            viewers.remove(websocket)
            if not viewers:
                del self.intercom_admins[k]

    async def relay_intercom_from_student(self, tenant_id: str, username: str, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        k = _key(tenant_id, username)
        viewers = self.intercom_admins.get(k)
        if not viewers:
            return
        dead: List[WebSocket] = []
        for ws in list(viewers):
            try:
                await ws.send_bytes(pcm_bytes)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.unregister_intercom_admin(tenant_id, username, ws)

    async def relay_intercom_from_admin(self, tenant_id: str, username: str, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        k = _key(tenant_id, username)
        st_ws = self.intercom_students.get(k)
        if not st_ws:
            return
        try:
            await st_ws.send_bytes(pcm_bytes)
        except Exception:
            self.unregister_intercom_student(tenant_id, username, st_ws)

    async def register_bot(self, tenant_id: str, username: str) -> None:
        k = _key(tenant_id, username)
        self.bots[k] = (tenant_id, username)
        await self._notify_admins(k, {"type": "peer-status", "role": "student", "status": "online", "source": "bot", "username": username})
        if self.admins.get(k):
            asyncio.create_task(send_bot_webrtc_signal(tenant_id, username, {"type": "admin-joined"}))

    async def unregister_bot(self, tenant_id: str, username: str) -> None:
        k = _key(tenant_id, username)
        if k in self.bots:
            del self.bots[k]
            if k not in self.students:
                await self._notify_admins(k, {"type": "peer-status", "role": "student", "status": "offline", "username": username})

    async def register_student(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        await websocket.accept()
        k = _key(tenant_id, username)
        self.students[k] = websocket
        await self._notify_admins(k, {"type": "peer-status", "role": "student", "status": "online", "username": username})
        if self.admins.get(k):
            try:
                await websocket.send_json({"type": "admin-joined", "role": "admin", "username": username})
            except Exception:
                pass

    def unregister_student(self, tenant_id: str, username: str, websocket: WebSocket) -> bool:
        """Unregister closing student socket; return True only if it was active and no bot owns the room."""
        k = _key(tenant_id, username)
        if self.students.get(k) == websocket:
            del self.students[k]
            return k not in self.bots
        return False

    async def register_admin(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        await websocket.accept()
        k = _key(tenant_id, username)
        self.admins.setdefault(k, []).append(websocket)
        is_bot = k in self.bots
        is_online = is_bot or (k in self.students)
        await websocket.send_json({
            "type": "peer-status",
            "role": "student",
            "status": "online" if is_online else "offline",
            "source": "bot" if is_bot else "student",
            "username": username,
        })
        if is_bot:
            raw_tid, raw_uname = self.bots[k]
            asyncio.create_task(send_bot_webrtc_signal(raw_tid, raw_uname, {"type": "admin-joined"}))
        elif k in self.students:
            try:
                await self.students[k].send_json({"type": "admin-joined", "role": "admin", "username": username})
            except Exception:
                pass

    def unregister_admin(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        k = _key(tenant_id, username)
        viewers = self.admins.get(k)
        if viewers and websocket in viewers:
            viewers.remove(websocket)
            if not viewers:
                del self.admins[k]
                if k in self.bots:
                    raw_tid, raw_uname = self.bots[k]
                    try:
                        asyncio.create_task(send_bot_webrtc_signal(raw_tid, raw_uname, {"type": "admin-left"}))
                    except Exception:
                        pass
                st_ws = self.students.get(k)
                if st_ws:
                    try:
                        asyncio.create_task(st_ws.send_json({"type": "admin-left", "role": "admin", "username": username}))
                    except Exception:
                        pass

    async def relay_from_student(self, tenant_id: str, username: str, data: Dict[str, Any]) -> None:
        k = _key(tenant_id, username)
        await self._notify_admins(k, data)

    async def relay_from_bot(self, tenant_id: str, username: str, data: Dict[str, Any]) -> None:
        k = _key(tenant_id, username)
        sig_type = str(data.get("type") or "")
        if sig_type == "peer-status":
            if data.get("status") == "online":
                await self.register_bot(tenant_id, username)
            else:
                await self.unregister_bot(tenant_id, username)
            return
        await self._notify_admins(k, data)

    async def relay_from_admin(self, tenant_id: str, username: str, data: Dict[str, Any]) -> None:
        k = _key(tenant_id, username)
        if data.get("type") != "proctor-message" and k in self.bots:
            raw_tid, raw_uname = self.bots[k]
            asyncio.create_task(send_bot_webrtc_signal(raw_tid, raw_uname, data))
            return
        st_ws = self.students.get(k)
        if st_ws:
            try:
                await st_ws.send_json(data)
            except Exception:
                pass

    async def _notify_admins(self, k: str, data: Dict[str, Any]) -> None:
        viewers = self.admins.get(k)
        if not viewers:
            return
        dead: List[WebSocket] = []
        for ws in list(viewers):
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            if ws in viewers:
                viewers.remove(ws)


signaling_manager = WebRtcSignalingManager()
