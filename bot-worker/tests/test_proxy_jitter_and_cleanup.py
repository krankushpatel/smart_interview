"""Tests for Playwright per-bot sticky proxy routing, WebRTC IP guard, jitter, and profile cleanup."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_WORKER_DIR = Path(__file__).resolve().parents[1]
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from app.browser_worker import BrowserWorker, build_sticky_proxy_config, resolve_and_log_outbound_ip
from app.config import BotWorkerSettings
from app.orchestrator import InterviewOrchestrator


class TestProxyJitterAndCleanup(unittest.TestCase):
    def test_sticky_proxy_config_fallback_and_webrtc_flag(self) -> None:
        direct_cfg = BotWorkerSettings(
            proxy_enabled=False,
            proxy_gateway_url="http://gw.proxy.local:22225",
            proxy_username="cust",
            proxy_password="pw",
        )
        self.assertIsNone(build_sticky_proxy_config(direct_cfg, "sess_123"))
        direct_args = BrowserWorker(direct_cfg, session_id="sess_123")._build_launch_args()
        self.assertNotIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", direct_args)

        proxy_cfg = BotWorkerSettings(
            proxy_enabled=True,
            proxy_gateway_url="http://gw.proxy.local:22225",
            proxy_username="acme_res",
            proxy_password="secret",
            proxy_session_ttl_minutes=45,
        )
        built = build_sticky_proxy_config(proxy_cfg, "sess_99", short_uuid="abcd1234")
        self.assertIsNotNone(built)
        self.assertEqual(built["server"], "http://gw.proxy.local:22225")
        self.assertEqual(built["username"], "acme_res-session-exam_sess_99_abcd1234")
        self.assertEqual(built["password"], "secret")
        self.assertIn("localhost", built["bypass"])

        bw = BrowserWorker(proxy_cfg, session_id="sess_99")
        args = bw._build_launch_args()
        self.assertIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", args)
        self.assertIn("--use-fake-ui-for-media-stream", args)

    def test_persistent_profile_proxy_and_guaranteed_temp_cleanup_on_close_error(self) -> None:
        cfg = BotWorkerSettings(
            headless=True,
            proxy_enabled=True,
            proxy_gateway_url="http://gw.proxy.local:22225",
            proxy_username="acme_res",
            proxy_password="pw",
        )
        worker = BrowserWorker(cfg, tenant_id="acme", username="stu1", session_id="sess_clean_1")
        captured_calls = []

        class _FakePage:
            async def close(self):
                pass

        class _FakeContext:
            def __init__(self):
                self.pages = [_FakePage()]

            async def add_init_script(self, script):
                pass

            async def route(self, pattern, handler):
                pass

            async def expose_function(self, name, fn):
                pass

            async def add_cookies(self, cookies):
                pass

            async def new_page(self):
                p = _FakePage()
                self.pages.append(p)
                return p

            async def close(self):
                raise RuntimeError("simulated browser crash on close")

        class _FakeChromium:
            async def launch_persistent_context(self, **kwargs):
                captured_calls.append(kwargs)
                return _FakeContext()

        class _FakePlaywright:
            def __init__(self):
                self.chromium = _FakeChromium()

            async def stop(self):
                pass

        class _FakeAsyncPWManager:
            async def start(self):
                return _FakePlaywright()

        with patch("app.browser_worker.async_playwright", return_value=_FakeAsyncPWManager()):
            asyncio.run(worker.start())

        self.assertEqual(len(captured_calls), 1)
        temp_dir = Path(captured_calls[0]["user_data_dir"])
        self.assertTrue(temp_dir.exists())
        self.assertIn("proxy", captured_calls[0])
        self.assertIn("-session-exam_sess_clean_1_", captured_calls[0]["proxy"]["username"])
        self.assertIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", captured_calls[0]["args"])

        # Stop must remove temporary profile even when context.close raises!
        asyncio.run(worker.stop())
        self.assertFalse(temp_dir.exists())

    def test_outbound_ip_logged_with_interview_id(self) -> None:
        proxy_cfg = {
            "server": "http://gw.proxy.local:22225",
            "username": "u-session-exam_iv77_abcd1234",
            "password": "secret",
        }
        seen_proxies = []

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                seen_proxies.append(kwargs.get("proxy"))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url):
                return SimpleNamespace(status_code=200, content=b"x", json=lambda: {"ip": "203.0.113.42"})

        with patch("app.browser_worker.httpx.AsyncClient", _FakeClient):
            with self.assertLogs("bot_worker.browser_worker", level="INFO") as cm:
                ip = asyncio.run(resolve_and_log_outbound_ip("iv77", proxy_cfg, ttl_minutes=45))

        self.assertEqual(ip, "203.0.113.42")
        self.assertIn("u-session-exam_iv77_abcd1234:secret@gw.proxy.local:22225", str(seen_proxies[0]))
        joined = "\n".join(cm.output)
        self.assertIn("iv77", joined)
        self.assertIn("203.0.113.42", joined)

    def test_join_jitter_and_37m_graceful_end(self) -> None:
        cfg = BotWorkerSettings(
            join_jitter_min_sec=2.0,
            join_jitter_max_sec=12.0,
            zoom_session_warn_minutes=1,
            zoom_session_hard_end_minutes=2,
            record_camera=False,
            record_screen=False,
        )
        orch = InterviewOrchestrator(
            tenant_id="acme",
            username="stu1",
            session_id="sess_j1",
            candidate_name="Stu One",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "Explain Python GIL."}],
            config=cfg,
        )
        sleeps = []

        async def _fake_sleep(sec):
            sleeps.append(sec)

        with (
            patch("app.orchestrator.random.uniform", return_value=2.75),
            patch("app.orchestrator.asyncio.sleep", side_effect=_fake_sleep),
        ):
            # Advance monotonic clock during loop so _apply_join_jitter exits on mocked sleep
            t_vals = iter([100.0, 100.0, 101.0, 103.0])
            with patch("app.orchestrator.time.monotonic", side_effect=lambda: next(t_vals, 103.0)):
                delay = asyncio.run(orch._apply_join_jitter())
        self.assertAlmostEqual(delay, 2.75)

        # Verify 34m/37m orchestrator threshold triggers warning chat + graceful 'ended' (preserving answer!)
        chats = []

        class _StubAdapter:
            async def send_chat(self, txt):
                chats.append(txt)
                return True

            async def read_new_messages(self):
                return []

            async def is_in_call(self):
                return True

            async def has_everyone_else_left(self):
                return False

            async def get_participant_count(self):
                return 2

        orch.adapter = _StubAdapter()  # type: ignore[assignment]

        async def _noop(*a, **kw):
            return {"msSinceSpeech": 0}

        orch.worker.get_audio_status = _noop  # type: ignore[assignment]
        orch.worker.start_live_pcm_stream = _noop  # type: ignore[assignment]
        orch._check_face_presence = _noop  # type: ignore[assignment]
        orch._check_identity = _noop  # type: ignore[assignment]

        # Simulate elapsed session time crossing warn (60s in cfg override) then hard end (120s in cfg override)
        orch._session_mono_start = 1000.0
        # First poll at t=1065s -> triggers 3-minute remaining chat; second poll at t=1125s -> returns "ended"
        times_wall = iter([10.0, 10.0, 10.0, 11.0])
        times_mono = iter([1065.0, 1125.0])
        with (
            patch("app.orchestrator.time.time", side_effect=lambda: next(times_wall, 11.0)),
            patch("app.orchestrator.time.monotonic", side_effect=lambda: next(times_mono, 1125.0)),
            patch("app.orchestrator.asyncio.sleep", return_value=None),
        ):
            outcome = asyncio.run(orch._wait_question_outcome(0, orch.questions[0], 10.0))

        self.assertEqual(outcome, "ended")
        self.assertTrue(any("3 minutes remaining" in c for c in chats))


if __name__ == "__main__":
    unittest.main()
