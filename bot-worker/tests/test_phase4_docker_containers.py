"""Phase 4 tests: Ephemeral Docker bot containers, URL rewriting, dispatcher, and 50-bot load test."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_WORKER_DIR = Path(__file__).resolve().parents[1]
_ROOT_DIR = _WORKER_DIR.parent
_DOCKER_BOTS_DIR = _ROOT_DIR / "docker-bots"
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))
if str(_DOCKER_BOTS_DIR) not in sys.path:
    sys.path.insert(0, str(_DOCKER_BOTS_DIR))

from fastapi import HTTPException

from app import config as bot_config
from app.browser_worker import BrowserWorker
from app.session_builder import build_orchestrator_for_payload
import container_dispatcher
import container_runner


class TestPhase4DockerContainers(unittest.TestCase):
    def test_config_container_channel_uploads_override_and_secure_origin_flag(self) -> None:
        with patch.dict(os.environ, {"BOT_CONTAINERIZED": "1"}, clear=False):
            os.environ.pop("BOT_CHANNEL", None)
            self.assertEqual(bot_config._default_browser_channel(), "")

        tmp_uploads = str(Path(tempfile.gettempdir()) / "custom_bot_uploads_test")
        with patch.dict(os.environ, {"BOT_UPLOADS_DIR": tmp_uploads}, clear=False):
            self.assertEqual(bot_config._default_uploads_dir(), Path(tmp_uploads).resolve())

        cfg = bot_config.BotWorkerSettings(
            backend_url="http://host.docker.internal:7500",
            insecure_secure_origins="http://host.docker.internal:7500,http://backend:7500",
        )
        bw = BrowserWorker(cfg)
        args = bw._build_launch_args()
        matching = [a for a in args if a.startswith("--unsafely-treat-insecure-origin-as-secure=")]
        self.assertEqual(len(matching), 1)
        self.assertIn("http://host.docker.internal:7500", matching[0])
        self.assertIn("http://backend:7500", matching[0])

    def test_rewrite_payload_and_build_docker_run_command(self) -> None:
        payload = {
            "tenant_id": "acme",
            "username": "ankush.patel",
            "session_id": "sess_12345",
            "meeting_url": "https://zoom.us/j/87226432420?pwd=abc",
            "sdk_bot_url": "http://localhost:7500/meetings/zoom-sdk-bot?token=t1",
            "callback_url": "http://127.0.0.1:7500/meetings/bot-callback",
            "frame_url": "http://localhost:7500/meetings/bot-frame",
            "audio_chunk_url": "http://localhost:7500/meetings/bot-audio-chunk",
            "questions": [{"question_id": 1, "question": "What is Docker?"}],
        }
        settings = bot_config.BotWorkerSettings(
            container_image="smart-interview-bot-worker:latest",
            container_backend_host="host.docker.internal",
            container_uploads_volume="smart_interview_uploads_data",
            container_network="smart_interview_net",
            container_cpus="1.5",
            container_memory="2g",
            container_shm_size="512m",
        )
        cname = container_dispatcher.make_container_name("acme", "ankush.patel", "sess_12345")
        cmd = container_dispatcher.build_docker_run_command(cname, payload, settings)

        self.assertEqual(cmd[:5], ["docker", "run", "-d", "--rm", "--init"])
        self.assertIn("--network", cmd)
        self.assertIn("smart_interview_net", cmd)
        self.assertIn("smart_interview_uploads_data:/app/backend/uploads", cmd)
        self.assertEqual(cmd[-1], "smart-interview-bot-worker:latest")

        b64_arg = next(item.split("=", 1)[1] for item in cmd if item.startswith("BOT_SESSION_PAYLOAD_B64="))
        with patch.dict(os.environ, {"BOT_SESSION_PAYLOAD_B64": b64_arg}, clear=False):
            decoded = container_runner.load_session_payload()
        self.assertEqual(decoded["meeting_url"], "https://zoom.us/j/87226432420?pwd=abc")
        self.assertTrue(decoded["sdk_bot_url"].startswith("http://host.docker.internal:7500/meetings/zoom-sdk-bot?"))
        self.assertEqual(decoded["callback_url"], "http://host.docker.internal:7500/meetings/bot-callback")
        self.assertEqual(decoded["audio_chunk_url"], "http://host.docker.internal:7500/meetings/bot-audio-chunk")

    def test_ephemeral_docker_pool_lifecycle_and_container_runner(self) -> None:
        running: set[str] = set()
        events = []

        def _fake_runner(args, timeout_sec=20.0):
            events.append(args)
            if args[:2] == ["docker", "run"]:
                cname = args[args.index("--name") + 1]
                running.add(cname)
                return 0, f"cid_{cname}", ""
            if args[:2] == ["docker", "inspect"]:
                cname = args[-1]
                return (0, "true", "") if cname in running else (1, "", "not found")
            if args[:2] in (["docker", "stop"], ["docker", "rm"]):
                cname = args[-1]
                running.discard(cname)
                return 0, cname, ""
            return 0, "", ""

        pool = container_dispatcher.EphemeralDockerBotPool(
            bot_config.BotWorkerSettings(max_concurrent=1),
            cmd_runner=_fake_runner,
        )
        p1 = {
            "tenant_id": "acme",
            "username": "stu1",
            "session_id": "s1",
            "meeting_url": "https://zoom.us/j/111",
            "questions": [{"question_id": 1, "question": "Q1"}],
        }
        r1 = pool.launch(p1)
        self.assertFalse(r1["already_running"])
        self.assertEqual(pool.active_count(), 1)

        # Same session_id returns already_running
        r1_dup = pool.launch(p1)
        self.assertTrue(r1_dup["already_running"])

        # Second student hits max_concurrent=1 -> HTTP 503
        with self.assertRaises(HTTPException) as ctx:
            pool.launch({**p1, "username": "stu2", "session_id": "s2"})
        self.assertEqual(ctx.exception.status_code, 503)

        # Clean stop empties pool
        stopped = pool.stop("acme", "stu1")
        self.assertTrue(stopped["stopped"])
        self.assertEqual(pool.active_count(), 0)

        # Container runner invokes orchestrator cleanly and calls HTTP cleanup
        cleaned = {"called": False}

        class _StubOrch:
            tenant_id = "acme"
            username = "stu1"
            session_id = "s1"
            provider = "zoom"

            def request_abort(self):
                pass

            async def run(self):
                return SimpleNamespace(session_id="s1", status="completed", answers=[{"q": 1}])

        async def _cleanup():
            cleaned["called"] = True

        with patch.object(container_runner, "build_orchestrator_for_payload", return_value=(_StubOrch(), _cleanup)):
            exit_code = asyncio.run(container_runner.run_container_session(p1))
        self.assertEqual(exit_code, 0)
        self.assertTrue(cleaned["called"])

        # Shared session builder builds orchestrator with sdk_bot_url cleanly
        orch, _ = build_orchestrator_for_payload(
            {**p1, "sdk_bot_url": "http://localhost:7500/meetings/zoom-sdk-bot?token=t1"},
            bot_config.BotWorkerSettings(),
        )
        self.assertIn("/meetings/zoom-sdk-bot?", orch.sdk_bot_url)

    def test_local_backend_bridge_rewrites_to_localhost_and_relays(self) -> None:
        import http.server
        import socketserver
        import threading

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"BRIDGE_OK")

            def log_message(self, fmt, *args):
                pass

        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
        up_port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # Force loopback upstream host via non-literal hostname alias if resolvable, or localhost check:
            async def _exercise():
                payload = {
                    "backend_url": f"http://host.docker.internal:{up_port}",
                    "sdk_bot_url": f"http://host.docker.internal:{up_port}/meetings/zoom-sdk-bot?x=1",
                    "callback_url": f"http://host.docker.internal:{up_port}/cb",
                }
                rewritten, proxy_srv = await container_runner._start_local_backend_bridge(payload)
                try:
                    self.assertIsNotNone(proxy_srv)
                    self.assertTrue(rewritten["sdk_bot_url"].startswith("http://localhost:"))
                    self.assertTrue(rewritten["backend_url"].startswith("http://localhost:"))
                    self.assertTrue(rewritten["callback_url"].startswith("http://localhost:"))
                    self.assertNotIn("host.docker.internal", rewritten["sdk_bot_url"])
                finally:
                    if proxy_srv is not None:
                        proxy_srv.close()
                        await proxy_srv.wait_closed()

            asyncio.run(_exercise())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_50_concurrent_dry_run_load_harness(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(_DOCKER_BOTS_DIR / "load_test_50.py"), "--mode", "dry-run", "--count", "50"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        summary = json.loads(proc.stdout.strip().splitlines()[-1].replace("'", '"').replace("True", "true").replace("False", "false"))
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["count"], 50)
        self.assertEqual(summary["active_peak"], 50)
        self.assertEqual(sum(summary["host_distribution"].values()), 50)


if __name__ == "__main__":
    unittest.main()
