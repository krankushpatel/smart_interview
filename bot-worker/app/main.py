"""Isolated Multi-Tenant & Multi-Student Bot Worker Pool service (Port 7501)."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_WORKER_DIR = Path(__file__).resolve().parents[1]
_ROOT_DIR = _WORKER_DIR.parent
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from fastapi import Body, FastAPI, Header, HTTPException, status
import httpx

from app.browser_worker import test_google_meet_storage_state
from app.config import BotWorkerSettings, bot_settings, enforce_bot_pool_capacity
from app.orchestrator import InterviewOrchestrator
from app.session_builder import (
    build_orchestrator_for_payload,
    deliver_callback_event,
    expected_bot_secret as _expected_secret,
)

log = logging.getLogger("bot_worker.pool")
app = FastAPI(title="InterviewNew Bot Worker Pool", version="1.0.0")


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
            enforce_bot_pool_capacity(
                self._sessions,
                tid,
                payload,
                bot_settings,
                pool_label="Bot worker pool",
            )

            orch, cleanup_cb = build_orchestrator_for_payload(payload, bot_settings)
            bot_loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()

            def _runner() -> None:
                asyncio.set_event_loop(bot_loop)
                try:
                    bot_loop.run_until_complete(orch.run())
                finally:
                    with self._lock:
                        if self._sessions.get(key) is handle:
                            self._sessions.pop(key, None)
                    try:
                        bot_loop.run_until_complete(cleanup_cb())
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


def _create_pool() -> Any:
    if bot_settings.execution_mode == "container":
        import importlib.util

        disp_path = _ROOT_DIR / "docker-bots" / "container_dispatcher.py"
        if disp_path.is_file():
            spec = importlib.util.spec_from_file_location("docker_bots_dispatcher", disp_path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod.EphemeralDockerBotPool(bot_settings)
        log.warning("[Pool] BOT_EXECUTION_MODE=container requested but %s not found; falling back to local.", disp_path)
    return MultiTenantBotPool()


pool = _create_pool()


@app.get("/health")
async def health():
    active = pool.active_count()
    return {
        "status": "ok",
        "execution_mode": bot_settings.execution_mode,
        "max_concurrent": bot_settings.max_concurrent,
        "active_sessions": active,
        "headless": bot_settings.headless,
        "backend_url": bot_settings.backend_url,
        "pcm_audio_monitor": True,
    }


@app.get("/pool/status")
async def pool_status():
    sessions = pool.list_sessions()
    by_tenant: Dict[str, int] = {}
    for s in sessions:
        stid = str(s.get("tenant_id") or "").strip().lower()
        if stid:
            by_tenant[stid] = by_tenant.get(stid, 0) + 1
    return {
        "max_concurrent": bot_settings.max_concurrent,
        "active_sessions": len(sessions),
        "available_slots": max(0, bot_settings.max_concurrent - len(sessions)),
        "by_tenant": by_tenant,
        "sessions": sessions,
    }


@app.post("/pool/config")
async def update_pool_config(payload: dict = Body(...), x_bot_secret: Optional[str] = Header(default=None)):
    _check_secret(x_bot_secret)
    if "max_concurrent" in payload and payload["max_concurrent"] is not None:
        try:
            bot_settings.max_concurrent = max(1, min(5000, int(payload["max_concurrent"])))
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
    if hasattr(pool, "stop"):
        return pool.stop(tenant_id, username)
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
    if not h:
        raise HTTPException(status_code=404, detail="No active bot session for this candidate.")
    if not hasattr(h, "loop") or not hasattr(h, "orchestrator"):
        return {"sent": False, "container_mode": True}
    if not h.loop.is_running():
        raise HTTPException(status_code=404, detail="No active local bot session for this candidate.")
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
    if not h:
        raise HTTPException(status_code=404, detail="No active bot session for this candidate.")
    if not hasattr(h, "loop") or not hasattr(h, "orchestrator"):
        return {"ok": False, "container_mode": True}
    if not h.loop.is_running():
        raise HTTPException(status_code=404, detail="No active local bot session for this candidate.")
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
    if not hasattr(h, "orchestrator"):
        return {
            "live": bool(getattr(h, "alive", False)),
            "session_id": getattr(h, "session_id", ""),
            "provider": getattr(h, "provider", "zoom"),
            "status": getattr(h, "status", "running"),
            "container_name": getattr(h, "container_name", ""),
            "question_index": 0,
            "total_questions": getattr(h, "total_questions", 0),
        }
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
