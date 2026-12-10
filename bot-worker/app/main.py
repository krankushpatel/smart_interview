"""Isolated Multi-Tenant & Multi-Student Bot Worker Pool service (Port 7501)."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_WORKER_DIR = Path(__file__).resolve().parents[1]
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, status

from app.browser_worker import test_google_meet_storage_state
from app.config import BotWorkerSettings, bot_settings
from app.orchestrator import InterviewOrchestrator

log = logging.getLogger("bot_worker.pool")
app = FastAPI(title="InterviewNew Bot Worker Pool", version="1.0.0")


async def deliver_callback_event(
    cb_url: str,
    ev: Dict[str, Any],
    headers: Dict[str, str],
) -> bool:
    """Deliver lifecycle events reliably, retrying terminal failure/completed callbacks."""
    ev_type = str(ev.get("event") or "")
    ev_status = str(ev.get("status") or "")
    critical = ev_type in ("completed", "question_answer") or (ev_type == "status" and ev_status in ("failed", "aborted", "unavailable"))
    max_attempts = 3 if critical else 1
    for attempt in range(1, max_attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(cb_url, json=ev, headers=headers)
            if resp.status_code < 500:
                return resp.status_code < 400
            log.warning("[Pool] Callback %s returned HTTP %s (attempt %s/%s)", ev_type, resp.status_code, attempt, max_attempts)
        except Exception as exc:
            log.warning("[Pool] Callback %s delivery error (attempt %s/%s): %s", ev_type, attempt, max_attempts, exc)
        if attempt < max_attempts:
            await asyncio.sleep(0.4 * attempt)
    return False


def _expected_secret() -> str:
    jwt_sec = os.getenv("JWT_SECRET_KEY", "dev-secret-change-in-production")
    return hmac.new(jwt_sec.encode("utf-8"), b"interview_new_bot_bridge", hashlib.sha256).hexdigest()


def _check_secret(header_val: Optional[str]) -> None:
    if not header_val or header_val.strip() != _expected_secret():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized bot worker request.")


class BotSessionHandle:
    def __init__(self, orchestrator: InterviewOrchestrator, loop: asyncio.AbstractEventLoop, thread: threading.Thread):
        self.orchestrator = orchestrator
        self.loop = loop
        self.thread = thread
        self.started_at = time.time()


class MultiTenantBotPool:
    def __init__(self) -> None:
        self._sessions: Dict[Tuple[str, str], BotSessionHandle] = {}
        self._lock = threading.Lock()

    def active_count(self) -> int:
        with self._lock:
            self._prune_finished()
            return len(self._sessions)

    def _prune_finished(self) -> None:
        dead = [k for k, h in self._sessions.items() if not h.thread.is_alive()]
        for k in dead:
            self._sessions.pop(k, None)

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._prune_finished()
            return [
                {
                    "tenant_id": k[0],
                    "username": k[1],
                    "session_id": h.orchestrator.session_id,
                    "provider": h.orchestrator.provider,
                    "status": h.orchestrator.status,
                    "question_index": h.orchestrator.current_index,
                    "total_questions": len(h.orchestrator.questions),
                }
                for k, h in self._sessions.items()
            ]

    def get(self, tenant_id: str, username: str) -> Optional[BotSessionHandle]:
        with self._lock:
            self._prune_finished()
            return self._sessions.get((tenant_id.strip().lower(), username.strip()))

    def launch(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tid = str(payload.get("tenant_id") or "default").strip().lower()
        uname = str(payload.get("username") or "").strip()
        key = (tid, uname)

        with self._lock:
            self._prune_finished()
            existing = self._sessions.get(key)
            new_sid = str(payload.get("session_id") or "").strip()
            if existing and existing.thread.is_alive():
                if not new_sid or existing.orchestrator.session_id == new_sid:
                    return {
                        "already_running": True,
                        "session_id": existing.orchestrator.session_id,
                        "status": existing.orchestrator.status,
                    }
                # Old attempt/terminated bot for the same candidate is still unwinding:
                # abort it immediately and unplug it so the new session starts cleanly.
                existing.orchestrator.request_abort()
                if existing.loop.is_running():
                    try:
                        asyncio.run_coroutine_threadsafe(existing.orchestrator.force_abort_now(), existing.loop)
                    except Exception:
                        pass
                self._sessions.pop(key, None)
            req_max = payload.get("max_concurrent")
            if req_max is not None:
                try:
                    bot_settings.max_concurrent = max(1, min(50, int(req_max)))
                except (TypeError, ValueError):
                    pass
            if len(self._sessions) >= bot_settings.max_concurrent:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Bot worker pool is full ({bot_settings.max_concurrent} concurrent sessions active).",
                )

            cfg = BotWorkerSettings(
                bot_name=str(payload.get("bot_name") or bot_settings.bot_name),
                headless=bool(payload.get("headless", bot_settings.headless)),
                browser_launch_concurrency=bot_settings.browser_launch_concurrency,
                screencast_interval_sec=bot_settings.screencast_interval_sec,
                identity_verify_interval_sec=bot_settings.identity_verify_interval_sec,
                storage_state_path=str(payload.get("storage_state_path") or bot_settings.storage_state_path),
                storage_state=payload.get("storage_state") if isinstance(payload.get("storage_state"), dict) else None,
                default_time_limit_sec=int(payload.get("default_time_limit_sec") or bot_settings.default_time_limit_sec),
                silence_timeout_sec=int(payload.get("silence_timeout_sec") or bot_settings.silence_timeout_sec),
                warn_before_sec=int(payload.get("warn_before_sec") or bot_settings.warn_before_sec),
                candidate_wait_timeout_sec=int(payload.get("candidate_wait_timeout_sec") or bot_settings.candidate_wait_timeout_sec),
                record_camera=bool(payload.get("record_camera", bot_settings.record_camera)),
                record_screen=bool(payload.get("record_screen", bot_settings.record_screen)),
                stt_provider=str(payload.get("stt_provider") or bot_settings.stt_provider),
                deepgram_api_key=str(payload.get("deepgram_api_key") or bot_settings.deepgram_api_key),
                deepgram_model=str(payload.get("deepgram_model") or bot_settings.deepgram_model),
                deepgram_language=str(payload.get("deepgram_language") or bot_settings.deepgram_language),
                face_match_threshold_arrival=float(
                    payload.get("face_match_threshold_arrival") or bot_settings.face_match_threshold_arrival
                ),
                face_match_threshold_continuous=float(
                    payload.get("face_match_threshold_continuous") or bot_settings.face_match_threshold_continuous
                ),
            )

            cb_url = str(payload.get("callback_url") or f"{bot_settings.backend_url}/meetings/bot-callback")
            fr_url = str(payload.get("frame_url") or f"{bot_settings.backend_url}/meetings/bot-frame")
            rtc_url = str(
                payload.get("webrtc_signal_url")
                or (
                    cb_url.rsplit("/bot-callback", 1)[0] + "/bot-webrtc-signal"
                    if "/bot-callback" in cb_url
                    else f"{bot_settings.backend_url}/meetings/bot-webrtc-signal"
                )
            )
            aud_url = str(
                payload.get("audio_chunk_url")
                or (
                    cb_url.rsplit("/bot-callback", 1)[0] + "/bot-audio-chunk"
                    if "/bot-callback" in cb_url
                    else f"{bot_settings.backend_url}/meetings/bot-audio-chunk"
                )
            )
            sec_hdr = {"X-Bot-Secret": str(payload.get("secret") or _expected_secret())}
            frame_state = {"cam": "", "scr": "", "sending": False, "client": None}
            audio_state: Dict[str, Any] = {"client": None}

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
                try:
                    async with httpx.AsyncClient(timeout=5.0) as client:
                        await client.post(
                            rtc_url,
                            json={"tenant_id": tid, "username": uname, "signal": sig},
                            headers=sec_hdr,
                        )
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
                        "[Pool] bot-audio-chunk rejected (%s) for %s/%s: %s",
                        resp.status_code,
                        tid,
                        uname,
                        resp.text[:200],
                    )
                    return None
                return resp.json()

            orch = InterviewOrchestrator(
                tenant_id=tid,
                username=uname,
                session_id=str(payload.get("session_id") or ""),
                candidate_name=str(payload.get("candidate_name") or uname),
                meeting_url=str(payload.get("meeting_url") or ""),
                provider=str(payload.get("provider") or "zoom"),
                questions=payload.get("questions") or [],
                config=cfg,
                expected_descriptors=payload.get("expected_descriptors"),
                on_event_cb=_on_event,
                on_frame_cb=_on_frame,
                on_webrtc_cb=_on_webrtc_signal,
                on_audio_pcm_cb=_on_audio_pcm,
            )

            bot_loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()

            def _runner() -> None:
                asyncio.set_event_loop(bot_loop)
                try:
                    bot_loop.run_until_complete(orch.run())
                finally:
                    with self._lock:
                        if self._sessions.get(key) is handle:
                            self._sessions.pop(key, None)
                    for st_map in (frame_state, audio_state):
                        if st_map.get("client") is not None:
                            try:
                                bot_loop.run_until_complete(st_map["client"].aclose())
                            except Exception:
                                pass
                    try:
                        bot_loop.close()
                    except Exception:
                        pass

            thread = threading.Thread(target=_runner, name=f"bot-{tid}-{uname}", daemon=True)
            handle = BotSessionHandle(orch, bot_loop, thread)
            self._sessions[key] = handle
            thread.start()
            return {"already_running": False, "session_id": orch.session_id}


pool = MultiTenantBotPool()


@app.get("/health")
async def health():
    active = pool.active_count()
    return {
        "status": "ok",
        "max_concurrent": bot_settings.max_concurrent,
        "active_sessions": active,
        "headless": bot_settings.headless,
        "backend_url": bot_settings.backend_url,
        "pcm_audio_monitor": True,
    }


@app.get("/pool/status")
async def pool_status():
    sessions = pool.list_sessions()
    return {
        "max_concurrent": bot_settings.max_concurrent,
        "active_sessions": len(sessions),
        "available_slots": max(0, bot_settings.max_concurrent - len(sessions)),
        "sessions": sessions,
    }


@app.post("/pool/config")
async def update_pool_config(payload: dict = Body(...), x_bot_secret: Optional[str] = Header(default=None)):
    _check_secret(x_bot_secret)
    if "max_concurrent" in payload and payload["max_concurrent"] is not None:
        try:
            bot_settings.max_concurrent = max(1, min(50, int(payload["max_concurrent"])))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid max_concurrent value")
    return {"max_concurrent": bot_settings.max_concurrent}


@app.post("/sessions/launch")
async def launch_session(payload: dict = Body(...), x_bot_secret: Optional[str] = Header(default=None)):
    _check_secret(x_bot_secret)
    if not payload.get("username") or not payload.get("meeting_url"):
        raise HTTPException(status_code=400, detail="username and meeting_url are required.")
    return pool.launch(payload)


def _run_storage_state_test_sync(state: Dict[str, Any]) -> Dict[str, Any]:
    loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(test_google_meet_storage_state(state, bot_settings))
    finally:
        try:
            loop.close()
        except Exception:
            pass


@app.post("/google-meet/test-session")
async def test_google_meet_session(body: dict = Body(...), x_bot_secret: Optional[str] = Header(default=None)):
    _check_secret(x_bot_secret)
    state = body.get("storage_state")
    if not isinstance(state, dict) or not isinstance(state.get("cookies"), list):
        raise HTTPException(status_code=400, detail="Valid Playwright storage_state dict is required.")
    try:
        return await asyncio.to_thread(_run_storage_state_test_sync, state)
    except Exception as exc:
        err_detail = str(exc).strip() or repr(exc)
        raise HTTPException(status_code=500, detail=f"Session verification error: {err_detail}")


@app.post("/sessions/{tenant_id}/{username}/stop")
async def stop_session(tenant_id: str, username: str, x_bot_secret: Optional[str] = Header(default=None)):
    _check_secret(x_bot_secret)
    h = pool.get(tenant_id, username)
    if not h:
        return {"stopped": False, "reason": "not_running"}
    h.orchestrator.request_abort()
    if h.loop.is_running():
        try:
            asyncio.run_coroutine_threadsafe(h.orchestrator.force_abort_now(), h.loop)
        except Exception:
            pass
    return {"stopped": True, "session_id": h.orchestrator.session_id}


@app.post("/sessions/{tenant_id}/{username}/chat")
async def inject_chat(
    tenant_id: str,
    username: str,
    body: dict = Body(...),
    x_bot_secret: Optional[str] = Header(default=None),
):
    _check_secret(x_bot_secret)
    h = pool.get(tenant_id, username)
    if not h or not h.loop.is_running():
        raise HTTPException(status_code=404, detail="No active bot session for this candidate.")
    msg = str(body.get("message") or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    fut = asyncio.run_coroutine_threadsafe(h.orchestrator.send_proctor_chat(msg), h.loop)
    try:
        sent = fut.result(timeout=6.0)
        return {"sent": bool(sent)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/sessions/{tenant_id}/{username}/webrtc-signal")
async def inject_webrtc_signal(
    tenant_id: str,
    username: str,
    body: dict = Body(...),
    x_bot_secret: Optional[str] = Header(default=None),
):
    _check_secret(x_bot_secret)
    h = pool.get(tenant_id, username)
    if not h or not h.loop.is_running():
        raise HTTPException(status_code=404, detail="No active bot session for this candidate.")
    sig = body.get("signal") if isinstance(body.get("signal"), dict) else body
    fut = asyncio.run_coroutine_threadsafe(h.orchestrator.handle_admin_webrtc_signal(sig), h.loop)
    try:
        res = fut.result(timeout=6.0)
        return {"ok": True, **(res if isinstance(res, dict) else {})}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/sessions/{tenant_id}/{username}/status")
async def session_status(tenant_id: str, username: str, x_bot_secret: Optional[str] = Header(default=None)):
    _check_secret(x_bot_secret)
    h = pool.get(tenant_id, username)
    if not h:
        return {"live": False}
    return {
        "live": h.thread.is_alive(),
        "session_id": h.orchestrator.session_id,
        "provider": h.orchestrator.provider,
        "status": h.orchestrator.status,
        "question_index": h.orchestrator.current_index,
        "total_questions": len(h.orchestrator.questions),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=bot_settings.port, reload=True)
