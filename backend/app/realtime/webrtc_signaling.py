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
        self.bot_control_sockets: Dict[str, WebSocket] = {}
        self.pending_bot_signals: Dict[str, List[Dict[str, Any]]] = {}
        self.intercom_students: Dict[str, WebSocket] = {}
        self.intercom_admins: Dict[str, List[WebSocket]] = {}

    async def register_bot_control(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        await websocket.accept()
        k = _key(tenant_id, username)
        self.bot_control_sockets[k] = websocket
        queued = self.pending_bot_signals.pop(k, [])
        for sig in queued:
            if not await self._send_to_bot_control(k, sig):
                break
        if k in self.bots and self.admins.get(k):
            await self._send_to_bot_control(k, {"type": "admin-joined"})
        if self.intercom_admins.get(k):
            await self._send_to_bot_control(k, {"type": "intercom-listeners", "active": True})

    def unregister_bot_control(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        k = _key(tenant_id, username)
        if self.bot_control_sockets.get(k) == websocket:
            del self.bot_control_sockets[k]

    async def _send_to_bot_control(self, k: str, payload: Dict[str, Any]) -> bool:
        ws = self.bot_control_sockets.get(k)
        if not ws:
            return False
        try:
            await ws.send_json(payload)
            return True
        except Exception:
            if self.bot_control_sockets.get(k) == ws:
                del self.bot_control_sockets[k]
            return False

    async def deliver_to_bot(self, tenant_id: str, username: str, payload: Dict[str, Any]) -> bool:
        """Deliver a signaling/control message to an active bot (WS first, HTTP worker fallback)."""
        k = _key(tenant_id, username)
        if await self._send_to_bot_control(k, payload):
            return True
        if await send_bot_webrtc_signal(tenant_id, username, payload):
            return True
        if payload.get("type") in ("admin-joined", "talk-state", "proctor-chat") and k in self.bots:
            queue = self.pending_bot_signals.setdefault(k, [])
            queue.append(payload)
            if len(queue) > 50:
                del queue[:-50]
        return False

    async def deliver_chat_to_bot(self, tenant_id: str, username: str, message: str) -> bool:
        """Send an instant proctor chat notice over the live bot control WebSocket when connected."""
        k = _key(tenant_id, username)
        return await self._send_to_bot_control(k, {"type": "proctor-chat", "message": message})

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
        was_empty = len(viewers) == 0
        if websocket not in viewers:
            viewers.append(websocket)
        if was_empty:
            await self._send_to_bot_control(k, {"type": "intercom-listeners", "active": True})

    def unregister_intercom_admin(self, tenant_id: str, username: str, websocket: WebSocket) -> None:
        k = _key(tenant_id, username)
        viewers = self.intercom_admins.get(k)
        if viewers and websocket in viewers:
            viewers.remove(websocket)
            if not viewers:
                del self.intercom_admins[k]
                try:
                    asyncio.create_task(self._send_to_bot_control(k, {"type": "intercom-listeners", "active": False}))
                except Exception:
                    pass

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
        bot_ws = self.bot_control_sockets.get(k)
        if bot_ws is not None:
            try:
                await bot_ws.send_bytes(pcm_bytes)
                return
            except Exception:
                self.unregister_bot_control(tenant_id, username, bot_ws)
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
            asyncio.create_task(self.deliver_to_bot(tenant_id, username, {"type": "admin-joined"}))

    async def unregister_bot(self, tenant_id: str, username: str) -> None:
        k = _key(tenant_id, username)
        self.pending_bot_signals.pop(k, None)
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
            asyncio.create_task(self.deliver_to_bot(raw_tid, raw_uname, {"type": "admin-joined"}))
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
                        asyncio.create_task(self.deliver_to_bot(raw_tid, raw_uname, {"type": "talk-state", "talking": False}))
                        asyncio.create_task(self.deliver_to_bot(raw_tid, raw_uname, {"type": "admin-left"}))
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
            asyncio.create_task(self.deliver_to_bot(raw_tid, raw_uname, data))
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
