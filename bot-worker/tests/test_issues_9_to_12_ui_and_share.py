"""Automated tests for Issues #9-#12 (Question Card auto-fit, screen share validation, camera regex, WebRTC hints)."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

_WORKER_DIR = Path(__file__).resolve().parents[1]
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from app.adapters import GoogleMeetAdapter, TeamsWebAdapter
from app.adapters.base import BasePlatformAdapter
from app.adapters.zoom_web import ZoomWebAdapter
from app.browser_worker import BrowserWorker
from app.config import BotWorkerSettings


class _FakeLocator:
    def __init__(self, visible: bool) -> None:
        self._visible = visible

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def is_visible(self, timeout: int = 0) -> bool:
        return self._visible

    async def click(self, timeout: int = 0) -> None:
        return None


class _FakePage:
    def __init__(self, *, url: str = "", body: str = "", visible: set[str] | None = None, on_click_activate: str | None = None) -> None:
        self.url = url
        self.name = ""
        self._body = body
        self._visible = set(visible or ())
        self._on_click_activate = on_click_activate
        self.clicked: list[str] = []
        self.display_active = False
        self.frames = [self]
        self.main_frame = self

    async def evaluate(self, script: str, *args):
        if "document.body" in script:
            return self._body
        if "__AI_INTERVIEWER_DISPLAY__.getState()" in script:
            return {"displayShareActive": self.display_active}
        return None

    def locator(self, selector: str) -> _FakeLocator:
        page = self
        vis = selector in self._visible

        class _TrackingLocator(_FakeLocator):
            async def click(self, timeout: int = 0) -> None:
                page.clicked.append(selector)
                if page._on_click_activate and selector == page._on_click_activate:
                    page.display_active = True

        return _TrackingLocator(vis)


class TestIssues9To12UiAndShare(unittest.IsolatedAsyncioTestCase):
    def test_issue_9_and_12_canvas_renderer_autofit_and_webrtc_hints(self) -> None:
        canvas_js_path = _WORKER_DIR / "app" / "injected" / "canvas_renderer.js"
        subprocess.run(["node", "--check", str(canvas_js_path)], check=True)

        probe = r"""
        const fs = require('fs');
        const vm = require('vm');
        const code = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');

        function makeFakeCtx() {
          let curFontSize = 20;
          return {
            set font(v) {
              const m = String(v).match(/(\d+(?:\.\d+)?)px/);
              if (m) curFontSize = parseFloat(m[1]);
            },
            get font() { return `700 ${curFontSize}px sans-serif`; },
            measureText(str) { return { width: String(str || '').length * curFontSize * 0.56 }; },
            createLinearGradient() { return { addColorStop() {} }; },
            createRadialGradient() { return { addColorStop() {} }; },
            fillRect() {}, beginPath() {}, moveTo() {}, arcTo() {}, closePath() {},
            fill() {}, stroke() {}, arc() {}, save() {}, clip() {}, restore() {},
            fillText() {}
          };
        }

        function makeTrack(kind) {
          const listeners = {};
          return {
            kind,
            readyState: 'live',
            label: '',
            contentHint: '',
            clone() { return makeTrack(kind); },
            getSettings() { return { width: 640, height: 480 }; },
            applyConstraints: async () => {},
            addEventListener(ev, fn) { listeners[ev] = fn; },
            stop() { this.readyState = 'ended'; if (listeners.ended) listeners.ended(); }
          };
        }

        class FakeMediaStream {
          constructor(tracks = []) { this._tracks = tracks; }
          getVideoTracks() { return this._tracks.filter(t => t.kind === 'video'); }
          getAudioTracks() { return this._tracks.filter(t => t.kind === 'audio'); }
        }

        const ctx2d = makeFakeCtx();
        let capturedCtxOpts = null;
        const fakeCanvas = {
          width: 1280,
          height: 720,
          setAttribute() {},
          getContext(_type, opts) { capturedCtxOpts = opts || {}; return ctx2d; },
          captureStream() { return new FakeMediaStream([makeTrack('video')]); },
          toDataURL() { return 'data:image/png;base64,abc'; }
        };

        const sandbox = {
          console,
          Math,
          Date,
          Set,
          Array,
          Object,
          String,
          Number,
          Boolean,
          setInterval: () => 1,
          clearInterval: () => {},
          MediaStream: FakeMediaStream,
          HTMLMediaElement: { prototype: {} },
          document: {
            createElement(tag) { return tag === 'canvas' ? fakeCanvas : { style: {}, play: async () => {} }; }
          },
          window: {
            location: { hostname: 'teams.cloud.microsoft', pathname: '/l/meetup-join/1' },
            navigator: {}
          }
        };
        sandbox.window.window = sandbox.window;
        sandbox.navigator = { mediaDevices: {} };
        sandbox.window.navigator = sandbox.navigator;

        vm.runInNewContext(code, sandbox);

        // Extract fitQuestionLines behavior directly via question updates + check sizes directly
        const fnMatch = code.match(/function wrapLines[\s\S]*?\n  \}\n\n  function formatTime/) &&
                        code.match(/function fitQuestionLines[\s\S]*?\n  \}/);
        const wrapMatch = code.match(/function wrapLines\([\s\S]*?\n  \}/);
        const fitSandbox = { ctx: makeFakeCtx() };
        vm.runInNewContext(wrapMatch[0] + '\n' + fnMatch[0] + '\nglobalThis.fit = fitQuestionLines;', fitSandbox);

        const shortFit = fitSandbox.fit(fitSandbox.ctx, 'What is HTTP?', 1152 - 104, 446 - 148);
        const eightLinePrompt = Array.from({ length: 8 }, (_, i) => `Line ${i + 1}: Explain concept ${i + 1}`).join('\n');
        const multiFit = fitSandbox.fit(fitSandbox.ctx, eightLinePrompt, 1152 - 104, 446 - 148);
        const hugePrompt = Array.from({ length: 18 }, (_, i) => `Step ${i + 1}: Implement a distributed rate limiter across Redis clusters cleanly.`).join('\n');
        const hugeFit = fitSandbox.fit(fitSandbox.ctx, hugePrompt, 1152 - 104, 446 - 148);

        (async () => {
          const md = sandbox.navigator.mediaDevices;
          const displayStream = await md.getDisplayMedia({ video: true });
          const dispTrack = displayStream.getVideoTracks()[0];
          const activeAfterStart = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().displayShareActive;
          const reqCount = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().displayShareRequests;
          const settings = dispTrack.getSettings();
          const contentHintDisplay = dispTrack.contentHint;
          dispTrack.stop();
          const activeAfterStop = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().displayShareActive;

          const camStream = await md.getUserMedia({ video: true });
          const camTrack = camStream.getVideoTracks()[0];

          console.log(JSON.stringify({
            shortFitSize: shortFit.fontSize,
            shortTrunc: shortFit.truncated,
            multiLines: multiFit.lines.length,
            multiTrunc: multiFit.truncated,
            hugeTrunc: hugeFit.truncated,
            hugeLastLineEndsEllipsis: hugeFit.lines[hugeFit.lines.length - 1].endsWith('...'),
            activeAfterStart,
            activeAfterStop,
            reqCount,
            contentHintDisplay,
            contentHintCamera: camTrack.contentHint,
            displaySurface: settings.displaySurface,
            width: settings.width,
            height: settings.height,
            fps: settings.frameRate,
            canvasAlpha: Boolean(capturedCtxOpts && capturedCtxOpts.alpha)
          }));
        })();
        """
        out = subprocess.check_output(["node", "-e", probe, str(canvas_js_path)], text=True)
        res = json.loads(out.strip())
        # Issue #9 assertions
        self.assertGreaterEqual(res["shortFitSize"], 36)
        self.assertFalse(res["shortTrunc"])
        self.assertEqual(res["multiLines"], 8)
        self.assertFalse(res["multiTrunc"])
        self.assertTrue(res["hugeTrunc"])
        self.assertTrue(res["hugeLastLineEndsEllipsis"])
        # Issue #10 & #12 assertions
        self.assertTrue(res["activeAfterStart"])
        self.assertFalse(res["activeAfterStop"])
        self.assertEqual(res["reqCount"], 1)
        self.assertEqual(res["contentHintDisplay"], "text")
        self.assertEqual(res["contentHintCamera"], "detail")
        self.assertEqual(res["displaySurface"], "monitor")
        self.assertEqual((res["width"], res["height"], res["fps"]), (1280, 720, 10))
        self.assertTrue(res["canvasAlpha"], "Canvas must keep alpha: true (BGRA) so Zoom SDK WASM sharer does not reject BGRX")

    async def test_issue_10_screen_share_verification_across_adapters(self) -> None:
        # Teams: share tray click actually activates getDisplayMedia -> True
        teams_page_ok = _FakePage(
            url="https://teams.cloud.microsoft/l/meetup-join/19%3a1/0",
            visible={"#share-button", 'button[data-tid="share-screen"]'},
            on_click_activate='button[data-tid="share-screen"]',
        )
        worker_ok = BrowserWorker(BotWorkerSettings())
        worker_ok.page = teams_page_ok  # type: ignore[assignment]
        teams_ok = TeamsWebAdapter(worker_ok)
        self.assertTrue(await teams_ok.start_screen_share())
        self.assertIn('button[data-tid="share-screen"]', teams_page_ok.clicked)

        # Teams: clicking #share-button without activating display share MUST return False
        teams_page_fail = _FakePage(
            url="https://teams.cloud.microsoft/l/meetup-join/19%3a1/0",
            visible={"#share-button"},
        )
        worker_fail = BrowserWorker(BotWorkerSettings())
        worker_fail.page = teams_page_fail  # type: ignore[assignment]
        teams_fail = TeamsWebAdapter(worker_fail)
        self.assertFalse(await teams_fail.start_screen_share())

        # Zoom: host disabled participant screen sharing -> returns False immediately
        zoom_blocked_page = _FakePage(
            url="https://app.zoom.us/wc/123456/join",
            body="Host disabled participant screen sharing",
            visible={'button[aria-label*="Share Screen" i]', 'button:has-text("OK")'},
        )
        worker_zoom = BrowserWorker(BotWorkerSettings())
        worker_zoom.page = zoom_blocked_page  # type: ignore[assignment]
        self.assertFalse(await ZoomWebAdapter(worker_zoom).start_screen_share())

        # Zoom 7.x: clicks outer <div feature-type="share"> wrapper first (avoiding pointer-events:none button timeout)
        zoom_div_page = _FakePage(
            url="https://app.zoom.us/wc/123456/join",
            visible={'div[feature-type="share"]', 'button[aria-label="Share" i]'},
            on_click_activate='div[feature-type="share"]',
        )
        worker_zoom_div = BrowserWorker(BotWorkerSettings())
        worker_zoom_div.page = zoom_div_page  # type: ignore[assignment]
        self.assertTrue(await ZoomWebAdapter(worker_zoom_div).start_screen_share())
        self.assertEqual(zoom_div_page.clicked, ['div[feature-type="share"]'])

        # Meet: Present now + Entire screen activates share -> True
        meet_page = _FakePage(
            url="https://meet.google.com/abc-defg-hij",
            visible={'button[aria-label*="Present now" i]', '[role="menuitem"]:has-text("entire screen")'},
            on_click_activate='[role="menuitem"]:has-text("entire screen")',
        )
        worker_meet = BrowserWorker(BotWorkerSettings())
        worker_meet.page = meet_page  # type: ignore[assignment]
        self.assertTrue(await GoogleMeetAdapter(worker_meet).start_screen_share())

    def test_issue_11_camera_and_mic_regex_labels(self) -> None:
        base_src = (_WORKER_DIR / "app" / "adapters" / "base.py").read_text(encoding="utf-8")
        # Extract the JS arrow strings inside set_camera_enabled and set_mic_muted
        cam_start = base_src.index('js_fn = """(wantOn) => {') + len('js_fn = """')
        cam_end = base_src.index('"""', cam_start)
        cam_js = base_src[cam_start:cam_end].replace(r"\\", "\\")

        mic_start = base_src.index('js_fn = """(wantMuted) => {') + len('js_fn = """')
        mic_end = base_src.index('"""', mic_start)
        mic_js = base_src[mic_start:mic_end].replace(r"\\", "\\")

        probe = r"""
        function runEval(fnSrc, arg, label, pressed) {
          let clicks = 0;
          const el = {
            disabled: false,
            id: '',
            getBoundingClientRect: () => ({ width: 40, height: 40 }),
            getAttribute: (k) => (k === 'aria-label' ? label : (k === 'aria-pressed' ? pressed : null)),
            click: () => { clicks++; }
          };
          globalThis.document = { querySelectorAll: () => [el] };
          const fn = eval('(' + fnSrc + ')');
          const res = fn(arg);
          return { clicked: Boolean(res && res.clicked), clicks };
        }
        const camFn = process.argv[1];
        const micFn = process.argv[2];
        console.log(JSON.stringify({
          camDisableMeet: runEval(camFn, false, 'Turn off camera (ctrl + e)', null).clicked,
          camDisableReverse: runEval(camFn, false, 'Turn camera off', null).clicked,
          camDisableAlreadyOff: runEval(camFn, false, 'Turn on camera (ctrl + e)', null).clicked,
          camEnableMeet: runEval(camFn, true, 'Turn on camera (ctrl + e)', null).clicked,
          camEnableReverse: runEval(camFn, true, 'Turn camera on', null).clicked,
          camEnableAlreadyOn: runEval(camFn, true, 'Stop Video', null).clicked,
          micMuteMeet: runEval(micFn, true, 'Turn off microphone (ctrl + d)', null).clicked,
          micMuteReverse: runEval(micFn, true, 'Turn microphone off', null).clicked,
          micMuteAlreadyMuted: runEval(micFn, true, 'Unmute', null).clicked,
          micUnmuteReverse: runEval(micFn, false, 'Turn microphone on', null).clicked
        }));
        """
        out = subprocess.check_output(["node", "-e", probe, cam_js, mic_js], text=True)
        res = json.loads(out.strip())
        self.assertTrue(res["camDisableMeet"])
        self.assertTrue(res["camDisableReverse"])
        self.assertFalse(res["camDisableAlreadyOff"])
        self.assertTrue(res["camEnableMeet"])
        self.assertTrue(res["camEnableReverse"])
        self.assertFalse(res["camEnableAlreadyOn"])
        self.assertTrue(res["micMuteMeet"])
        self.assertTrue(res["micMuteReverse"])
        self.assertFalse(res["micMuteAlreadyMuted"])
        self.assertTrue(res["micUnmuteReverse"])

    async def test_aux_helper_pages_never_open_tabs_in_visible_context(self) -> None:
        import tempfile
        from unittest.mock import patch

        class _AuxPage:
            async def expose_function(self, name, fn) -> None:
                return None

            async def set_content(self, html: str) -> None:
                return None

            async def evaluate(self, script: str, *args):
                return None

            async def route(self, pattern: str, handler) -> None:
                return None

            async def add_script_tag(self, **kwargs) -> None:
                return None

            async def close(self) -> None:
                return None

        class _AuxCtx:
            def __init__(self) -> None:
                self.pages: list[_AuxPage] = []

            async def new_page(self) -> _AuxPage:
                p = _AuxPage()
                self.pages.append(p)
                return p

            async def close(self) -> None:
                return None

        class _AuxBrowser:
            def __init__(self, ctx: _AuxCtx) -> None:
                self.ctx = ctx

            async def new_context(self, **kwargs) -> _AuxCtx:
                return self.ctx

            async def close(self) -> None:
                return None

        aux_ctx = _AuxCtx()
        launch_calls: list[dict] = []

        class _FakeChromium:
            async def launch(self, **kwargs) -> _AuxBrowser:
                launch_calls.append(kwargs)
                return _AuxBrowser(aux_ctx)

        class _VisibleCtx:
            def __init__(self) -> None:
                self.pages = ["visible-meeting-tab"]

            async def new_page(self):
                raise AssertionError("Helper page must NEVER open a new tab in visible _context!")

        worker = BrowserWorker(BotWorkerSettings())
        worker._pw = SimpleNamespace(chromium=_FakeChromium())  # type: ignore[assignment]
        worker._context = _VisibleCtx()  # type: ignore[assignment]
        worker.page = _FakePage(url="https://app.zoom.us/wc/123/join")  # type: ignore[assignment]

        with tempfile.TemporaryDirectory() as tmpdir:
            await worker.start_screen_recording(Path(tmpdir) / "screen.webm")
            with patch("pathlib.Path.exists", return_value=True), patch("pathlib.Path.read_text", return_value=""):
                ready = await worker._ensure_verify_page()

        self.assertTrue(ready)
        self.assertEqual(len(launch_calls), 1)
        self.assertTrue(launch_calls[0]["headless"])
        self.assertEqual(len(aux_ctx.pages), 2)
        self.assertEqual(worker._context.pages, ["visible-meeting-tab"])
        await worker.stop()
        self.assertIsNone(worker._aux_context)
        self.assertIsNone(worker._aux_browser)

    def test_intercom_bridge_preserves_talk_active_on_renegotiation_and_stops_display_share(self) -> None:
        import subprocess

        canvas_js_path = Path(__file__).resolve().parents[1] / "app" / "injected" / "canvas_renderer.js"
        bridge_js_path = Path(__file__).resolve().parents[1] / "app" / "injected" / "intercom_bridge.js"

        probe = r"""
        const fs = require('fs');
        const vm = require('vm');
        const canvasCode = fs.readFileSync(process.argv[1], 'utf8');
        const bridgeCode = fs.readFileSync(process.argv[2], 'utf8');

        const makeTrack = () => ({
          readyState: 'live',
          contentHint: '',
          stop() { this.readyState = 'ended'; },
          getSettings() { return {}; },
          applyConstraints: async () => {},
          addEventListener() {},
          removeEventListener() {},
          clone() { return makeTrack(); },
        });
        const appended = [];
        const createdCanvas = { width: 0, height: 0, id: '', setAttribute() {}, getContext() {
          return {
            fillStyle: '', strokeStyle: '', font: '', textAlign: '', textBaseline: '', lineWidth: 1, globalAlpha: 1,
            createLinearGradient() { return { addColorStop() {} }; },
            createRadialGradient() { return { addColorStop() {} }; },
            fillRect() {}, strokeRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, quadraticCurveTo() {}, arcTo() {}, arc() {}, clip() {}, closePath() {},
            fill() {}, stroke() {}, save() {}, restore() {},
            measureText(t) { return { width: (t || '').length * 10 }; },
            fillText() {},
          };
        }, captureStream() { return { getVideoTracks() { return [makeTrack()]; }, getTracks() { return []; } }; }, toDataURL() { return 'data:image/png;base64,a'; } };
        const createdAudio = { muted: false, autoplay: false, playsInline: false, style: {}, srcObject: null, isConnected: false, play: async () => {} };
        const sandbox = {
          console, Math, Date, Array, Set, Map, Uint8Array, Float32Array, DataView, atob: (s) => Buffer.from(s, 'base64').toString('binary'),
          JSON, Promise, String, Boolean, Number, Object,
          setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {},
          MediaStream: function(tracks) { this._tracks = tracks || []; this.id = 'ms_1'; this.getTracks = () => this._tracks; this.getVideoTracks = () => this._tracks; this.getAudioTracks = () => []; },
          HTMLMediaElement: function() {},
          RTCPeerConnection: function() {
            this.onicecandidate = null; this.ontrack = null; this.onconnectionstatechange = null;
            this.addTrack = () => {}; this.addTransceiver = () => {};
            this.createOffer = async () => ({ type: 'offer', sdp: 'v=0' });
            this.setLocalDescription = async () => {};
            this.close = () => {};
          },
          RTCSessionDescription: function(x) { return x; },
          RTCIceCandidate: function(x) { return x; },
          window: null,
          location: { hostname: 'localhost', pathname: '/meetings/zoom-sdk-bot', href: 'http://localhost/meetings/zoom-sdk-bot' },
          navigator: { mediaDevices: { getUserMedia: async () => ({}), getDisplayMedia: async () => ({}), enumerateDevices: async () => [] } },
          document: {
            body: { appendChild(el) { el.isConnected = true; appended.push(el); } },
            createElement(tag) { return tag === 'canvas' ? createdCanvas : Object.assign({}, createdAudio); },
          },
          AudioContext: function() {
            this.state = 'running'; this.currentTime = 0; this.resume = async () => {};
            this.createMediaStreamDestination = () => ({ stream: { id: 'mic', getAudioTracks: () => [{ clone: () => ({}) }] } });
            this.createMediaStreamSource = () => ({ connect() {}, disconnect() {} });
            this.createOscillator = () => ({ connect() {}, start() {} });
            this.createGain = () => ({ gain: { value: 0, setValueAtTime() {} }, connect() {} });
          },
          __onBotWebRtcSignal: () => {},
        };
        const emitted = [];
        sandbox.__onBotWebRtcSignal = (sig) => emitted.push(sig);
        sandbox.window = sandbox;
        sandbox.HTMLMediaElement.prototype = {};
        vm.runInNewContext(canvasCode, sandbox);
        vm.runInNewContext(bridgeCode, sandbox);

        (async () => {
          const disp = await sandbox.navigator.mediaDevices.getDisplayMedia({ video: true });
          const activeBeforeStop = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().displayShareActive;
          const stoppedInfo = sandbox.window.__AI_INTERVIEWER_DISPLAY__.stopDisplayShare();
          const activeAfterStop = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().displayShareActive;
          const liveDisp = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getLiveDisplayStream();

          const attached = sandbox.window.__AI_INTERVIEWER_DISPLAY__.attachTalkAudioStream({ id: 'adm', getAudioTracks: () => [] });
          sandbox.window.__AI_INTERVIEWER_DISPLAY__.setTalkActive(true);
          await sandbox.window.__AI_BOT_INTERCOM__.handleSignal({ type: 'request-offer' });
          const offerSig = emitted.find((s) => s && s.type === 'offer') || null;
          const talkAfterReneg = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().talkActive;
          await sandbox.window.__AI_BOT_INTERCOM__.handleSignal({ type: 'admin-left' });
          const talkAfterLeft = sandbox.window.__AI_INTERVIEWER_DISPLAY__.getState().talkActive;

          console.log(JSON.stringify({
            activeBeforeStop, stoppedInfo, activeAfterStop, attached,
            appendedLen: appended.length, talkAfterReneg, talkAfterLeft,
            liveDispIsBot: Boolean(liveDisp && liveDisp.__isAiInterviewerBot),
            offerHasScreenStreamId: Boolean(offerSig && offerSig.screenStreamId),
          }));
        })();
        """
        out = subprocess.check_output(["node", "-e", probe, str(canvas_js_path), str(bridge_js_path)], text=True)
        res = json.loads(out.strip())
        self.assertTrue(res["activeBeforeStop"])
        self.assertEqual(res["stoppedInfo"], {"ok": True, "stopped": 1})
        self.assertFalse(res["activeAfterStop"])
        self.assertTrue(res["attached"])
        self.assertGreaterEqual(res["appendedLen"], 1)
        self.assertTrue(res["talkAfterReneg"], "request-offer closePeer() must NOT silence active Admin Talk")
        self.assertFalse(res["talkAfterLeft"])
        self.assertTrue(res["liveDispIsBot"])
        self.assertTrue(res["offerHasScreenStreamId"])


if __name__ == "__main__":
    unittest.main()
