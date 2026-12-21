"""One-shot ephemeral container entrypoint: executes 1 student interview and exits cleanly."""
from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import json
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

_ROOT_DIR = Path(__file__).resolve().parents[1]
_WORKER_DIR = _ROOT_DIR / "bot-worker"
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from app.config import bot_settings
from app.session_builder import build_orchestrator_for_payload

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("docker_bots.runner")


def load_session_payload(payload_file: str = "") -> Dict[str, Any]:
    """Decode session payload JSON from --payload-file or BOT_SESSION_PAYLOAD_B64 env var."""
    if payload_file:
        p = Path(payload_file)
        if not p.is_file():
            raise FileNotFoundError(f"Bot payload file not found: {payload_file}")
        return json.loads(p.read_text(encoding="utf-8"))

    raw_b64 = os.getenv("BOT_SESSION_PAYLOAD_B64", "").strip()
    if raw_b64:
        decoded = base64.b64decode(raw_b64.encode("ascii")).decode("utf-8")
        return json.loads(decoded)

    raw_json = os.getenv("BOT_SESSION_PAYLOAD_JSON", "").strip()
    if raw_json:
        return json.loads(raw_json)

    raise RuntimeError("Missing bot payload: provide --payload-file, BOT_SESSION_PAYLOAD_B64, or BOT_SESSION_PAYLOAD_JSON.")


_LOOPBACK_REWRITE_KEYS = (
    "sdk_bot_url",
    "backend_url",
    "callback_url",
    "frame_url",
    "audio_chunk_url",
    "webrtc_signal_url",
    "bot_control_ws_url",
)


async def _pipe_stream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def _start_local_backend_bridge(
    payload: Dict[str, Any],
) -> Tuple[Dict[str, Any], Optional[asyncio.AbstractServer]]:
    """Bridge http://host.docker.internal:PORT -> http://localhost:PORT so browser sees a Secure Context."""
    cloned = copy.deepcopy(payload)
    target_host = ""
    target_port = 0
    for key in ("sdk_bot_url", "backend_url", "callback_url", "bot_control_ws_url"):
        raw = str(cloned.get(key) or "").strip()
        if not raw:
            continue
        parsed = urlparse(raw)
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme in ("http", "ws") and host and host not in ("localhost", "127.0.0.1", "::1"):
            target_host = host
            target_port = int(parsed.port or 80)
            break

    if not target_host or target_port <= 0:
        return cloned, None

    async def _handle_client(client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter) -> None:
        try:
            upstream_r, upstream_w = await asyncio.open_connection(target_host, target_port)
        except Exception as exc:
            log.debug("[ContainerRunner] Loopback bridge upstream connect error (%s:%s): %s", target_host, target_port, exc)
            try:
                client_w.close()
            except Exception:
                pass
            return
        await asyncio.gather(
            _pipe_stream(client_r, upstream_w),
            _pipe_stream(upstream_r, client_w),
        )

    try:
        srv = await asyncio.start_server(_handle_client, "127.0.0.1", target_port)
    except OSError:
        srv = await asyncio.start_server(_handle_client, "127.0.0.1", 0)

    bound_port = int(srv.sockets[0].getsockname()[1])
    for key in _LOOPBACK_REWRITE_KEYS:
        raw = str(cloned.get(key) or "").strip()
        if not raw:
            continue
        parsed = urlparse(raw)
        if (
            parsed.scheme in ("http", "ws")
            and (parsed.hostname or "").strip().lower() == target_host
            and int(parsed.port or 80) == target_port
        ):
            cloned[key] = urlunparse(
                (parsed.scheme, f"localhost:{bound_port}", parsed.path, parsed.params, parsed.query, parsed.fragment)
            )
    log.info(
        "[ContainerRunner] Localhost secure-context bridge active: http://localhost:%s -> http://%s:%s",
        bound_port,
        target_host,
        target_port,
    )
    return cloned, srv


async def run_container_session(payload: Dict[str, Any]) -> int:
    effective_payload, loopback_srv = await _start_local_backend_bridge(payload)
    orch, cleanup = build_orchestrator_for_payload(effective_payload, bot_settings)
    loop = asyncio.get_running_loop()

    def _on_signal(signum: int, _frame: Any = None) -> None:
        log.warning(
            "[ContainerRunner] Received signal %s for %s/%s (%s); requesting graceful abort...",
            signum,
            orch.tenant_id,
            orch.username,
            orch.session_id,
        )
        try:
            loop.call_soon_threadsafe(orch.request_abort)
        except Exception:
            orch.request_abort()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _on_signal)
        except Exception:
            pass

    log.info(
        "[ContainerRunner] Starting ephemeral session tenant=%s user=%s session=%s provider=%s",
        orch.tenant_id,
        orch.username,
        orch.session_id,
        orch.provider,
    )
    try:
        res = await orch.run()
        log.info(
            "[ContainerRunner] Finished session=%s status=%s answers=%s",
            res.session_id,
            res.status,
            len(res.answers),
        )
        return 0 if res.status in ("completed", "aborted") else 1
    finally:
        await cleanup()
        if loopback_srv is not None:
            try:
                loopback_srv.close()
                await loopback_srv.wait_closed()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ephemeral 1-student Smart_Interview bot container runner")
    parser.add_argument("--payload-file", default="", help="Path to JSON payload file mounted into container")
    args = parser.parse_args(argv)
    payload = load_session_payload(args.payload_file)
    return asyncio.run(run_container_session(payload))


if __name__ == "__main__":
    raise SystemExit(main())
