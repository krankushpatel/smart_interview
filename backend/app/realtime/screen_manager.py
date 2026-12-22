"""Tenant-isolated live camera & screen frame broadcast manager."""
from __future__ import annotations

import asyncio
from typing import Dict, List, Optional
from fastapi import WebSocket


def _room_key(tenant_id: str, username: str) -> str:
    return f"{(tenant_id or 'default').strip().lower()}::{(username or '').strip().lower()}"


class LiveScreenManager:
    def __init__(self) -> None:
        self.screen_viewers: Dict[str, List[WebSocket]] = {}
        self.camera_viewers: Dict[str, List[WebSocket]] = {}
        self.latest_screen_frame: Dict[str, str] = {}
        self.latest_camera_frame: Dict[str, str] = {}
        self.portal_sockets: Dict[str, int] = {}
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None

    def register_portal_socket(self, tenant_id: str, username: str) -> int:
        key = _room_key(tenant_id, username)
        cnt = self.portal_sockets.get(key, 0) + 1
        self.portal_sockets[key] = cnt
        return cnt

    def unregister_portal_socket(self, tenant_id: str, username: str) -> int:
        key = _room_key(tenant_id, username)
        cnt = self.portal_sockets.get(key, 0) - 1
        if cnt <= 0:
            self.portal_sockets.pop(key, None)
            return 0
        self.portal_sockets[key] = cnt
        return cnt

    def active_portal_keys(self) -> set[str]:
        return {k for k, cnt in self.portal_sockets.items() if cnt > 0}

    def has_active_portal_socket(self, tenant_id: str, username: str) -> bool:
        return self.portal_sockets.get(_room_key(tenant_id, username), 0) > 0

    async def connect_screen_viewer(self, websocket: WebSocket, tenant_id: str, username: str) -> None:
        await websocket.accept()
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        key = _room_key(tenant_id, username)
        self.screen_viewers.setdefault(key, []).append(websocket)
        if key in self.latest_screen_frame:
            await websocket.send_text(self.latest_screen_frame[key])

    def disconnect_screen_viewer(self, websocket: WebSocket, tenant_id: str, username: str) -> None:
        key = _room_key(tenant_id, username)
        viewers = self.screen_viewers.get(key)
        if viewers and websocket in viewers:
            viewers.remove(websocket)

    async def connect_camera_viewer(self, websocket: WebSocket, tenant_id: str, username: str) -> None:
        await websocket.accept()
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        key = _room_key(tenant_id, username)
        self.camera_viewers.setdefault(key, []).append(websocket)
        if key in self.latest_camera_frame:
            await websocket.send_text(self.latest_camera_frame[key])

    def disconnect_camera_viewer(self, websocket: WebSocket, tenant_id: str, username: str) -> None:
        key = _room_key(tenant_id, username)
        viewers = self.camera_viewers.get(key)
        if viewers and websocket in viewers:
            viewers.remove(websocket)

    def clear_user_frames(self, tenant_id: str, username: str) -> None:
        """Drop cached last-known frames so a new/staggered attempt never shows stale snapshots."""
        key = _room_key(tenant_id, username)
        self.latest_screen_frame.pop(key, None)
        self.latest_camera_frame.pop(key, None)

    async def _send_to_viewers(self, key: str, viewers: List[WebSocket], frame_data: str, is_camera: bool) -> None:
        disconnected: List[WebSocket] = []
        for ws in list(viewers):
            try:
                await asyncio.wait_for(ws.send_text(frame_data), timeout=1.5)
            except Exception:
                disconnected.append(ws)
        for ws in disconnected:
            if ws in viewers:
                viewers.remove(ws)

    async def broadcast_screen_frame(self, tenant_id: str, username: str, frame_data: str) -> None:
        key = _room_key(tenant_id, username)
        self.latest_screen_frame[key] = frame_data
        viewers = self.screen_viewers.get(key)
        if not viewers:
            return
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        if self._main_loop and self._main_loop.is_running() and cur_loop != self._main_loop:
            asyncio.run_coroutine_threadsafe(self._send_to_viewers(key, viewers, frame_data, False), self._main_loop)
        else:
            await self._send_to_viewers(key, viewers, frame_data, False)

    async def broadcast_camera_frame(self, tenant_id: str, username: str, frame_data: str) -> None:
        key = _room_key(tenant_id, username)
        self.latest_camera_frame[key] = frame_data
        viewers = self.camera_viewers.get(key)
        if not viewers:
            return
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        if self._main_loop and self._main_loop.is_running() and cur_loop != self._main_loop:
            asyncio.run_coroutine_threadsafe(self._send_to_viewers(key, viewers, frame_data, True), self._main_loop)
        else:
            await self._send_to_viewers(key, viewers, frame_data, True)


screen_manager = LiveScreenManager()
