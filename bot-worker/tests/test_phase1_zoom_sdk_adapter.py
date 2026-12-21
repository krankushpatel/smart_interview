"""Phase 1 bot-worker tests: Official Zoom Meeting SDK bridge adapter & anti-bot detection."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import patch

_WORKER_DIR = Path(__file__).resolve().parents[1]
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from app.adapters.zoom_web import ZoomWebAdapter
from app.config import BotWorkerSettings
from app.orchestrator import InterviewOrchestrator, parse_chat_command


class _FakeLocator:
    def __init__(self, visible: bool = False) -> None:
        self._visible = visible

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def is_visible(self, timeout: int = 0) -> bool:
        return self._visible

    async def click(self, timeout: int = 0) -> None:
        return None


class _FakeSdkPage:
    def __init__(
        self,
        *,
        url: str = "http://localhost:7500/meetings/zoom-sdk-bot?session_id=s1",
        body: str = "",
        sdk_state: Optional[Dict[str, Any]] = None,
        incoming_chats: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.url = url
        self.name = ""
        self._body = body
        self.sdk_state = sdk_state
        self.incoming_chats = list(incoming_chats or [])
        self.sent_chats: List[str] = []
        self.admitted_called = False
        self.left_called = False
        self.media_joined_called = False
        self.muted_calls: List[bool] = []
        self.frames = [self]
        self.main_frame = self
        self.mouse = SimpleNamespace(move=self._noop_async)

    async def _noop_async(self, *args, **kwargs):
        return None

    async def evaluate(self, script: str, *args):
        if "__AI_ZOOM_SDK_BRIDGE__" in script:
            if ".getState()" in script:
                return self.sdk_state
            if ".ensureMediaJoined()" in script:
                self.media_joined_called = True
                return True
            if ".sendChat(" in script:
                msg = str(args[0] if args else "")
                self.sent_chats.append(msg)
                return {"ok": True}
            if ".drainIncomingChats()" in script:
                items = list(self.incoming_chats)
                self.incoming_chats.clear()
                return items
            if ".refreshAttendees(" in script:
                return (self.sdk_state or {}).get("attendees") or []
            if ".admitAll()" in script:
                self.admitted_called = True
                return {"ok": True}
            if ".leave()" in script:
                self.left_called = True
                return {"ok": True}
            if ".setMuted(" in script:
                m = bool(args[0]) if args else False
                self.muted_calls.append(m)
                return {"ok": True, "muted": m}
        if "document.body" in script:
            return self._body
        return None

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(False)


class _FakeWorker:
    def __init__(self, page: _FakeSdkPage) -> None:
        self.config = BotWorkerSettings(bot_name="Interviewer")
        self.page = page
        self.opened_urls: List[str] = []

    async def open_url(self, url: str) -> None:
        self.opened_urls.append(url)
        self.page.url = url

    async def is_screen_share_active(self) -> bool:
        return False

    async def wait_for_screen_share(self, timeout_sec: float = 2.0) -> bool:
        return False


class TestPhase1ZoomSdkAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_detects_automated_bots_not_allowed_blocker(self) -> None:
        page = _FakeSdkPage(
            url="https://app.zoom.us/wc/87226432420/join",
            body="Enter Meeting Info\nAutomated bots aren't allowed to join this meeting.\nSign in to join",
            sdk_state=None,
        )
        adapter = ZoomWebAdapter(_FakeWorker(page))
        blocked = await adapter._check_join_blocked()
        self.assertTrue(blocked)
        self.assertEqual(adapter.last_join_error_code, "captcha_blocked")
        self.assertIn("Meeting SDK", adapter.last_join_error)

    async def test_sdk_runner_join_and_blocked_reason(self) -> None:
        # 1) Cross-account Marketplace restriction fails fast with descriptive code
        page_err = _FakeSdkPage(
            sdk_state={
                "sdkReady": True,
                "joined": False,
                "waitingRoom": False,
                "blockedReason": "cross_account_restricted",
                "lastError": {"errorMessage": "External account restricted"},
            }
        )
        worker_err = _FakeWorker(page_err)
        adapter_err = ZoomWebAdapter(worker_err)
        joined_err = await adapter_err.join(
            "http://localhost:7500/meetings/zoom-sdk-bot?tenant_id=acme&username=u1&session_id=s1&token=t1",
            bot_name="Interviewer",
            lobby_timeout_sec=3,
        )
        self.assertFalse(joined_err)
        self.assertEqual(adapter_err.last_join_error_code, "cross_account_restricted")
        self.assertEqual(worker_err.opened_urls[0].startswith("http://localhost:7500/meetings/zoom-sdk-bot?"), True)

        # 2) Clean SDK join transitions smoothly into in_call + ensureMediaJoined
        page_ok = _FakeSdkPage(
            sdk_state={
                "sdkReady": True,
                "joined": True,
                "waitingRoom": False,
                "disconnected": False,
                "hostEnded": False,
                "removed": False,
                "attendees": [{"userId": 1, "userName": "Interviewer"}, {"userId": 2, "userName": "Ankush"}],
            }
        )
        worker_ok = _FakeWorker(page_ok)
        adapter_ok = ZoomWebAdapter(worker_ok)
        with patch.object(adapter_ok, "set_mic_muted", return_value=True), patch.object(
            adapter_ok, "open_chat", return_value=True
        ):
            joined_ok = await adapter_ok.join(
                "http://localhost:7500/meetings/zoom-sdk-bot?tenant_id=acme&username=u1&session_id=s1&token=t1",
                bot_name="Interviewer",
                lobby_timeout_sec=3,
            )
        self.assertTrue(joined_ok)
        self.assertTrue(page_ok.media_joined_called)
        self.assertTrue(await adapter_ok.is_in_call())

    async def test_sdk_runner_clicks_preview_join_button_when_visible(self) -> None:
        state_holder = {
            "sdkReady": True,
            "joined": False,
            "waitingRoom": False,
            "disconnected": False,
            "hostEnded": False,
            "removed": False,
            "attendees": [],
        }
        clicks: List[str] = []

        class _PreviewBtnLocator(_FakeLocator):
            def __init__(self, sel: str) -> None:
                super().__init__(visible=(sel == "button.preview-join-button"))
                self._sel = sel

            async def is_enabled(self, timeout: int = 0) -> bool:
                return self._visible

            async def click(self, timeout: int = 0) -> None:
                clicks.append(self._sel)
                state_holder["joined"] = True
                state_holder["attendees"] = [{"userId": 1, "userName": "Interviewer"}]

        class _PreviewSdkPage(_FakeSdkPage):
            def locator(self, selector: str) -> _FakeLocator:
                return _PreviewBtnLocator(selector)

        page_prev = _PreviewSdkPage(sdk_state=state_holder)
        adapter = ZoomWebAdapter(_FakeWorker(page_prev))
        with (
            patch.object(adapter, "set_mic_muted", return_value=True),
            patch.object(adapter, "open_chat", return_value=True),
        ):
            ok = await adapter.join(
                "http://localhost:7500/meetings/zoom-sdk-bot?tenant_id=acme&username=u1&session_id=s1&token=t1",
                bot_name="Interviewer",
                lobby_timeout_sec=5,
            )
        self.assertTrue(ok)
        self.assertEqual(clicks, ["button.preview-join-button"])
        self.assertTrue(page_prev.media_joined_called)

    async def test_sdk_bridge_chat_attendees_admit_and_leave(self) -> None:
        page = _FakeSdkPage(
            sdk_state={
                "sdkReady": True,
                "joined": True,
                "waitingRoom": False,
                "disconnected": False,
                "hostEnded": False,
                "removed": False,
                "attendees": [{"userId": 1, "userName": "Interviewer"}, {"userId": 2, "userName": "Ankush"}],
            },
            incoming_chats=[
                {"id": "m1", "sender": "Interviewer", "text": "Question 1: Explain Docker"},
                {"id": "m2", "sender": "Ankush", "text": "/submit"},
                {"id": "m2", "sender": "Ankush", "text": "/submit"},
            ],
        )
        adapter = ZoomWebAdapter(_FakeWorker(page))
        adapter.bot_name = "Interviewer"

        self.assertTrue(await adapter.send_chat("Question 1: Explain Docker"))
        self.assertEqual(page.sent_chats, ["Question 1: Explain Docker"])

        msgs = await adapter.read_new_messages()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].sender, "Ankush")
        self.assertEqual(msgs[0].text, "/submit")

        self.assertEqual(await adapter.get_participant_count(), 2)
        self.assertFalse(await adapter.has_everyone_else_left())
        self.assertTrue(await adapter.admit_waiting_participants())
        self.assertTrue(page.admitted_called)

        page.sdk_state["hostEnded"] = True
        self.assertTrue(await adapter.has_everyone_else_left())
        self.assertFalse(await adapter.is_in_call())

        await adapter.leave()
        self.assertTrue(page.left_called)

    async def test_orchestrator_uses_sdk_bot_url_when_present(self) -> None:
        joined_urls: List[str] = []

        class _StubAdapter:
            last_join_error = ""
            last_join_error_code = ""

            def set_abort_check(self, cb):
                pass

            async def join(self, url, bot_name=None, lobby_timeout_sec=180):
                joined_urls.append(url)
                return False

            async def leave(self):
                pass

        class _StubWorker:
            async def start(self):
                pass

            async def show_welcome(self, *args, **kwargs):
                pass

            async def stop_live_pcm_stream(self):
                pass

            async def stop(self):
                pass

        orch = InterviewOrchestrator(
            tenant_id="acme",
            username="stu1",
            session_id="sess-1",
            candidate_name="Stu One",
            meeting_url="https://zoom.us/j/87226432420?pwd=abc",
            sdk_bot_url="http://localhost:7500/meetings/zoom-sdk-bot?tenant_id=acme&username=stu1&session_id=sess-1&token=t1",
            provider="zoom",
            questions=[{"question_id": 1, "question": "Q1", "category": "Tech"}],
            config=BotWorkerSettings(),
        )
        orch.worker = _StubWorker()  # type: ignore[assignment]
        with patch("app.orchestrator.create_adapter_for_url", return_value=_StubAdapter()):
            await orch.run()

        self.assertEqual(
            joined_urls,
            ["http://localhost:7500/meetings/zoom-sdk-bot?tenant_id=acme&username=stu1&session_id=sess-1&token=t1"],
        )

    async def test_zoom_sdk_mic_mute_intercom_pcm_and_skip_submit_commands(self) -> None:
        # 1. parse_chat_command handles direct commands & @mentions without false-positives on normal answers
        self.assertEqual(parse_chat_command("/skip"), "/skip")
        self.assertEqual(parse_chat_command("Skip!"), "/skip")
        self.assertEqual(parse_chat_command("@AI Interviewer /skip"), "/skip")
        self.assertEqual(parse_chat_command("/submit"), "/submit")
        self.assertEqual(parse_chat_command("/next please"), "/submit")
        self.assertEqual(parse_chat_command(" @bot /submit "), "/submit")
        self.assertEqual(parse_chat_command("/end"), "/end")
        self.assertIsNone(parse_chat_command("I usually skip unnecessary work and submit quality code"))

        # 2. ZoomWebAdapter.set_mic_muted invokes __AI_ZOOM_SDK_BRIDGE__.setMuted cleanly
        page = _FakeSdkPage(
            sdk_state={
                "sdkReady": True,
                "joined": True,
                "attendees": [{"userId": 1, "userName": "Interviewer"}, {"userId": 2, "userName": "Ningamma"}],
            }
        )
        adapter = ZoomWebAdapter(_FakeWorker(page))
        self.assertTrue(await adapter.set_mic_muted(False))
        self.assertTrue(await adapter.set_mic_muted(True))
        self.assertEqual(page.muted_calls, [False, True])

        # 3. Immediate /skip and /submit during question (< 1.2s elapsed) are honored and not dropped
        async def _noop(*a, **kw):
            return {"msSinceSpeech": 0}

        orch = InterviewOrchestrator(
            tenant_id="12345",
            username="Ningamma",
            session_id="sess-cmd",
            candidate_name="Ningamma",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "Q1", "time_limit_sec": 60}],
            config=BotWorkerSettings(),
        )
        orch.adapter = adapter
        orch.worker.get_audio_status = _noop  # type: ignore[assignment]
        orch.worker.start_live_pcm_stream = _noop  # type: ignore[assignment]
        orch._check_face_presence = _noop  # type: ignore[assignment]
        orch._check_identity = _noop  # type: ignore[assignment]

        page.incoming_chats.append({"id": "c1", "sender": "Ningamma", "text": "/skip"})
        import time as _time
        out_skip = await orch._wait_question_outcome(0, orch.questions[0], _time.time())
        self.assertEqual(out_skip, "skipped")

        page.incoming_chats.append({"id": "c2", "sender": "Ningamma", "text": "/submit"})
        out_submit = await orch._wait_question_outcome(0, orch.questions[0], _time.time())
        self.assertEqual(out_submit, "submitted")

        # 4. Admin talk-state unmutes Zoom mic & allows incoming Admin PCM; talk-state=False mutes & stops PCM
        pushed_pcm: List[str] = []
        intercom_flags: List[bool] = []
        webrtc_sigs: List[Dict[str, Any]] = []

        async def _rec_sig(sig):
            webrtc_sigs.append(sig)
            return {"ok": True}

        async def _rec_pcm(b64, sample_rate=16000):
            pushed_pcm.append(b64)
            return True

        async def _rec_ic_flag(flag):
            intercom_flags.append(flag)

        orch.worker.handle_webrtc_signal = _rec_sig  # type: ignore[assignment]
        orch.worker.push_admin_talk_pcm = _rec_pcm  # type: ignore[assignment]
        orch.worker.set_intercom_pcm_enabled = _rec_ic_flag  # type: ignore[assignment]

        await orch.set_intercom_listeners_active(True)
        self.assertEqual(intercom_flags, [True])

        # Ignored when admin not talking
        self.assertFalse(await orch.handle_admin_intercom_pcm(b"\x01\x02"))
        await orch.handle_admin_webrtc_signal({"type": "talk-state", "talking": True})
        self.assertTrue(await orch.handle_admin_intercom_pcm(b"\x03\x04"))
        await orch.handle_admin_webrtc_signal({"type": "talk-state", "talking": False})
        self.assertFalse(await orch.handle_admin_intercom_pcm(b"\x05\x06"))
        self.assertEqual(len(pushed_pcm), 1)
        self.assertEqual(page.muted_calls[-2:], [False, True])

    async def test_zoom_sdk_set_mic_muted_timeout_and_false_fallback_to_dom(self) -> None:
        import asyncio

        class _HangingMutePage(_FakeSdkPage):
            def __init__(self, *, hang: bool = False) -> None:
                super().__init__(
                    sdk_state={
                        "sdkReady": True,
                        "joined": True,
                        "attendees": [{"userId": 1, "userName": "Interviewer"}],
                    }
                )
                self._hang = hang

            async def evaluate(self, script: str, *args):
                if ".setMuted(" in script:
                    if self._hang:
                        await asyncio.sleep(10)
                    return {"ok": False, "error": "sdk_mute_rejected"}
                return await super().evaluate(script, *args)

        from app.adapters.base import BasePlatformAdapter

        async def _fake_super_mute(self_adapter, muted: bool) -> bool:
            return True

        # 1. SDK returns { ok: false } -> falls back cleanly to DOM mute toggle
        adapter_rej = ZoomWebAdapter(_FakeWorker(_HangingMutePage(hang=False)))
        with patch.object(BasePlatformAdapter, "set_mic_muted", _fake_super_mute):
            self.assertTrue(await adapter_rej.set_mic_muted(True))

        # 2. SDK evaluate hangs -> wait_for timeout aborts cleanly & falls back to DOM toggle
        adapter_hang = ZoomWebAdapter(_FakeWorker(_HangingMutePage(hang=True)))
        real_wait_for = asyncio.wait_for

        async def _fast_wait_for(coro, timeout=None):
            return await real_wait_for(coro, timeout=0.05 if (timeout and timeout >= 3.0) else timeout)

        with (
            patch("app.adapters.zoom_web.asyncio.wait_for", side_effect=_fast_wait_for),
            patch.object(BasePlatformAdapter, "set_mic_muted", _fake_super_mute),
        ):
            self.assertTrue(await adapter_hang.set_mic_muted(True))

    async def test_termination_stops_screen_share_and_leaves_before_slow_cleanup(self) -> None:
        import asyncio
        import tempfile

        order: List[str] = []

        class _TermAdapter:
            last_join_error = ""
            last_join_error_code = ""

            def set_abort_check(self, cb): pass
            async def join(self, url, bot_name=None, lobby_timeout_sec=180): return True
            async def start_screen_share(self): return True
            async def set_camera_enabled(self, v): pass
            async def open_chat(self): pass
            async def is_in_call(self): return True
            async def has_everyone_else_left(self): return False
            async def get_participant_count(self): return 2
            async def read_new_messages(self): return []
            async def admit_waiting_participants(self): return False
            async def send_chat(self, txt): order.append("chat")
            async def set_mic_muted(self, muted): return True
            async def leave(self): order.append("leave")

        with tempfile.TemporaryDirectory() as tmp:
            cfg = BotWorkerSettings(
                audio_dir=Path(tmp) / "aud",
                uploads_dir=Path(tmp) / "upl",
                join_jitter_min_sec=0.0,
                join_jitter_max_sec=0.0,
                ready_buffer_sec=0.0,
                candidate_wait_timeout_sec=5,
                record_camera=True,
                record_screen=True,
            )

            async def _on_pcm(b64, sr, snap):
                return {"alerts": [{"event": "multiple_speakers_detected"}], "should_terminate": True}

            emitted: List[Dict[str, Any]] = []
            async def _on_event(ev):
                emitted.append(ev)

            orch = InterviewOrchestrator(
                tenant_id="12345",
                username="ninga",
                session_id="sess-term",
                candidate_name="Ningamma",
                meeting_url="https://zoom.us/j/123",
                provider="zoom",
                questions=[{"question_id": 1, "question": "Q1", "time_limit_sec": 30}],
                config=cfg,
                on_event_cb=_on_event,
                on_audio_pcm_cb=_on_pcm,
            )
            adapter = _TermAdapter()
            orch.adapter = adapter  # type: ignore[assignment]

            async def _noop(*a, **kw): return None
            async def _ok_dict(*a, **kw): return {"ok": True}
            async def _stop_scr_share():
                order.append("stop_screen_share")
                return 1
            async def _stop_vid(*a, **kw):
                order.append("stop_video_rec")
                return {}
            async def _stop_scr_rec(*a, **kw):
                order.append("stop_screen_rec")
                return {}

            orch.worker.start = _noop  # type: ignore[assignment]
            orch.worker.stop = _noop  # type: ignore[assignment]
            orch.worker.show_welcome = _noop  # type: ignore[assignment]
            orch.worker.show_question = _noop  # type: ignore[assignment]
            orch.worker.start_screencast_stream = _noop  # type: ignore[assignment]
            orch.worker.stop_screencast_stream = _noop  # type: ignore[assignment]
            orch.worker.stop_screen_share = _stop_scr_share  # type: ignore[assignment]
            orch.worker.start_live_pcm_stream = _ok_dict  # type: ignore[assignment]
            orch.worker.stop_live_pcm_stream = _noop  # type: ignore[assignment]
            orch.worker.start_audio_segment = _ok_dict  # type: ignore[assignment]
            orch.worker.stop_audio_segment = _ok_dict  # type: ignore[assignment]
            orch.worker.start_candidate_video_recording = _noop  # type: ignore[assignment]
            orch.worker.stop_candidate_video_recording = _stop_vid  # type: ignore[assignment]
            orch.worker.start_screen_recording = _noop  # type: ignore[assignment]
            orch.worker.stop_screen_recording = _stop_scr_rec  # type: ignore[assignment]
            async def _is_share_active(): return True
            async def _audio_status(): return {"msSinceSpeech": 0}
            async def _latest_snap(): return None
            orch.worker.is_screen_share_active = _is_share_active  # type: ignore[assignment]
            orch.worker.get_audio_status = _audio_status  # type: ignore[assignment]
            orch.worker.get_latest_snapshot = _latest_snap  # type: ignore[assignment]
            orch.worker.pop_identity_events = lambda: []  # type: ignore[assignment]

            # 1. Simulate voice proctoring termination mid-question -> stops share + leaves BEFORE run() finishes recordings
            orch.status = "in_progress"
            await orch._on_candidate_audio_pcm("AAAA", 16000)
            self.assertTrue(orch._abort_requested)
            self.assertEqual(order, ["chat", "chat", "stop_screen_share", "leave"])

            # 2. Simulate Admin force abort during run() loop -> stops screen share & leaves BEFORE stop_video_rec / stop_screen_rec
            order.clear()
            orch._abort_requested = False
            orch._left_meeting = False

            async def _abort_during_question(*a, **kw):
                orch.request_abort()
                return "ended"

            async def _wait_true(*a, **kw):
                return True

            with (
                patch("app.orchestrator.create_adapter_for_url", return_value=adapter),
                patch.object(orch, "_wait_for_candidate", side_effect=_wait_true),
                patch.object(orch, "_wait_question_outcome", side_effect=_abort_during_question),
            ):
                res = await orch.run()
            self.assertEqual(res.status, "aborted")
            self.assertIn("stop_screen_share", order)
            self.assertIn("leave", order)
            self.assertLess(order.index("leave"), order.index("stop_video_rec"))
            self.assertLess(order.index("leave"), order.index("stop_screen_rec"))

    async def test_talk_state_retries_zoom_unmute_when_rate_limited(self) -> None:
        import asyncio

        mute_calls: List[bool] = []

        class _RateLimitedAdapter:
            async def set_mic_muted(self, muted: bool) -> bool:
                mute_calls.append(muted)
                # First unmute hits Zoom 1s rate limit -> False; second succeeds -> True
                return len(mute_calls) >= 2

        orch = InterviewOrchestrator(
            tenant_id="12345",
            username="ninga",
            session_id="sess-mic",
            candidate_name="Ningamma",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "Q1"}],
            config=BotWorkerSettings(),
        )
        orch.adapter = _RateLimitedAdapter()  # type: ignore[assignment]
        async def _webrtc_ok(sig):
            return {"ok": True}

        orch.worker.handle_webrtc_signal = _webrtc_ok  # type: ignore[assignment]

        real_sleep = asyncio.sleep

        async def _fast_sleep(delay: float, result=None):
            return await real_sleep(0 if delay >= 0.5 else delay, result=result)

        with patch("app.orchestrator.asyncio.sleep", side_effect=_fast_sleep):
            await orch.handle_admin_webrtc_signal({"type": "talk-state", "talking": True})
            await real_sleep(0.02)

        self.assertEqual(mute_calls, [False, False])

    async def test_audio_proctor_paused_during_admin_talk_and_grace_window(self) -> None:
        import time

        forwarded: List[str] = []

        async def _on_pcm(b64, sr, snap):
            forwarded.append(b64)
            return {"alerts": [], "should_terminate": False}

        async def _webrtc_ok(sig):
            return {"ok": True}

        async def _no_snap():
            return None

        orch = InterviewOrchestrator(
            tenant_id="12345",
            username="ninga",
            session_id="sess-echo",
            candidate_name="Ningamma",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "Q1"}],
            config=BotWorkerSettings(),
            on_audio_pcm_cb=_on_pcm,
        )
        orch.status = "in_progress"
        orch.worker.handle_webrtc_signal = _webrtc_ok  # type: ignore[assignment]
        orch.worker.get_latest_snapshot = _no_snap  # type: ignore[assignment]

        # Normal speech forwards cleanly
        await orch._on_candidate_audio_pcm("C1", 16000)
        self.assertEqual(forwarded, ["C1"])

        # While Admin is talking -> suppressed
        await orch.handle_admin_webrtc_signal({"type": "talk-state", "talking": True})
        await orch._on_candidate_audio_pcm("ADMIN_ECHO", 16000)
        self.assertEqual(forwarded, ["C1"])

        # Immediately after Admin stops talking -> still suppressed during 2.5s trailing echo guard
        await orch.handle_admin_webrtc_signal({"type": "talk-state", "talking": False})
        await orch._on_candidate_audio_pcm("TRAIL_ECHO", 16000)
        self.assertEqual(forwarded, ["C1"])

        # Once trailing grace expires -> resumes normal forwarding
        orch._admin_talking_until = time.monotonic() - 0.1
        await orch._on_candidate_audio_pcm("C2", 16000)
        self.assertEqual(forwarded, ["C1", "C2"])


if __name__ == "__main__":
    unittest.main()
