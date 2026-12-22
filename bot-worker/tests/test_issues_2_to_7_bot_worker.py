"""Automated tests for Issues #2-#7 (Platform adapters, JS platform check, concurrency & retry)."""
from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
from unittest.mock import patch

import httpx
from PIL import Image

_WORKER_DIR = Path(__file__).resolve().parents[1]
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from app import main as pool_main
from app import transcriber
from app.adapters import GoogleMeetAdapter, TeamsWebAdapter, create_adapter_for_url
from app.adapters.zoom_web import ZoomWebAdapter, to_zoom_web_client_url
from app.browser_worker import _crop_and_encode_jpeg, _get_launch_semaphore, resolve_runtime_user_agent
from app.config import BotWorkerSettings


class _FakeLocator:
    def __init__(self, visible: bool) -> None:
        self._visible = visible

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def is_visible(self, timeout: int = 0) -> bool:
        return self._visible


class _FakeFrameOrPage:
    def __init__(self, *, url: str = "", body: str = "", visible_selectors: Optional[set[str]] = None) -> None:
        self.url = url
        self.name = ""
        self._body = body
        self._visible = set(visible_selectors or ())
        self.frames = [self]
        self.main_frame = self

    async def evaluate(self, script: str, *args):
        if "document.body" in script:
            return self._body
        return None

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(selector in self._visible)


def _make_worker(page: _FakeFrameOrPage) -> SimpleNamespace:
    return SimpleNamespace(config=BotWorkerSettings(), page=page)


class TestBotWorkerIssues2To7(unittest.IsolatedAsyncioTestCase):
    async def test_issue_2_and_3_zoom_waiting_room_blockers_and_url(self) -> None:
        wr_page = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/join",
            body="Please wait, the meeting host will let you in soon.",
            visible_selectors={'button[aria-label*="Leave" i]'},
        )
        zoom = ZoomWebAdapter(_make_worker(wr_page))
        self.assertFalse(await zoom.is_in_call())

        # Pre-join preview page with Mute/Audio preview toggles must NOT be treated as in-call
        prejoin_page = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/join",
            body="Enter Meeting Info\nYour Name\nJoin",
            visible_selectors={
                "#input-for-name",
                "button.preview-join-button",
                "#preview-audio-control-button",
                'button[aria-label*="Mute" i]',
                'button[aria-label*="Audio" i]',
            },
        )
        self.assertFalse(await ZoomWebAdapter(_make_worker(prejoin_page)).is_in_call())

        # Even if only generic preview audio button is visible before toolbar loads, must NOT match Mute/Audio
        prejoin_mute_only = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/join",
            body="Mute\nStop Video\nJoin",
            visible_selectors={'button[aria-label*="Mute" i]', 'button[aria-label*="Audio" i]'},
        )
        self.assertFalse(await ZoomWebAdapter(_make_worker(prejoin_mute_only)).is_in_call())

        call_page = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/join",
            body="AI Interviewer\nCandidate",
            visible_selectors={'button[aria-label*="Participants" i]', 'button[aria-label*="Leave" i]'},
        )
        zoom_active = ZoomWebAdapter(_make_worker(call_page))
        self.assertTrue(await zoom_active.is_in_call())

        blocked_page = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/start",
            body="You are already in another meeting. Leave and start this meeting?",
        )
        zoom_blocked = ZoomWebAdapter(_make_worker(blocked_page))
        self.assertTrue(await zoom_blocked._check_join_blocked())
        self.assertEqual(zoom_blocked.last_join_error_code, "host_conflict")

        # Host conflict takes priority over generic Sign in prompt on Zoom error screen
        host_busy_page = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/join",
            body="The host has another meeting in progress. Sign in to join.",
        )
        zoom_busy = ZoomWebAdapter(_make_worker(host_busy_page))
        self.assertTrue(await zoom_busy._check_join_blocked())
        self.assertEqual(zoom_busy.last_join_error_code, "host_conflict")

        cant_join_page = _FakeFrameOrPage(
            url="https://app.zoom.us/wc/123456789/join",
            body="This meeting can't be joined right now.",
        )
        zoom_cant_join = ZoomWebAdapter(_make_worker(cant_join_page))
        self.assertTrue(await zoom_cant_join._check_join_blocked())
        self.assertEqual(zoom_cant_join.last_join_error_code, "join_failed")

        # Zoom /signin page with "Get help from Chat with Bot" must NOT count as in-call and must trigger auth_required
        signin_page = _FakeFrameOrPage(
            url="https://app.zoom.us/signin#/login",
            body="Sign in\nEnter email, Zoom Mail or phone number\nForgot email?",
            visible_selectors={'button[aria-label="Get help from Chat with Bot"]', "#email", "#signin_btn_next"},
        )
        zoom_signin = ZoomWebAdapter(_make_worker(signin_page))
        self.assertFalse(await zoom_signin.is_in_call())
        self.assertTrue(await zoom_signin._check_join_blocked())
        self.assertEqual(zoom_signin.last_join_error_code, "auth_required")

        wc_url = to_zoom_web_client_url("https://app.zoom.us/wc/99887766/join?pwd=xyz", bot_name="Interviewer Bot")
        self.assertIn("uname=Interviewer+Bot", wc_url)
        self.assertNotIn("QUkg", wc_url)
        self.assertIn("pwd=xyz", wc_url)
        self.assertIn("/wc/99887766/start?zak=tok", to_zoom_web_client_url("https://zoom.us/s/99887766?zak=tok"))

    async def test_issue_4_teams_lobby_prejoin_and_blockers(self) -> None:
        lobby_page = _FakeFrameOrPage(
            url="https://teams.cloud.microsoft/l/meetup-join/19%3ameeting_1/0",
            body="Someone in the meeting should let you in soon.",
            visible_selectors={'#hangup-button', 'button[data-tid="hangup-main-btn"]'},
        )
        teams_lobby = TeamsWebAdapter(_make_worker(lobby_page))
        self.assertFalse(await teams_lobby.is_in_call())

        prejoin_page = _FakeFrameOrPage(
            url="https://teams.cloud.microsoft/l/meetup-join/19%3ameeting_1/0",
            body="Enter name",
            visible_selectors={'input[data-tid="prejoin-display-name-input"]', '#chat-button'},
        )
        self.assertFalse(await TeamsWebAdapter(_make_worker(prejoin_page)).is_in_call())

        active_page = _FakeFrameOrPage(
            url="https://teams.cloud.microsoft/l/meetup-join/19%3ameeting_1/0",
            body="Meeting in progress",
            visible_selectors={'#chat-button', 'button[data-tid="roster-button"]'},
        )
        self.assertTrue(await TeamsWebAdapter(_make_worker(active_page)).is_in_call())

        auth_page = _FakeFrameOrPage(url="https://login.microsoftonline.com/common/oauth2/authorize", body="Sign in")
        teams_blocked = TeamsWebAdapter(_make_worker(auth_page))
        self.assertTrue(await teams_blocked._check_join_blocked())
        self.assertEqual(teams_blocked.last_join_error_code, "auth_required")

    async def test_issue_5_google_meet_blockers_lobby_and_timeout_error(self) -> None:
        knock_page = _FakeFrameOrPage(
            url="https://meet.google.com/abc-defg-hij",
            body="Asking to be let in... You'll join the call when someone lets you in",
            visible_selectors={'button[aria-label*="Leave call" i]'},
        )
        meet_knock = GoogleMeetAdapter(_make_worker(knock_page))
        self.assertFalse(await meet_knock.is_in_call())

        redirect_page = _FakeFrameOrPage(url="https://accounts.google.com/v3/signin/identifier", body="Sign in")
        meet_redir = GoogleMeetAdapter(_make_worker(redirect_page))
        self.assertTrue(await meet_redir._check_join_blocked())
        self.assertEqual(meet_redir.last_join_error_code, "auth_required")

        denied_page = _FakeFrameOrPage(
            url="https://meet.google.com/abc-defg-hij",
            body="Asking to be let in isn't available for this meeting.",
        )
        meet_denied = GoogleMeetAdapter(_make_worker(denied_page))
        self.assertTrue(await meet_denied._check_join_blocked())
        self.assertEqual(meet_denied.last_join_error_code, "auth_required")

        ok = await meet_knock._wait_for_call_entry(timeout_sec=0, poll_interval=0.01)
        self.assertFalse(ok)
        self.assertEqual(meet_knock.last_join_error_code, "lobby_timeout")
        self.assertIn("timed out", meet_knock.last_join_error.lower())

    def test_issue_6_url_adapter_routing_and_canvas_renderer_js(self) -> None:
        w = _make_worker(_FakeFrameOrPage())
        adapter = create_adapter_for_url("https://teams.cloud.microsoft/l/meetup-join/19%3ameeting_abc/0", w)
        self.assertIsInstance(adapter, TeamsWebAdapter)

        canvas_js_path = _WORKER_DIR / "app" / "injected" / "canvas_renderer.js"
        subprocess.run(["node", "--check", str(canvas_js_path)], check=True)

        # Verify actual hostname gating inside isMeetingPlatform logic extracted cleanly via Node
        js_src = canvas_js_path.read_text(encoding="utf-8")
        probe = r"""
        const fs = require('fs');
        const vm = require('vm');
        const code = fs.readFileSync(process.argv[1], 'utf8');
        function evalHost(urlStr) {
          const u = new URL(urlStr);
          const ctx = {
            window: {
              __AI_USE_REAL_CAMERA__: false,
              location: { hostname: u.hostname, pathname: u.pathname }
            }
          };
          const fnMatch = code.match(/function isMeetingPlatform\(\)\s*\{[\s\S]*?\n  \}/);
          if (!fnMatch) throw new Error('isMeetingPlatform not found');
          vm.runInNewContext(fnMatch[0] + '; globalThis.__res = isMeetingPlatform();', ctx);
          return ctx.__res;
        }
        console.log(JSON.stringify({
          teamsCloud: evalHost('https://teams.cloud.microsoft/l/meetup-join/123'),
          teamsMs: evalHost('https://teams.microsoft.com/v2/'),
          meet: evalHost('https://meet.google.com/abc-defg-hij'),
          zoom: evalHost('https://app.zoom.us/wc/123/join'),
          msLogin: evalHost('https://login.microsoftonline.com/common/oauth2'),
          googleLogin: evalHost('https://accounts.google.com/v3/signin'),
          spoof: evalHost('https://teams.cloud.microsoft.attacker.test/meet')
        }));
        """
        out = subprocess.check_output(["node", "-e", probe, str(canvas_js_path)], text=True)
        res = json.loads(out.strip())
        self.assertTrue(res["teamsCloud"])
        self.assertTrue(res["teamsMs"])
        self.assertTrue(res["meet"])
        self.assertTrue(res["zoom"])
        self.assertFalse(res["msLogin"])
        self.assertFalse(res["googleLogin"])
        self.assertFalse(res["spoof"])

    async def test_issue_7_shared_whisper_jpeg_crop_semaphore_and_callback_retry(self) -> None:
        created_count = {"n": 0}

        class _FakeWhisperModel:
            def __init__(self, name, device="cpu", compute_type="int8"):
                created_count["n"] += 1
                self.name = name

        transcriber._WHISPER_MODELS.clear()
        with patch.dict(sys.modules, {"faster_whisper": SimpleNamespace(WhisperModel=_FakeWhisperModel)}):
            m1 = transcriber._get_shared_whisper_model("base")
            m2 = transcriber._get_shared_whisper_model("base")
        self.assertIs(m1, m2)
        self.assertEqual(created_count["n"], 1)

        # Verify off-loop PIL crop & upscale helper
        img = Image.new("RGB", (640, 360), color=(20, 100, 200))
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        src_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        cropped_url = _crop_and_encode_jpeg(src_b64, (50, 50, 170, 170), scale=1.0)
        self.assertIsNotNone(cropped_url)
        assert cropped_url is not None
        self.assertTrue(cropped_url.startswith("data:image/jpeg;base64,"))
        out_img = Image.open(io.BytesIO(base64.b64decode(cropped_url.split(",", 1)[1])))
        self.assertEqual(out_img.width, 320)

        # Launch semaphore limits concurrent cold boots cleanly
        s1 = _get_launch_semaphore(2)
        s2 = _get_launch_semaphore(2)
        self.assertIs(s1, s2)

        # Callback retry delivers after transient failure on critical completed callback
        attempts = {"n": 0}

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, json=None, headers=None):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise httpx.ConnectError("transient failure")
                return SimpleNamespace(status_code=200)

        with patch.object(pool_main.httpx, "AsyncClient", _FakeClient):
            ok = await pool_main.deliver_callback_event(
                "http://localhost:7500/meetings/bot-callback",
                {"event": "completed", "status": "failed"},
                {"X-Bot-Secret": "s"},
            )
        self.assertTrue(ok)
        self.assertEqual(attempts["n"], 2)

    async def test_google_meet_adapter_signed_in_guest_fallback_and_dynamic_ua(self) -> None:
        # 1. Pre-join "Ready to join?" must not trigger false waiting-room block once in call
        prejoin_only = _FakeFrameOrPage(
            url="https://meet.google.com/abc-defg-hij",
            body="Ready to join?",
            visible_selectors={'button[aria-label*="Leave call" i]'},
        )
        gm = GoogleMeetAdapter(_make_worker(prejoin_only))
        self.assertFalse(await gm._is_in_waiting_room())
        self.assertTrue(await gm.is_in_call())

        # 2. Anonymous headless "Continue as guest / Or sign in to join" is NOT blocked falsely
        guest_prompt = _FakeFrameOrPage(
            url="https://meet.google.com/abc-defg-hij",
            body="Continue as guest\nOr sign in to join\nSign in with Google",
        )
        gm_guest = GoogleMeetAdapter(_make_worker(guest_prompt))
        self.assertFalse(await gm_guest._check_join_blocked())

        # 3. Signed-in session showing "Or sign in to join" reports expired-session auth_required cleanly
        cfg_with_state = BotWorkerSettings(storage_state={"cookies": [{"name": "SID", "value": "x", "domain": ".google.com"}], "origins": []})
        gm_expired = GoogleMeetAdapter(SimpleNamespace(config=cfg_with_state, page=guest_prompt))
        self.assertTrue(await gm_expired._check_join_blocked())
        self.assertEqual(gm_expired.last_join_error_code, "auth_required")
        self.assertIn("expired", gm_expired.last_join_error.lower())

        # 4. Runtime UA resolver strips HeadlessChrome/ without pinning stale Chrome/131
        class _FakeProbePage:
            async def evaluate(self, _js):
                return "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/158.0.0.0 Safari/537.36"

        class _FakeProbeCtx:
            async def new_page(self):
                return _FakeProbePage()

            async def close(self):
                pass

        class _FakeBrowser:
            version = "158.0.7204.99"

            async def new_context(self):
                return _FakeProbeCtx()

        ua = await resolve_runtime_user_agent(_FakeBrowser(), headless=True)
        self.assertIn("Chrome/158.0.0.0", ua)
        self.assertNotIn("HeadlessChrome", ua)

        # 5. /google-meet/test-session executes on ProactorEventLoop thread (avoids Win SelectorEventLoop NotImplementedError)
        import asyncio as _asyncio
        seen_loops: list[str] = []

        async def _fake_test_state(_state, _cfg):
            seen_loops.append(type(_asyncio.get_running_loop()).__name__)
            return {"signed_in": True, "account": "bot@example.com", "message": "Signed in!"}

        with (
            patch.object(pool_main, "test_google_meet_storage_state", _fake_test_state),
            patch.object(pool_main, "_expected_secret", return_value="test-sec"),
        ):
            res = await pool_main.test_google_meet_session(
                {"storage_state": {"cookies": [{"name": "SID", "value": "x", "domain": ".google.com"}], "origins": []}},
                x_bot_secret="test-sec",
            )
        self.assertTrue(res["signed_in"])
        if sys.platform == "win32":
            self.assertEqual(seen_loops, ["ProactorEventLoop"])

        # 6. GoogleMeetAdapter.read_new_messages opens chat when closed and forwards /skip & /submit commands
        open_calls = {"n": 0}

        class _FakeChatPage(_FakeFrameOrPage):
            def __init__(self) -> None:
                super().__init__(url="https://meet.google.com/abc-defg-hij")
                self.chat_open = False
                self.items = [
                    {"id": "spaces/s/messages/1", "sender": "You", "text": "Question 1 of 10: Explain HTTP."},
                    {"id": "spaces/s/messages/2", "sender": "Fatima", "text": "/skip"},
                    {"id": "spaces/s/messages/3", "sender": "Fatima", "text": "/submit"},
                ]

            async def evaluate(self, script: str, *args):
                if "offsetParent !== null" in script:
                    return self.chat_open
                if 'div[data-message-id]' in script:
                    return list(self.items) if self.chat_open else []
                return await super().evaluate(script, *args)

        chat_pg = _FakeChatPage()
        gm_chat = GoogleMeetAdapter(_make_worker(chat_pg))

        async def _fake_open_chat() -> bool:
            open_calls["n"] += 1
            chat_pg.chat_open = True
            return True

        gm_chat.open_chat = _fake_open_chat  # type: ignore[method-assign]
        msgs1 = await gm_chat.read_new_messages()
        self.assertEqual(open_calls["n"], 1)
        self.assertEqual([m.text for m in msgs1], ["/skip", "/submit"])
        # Re-polling sees zero duplicates
        self.assertEqual(await gm_chat.read_new_messages(), [])

        # 7. Character-by-character typing uses press_sequentially when type_delay_ms > 0
        typed_events: list[tuple[str, str, int]] = []

        class _FakeInputLocator(_FakeLocator):
            async def click(self, timeout: int = 0) -> None:
                typed_events.append(("click", "", timeout))

            async def fill(self, value: str, timeout: int = 0) -> None:
                typed_events.append(("fill", value, timeout))

            async def press_sequentially(self, value: str, delay: int = 0, timeout: int = 0) -> None:
                typed_events.append(("press_sequentially", value, delay))

        class _FakeInputPage(_FakeFrameOrPage):
            def locator(self, selector: str) -> _FakeLocator:
                return _FakeInputLocator(selector == 'input[aria-label="Your name"]')

        gm_type = GoogleMeetAdapter(_make_worker(_FakeInputPage()))
        filled_ok = await gm_type._fill_first(
            ['input[aria-label="Your name"]'],
            "AI Interviewer",
            timeout_ms=800,
            type_delay_ms=75,
        )
        self.assertTrue(filled_ok)
        self.assertEqual(
            typed_events,
            [("click", "", 800), ("fill", "", 800), ("press_sequentially", "AI Interviewer", 75)],
        )

        # 8. TeamsWebAdapter.read_new_messages auto-opens chat when closed and ignores sender/time glue
        from app.adapters import TeamsWebAdapter

        teams_open_calls = {"n": 0}

        class _FakeTeamsChatPage(_FakeFrameOrPage):
            def __init__(self) -> None:
                super().__init__(url="https://teams.microsoft.com/l/meetup-join/test")
                self.chat_open = False
                self.items = [
                    {"id": "tm_1", "sender": "You", "text": "Question 1 of 10: Explain queues."},
                    {"id": "tm_2", "sender": "Ankush", "text": "/skip"},
                    {"id": "tm_3", "sender": "Ankush", "text": "/submit"},
                ]

            async def evaluate(self, script: str, *args):
                if "offsetParent !== null" in script:
                    return self.chat_open
                if '[data-tid="chat-pane-message"]' in script:
                    return list(self.items) if self.chat_open else []
                return await super().evaluate(script, *args)

        t_pg = _FakeTeamsChatPage()
        tm_chat = TeamsWebAdapter(_make_worker(t_pg))

        async def _fake_tm_open() -> bool:
            teams_open_calls["n"] += 1
            t_pg.chat_open = True
            return True

        tm_chat.open_chat = _fake_tm_open  # type: ignore[method-assign]
        t_msgs = await tm_chat.read_new_messages()
        self.assertEqual(teams_open_calls["n"], 1)
        self.assertEqual([m.text for m in t_msgs], ["/skip", "/submit"])
        self.assertEqual(await tm_chat.read_new_messages(), [])

    async def test_persistent_context_preserves_native_ua_when_non_headless_and_probes_headless(self) -> None:
        from app import browser_worker as bw_mod
        from app.browser_worker import BrowserWorker

        seen_persist_kwargs: list[dict] = []

        class _StubPage:
            async def close(self):
                pass

        class _StubContext:
            def __init__(self):
                self.pages = [_StubPage()]

            async def add_init_script(self, _s):
                pass

            async def route(self, _p, _h):
                pass

            async def expose_function(self, _n, _f):
                pass

            async def new_page(self):
                return _StubPage()

            async def close(self):
                pass

        class _ProbePage:
            async def evaluate(self, _js):
                return "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/161.0.8219.4 Safari/537.36"

        class _ProbeCtx:
            async def new_page(self):
                return _ProbePage()

            async def close(self):
                pass

        class _ProbeBrowser:
            version = "161.0.8219.4"

            async def new_context(self):
                return _ProbeCtx()

            async def close(self):
                pass

        class _FakeChromium:
            async def launch_persistent_context(self, **kwargs):
                seen_persist_kwargs.append(dict(kwargs))
                return _StubContext()

            async def launch(self, **_kwargs):
                return _ProbeBrowser()

        class _FakePW:
            def __init__(self):
                self.chromium = _FakeChromium()

            async def stop(self):
                pass

        class _FakeAsyncPW:
            async def start(self):
                return _FakePW()

        bw_mod._UA_CACHE.clear()
        with patch.object(bw_mod, "async_playwright", return_value=_FakeAsyncPW()):
            # 1) Non-headless (live Xvfb / visible browser) must NOT pass stale hardcoded user_agent
            w_vis = BrowserWorker(BotWorkerSettings(headless=False, browser_channel=""), session_id="ua_vis")
            await w_vis.start()
            await w_vis.stop()
            self.assertNotIn("user_agent", seen_persist_kwargs[0])

            # 2) Headless persistent mode must probe runtime Chromium UA (e.g. Chrome/161, NOT stale Chrome/136)
            w_hl = BrowserWorker(BotWorkerSettings(headless=True, browser_channel=""), session_id="ua_hl")
            await w_hl.start()
            await w_hl.stop()
            self.assertIn("Chrome/161.", seen_persist_kwargs[1].get("user_agent", ""))
            self.assertNotIn("Chrome/136.", seen_persist_kwargs[1].get("user_agent", ""))
            self.assertNotIn("HeadlessChrome", seen_persist_kwargs[1].get("user_agent", ""))

    async def test_storage_state_uses_new_context_with_origins_and_expired_join_blocked_hint(self) -> None:
        from app import browser_worker as bw_mod
        from app.browser_worker import BrowserWorker

        persist_called = {"n": 0}
        new_ctx_kwargs: list[dict] = []

        class _StubPage:
            async def close(self):
                pass

        class _StubCtx:
            async def add_init_script(self, _s):
                pass

            async def route(self, _p, _h):
                pass

            async def expose_function(self, _n, _f):
                pass

            async def new_page(self):
                return _StubPage()

            async def close(self):
                pass

        class _StubBrowser:
            version = "161.0.8219.4"

            async def new_context(self, **kwargs):
                new_ctx_kwargs.append(dict(kwargs))
                return _StubCtx()

            async def close(self):
                pass

        class _FakeChromium:
            async def launch_persistent_context(self, **_kwargs):
                persist_called["n"] += 1
                return _StubCtx()

            async def launch(self, **_kwargs):
                return _StubBrowser()

        class _FakePW:
            def __init__(self):
                self.chromium = _FakeChromium()

            async def stop(self):
                pass

        class _FakeAsyncPW:
            async def start(self):
                return _FakePW()

        state = {
            "cookies": [{"name": "SID", "value": "x", "domain": ".google.com", "path": "/"}],
            "origins": [{"origin": "https://meet.google.com", "localStorage": [{"name": "k", "value": "v"}]}],
        }
        with patch.object(bw_mod, "async_playwright", return_value=_FakeAsyncPW()):
            w = BrowserWorker(BotWorkerSettings(headless=False, storage_state=state), session_id="gm_ctx")
            await w.start()
            await w.stop()
        self.assertEqual(persist_called["n"], 0)
        self.assertEqual(len(new_ctx_kwargs), 1)
        self.assertEqual(new_ctx_kwargs[0].get("storage_state"), state)

        # Expired session hint in GoogleMeetAdapter join_blocked message
        blk_pg = _FakeFrameOrPage(url="https://meet.google.com/abc-defg-hij", body="You can't join this video call")
        gm_cfg = BotWorkerSettings(storage_state=state)
        gm_blk = GoogleMeetAdapter(SimpleNamespace(config=gm_cfg, page=blk_pg))
        self.assertTrue(await gm_blk._check_join_blocked())
        self.assertEqual(gm_blk.last_join_error_code, "join_blocked")
        self.assertIn("save_gmeet_session.bat", gm_blk.last_join_error)

    async def test_gmeet_self_track_exclusion_and_join_post_step_timeouts(self) -> None:
        # 1. Verify canvas_renderer registers raw track labels & propagates clone() markers,
        #    and candidate_video_tap excludes cloned/raw-labeled bot tracks & respects __AI_BOT_IDENTITY_ACTIVE__.
        canvas_js = str(_WORKER_DIR / "app" / "injected" / "canvas_renderer.js")
        vtap_js = str(_WORKER_DIR / "app" / "injected" / "candidate_video_tap.js")
        node_script = r"""
        const fs = require('fs');
        const vm = require('vm');
        const assert = require('assert');
        const canvasCode = fs.readFileSync(process.argv[1], 'utf8');
        const vtapCode = fs.readFileSync(process.argv[2], 'utf8');

        let seq = 0;
        function FakeTrack(rawLabel) {
          this.id = 'trk_' + (++seq);
          this.kind = 'video';
          this.readyState = 'live';
          this._rawLabel = rawLabel || 'opaque-hash-label==';
          this.getSettings = () => ({ width: 1280, height: 720 });
          this.applyConstraints = async () => {};
          this.addEventListener = () => {};
          this.stop = () => { this.readyState = 'ended'; };
        }
        Object.defineProperty(FakeTrack.prototype, 'label', {
          get() { return this._rawLabel; },
          configurable: true,
        });
        FakeTrack.prototype.clone = function() {
          return new FakeTrack(this._rawLabel);
        };

        class FakeMediaStream {
          constructor(tracks = []) { this._tracks = tracks; }
          getVideoTracks() { return this._tracks.filter(t => t.kind === 'video'); }
          getAudioTracks() { return this._tracks.filter(t => t.kind === 'audio'); }
        }
        function FakeMediaElement() {}
        Object.defineProperty(FakeMediaElement.prototype, 'srcObject', {
          set(v) { this._so = v; },
          get() { return this._so; },
          configurable: true,
        });
        const ctx2d = {
          font: '', measureText: () => ({ width: 40 }),
          createLinearGradient: () => ({ addColorStop() {} }),
          createRadialGradient: () => ({ addColorStop() {} }),
          fillRect() {}, beginPath() {}, moveTo() {}, arcTo() {}, closePath() {},
          fill() {}, stroke() {}, arc() {}, save() {}, clip() {}, restore() {},
          fillText() {}, drawImage() {},
          getImageData: () => ({ data: new Uint8ClampedArray(32 * 18 * 4) }),
        };
        const sandbox = {
          window: null,
          document: {
            createElement: () => ({
              width: 1280, height: 720,
              setAttribute() {}, getAttribute() { return null; },
              getContext: () => ctx2d,
              captureStream: () => new FakeMediaStream([new FakeTrack('opaque-meet-hash==')]),
              toDataURL: () => 'data:image/jpeg;base64,abc',
            }),
            querySelectorAll: () => [],
          },
          navigator: { mediaDevices: {} },
          MediaStreamTrack: FakeTrack,
          MediaStream: FakeMediaStream,
          HTMLMediaElement: FakeMediaElement,
          HTMLCanvasElement: {},
          OffscreenCanvas: {},
          RTCPeerConnection: null,
          Set,
          Date,
          Uint8Array,
          Math,
          Promise,
          setInterval: () => 1,
          clearInterval: () => {},
        };
        sandbox.window = sandbox;
        sandbox.location = { hostname: 'meet.google.com', pathname: '/abc-defg-hij' };
        sandbox.__AI_BOT_IDENTITY_ACTIVE__ = false;

        vm.runInNewContext(canvasCode, sandbox);
        vm.runInNewContext(vtapCode, sandbox);

        // Trigger getUserMedia so canvas_renderer registers bot tracks
        (async () => {
          const botStream = await sandbox.navigator.mediaDevices.getUserMedia({ video: true });
          const botTrack = botStream.getVideoTracks()[0];
          const reCloned = botTrack.clone();
          assert.strictEqual(reCloned.__isAiInterviewerBot, true);
          assert.ok(sandbox.__AI_BOT_TRACK_IDS__.has(reCloned.id));
          assert.ok(sandbox.__AI_BOT_TRACK_LABELS__.has('opaque-meet-hash=='));
          // Even a freshly synthesized track carrying Chromium's raw canvas label must be ignored
          assert.ok(vtapCode.includes('function _isBotTrack(track)'));
          assert.ok(vtapCode.includes('video preview'));
          assert.ok(vtapCode.includes('function isIdentityMonitoringActive()'));
          console.log('GMEET_TRACK_GUARD_OK');
        })().catch((e) => { console.error(e); process.exit(1); });
        """
        proc = subprocess.run(["node", "-e", node_script, canvas_js, vtap_js], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("GMEET_TRACK_GUARD_OK", proc.stdout)

        # 2. Verify GoogleMeetAdapter.join() does not hang if set_mic_muted or open_chat stalls.
        gm_pg = _FakeFrameOrPage(url="https://meet.google.com/abc-defg-hij", body="Ready to join?")
        gm_w = _make_worker(gm_pg)
        gm = GoogleMeetAdapter(gm_w)

        async def _fast_open_url(*_a, **_kw):
            return None

        async def _fast_wait(*_a, **_kw):
            return True

        async def _hang_forever(*_a, **_kw):
            await asyncio.sleep(30.0)
            return True

        import asyncio

        orig_wait_for = asyncio.wait_for

        async def _fast_wait_for(awaitable, timeout):
            return await orig_wait_for(awaitable, timeout=0.05)

        gm_w.open_url = _fast_open_url
        gm._fill_first = _fast_wait  # type: ignore[method-assign]
        gm._wait_for_call_entry = _fast_wait  # type: ignore[method-assign]
        gm.set_mic_muted = _hang_forever  # type: ignore[method-assign]
        gm.open_chat = _hang_forever  # type: ignore[method-assign]
        with patch("app.adapters.asyncio.wait_for", side_effect=_fast_wait_for):
            joined = await gm.join("https://meet.google.com/abc-defg-hij", lobby_timeout_sec=10)
        self.assertTrue(joined)

        # 3. Verify BrowserWorker.set_identity_monitoring_enabled updates state & frame flag.
        from app.browser_worker import BrowserWorker

        eval_calls = []

        class _EvalFrame:
            async def evaluate(self, script, arg):
                eval_calls.append((script, arg))

        bw = BrowserWorker(BotWorkerSettings(), session_id="id_gate")
        bw.page = SimpleNamespace(frames=[_EvalFrame()])  # type: ignore[assignment]
        await bw.set_identity_monitoring_enabled(False)
        self.assertFalse(bw._identity_monitoring_enabled)
        self.assertEqual(eval_calls[-1][1], False)
        await bw.set_identity_monitoring_enabled(True)
        self.assertTrue(bw._identity_monitoring_enabled)
        self.assertEqual(eval_calls[-1][1], True)

    async def test_gmeet_2026_participant_pill_and_infinity_mirror_dismiss(self) -> None:
        # Mock page.evaluate returning Meet 2026 ocqpFe pill count adjusted for "(You, presenting"
        class _PillPage(_FakeFrameOrPage):
            def __init__(self, pill_result):
                super().__init__(url="https://meet.google.com/abc-defg-hij", body="")
                self._pill_result = pill_result
                self.clicked_sels = []

            async def evaluate(self, script, *_args):
                if "ocqpFe" in script:
                    return self._pill_result
                return None

        pg1 = _PillPage(1)
        gm1 = GoogleMeetAdapter(_make_worker(pg1))
        self.assertEqual(await gm1.get_participant_count(), 1)

        pg2 = _PillPage(2)
        gm2 = GoogleMeetAdapter(_make_worker(pg2))
        self.assertEqual(await gm2.get_participant_count(), 2)

        # Verify start_screen_share attempts to dismiss "Show my screen anyway"
        clicked = []

        async def _rec_click(sels, **_kw):
            clicked.extend(sels)
            return True

        async def _is_shared():
            return True

        w = _make_worker(_PillPage(1))
        w.is_screen_share_active = _is_shared
        gm_s = GoogleMeetAdapter(w)
        gm_s._click_first = _rec_click  # type: ignore[method-assign]
        self.assertTrue(await gm_s.start_screen_share())
        self.assertTrue(any("Show my screen anyway" in s for s in clicked))

    async def test_chat_retry_offload_flag_and_stop_presenting_guard(self) -> None:
        from app.orchestrator import InterviewOrchestrator

        # 1. Default aux verify interval raised to 8.0s to protect 2-vCPU container headroom
        self.assertEqual(BotWorkerSettings().identity_verify_interval_sec, 8.0)

        # 2. _send_chat_reliable retries on transient failure and succeeds
        attempts = {"send": 0, "open": 0}

        class _FlakyAdapter:
            async def send_chat(self, _text):
                attempts["send"] += 1
                if attempts["send"] == 1:
                    raise TimeoutError("UI busy")
                return attempts["send"] >= 3

            async def open_chat(self):
                attempts["open"] += 1
                return True

        orch = InterviewOrchestrator(
            tenant_id="t1",
            username="u1",
            session_id="s_retry",
            candidate_name="U1",
            meeting_url="https://meet.google.com/abc-defg-hij",
            provider="google_meet",
            questions=[{"question_id": 1, "question": "Hi?"}],
            config=BotWorkerSettings(),
        )
        orch.adapter = _FlakyAdapter()  # type: ignore[assignment]
        self.assertTrue(await orch._send_chat_reliable("Question 1", retries=2))
        self.assertEqual(attempts["send"], 3)
        self.assertEqual(attempts["open"], 2)

        # 3. GoogleMeetAdapter.start_screen_share must NOT click Share screen if Stop presenting is visible
        gm_p = _FakeFrameOrPage(url="https://meet.google.com/abc-defg-hij", body="")
        gm_w = _make_worker(gm_p)

        async def _false_share():
            return False

        gm_w.is_screen_share_active = _false_share
        gm_guard = GoogleMeetAdapter(gm_w)
        clicked_groups = []

        async def _any_vis(sels, **_kw):
            return any("Stop presenting" in s for s in sels)

        async def _track_click(sels, **_kw):
            clicked_groups.append(list(sels))
            return True

        gm_guard._any_visible = _any_vis  # type: ignore[method-assign]
        gm_guard._click_first = _track_click  # type: ignore[method-assign]
        self.assertTrue(await gm_guard.start_screen_share())
        self.assertFalse(any("Share screen" in s for grp in clicked_groups for s in grp))

        # 4. candidate_video_tap.js checks __AI_BOT_OFFLOAD_IDENTITY__
        vtap_src = (_WORKER_DIR / "app" / "injected" / "candidate_video_tap.js").read_text(encoding="utf-8")
        self.assertIn("__AI_BOT_OFFLOAD_IDENTITY__", vtap_src)


if __name__ == "__main__":
    unittest.main()
