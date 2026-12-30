"""Shared HTTP callback wiring and InterviewOrchestrator builder for local and container workers."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import sys
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple
from urllib.parse import quote, urlencode, urlparse, urlunparse

import httpx
import websockets

from app.config import BotWorkerSettings
from app.orchestrator import InterviewOrchestrator

log = logging.getLogger("bot_worker.session_builder")


def _async_client_cls():
    main_mod = sys.modules.get("app.main")
    main_httpx = getattr(main_mod, "httpx", None) if main_mod is not None else None
    return getattr(main_httpx, "AsyncClient", httpx.AsyncClient)


def expected_bot_secret() -> str:
    jwt_sec = os.getenv("JWT_SECRET_KEY", "dev-secret-change-in-production")
    return hmac.new(jwt_sec.encode("utf-8"), b"interview_new_bot_bridge", hashlib.sha256).hexdigest()


async def deliver_callback_event(
    cb_url: str,
    ev: Dict[str, Any],
    headers: Dict[str, str],
) -> bool:
    """Deliver lifecycle events reliably, retrying terminal failure/completed callbacks."""
    ev_type = str(ev.get("event") or "")
    ev_status = str(ev.get("status") or "")
    critical = ev_type in ("completed", "question_answer") or (
        ev_type == "status" and ev_status in ("failed", "aborted", "unavailable")
    )
    max_attempts = 3 if critical else 1
    client_cls = _async_client_cls()
    for attempt in range(1, max_attempts + 1):
        try:
            async with client_cls(timeout=10.0) as client:
                resp = await client.post(cb_url, json=ev, headers=headers)
            if resp.status_code < 500:
                return resp.status_code < 400
            log.warning(
                "[Worker] Callback %s returned HTTP %s (attempt %s/%s)",
                ev_type,
                resp.status_code,
                attempt,
                max_attempts,
            )
        except Exception as exc:
            log.warning("[Worker] Callback %s delivery error (attempt %s/%s): %s", ev_type, attempt, max_attempts, exc)
        if attempt < max_attempts:
            await asyncio.sleep(0.4 * attempt)
    return False


def build_orchestrator_for_payload(
    payload: Dict[str, Any],
    base_settings: BotWorkerSettings,
) -> Tuple[InterviewOrchestrator, Callable[[], Awaitable[None]]]:
    """Construct a configured InterviewOrchestrator + HTTP client cleanup coroutine from a session payload."""
    tid = str(payload.get("tenant_id") or "default").strip().lower()
    uname = str(payload.get("username") or "").strip()

    cfg = BotWorkerSettings(
        backend_url=str(payload.get("backend_url") or base_settings.backend_url).rstrip("/"),
        bot_name=str(payload.get("bot_name") or base_settings.bot_name),
        headless=bool(payload.get("headless", base_settings.headless)),
        browser_channel=base_settings.browser_channel,
        browser_launch_concurrency=base_settings.browser_launch_concurrency,
        screencast_interval_sec=base_settings.screencast_interval_sec,
        identity_verify_interval_sec=base_settings.identity_verify_interval_sec,
        storage_state_path=str(payload.get("storage_state_path") or base_settings.storage_state_path),
        storage_state=payload.get("storage_state") if isinstance(payload.get("storage_state"), dict) else None,
        user_data_dir=str(payload.get("user_data_dir") or base_settings.user_data_dir).strip(),
        default_time_limit_sec=int(payload.get("default_time_limit_sec") or base_settings.default_time_limit_sec),
        silence_timeout_sec=int(payload.get("silence_timeout_sec") or base_settings.silence_timeout_sec),
        warn_before_sec=int(payload.get("warn_before_sec") or base_settings.warn_before_sec),
        candidate_wait_timeout_sec=int(payload.get("candidate_wait_timeout_sec") or base_settings.candidate_wait_timeout_sec),
        record_camera=bool(payload.get("record_camera", base_settings.record_camera)),
        record_screen=bool(payload.get("record_screen", base_settings.record_screen)),
        stt_provider=str(payload.get("stt_provider") or base_settings.stt_provider),
        deepgram_api_key=str(payload.get("deepgram_api_key") or base_settings.deepgram_api_key),
        deepgram_model=str(payload.get("deepgram_model") or base_settings.deepgram_model),
        deepgram_language=str(payload.get("deepgram_language") or base_settings.deepgram_language),
        face_match_threshold_arrival=float(
            payload.get("face_match_threshold_arrival") or base_settings.face_match_threshold_arrival
        ),
        face_match_threshold_continuous=float(
            payload.get("face_match_threshold_continuous") or base_settings.face_match_threshold_continuous
        ),
        uploads_dir=base_settings.uploads_dir,
        audio_dir=base_settings.audio_dir,
        insecure_secure_origins=base_settings.insecure_secure_origins,
        proxy_enabled=bool(payload.get("proxy_enabled", base_settings.proxy_enabled)),
        proxy_gateway_url=str(payload.get("proxy_gateway_url") or base_settings.proxy_gateway_url).strip(),
        proxy_username=str(payload.get("proxy_username") or base_settings.proxy_username).strip(),
        proxy_password=str(payload.get("proxy_password") or base_settings.proxy_password).strip(),
        proxy_session_ttl_minutes=max(
            5, int(payload.get("proxy_session_ttl_minutes") or base_settings.proxy_session_ttl_minutes)
        ),
        join_jitter_min_sec=max(
            0.0,
            float(
                payload["join_jitter_min_sec"]
                if payload.get("join_jitter_min_sec") is not None
                else base_settings.join_jitter_min_sec
            ),
        ),
        join_jitter_max_sec=max(
            0.0,
            float(
                payload["join_jitter_max_sec"]
                if payload.get("join_jitter_max_sec") is not None
                else base_settings.join_jitter_max_sec
            ),
        ),
        zoom_session_warn_minutes=max(
            1, int(payload.get("zoom_session_warn_minutes") or base_settings.zoom_session_warn_minutes)
        ),
        zoom_session_hard_end_minutes=max(
            2, int(payload.get("zoom_session_hard_end_minutes") or base_settings.zoom_session_hard_end_minutes)
        ),
        meet_session_warn_minutes=max(
            1, int(payload.get("meet_session_warn_minutes") or base_settings.meet_session_warn_minutes)
        ),
        meet_session_hard_end_minutes=max(
            2, int(payload.get("meet_session_hard_end_minutes") or base_settings.meet_session_hard_end_minutes)
        ),
    )

    cb_url = str(payload.get("callback_url") or f"{cfg.backend_url}/meetings/bot-callback")
    fr_url = str(payload.get("frame_url") or f"{cfg.backend_url}/meetings/bot-frame")
    rtc_url = str(
        payload.get("webrtc_signal_url")
        or (
            cb_url.rsplit("/bot-callback", 1)[0] + "/bot-webrtc-signal"
            if "/bot-callback" in cb_url
            else f"{cfg.backend_url}/meetings/bot-webrtc-signal"
        )
    )
    aud_url = str(
        payload.get("audio_chunk_url")
        or (
            cb_url.rsplit("/bot-callback", 1)[0] + "/bot-audio-chunk"
            if "/bot-callback" in cb_url
            else f"{cfg.backend_url}/meetings/bot-audio-chunk"
        )
    )
    sec_val = str(payload.get("secret") or expected_bot_secret())
    sec_hdr = {"X-Bot-Secret": sec_val}
    raw_ws_url = str(payload.get("bot_control_ws_url") or "").strip()
    if not raw_ws_url:
        parsed_be = urlparse(cfg.backend_url)
        ws_scheme = "wss" if parsed_be.scheme == "https" else "ws"
        raw_ws_url = (
            f"{ws_scheme}://{parsed_be.netloc}/ws/bot-control/{quote(tid)}/{quote(uname)}"
            if parsed_be.netloc
            else ""
        )
    frame_state: Dict[str, Any] = {"cam": "", "scr": "", "sending": False, "client": None}
    audio_state: Dict[str, Any] = {"client": None}
    control_state: Dict[str, Any] = {"ws": None, "task": None, "stop": False}

    async def _flush_frames() -> None:
        try:
            client = frame_state["client"]
            if client is None:
                client = httpx.AsyncClient(timeout=3.0)
                frame_state["client"] = client
            while frame_state["cam"] or frame_state["scr"]:
                cam_to_send = frame_state["cam"]
                scr_to_send = frame_state["scr"]
                frame_state["cam"] = ""
                frame_state["scr"] = ""
                try:
                    await client.post(
                        fr_url,
                        json={
                            "tenant_id": tid,
                            "username": uname,
                            "camera_frame": cam_to_send,
                            "screen_frame": scr_to_send,
                        },
                        headers=sec_hdr,
                    )
                except Exception:
                    pass
        finally:
            frame_state["sending"] = False

    async def _on_event(ev: Dict[str, Any]) -> None:
        await deliver_callback_event(cb_url, ev, sec_hdr)

    async def _on_frame(cam_b64: str, scr_b64: str) -> None:
        if cam_b64:
            frame_state["cam"] = cam_b64
        if scr_b64:
            frame_state["scr"] = scr_b64
        if not frame_state["sending"] and (frame_state["cam"] or frame_state["scr"]):
            frame_state["sending"] = True
            asyncio.create_task(_flush_frames())

    async def _on_webrtc_signal(sig: Dict[str, Any]) -> None:
        ws = control_state.get("ws")
        if ws is not None:
            try:
                await ws.send(json.dumps(sig))
                return
            except Exception:
                pass
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(
                    rtc_url,
                    json={"tenant_id": tid, "username": uname, "signal": sig},
                    headers=sec_hdr,
                )
        except Exception:
            pass

    async def _on_intercom_pcm(pcm_b64: str, _sample_rate: int = 16000) -> None:
        ws = control_state.get("ws")
        if ws is None or not pcm_b64:
            return
        try:
            pcm_bytes = base64.b64decode(pcm_b64)
            if pcm_bytes:
                await ws.send(pcm_bytes)
        except Exception:
            pass

    async def _on_audio_pcm(pcm_b64: str, sample_rate: int, snap_b64: Optional[str]) -> Optional[Dict[str, Any]]:
        client = audio_state.get("client")
        if client is None:
            client = httpx.AsyncClient(timeout=8.0)
            audio_state["client"] = client
        resp = await client.post(
            aud_url,
            json={
                "tenant_id": tid,
                "username": uname,
                "session_id": str(payload.get("session_id") or ""),
                "pcm_b64": pcm_b64,
                "sample_rate": int(sample_rate or 16000),
                "snapshot_b64": snap_b64,
            },
            headers=sec_hdr,
        )
        if resp.status_code >= 400:
            log.warning(
                "[Worker] bot-audio-chunk rejected (%s) for %s/%s: %s",
                resp.status_code,
                tid,
                uname,
                resp.text[:200],
            )
            return None
        return resp.json()

    async def _control_ws_loop() -> None:
        if not raw_ws_url:
            return
        sep = "&" if "?" in raw_ws_url else "?"
        connect_url = f"{raw_ws_url}{sep}{urlencode({'secret': sec_val})}"
        while not control_state["stop"] and not orch._abort_requested:
            try:
                async with websockets.connect(
                    connect_url,
                    additional_headers=sec_hdr,
                    open_timeout=8,
                    ping_interval=20,
                    ping_timeout=20,
                ) as ws:
                    control_state["ws"] = ws
                    async for raw_msg in ws:
                        if isinstance(raw_msg, bytes):
                            await orch.handle_admin_intercom_pcm(raw_msg)
                        elif isinstance(raw_msg, str):
                            if raw_msg == "ping":
                                await ws.send("pong")
                                continue
                            if raw_msg == "pong":
                                continue
                            try:
                                data = json.loads(raw_msg)
                            except Exception:
                                continue
                            if not isinstance(data, dict):
                                continue
                            mtype = str(data.get("type") or "")
                            if mtype == "proctor-chat":
                                msg_txt = str(data.get("message") or "").strip()
                                if msg_txt:
                                    asyncio.create_task(orch.send_proctor_chat(msg_txt))
                            elif mtype == "intercom-listeners":
                                await orch.set_intercom_listeners_active(bool(data.get("active")))
                            elif mtype:
                                asyncio.create_task(orch.handle_admin_webrtc_signal(data))
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.debug("[Worker] bot-control WS reconnect for %s/%s: %s", tid, uname, exc)
            finally:
                control_state["ws"] = None
            if not control_state["stop"] and not orch._abort_requested:
                await asyncio.sleep(1.5)

    async def _start_control() -> None:
        control_state["stop"] = False
        if raw_ws_url and (control_state.get("task") is None or control_state["task"].done()):
            control_state["task"] = asyncio.create_task(_control_ws_loop())

    async def _stop_control() -> None:
        control_state["stop"] = True
        task = control_state.get("task")
        control_state["task"] = None
        control_state["ws"] = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    orch = InterviewOrchestrator(
        tenant_id=tid,
        username=uname,
        session_id=str(payload.get("session_id") or ""),
        candidate_name=str(payload.get("candidate_name") or uname),
        meeting_url=str(payload.get("meeting_url") or ""),
        sdk_bot_url=str(payload.get("sdk_bot_url") or ""),
        provider=str(payload.get("provider") or "zoom"),
        questions=payload.get("questions") or [],
        config=cfg,
        expected_descriptors=payload.get("expected_descriptors"),
        on_event_cb=_on_event,
        on_frame_cb=_on_frame,
        on_webrtc_cb=_on_webrtc_signal,
        on_audio_pcm_cb=_on_audio_pcm,
        on_intercom_pcm_cb=_on_intercom_pcm,
        start_control_cb=_start_control,
        stop_control_cb=_stop_control,
    )

    async def _cleanup() -> None:
        await _stop_control()
        for st_map in (frame_state, audio_state):
            client = st_map.get("client")
            if client is not None:
                try:
                    await client.aclose()
                except Exception:
                    pass
                st_map["client"] = None

    return orch, _cleanup
