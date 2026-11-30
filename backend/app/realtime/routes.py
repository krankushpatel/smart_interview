"""Authenticated, tenant-isolated WebSocket endpoints for Live Tracking & WebRTC Intercom."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.auth.dependencies import verify_ws_access
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.realtime.webrtc_signaling import signaling_manager

router = APIRouter()


async def _auth_or_close(
    websocket: WebSocket,
    *,
    tenant_id: str,
    username: str,
    roles: tuple[str, ...],
) -> Optional[Dict[str, Any]]:
    user = verify_ws_access(websocket, tenant_id=tenant_id, username=username, allowed_roles=roles)
    if not user:
        await websocket.close(code=4401)
        return None
    return user


@router.websocket("/ws/stream-screen/{tenant_id}/{username}")
async def ws_stream_screen(websocket: WebSocket, tenant_id: str, username: str):
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",)):
        return
    await websocket.accept()
    try:
        while True:
            frame = await websocket.receive_text()
            await screen_manager.broadcast_screen_frame(tenant_id, username, frame)
    except WebSocketDisconnect:
        pass


@router.websocket("/ws/stream-camera/{tenant_id}/{username}")
async def ws_stream_camera(websocket: WebSocket, tenant_id: str, username: str):
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",)):
        return
    await websocket.accept()
    try:
        while True:
            frame = await websocket.receive_text()
            await screen_manager.broadcast_camera_frame(tenant_id, username, frame)
    except WebSocketDisconnect:
        pass


@router.websocket("/ws/view-screen/{tenant_id}/{username}")
async def ws_view_screen(websocket: WebSocket, tenant_id: str, username: str):
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("admin", "super_admin")):
        return
    await screen_manager.connect_screen_viewer(websocket, tenant_id, username)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        screen_manager.disconnect_screen_viewer(websocket, tenant_id, username)


@router.websocket("/ws/view-camera/{tenant_id}/{username}")
async def ws_view_camera(websocket: WebSocket, tenant_id: str, username: str):
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("admin", "super_admin")):
        return
    await screen_manager.connect_camera_viewer(websocket, tenant_id, username)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        screen_manager.disconnect_camera_viewer(websocket, tenant_id, username)


@router.websocket("/ws/webrtc/student/{tenant_id}/{username}")
async def ws_webrtc_student(websocket: WebSocket, tenant_id: str, username: str):
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",)):
        return
    await signaling_manager.register_student(tenant_id, username, websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if data.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            await signaling_manager.relay_from_student(tenant_id, username, data)
    except WebSocketDisconnect:
        signaling_manager.unregister_student(tenant_id, username, websocket)
        await signaling_manager.relay_from_student(
            tenant_id,
            username,
            {"type": "peer-status", "role": "student", "status": "offline", "username": username},
        )


@router.websocket("/ws/webrtc/admin/{tenant_id}/{username}")
async def ws_webrtc_admin(websocket: WebSocket, tenant_id: str, username: str):
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("admin", "super_admin")):
        return
    await signaling_manager.register_admin(tenant_id, username, websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if data.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            await signaling_manager.relay_from_admin(tenant_id, username, data)
    except WebSocketDisconnect:
        signaling_manager.unregister_admin(tenant_id, username, websocket)


@router.websocket("/ws/admin/live-exams")
async def ws_admin_live_exams(websocket: WebSocket):
    q_tid = (websocket.query_params.get("tenant_id") or "").strip().lower()
    user = await _auth_or_close(websocket, tenant_id=q_tid, username="", roles=("admin", "super_admin"))
    if not user:
        return
    target_tid = (q_tid or str(user.get("tenant_id") or "default")).strip().lower()
    await admin_ws_manager.connect(websocket, target_tid, db=get_db())
    try:
        while True:
            raw = await websocket.receive_text()
            if raw == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        admin_ws_manager.disconnect(websocket, target_tid)
