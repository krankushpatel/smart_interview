"""Ephemeral Docker container dispatcher (`BOT_EXECUTION_MODE=container`)."""
from __future__ import annotations

import base64
import copy
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

_ROOT_DIR = Path(__file__).resolve().parents[1]
_WORKER_DIR = _ROOT_DIR / "bot-worker"
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from fastapi import HTTPException, status

from app.config import BotWorkerSettings, bot_settings

log = logging.getLogger("docker_bots.dispatcher")

_REWRITE_URL_KEYS = (
    "backend_url",
    "callback_url",
    "frame_url",
    "audio_chunk_url",
    "webrtc_signal_url",
    "sdk_bot_url",
)


def sanitize_container_slug(raw: str, max_len: int = 24) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", str(raw or "").strip()).strip(".-").lower()
    return (cleaned or "x")[:max_len]


def make_container_name(tenant_id: str, username: str, session_id: str) -> str:
    return (
        f"smartbot-{sanitize_container_slug(tenant_id, 14)}"
        f"-{sanitize_container_slug(username, 18)}"
        f"-{sanitize_container_slug(session_id, 16)}"
    )


def rewrite_url_for_container(url: str, container_backend_host: str) -> str:
    """Rewrite localhost / 127.0.0.1 callback URLs so containers reach host or compose backend."""
    raw = str(url or "").strip()
    host_target = (container_backend_host or "host.docker.internal").strip()
    if not raw or not host_target:
        return raw
    try:
        parsed = urlparse(raw)
        if parsed.hostname in ("localhost", "127.0.0.1", "0.0.0.0"):
            netloc = f"{host_target}:{parsed.port}" if parsed.port else host_target
            return urlunparse(
                (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)
            )
    except Exception:
        pass
    return raw


def rewrite_payload_for_container(
    payload: Dict[str, Any],
    settings: BotWorkerSettings,
) -> Dict[str, Any]:
    """Deep-copy payload with container-reachable internal URLs (leaving external Zoom/Teams URLs intact)."""
    cloned = copy.deepcopy(payload)
    host_target = settings.container_backend_host
    for key in _REWRITE_URL_KEYS:
        if cloned.get(key):
            cloned[key] = rewrite_url_for_container(str(cloned[key]), host_target)
    return cloned


def build_docker_run_command(
    container_name: str,
    payload: Dict[str, Any],
    settings: BotWorkerSettings,
) -> List[str]:
    """Build hardened `docker run -d --rm` invocation for 1 isolated ephemeral student bot."""
    rewritten = rewrite_payload_for_container(payload, settings)
    payload_b64 = base64.b64encode(json.dumps(rewritten).encode("utf-8")).decode("ascii")
    be_url = rewrite_url_for_container(
        str(rewritten.get("backend_url") or settings.backend_url),
        settings.container_backend_host,
    )

    cmd: List[str] = [
        "docker",
        "run",
        "-d",
        "--rm",
        "--init",
        "--name",
        container_name,
        "--cpus",
        str(settings.container_cpus or "1.5"),
        "--memory",
        str(settings.container_memory or "2g"),
        "--shm-size",
        str(settings.container_shm_size or "512m"),
        "--add-host=host.docker.internal:host-gateway",
    ]
    if settings.container_network:
        cmd.extend(["--network", settings.container_network])

    if settings.container_uploads_volume:
        cmd.extend(["-v", f"{settings.container_uploads_volume}:/app/backend/uploads"])
    else:
        host_uploads = settings.container_uploads_host_path or str(settings.uploads_dir)
        if host_uploads:
            cmd.extend(["-v", f"{host_uploads}:/app/backend/uploads"])

    jwt_secret = os.getenv("JWT_SECRET_KEY", "dev-secret-change-in-production")
    env_pairs = {
        "BOT_CONTAINERIZED": "1",
        "BOT_CHANNEL": "",
        "BOT_HEADLESS": "true" if bool(rewritten.get("headless", settings.headless)) else "false",
        "BOT_UPLOADS_DIR": "/app/backend/uploads",
        "BACKEND_URL": be_url,
        "BOT_INSECURE_SECURE_ORIGINS": settings.insecure_secure_origins,
        "JWT_SECRET_KEY": jwt_secret,
        "BOT_SESSION_PAYLOAD_B64": payload_b64,
    }
    for k, v in env_pairs.items():
        cmd.extend(["-e", f"{k}={v}"])

    cmd.append(settings.container_image)
    return cmd


def _default_cmd_runner(args: List[str], timeout_sec: float = 20.0) -> Tuple[int, str, str]:
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


class ContainerSessionHandle:
    def __init__(
        self,
        *,
        tenant_id: str,
        username: str,
        session_id: str,
        provider: str,
        container_name: str,
        container_id: str,
        total_questions: int,
    ) -> None:
        self.tenant_id = tenant_id
        self.username = username
        self.session_id = session_id
        self.provider = provider
        self.container_name = container_name
        self.container_id = container_id
        self.total_questions = total_questions
        self.started_at = time.time()
        self.alive = True
        self.status = "running"


class EphemeralDockerBotPool:
    """Drop-in replacement for MultiTenantBotPool dispatching ephemeral `docker run --rm` bots."""

    def __init__(
        self,
        settings: BotWorkerSettings = bot_settings,
        *,
        cmd_runner: Optional[Callable[[List[str], float], Tuple[int, str, str]]] = None,
    ) -> None:
        self.settings = settings
        self._run_cmd = cmd_runner or _default_cmd_runner
        self._sessions: Dict[Tuple[str, str], ContainerSessionHandle] = {}
        self._lock = threading.Lock()

    def _is_container_alive(self, handle: ContainerSessionHandle) -> bool:
        if not handle.alive:
            return False
        rc, out, _ = self._run_cmd(
            ["docker", "inspect", "-f", "{{.State.Running}}", handle.container_name],
            5.0,
        )
        if rc != 0 or out.lower() != "true":
            handle.alive = False
            return False
        return True

    def _prune_finished(self) -> None:
        for key, handle in list(self._sessions.items()):
            if not self._is_container_alive(handle):
                self._sessions.pop(key, None)

    def active_count(self) -> int:
        with self._lock:
            self._prune_finished()
            return len(self._sessions)

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._prune_finished()
            return [
                {
                    "tenant_id": h.tenant_id,
                    "username": h.username,
                    "session_id": h.session_id,
                    "provider": h.provider,
                    "status": h.status,
                    "container_name": h.container_name,
                    "container_id": h.container_id,
                    "question_index": 0,
                    "total_questions": h.total_questions,
                }
                for h in self._sessions.values()
            ]

    def get(self, tenant_id: str, username: str) -> Optional[ContainerSessionHandle]:
        key = (tenant_id.strip().lower(), username.strip())
        with self._lock:
            handle = self._sessions.get(key)
            if handle and not self._is_container_alive(handle):
                self._sessions.pop(key, None)
                return None
            return handle

    def _kill_container(self, container_name: str) -> None:
        try:
            self._run_cmd(["docker", "stop", "-t", "5", container_name], 10.0)
        except Exception:
            pass
        try:
            self._run_cmd(["docker", "rm", "-f", container_name], 5.0)
        except Exception:
            pass

    def launch(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tid = str(payload.get("tenant_id") or "default").strip().lower()
        uname = str(payload.get("username") or "").strip()
        new_sid = str(payload.get("session_id") or "").strip() or f"s_{int(time.time())}"
        key = (tid, uname)

        with self._lock:
            self._prune_finished()
            existing = self._sessions.get(key)
            if existing and self._is_container_alive(existing):
                if existing.session_id == new_sid:
                    return {
                        "already_running": True,
                        "session_id": existing.session_id,
                        "status": existing.status,
                        "container_name": existing.container_name,
                    }
                self._kill_container(existing.container_name)
                self._sessions.pop(key, None)

            req_max = payload.get("max_concurrent")
            if req_max is not None:
                try:
                    self.settings.max_concurrent = max(1, min(100, int(req_max)))
                except (TypeError, ValueError):
                    pass
            if len(self._sessions) >= self.settings.max_concurrent:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Container bot pool is full ({self.settings.max_concurrent} concurrent containers active).",
                )

            cname = make_container_name(tid, uname, new_sid)
            cmd = build_docker_run_command(cname, payload, self.settings)
            rc, out, err = self._run_cmd(cmd, 25.0)
            if rc != 0:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Failed to launch bot container: {err or out or f'exit {rc}'}",
                )

            handle = ContainerSessionHandle(
                tenant_id=tid,
                username=uname,
                session_id=new_sid,
                provider=str(payload.get("provider") or "zoom"),
                container_name=cname,
                container_id=(out.splitlines()[0] if out else cname)[:64],
                total_questions=len(payload.get("questions") or []),
            )
            self._sessions[key] = handle
            log.info("[DockerPool] Launched ephemeral container %s (%s)", cname, handle.container_id[:12])
            return {
                "already_running": False,
                "session_id": new_sid,
                "container_name": cname,
                "container_id": handle.container_id,
            }

    def stop(self, tenant_id: str, username: str) -> Dict[str, Any]:
        key = (tenant_id.strip().lower(), username.strip())
        with self._lock:
            handle = self._sessions.pop(key, None)
        if not handle:
            return {"stopped": False, "reason": "not_running"}
        handle.alive = False
        threading.Thread(
            target=self._kill_container,
            args=(handle.container_name,),
            name=f"stop-{handle.container_name}",
            daemon=True,
        ).start()
        return {"stopped": True, "session_id": handle.session_id, "container_name": handle.container_name}
