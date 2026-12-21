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
            "bot_control_ws_url": "ws://localhost:7500/ws/bot-control/acme/ankush.patel",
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
        self.assertEqual(
            decoded["bot_control_ws_url"],
            "ws://host.docker.internal:7500/ws/bot-control/acme/ankush.patel",
        )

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
                    "bot_control_ws_url": f"ws://host.docker.internal:{up_port}/ws/bot-control/acme/stu1",
                }
                rewritten, proxy_srv = await container_runner._start_local_backend_bridge(payload)
                try:
                    self.assertIsNotNone(proxy_srv)
                    self.assertTrue(rewritten["sdk_bot_url"].startswith("http://localhost:"))
                    self.assertTrue(rewritten["backend_url"].startswith("http://localhost:"))
                    self.assertTrue(rewritten["callback_url"].startswith("http://localhost:"))
                    self.assertTrue(rewritten["bot_control_ws_url"].startswith("ws://localhost:"))
                    self.assertNotIn("host.docker.internal", rewritten["sdk_bot_url"])
                    self.assertNotIn("host.docker.internal", rewritten["bot_control_ws_url"])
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

    def test_per_tenant_and_global_bot_quota_enforced_in_both_pools(self) -> None:
        from app import main as worker_main

        running = set()

        def _fake_runner(args, timeout_sec=20.0):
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
            bot_config.BotWorkerSettings(max_concurrent=5),
            cmd_runner=_fake_runner,
        )
        base_a = {
            "tenant_id": "acme",
            "meeting_url": "https://zoom.us/j/111",
            "questions": [{"question_id": 1, "question": "Q1"}],
            "max_concurrent": 5,
            "tenant_max_concurrent": 2,
        }
        pool.launch({**base_a, "username": "stu1", "session_id": "s1"})
        pool.launch({**base_a, "username": "stu2", "session_id": "s2"})
        self.assertEqual(pool.active_count(), 2)

        # Same user+session stays idempotent at tenant cap
        dup = pool.launch({**base_a, "username": "stu1", "session_id": "s1"})
        self.assertTrue(dup["already_running"])

        # 3rd student in 'acme' hits tenant_max_concurrent=2 even though global pool has 3 free slots
        with self.assertRaises(HTTPException) as ctx:
            pool.launch({**base_a, "username": "stu3", "session_id": "s3"})
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("Organization bot limit reached", str(ctx.exception.detail))

        # Different tenant 'beta' can still use its own allotted slots cleanly
        r_beta = pool.launch({
            "tenant_id": "beta",
            "username": "bstu1",
            "session_id": "bs1",
            "meeting_url": "https://zoom.us/j/222",
            "questions": [{"question_id": 1, "question": "Q1"}],
            "max_concurrent": 5,
            "tenant_max_concurrent": 3,
        })
        self.assertFalse(r_beta["already_running"])
        self.assertEqual(pool.active_count(), 3)

        # Also verify shared MultiTenantBotPool capacity guard enforces tenant limit before global limit
        fake_sessions = {("acme", "stu1"): object(), ("acme", "stu2"): object()}
        with self.assertRaises(HTTPException) as ctx_local:
            bot_config.enforce_bot_pool_capacity(
                fake_sessions,
                "acme",
                {"max_concurrent": 5, "tenant_max_concurrent": 2},
                bot_config.BotWorkerSettings(max_concurrent=5),
                pool_label="Bot worker pool",
            )
        self.assertEqual(ctx_local.exception.status_code, 503)
        self.assertIn("Organization bot limit reached", str(ctx_local.exception.detail))
        self.assertTrue(hasattr(worker_main, "pool"))

        # Container handles do not trigger local-mode HTTP 404 on /webrtc-signal or /chat
        handle = container_dispatcher.ContainerSessionHandle(
            tenant_id="acme",
            username="stu1",
            session_id="s1",
            container_name="smartbot-acme-stu1-s1",
            container_id="cid_1",
            provider="zoom",
            total_questions=3,
        )
        fake_pool = SimpleNamespace(get=lambda t, u: handle)
        with (
            patch.object(worker_main, "pool", fake_pool),
            patch.object(worker_main, "_expected_secret", return_value="sec123"),
        ):
            sig_res = asyncio.run(
                worker_main.inject_webrtc_signal(
                    "acme", "stu1", {"signal": {"type": "talk-state", "talking": True}}, x_bot_secret="sec123"
                )
            )
            chat_res = asyncio.run(
                worker_main.inject_chat(
                    "acme", "stu1", {"message": "Look at screen"}, x_bot_secret="sec123"
                )
            )
        self.assertEqual(sig_res, {"ok": False, "container_mode": True})
        self.assertEqual(chat_res, {"sent": False, "container_mode": True})


if __name__ == "__main__":
    unittest.main()
