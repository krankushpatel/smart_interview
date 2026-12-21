"""Authenticated, tenant-isolated WebSocket endpoints for Live Tracking & WebRTC Intercom."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hmac
import json
import logging
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import websockets

from app.auth.dependencies import is_tenant_active, verify_ws_access
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.realtime.webrtc_signaling import signaling_manager
from app.services.meeting_service import bot_internal_secret, verify_voice_page_token
from app.services.platform_settings import get_effective_settings
from app.services.settings_resolver import get_org_exam_settings
from app.services.speaker_monitor_service import acquire_session_monitor, release_session_monitor

log = logging.getLogger("interview_new.realtime")
router = APIRouter()

PORTAL_DISCONNECT_GRACE_SEC = 25.0
_disconnect_tasks: Dict[str, asyncio.Task] = {}


def _norm_room(tenant_id: str, username: str) -> str:
    return f"{(tenant_id or 'default').strip().lower()}::{(username or '').strip().lower()}"


def _enter_portal_socket(user: Dict[str, Any], fallback_tid: str, fallback_uname: str) -> Tuple[str, str]:
    tid = str(user.get("tenant_id") or fallback_tid or "default").strip().lower()
    uname = str(user.get("username") or fallback_uname or "").strip()
    rk = _norm_room(tid, uname)
    pending = _disconnect_tasks.pop(rk, None)
    if pending and not pending.done():
        pending.cancel()
    screen_manager.register_portal_socket(tid, uname)
    return tid, uname


def _abandon_portal_after_disconnect_sync(tenant_id: str, username: str, min_idle_seconds: float) -> None:
    db = get_db()
    live = db.live_exams.find_one(
        {"tenant_id": tenant_id, "username": username, "is_live": True},
        {"_id": 0, "session_id": 1, "mode": 1, "updated_at": 1, "started_at": 1},
    )
    if not live:
        return
    if str(live.get("mode") or "web_portal").strip().lower() != "web_portal":
        return
    raw_ts = str(live.get("updated_at") or live.get("started_at") or "").strip()
    if raw_ts:
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            idle_sec = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()
            if idle_sec < min_idle_seconds:
                return
        except Exception:
            pass
    sid = str(live.get("session_id") or "").strip()
    if sid:
        from app.services.exam_session_service import end_exam_session

        end_exam_session(
            db,
            tenant_id,
            username,
            sid,
            completed=False,
            termination_reason="",
            log_detail="Candidate disconnected (all exam WebSockets closed without resuming).",
        )
    else:
        db.live_exams.update_one(
            {"tenant_id": tenant_id, "username": username, "is_live": True},
            {"$set": {"is_live": False, "status": "abandoned", "updated_at": datetime.now(timezone.utc).isoformat()}},
        )
        screen_manager.clear_user_frames(tenant_id, username)
        admin_ws_manager.schedule_broadcast(db, tenant_id)


async def _abandon_after_disconnect_grace(tenant_id: str, username: str, delay_seconds: float = PORTAL_DISCONNECT_GRACE_SEC) -> None:
    rk = _norm_room(tenant_id, username)
    try:
        await asyncio.sleep(delay_seconds)
        if screen_manager.has_active_portal_socket(tenant_id, username):
            return
        await asyncio.to_thread(_abandon_portal_after_disconnect_sync, tenant_id, username, max(5.0, delay_seconds - 5.0))
    except asyncio.CancelledError:
        return
    except Exception as exc:
        log.debug("[Realtime] disconnect cleanup skipped for %s/%s: %s", tenant_id, username, exc)
    finally:
        cur = _disconnect_tasks.get(rk)
        if cur is asyncio.current_task():
            _disconnect_tasks.pop(rk, None)


def _exit_portal_socket(tenant_id: str, username: str) -> None:
    remaining = screen_manager.unregister_portal_socket(tenant_id, username)
    if remaining == 0:
        rk = _norm_room(tenant_id, username)
        prev = _disconnect_tasks.pop(rk, None)
        if prev and not prev.done():
            prev.cancel()
        _disconnect_tasks[rk] = asyncio.create_task(_abandon_after_disconnect_grace(tenant_id, username))


async def _auth_or_close(
    websocket: WebSocket,
    *,
    tenant_id: str,
    username: str,
    roles: tuple[str, ...],
) -> Optional[Dict[str, Any]]:
    user = await asyncio.to_thread(
        verify_ws_access, websocket, tenant_id=tenant_id, username=username, allowed_roles=roles
    )
    if not user:
        await websocket.close(code=4401)
        return None
    return user


@router.websocket("/ws/stream-screen/{tenant_id}/{username}")
async def ws_stream_screen(websocket: WebSocket, tenant_id: str, username: str):
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",))
    if not user:
        return
    await websocket.accept()
    canon_tid, canon_user = _enter_portal_socket(user, tenant_id, username)
    try:
        while True:
            frame = await websocket.receive_text()
            await screen_manager.broadcast_screen_frame(canon_tid, canon_user, frame)
    except WebSocketDisconnect:
        pass
    finally:
        _exit_portal_socket(canon_tid, canon_user)


@router.websocket("/ws/stream-camera/{tenant_id}/{username}")
async def ws_stream_camera(websocket: WebSocket, tenant_id: str, username: str):
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",))
    if not user:
        return
    await websocket.accept()
    canon_tid, canon_user = _enter_portal_socket(user, tenant_id, username)
    try:
        while True:
            frame = await websocket.receive_text()
            await screen_manager.broadcast_camera_frame(canon_tid, canon_user, frame)
    except WebSocketDisconnect:
        pass
    finally:
        _exit_portal_socket(canon_tid, canon_user)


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
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",))
    if not user:
        return
    await signaling_manager.register_student(tenant_id, username, websocket)
    canon_tid, canon_user = _enter_portal_socket(user, tenant_id, username)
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
            await signaling_manager.relay_from_student(canon_tid, canon_user, data)
    except WebSocketDisconnect:
        if signaling_manager.unregister_student(canon_tid, canon_user, websocket):
            await signaling_manager.relay_from_student(
                canon_tid,
                canon_user,
                {"type": "peer-status", "role": "student", "status": "offline", "username": canon_user},
            )
    finally:
        _exit_portal_socket(canon_tid, canon_user)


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


@router.websocket("/ws/intercom/student/{tenant_id}/{username}")
async def ws_intercom_student(websocket: WebSocket, tenant_id: str, username: str):
    """Low-latency 16 kHz Int16 PCM 2-way intercom fallback relay (student endpoint)."""
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",))
    if not user:
        return
    canon_tid = str(user.get("tenant_id") or tenant_id or "default").strip().lower()
    canon_user = str(user.get("username") or username or "").strip()
    await signaling_manager.register_intercom_student(canon_tid, canon_user, websocket)
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            pcm_bytes = msg.get("bytes")
            if pcm_bytes:
                await signaling_manager.relay_intercom_from_student(canon_tid, canon_user, pcm_bytes)
                continue
            text_data = msg.get("text")
            if text_data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        pass
    finally:
        signaling_manager.unregister_intercom_student(canon_tid, canon_user, websocket)


@router.websocket("/ws/intercom/admin/{tenant_id}/{username}")
async def ws_intercom_admin(websocket: WebSocket, tenant_id: str, username: str):
    """Low-latency 16 kHz Int16 PCM 2-way intercom fallback relay (admin endpoint)."""
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("admin", "super_admin"))
    if not user:
        return
    canon_tid = (tenant_id or str(user.get("tenant_id") or "default")).strip().lower()
    canon_user = username.strip()
    await signaling_manager.register_intercom_admin(canon_tid, canon_user, websocket)
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            pcm_bytes = msg.get("bytes")
            if pcm_bytes:
                await signaling_manager.relay_intercom_from_admin(canon_tid, canon_user, pcm_bytes)
                continue
            text_data = msg.get("text")
            if text_data == "ping":
                await websocket.send_text("pong")
            elif text_data:
                try:
                    ctrl = json.loads(text_data)
                except Exception:
                    ctrl = None
                if isinstance(ctrl, dict) and ctrl.get("type") == "talk-state":
                    await signaling_manager.deliver_to_bot(
                        canon_tid,
                        canon_user,
                        {"type": "talk-state", "talking": bool(ctrl.get("talking"))},
                    )
    except WebSocketDisconnect:
        pass
    finally:
        signaling_manager.unregister_intercom_admin(canon_tid, canon_user, websocket)


@router.websocket("/ws/bot-control/{tenant_id}/{username}")
async def ws_bot_control(websocket: WebSocket, tenant_id: str, username: str):
    """Bidirectional signal, proctor-chat, and 16 kHz PCM intercom tunnel for local & containerized bots."""
    provided_secret = (
        websocket.headers.get("x-bot-secret")
        or websocket.query_params.get("secret")
        or ""
    ).strip()
    if not provided_secret or not hmac.compare_digest(provided_secret, bot_internal_secret()):
        await websocket.close(code=4401)
        return
    canon_tid = (tenant_id or "default").strip().lower()
    canon_user = (username or "").strip()
    await signaling_manager.register_bot_control(canon_tid, canon_user, websocket)
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            pcm_bytes = msg.get("bytes")
            if pcm_bytes:
                await signaling_manager.relay_intercom_from_student(canon_tid, canon_user, pcm_bytes)
                continue
            text_data = msg.get("text")
            if not text_data:
                continue
            if text_data == "ping":
                await websocket.send_text("pong")
                continue
            try:
                data = json.loads(text_data)
            except Exception:
                continue
            if isinstance(data, dict):
                if data.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                    continue
                await signaling_manager.relay_from_bot(canon_tid, canon_user, data)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("[BotControl] ended for %s/%s: %s", canon_tid, canon_user, exc)
    finally:
        signaling_manager.unregister_bot_control(canon_tid, canon_user, websocket)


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
            await asyncio.to_thread(
                end_exam_session,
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
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",))
    if not user:
        return
    await websocket.accept()
    canon_tid, canon_user = _enter_portal_socket(user, tenant_id, username)

    db = get_db()
    session_id = (websocket.query_params.get("session_id") or "").strip()
    sample_rate = _parse_sample_rate(websocket.query_params.get("sample_rate") or "16000")
    org = await asyncio.to_thread(get_org_exam_settings, db, canon_tid)
    max_w = int((org or {}).get("max_warnings", 5))
    monitor = await asyncio.to_thread(
        acquire_session_monitor, db, canon_tid, canon_user, session_id, max_warnings=max_w
    )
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
                    tenant_id=canon_tid,
                    username=canon_user,
                    session_id=session_id,
                    max_warnings=max_w,
                    alerts=alerts,
                )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("[AudioProctor] ended for %s/%s: %s", canon_tid, canon_user, exc)
    finally:
        monitor.pcm_ws_count = max(0, monitor.pcm_ws_count - 1)
        release_session_monitor(canon_tid, canon_user, session_id)
        _exit_portal_socket(canon_tid, canon_user)


async def relay_deepgram_stt_socket(
    websocket: WebSocket,
    *,
    db: Any,
    tenant_id: str,
    username: str,
    sample_rate: int = 16000,
    session_id: str = "",
    is_voice_check: bool = False,
    manage_portal_socket: bool = False,
    user: Optional[Dict[str, Any]] = None,
) -> None:
    """Shared linear16 PCM -> Deepgram live transcription (and optional speaker monitor) WebSocket relay."""
    eff_tid = (tenant_id or "default").strip().lower()
    eff_user = (username or "").strip()

    eff = await asyncio.to_thread(get_effective_settings)
    stt_provider = str(eff.get("stt_provider") or "deepgram").strip().lower()
    dg_key = str(eff.get("deepgram_api_key") or "").strip()
    if stt_provider != "deepgram" or not dg_key:
        await websocket.send_json({"type": "fallback", "reason": "deepgram_not_configured"})
        await websocket.close()
        return

    dg_model = str(eff.get("deepgram_model") or "nova-3").strip()
    dg_lang = str(eff.get("deepgram_language") or "en").strip() or "en"

    max_w = 5
    if not is_voice_check:
        org = await asyncio.to_thread(get_org_exam_settings, db, eff_tid)
        max_w = int((org or {}).get("max_warnings", 5))

    dg_qs = urlencode(
        {
            "model": dg_model,
            "language": dg_lang,
            "smart_format": "true",
            "punctuate": "true",
            "diarize": "false" if is_voice_check else "true",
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
        log.warning("[STT] Deepgram connect failed for %s/%s: %s", eff_tid, eff_user, exc)
        await websocket.send_json({"type": "fallback", "reason": f"deepgram_connect_failed: {type(exc).__name__}"})
        await websocket.close()
        return

    canon_tid = eff_tid
    canon_user = eff_user
    monitor = None
    if manage_portal_socket:
        canon_tid, canon_user = _enter_portal_socket(user or {}, eff_tid, eff_user)
    if not is_voice_check:
        monitor = await asyncio.to_thread(
            acquire_session_monitor, db, canon_tid, canon_user, session_id, max_warnings=max_w
        )
    try:
        await websocket.send_json({"type": "connected", "model": dg_model, "sample_rate": sample_rate})
    except (WebSocketDisconnect, Exception):
        if not is_voice_check:
            release_session_monitor(canon_tid, canon_user, session_id)
        if manage_portal_socket:
            _exit_portal_socket(canon_tid, canon_user)
        try:
            await dg_ws.close()
        except Exception:
            pass
        return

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
                    if monitor is not None and monitor.pcm_ws_count == 0:
                        alerts = await monitor.process_pcm_chunk(db, pcm_bytes, source_sr=sample_rate)
                        if alerts:
                            await _dispatch_audio_alerts(
                                db,
                                websocket,
                                tenant_id=canon_tid,
                                username=canon_user,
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
                    is_final = bool(data.get("is_final", False))
                    await websocket.send_json(
                        {
                            "type": "transcript",
                            "transcript": alt.get("transcript", ""),
                            "is_final": is_final,
                            "speech_final": bool(data.get("speech_final", False)),
                            "confidence": float(alt.get("confidence", 0.0) or 0.0),
                        }
                    )
                    if monitor is not None and is_final:
                        dg_alerts = await monitor.process_deepgram_words(db, alt.get("words") or [])
                        if dg_alerts:
                            await _dispatch_audio_alerts(
                                db,
                                websocket,
                                tenant_id=canon_tid,
                                username=canon_user,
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
        if not is_voice_check:
            release_session_monitor(canon_tid, canon_user, session_id)
        if manage_portal_socket:
            _exit_portal_socket(canon_tid, canon_user)
        try:
            await dg_ws.close()
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass


@router.websocket("/ws/stt-stream/{tenant_id}/{username}")
async def ws_stt_stream(websocket: WebSocket, tenant_id: str, username: str):
    """Live linear16 PCM -> Deepgram streaming STT + speaker diarization proxy."""
    user = await _auth_or_close(websocket, tenant_id=tenant_id, username=username, roles=("student",))
    if not user:
        return
    await websocket.accept()
    eff_tid = str(user.get("tenant_id") or tenant_id or "default").strip().lower()
    eff_user = str(user.get("username") or username or "").strip()
    sample_rate = _parse_sample_rate(websocket.query_params.get("sample_rate") or "16000")
    session_id = (websocket.query_params.get("session_id") or "").strip()
    purpose = (websocket.query_params.get("purpose") or "").strip().lower()
    is_voice_check = purpose == "voice_check"
    await relay_deepgram_stt_socket(
        websocket,
        db=get_db(),
        tenant_id=eff_tid,
        username=eff_user,
        sample_rate=sample_rate,
        session_id=session_id,
        is_voice_check=is_voice_check,
        manage_portal_socket=(not is_voice_check),
        user=user,
    )


@router.websocket("/ws/voice-check-stt")
async def ws_meeting_voice_check_stt_ws(websocket: WebSocket):
    """Token-authorized live Deepgram STT stream over /ws proxy for pre-join voice verification."""
    tid = (websocket.query_params.get("tenant_id") or "default").strip().lower()
    uname = (websocket.query_params.get("username") or "").strip()
    tok = (websocket.query_params.get("token") or "").strip()
    db = get_db()
    if not uname or not is_tenant_active(db, tid) or not verify_voice_page_token(tid, uname, tok):
        await websocket.close(code=4403)
        return
    await websocket.accept()
    sample_rate = _parse_sample_rate(websocket.query_params.get("sample_rate") or "16000")
    await relay_deepgram_stt_socket(
        websocket,
        db=db,
        tenant_id=tid,
        username=uname,
        sample_rate=sample_rate,
        is_voice_check=True,
        manage_portal_socket=False,
    )
