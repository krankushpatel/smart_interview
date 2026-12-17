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
from app.orchestrator import InterviewOrchestrator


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


if __name__ == "__main__":
    unittest.main()
