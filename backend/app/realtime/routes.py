"""Authenticated, tenant-isolated WebSocket endpoints for Live Tracking & WebRTC Intercom."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import websockets

from app.auth.dependencies import verify_ws_access
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.realtime.webrtc_signaling import signaling_manager
from app.services.platform_settings import get_effective_settings
from app.services.settings_resolver import get_org_exam_settings
from app.services.speaker_monitor_service import acquire_session_monitor, release_session_monitor

log = logging.getLogger("interview_new.realtime")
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


async def _dispatch_audio_alerts(
    db: Any,
    websocket: WebSocket,
    *,
    tenant_id: str,
    username: str,
    session_id: str,
    max_warnings: int,
    alerts: List[Dict[str, Any]],
) -> None:
    """Push audio proctor alerts to candidate WS and terminate session when strike limit is reached."""
    for alert in alerts:
        try:
            await websocket.send_json(alert)
        except Exception:
            break
        if alert.get("should_terminate") and session_id:
            from app.services.evaluation_service import run_session_ai_evaluation_task
            from app.services.exam_session_service import end_exam_session

            ev_name = alert.get("event") or "audio_proctor"
            end_exam_session(
                db,
                tenant_id,
                username,
                session_id,
                completed=False,
                termination_reason=f"Exceeded maximum proctoring warnings ({max_warnings}) - {ev_name}",
            )
            asyncio.create_task(run_session_ai_evaluation_task(tenant_id, username, session_id))


def _parse_sample_rate(raw: str) -> int:
    try:
        return max(8000, min(48000, int((raw or "16000").strip())))
    except ValueError:
        return 16000


@router.websocket("/ws/audio-proctor/{tenant_id}/{username}")
async def ws_audio_proctor(websocket: WebSocket, tenant_id: str, username: str):
    """Continuous 16 kHz Int16 PCM monitor for multiple speakers & voiceprint mismatch."""
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",)):
        return
    await websocket.accept()

    db = get_db()
    session_id = (websocket.query_params.get("session_id") or "").strip()
    sample_rate = _parse_sample_rate(websocket.query_params.get("sample_rate") or "16000")
    org = get_org_exam_settings(db, tenant_id)
    max_w = int((org or {}).get("max_warnings", 5))
    monitor = acquire_session_monitor(db, tenant_id, username, session_id, max_warnings=max_w)
    monitor.pcm_ws_count += 1

    try:
        await websocket.send_json(
            {
                "type": "connected",
                "voice_enrolled": monitor.baseline_embedding is not None,
                "sample_rate": sample_rate,
            }
        )
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            text_data = msg.get("text")
            if text_data:
                try:
                    ctrl = json.loads(text_data)
                    if ctrl.get("type") == "ping":
                        await websocket.send_json({"type": "pong"})
                except Exception:
                    pass
                continue
            pcm_bytes = msg.get("bytes")
            if not pcm_bytes:
                continue
            alerts = await monitor.process_pcm_chunk(db, pcm_bytes, source_sr=sample_rate)
            if alerts:
                await _dispatch_audio_alerts(
                    db,
                    websocket,
                    tenant_id=tenant_id,
                    username=username,
                    session_id=session_id,
                    max_warnings=max_w,
                    alerts=alerts,
                )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("[AudioProctor] ended for %s/%s: %s", tenant_id, username, exc)
    finally:
        monitor.pcm_ws_count = max(0, monitor.pcm_ws_count - 1)
        release_session_monitor(tenant_id, username, session_id)


@router.websocket("/ws/stt-stream/{tenant_id}/{username}")
async def ws_stt_stream(websocket: WebSocket, tenant_id: str, username: str):
    """Live linear16 PCM -> Deepgram streaming STT + speaker diarization proxy."""
    if not await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",)):
        return
    await websocket.accept()

    eff = get_effective_settings()
    stt_provider = str(eff.get("stt_provider") or "deepgram").strip().lower()
    dg_key = str(eff.get("deepgram_api_key") or "").strip()
    if stt_provider != "deepgram" or not dg_key:
        await websocket.send_json({"type": "fallback", "reason": "deepgram_not_configured"})
        await websocket.close()
        return

    dg_model = str(eff.get("deepgram_model") or "nova-3").strip()
    dg_lang = str(eff.get("deepgram_language") or "en").strip() or "en"
    sample_rate = _parse_sample_rate(websocket.query_params.get("sample_rate") or "16000")
    session_id = (websocket.query_params.get("session_id") or "").strip()

    db = get_db()
    org = get_org_exam_settings(db, tenant_id)
    max_w = int((org or {}).get("max_warnings", 5))

    dg_qs = urlencode(
        {
            "model": dg_model,
            "language": dg_lang,
            "smart_format": "true",
            "punctuate": "true",
            "diarize": "true",
            "interim_results": "true",
            "endpointing": "250",
            "utterance_end_ms": "1000",
            "encoding": "linear16",
            "sample_rate": str(sample_rate),
            "channels": "1",
        }
    )
    dg_url = f"wss://api.deepgram.com/v1/listen?{dg_qs}"

    try:
        dg_ws = await websockets.connect(
            dg_url,
            additional_headers={"Authorization": f"Token {dg_key}"},
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
        )
    except Exception as exc:
        log.warning("[STT] Deepgram connect failed for %s/%s: %s", tenant_id, username, exc)
        await websocket.send_json({"type": "fallback", "reason": f"deepgram_connect_failed: {type(exc).__name__}"})
        await websocket.close()
        return

    monitor = acquire_session_monitor(db, tenant_id, username, session_id, max_warnings=max_w)
    await websocket.send_json({"type": "connected", "model": dg_model, "sample_rate": sample_rate})

    async def client_to_deepgram() -> None:
        try:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                text_data = msg.get("text")
                if text_data:
                    try:
                        ctrl = json.loads(text_data)
                        mtype = ctrl.get("type")
                        if mtype == "ping":
                            await websocket.send_json({"type": "pong"})
                        elif mtype in ("KeepAlive", "keepalive"):
                            await dg_ws.send(json.dumps({"type": "KeepAlive"}))
                        elif mtype == "CloseStream":
                            await dg_ws.send(json.dumps({"type": "CloseStream"}))
                    except Exception:
                        pass
                    continue
                pcm_bytes = msg.get("bytes")
                if pcm_bytes:
                    await dg_ws.send(pcm_bytes)
                    if monitor.pcm_ws_count == 0:
                        alerts = await monitor.process_pcm_chunk(db, pcm_bytes, source_sr=sample_rate)
                        if alerts:
                            await _dispatch_audio_alerts(
                                db,
                                websocket,
                                tenant_id=tenant_id,
                                username=username,
                                session_id=session_id,
                                max_warnings=max_w,
                                alerts=alerts,
                            )
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            log.debug("[STT] client_to_deepgram ended: %s", exc)

    async def deepgram_to_client() -> None:
        try:
            async for raw in dg_ws:
                if not isinstance(raw, str):
                    continue
                data = json.loads(raw)
                dtype = data.get("type")
                if dtype == "Results":
                    alts = (data.get("channel") or {}).get("alternatives") or []
                    if not alts:
                        continue
                    alt = alts[0]
                    await websocket.send_json(
                        {
                            "type": "transcript",
                            "transcript": alt.get("transcript", ""),
                            "is_final": bool(data.get("is_final", False)),
                            "speech_final": bool(data.get("speech_final", False)),
                            "confidence": float(alt.get("confidence", 0.0) or 0.0),
                        }
                    )
                    dg_alerts = await monitor.process_deepgram_words(db, alt.get("words") or [])
                    if dg_alerts:
                        await _dispatch_audio_alerts(
                            db,
                            websocket,
                            tenant_id=tenant_id,
                            username=username,
                            session_id=session_id,
                            max_warnings=max_w,
                            alerts=dg_alerts,
                        )
                elif dtype == "UtteranceEnd":
                    await websocket.send_json({"type": "utterance_end"})
        except Exception as exc:
            log.debug("[STT] deepgram_to_client ended: %s", exc)

    t1 = asyncio.create_task(client_to_deepgram())
    t2 = asyncio.create_task(deepgram_to_client())
    try:
        _, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
            try:
                await task
            except BaseException:
                pass
    finally:
        release_session_monitor(tenant_id, username, session_id)
        try:
            await dg_ws.close()
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
