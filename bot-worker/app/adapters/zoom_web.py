"""Zoom Web Client Adapter for Self-Hosted Bot."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

from .base import BasePlatformAdapter, ChatMessage, FrameOrPage

log = logging.getLogger("bot_worker.adapters.zoom")


def to_zoom_web_client_url(meeting_url: str, bot_name: Optional[str] = None) -> str:
    url = (meeting_url or "").strip()
    if not url or url.startswith("file://"):
        return url
    if "/wc/" in url:
        if "/join" in url and bot_name and "uname=" not in url:
            sep = "&" if "?" in url else "?"
            return f"{url}{sep}{urlencode({'uname': bot_name})}"
        return url
    parsed = urlparse(url)
    match = re.search(r"/(j|s)/(\d+)", parsed.path)
    if not match:
        return url
    kind, meeting_id = match.group(1), match.group(2)
    qs = parse_qs(parsed.query)
    zak = (qs.get("zak") or [""])[0]
    pwd = (qs.get("pwd") or [""])[0]

    if kind == "s" or zak:
        params = {"zak": zak} if zak else {}
        web_url = f"https://app.zoom.us/wc/{meeting_id}/start"
        return f"{web_url}?{urlencode(params)}" if params else web_url

    params = {}
    if pwd:
        params["pwd"] = pwd
    if bot_name:
        params["uname"] = bot_name
    web_url = f"https://app.zoom.us/wc/{meeting_id}/join"
    return f"{web_url}?{urlencode(params)}" if params else web_url


class ZoomWebAdapter(BasePlatformAdapter):
    platform_name = "zoom"

    def _candidate_frames(self) -> List[FrameOrPage]:
        frames: List[FrameOrPage] = []
        for frame in self.page.frames:
            try:
                name = (frame.name or "").lower()
                url = (frame.url or "").lower()
                if frame != self.page.main_frame and ("webclient" in name or "/wc/" in url or "zoom.us/wc" in url):
                    frames.append(frame)
            except Exception:
                continue
        frames.append(self.page)
        return frames

    def _all_frames(self) -> List[FrameOrPage]:
        return self._candidate_frames()

    def _active_frame(self) -> FrameOrPage:
        return self._candidate_frames()[0]

    def _mic_frames(self) -> List[FrameOrPage]:
        return self._candidate_frames()

    async def _fill_name_strict(self, bot_name: str, timeout_sec: float = 20.0) -> bool:
        selectors = [
            "#input-for-name",
            "#inputname",
            'input[id*="name" i]',
            'input[placeholder*="Name" i]',
            'input[aria-label*="Name" i]',
        ]
        deadline = asyncio.get_running_loop().time() + timeout_sec
        while asyncio.get_running_loop().time() < deadline:
            if self._is_aborted():
                return False
            for frame in self._candidate_frames():
                for sel in selectors:
                    try:
                        loc = frame.locator(sel).first
                        if await loc.is_visible(timeout=500):
                            current_val = ""
                            try:
                                current_val = (await loc.input_value(timeout=400) or "").strip()
                            except Exception:
                                current_val = ""
                            if current_val != bot_name:
                                await loc.click(timeout=1000)
                                await self.page.keyboard.press("Control+A")
                                await self.page.keyboard.press("Backspace")
                                await loc.fill(bot_name, timeout=1500)
                            # Always dispatch React-compatible input/change events and re-verify
                            try:
                                current_val = (await loc.input_value(timeout=400) or "").strip()
                            except Exception:
                                current_val = ""
                            if current_val != bot_name:
                                await loc.evaluate(
                                    """(el, val) => {
                                        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                                        if (setter) setter.call(el, val); else el.value = val;
                                        el.dispatchEvent(new Event('input', { bubbles: true }));
                                        el.dispatchEvent(new Event('change', { bubbles: true }));
                                    }""",
                                    bot_name,
                                )
                            return True
                    except Exception:
                        continue
            await asyncio.sleep(0.4)
        return False

    async def _get_sdk_state(self) -> Optional[Dict[str, Any]]:
        try:
            state = await asyncio.wait_for(
                self.page.evaluate(
                    "() => (typeof window !== 'undefined' && window.__AI_ZOOM_SDK_BRIDGE__) ? window.__AI_ZOOM_SDK_BRIDGE__.getState() : null"
                ),
                timeout=4.0,
            )
            return state if isinstance(state, dict) else None
        except Exception:
            return None

    async def _is_in_waiting_room(self) -> bool:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None:
            return bool(sdk_state.get("waitingRoom")) and not bool(sdk_state.get("joined"))
        return await self._any_body_phrase(
            (
                "waiting room",
                "meeting host will let you in",
                "host will let you in soon",
                "wait, the host will let you in",
                "waiting for the host to start",
                "has not started this meeting",
                "wait until the host starts",
            ),
            frames=self._candidate_frames(),
        )

    def _is_signin_url(self) -> bool:
        urls = [self.page.url or ""]
        for frame in self._candidate_frames():
            try:
                if frame.url:
                    urls.append(frame.url)
            except Exception:
                pass
        for u in urls:
            low = u.lower()
            if "/signin" in low or "/signup" in low or "#/login" in low:
                return True
        return False

    async def _check_join_blocked(self) -> bool:
        fatal_phrases = (
            ("Invalid meeting ID", "invalid_meeting", "Zoom reported an invalid meeting ID."),
            ("meeting link is invalid", "invalid_meeting", "Zoom meeting link is invalid."),
            ("Meeting not found", "invalid_meeting", "Zoom meeting was not found."),
            ("This meeting has been ended by host", "meeting_ended", "Zoom meeting was already ended by host."),
            ("This meeting has expired", "meeting_ended", "Zoom meeting link has expired."),
            ("the host has another meeting in progress", "host_conflict", "Zoom host account is already hosting another active meeting."),
            ("already in another meeting", "host_conflict", "Zoom host account is already hosting another active meeting."),
            ("leave and start", "host_conflict", "Zoom host account conflicted with another running meeting."),
            ("this meeting can't be joined", "join_failed", "Zoom reported that this meeting cannot be joined."),
            ("this meeting can\u2019t be joined", "join_failed", "Zoom reported that this meeting cannot be joined."),
            ("automated bots aren't allowed", "captcha_blocked", "Zoom blocked automated web-client join; enable Official Zoom Meeting SDK (General App) in Super Admin."),
            ("automated bots aren\u2019t allowed", "captcha_blocked", "Zoom blocked automated web-client join; enable Official Zoom Meeting SDK (General App) in Super Admin."),
            ("Only authenticated users can join", "auth_required", "Zoom meeting requires signed-in authenticated users."),
            ("Sign in to join", "auth_required", "Zoom meeting requires participant sign-in."),
            ("enter email, zoom mail or phone number", "auth_required", "Zoom redirected to Sign-In instead of joining the meeting."),
            ("forgot email?", "auth_required", "Zoom redirected to Sign-In instead of joining the meeting."),
            ("registration is required", "registration_required", "Zoom meeting requires prior registration."),
            ("removed by the host", "removed_by_host", "Bot was removed from the Zoom meeting by the host."),
            ("passcode is incorrect", "invalid_passcode", "Zoom meeting passcode was rejected."),
            ("verify you are human", "captcha_blocked", "Zoom triggered a human verification check."),
            ("i'm not a robot", "captcha_blocked", "Zoom triggered a reCAPTCHA verification check."),
        )
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None:
            blocked = str(sdk_state.get("blockedReason") or "").strip()
            if blocked:
                err_map = {
                    "cross_account_restricted": (
                        "cross_account_restricted",
                        "Zoom Meeting SDK app must belong to the same Zoom account as the host (or be published on Zoom Marketplace).",
                    ),
                    "meeting_not_started": ("meeting_not_started", "Zoom meeting has not started yet."),
                    "another_meeting_running": ("host_conflict", "Zoom host account is already hosting another active meeting."),
                    "wrong_passcode": ("invalid_passcode", "Zoom meeting passcode was rejected."),
                    "meeting_not_found": ("invalid_meeting", "Zoom meeting was not found."),
                    "meeting_ended": ("meeting_ended", "Zoom meeting was already ended."),
                    "invalid_sdk_credentials": (
                        "invalid_sdk_credentials",
                        "Zoom Meeting SDK Client ID/Secret or ZAK token is invalid.",
                    ),
                    "captcha_blocked": ("captcha_blocked", "Zoom triggered human verification."),
                }
                code, msg = err_map.get(
                    blocked,
                    ("join_failed", str(((sdk_state.get("lastError") or {}).get("errorMessage")) or blocked)),
                )
                self._set_join_error(code, msg)
                return True
        if await self._match_blocker_phrases(fatal_phrases, frames=self._candidate_frames()):
            return True
        if self._is_signin_url():
            self._set_join_error("auth_required", "Zoom redirected to Sign-In instead of joining the meeting.")
            log.warning("[zoom] Redirected to Zoom Sign-In page (%s)", self.page.url)
            return True
        return False

    async def _wait_for_zoom_preview(self, timeout_sec: float = 35.0, *, retry_url: Optional[str] = None) -> bool:
        join_sels = [
            "#input-for-name",
            "#inputname",
            'input[placeholder*="Name" i]',
            "button.preview-join-button",
            "#joinBtn",
            'button:has-text("Join")',
            'button:has-text("Start")',
        ]
        signin_retried = False
        deadline = asyncio.get_running_loop().time() + timeout_sec
        while asyncio.get_running_loop().time() < deadline:
            if self._is_aborted():
                return False
            if (
                retry_url
                and not signin_retried
                and (
                    self._is_signin_url()
                    or await self._any_body_phrase(
                        ("enter email, zoom mail or phone number", "forgot email?"),
                        frames=self._candidate_frames(),
                    )
                )
            ):
                signin_retried = True
                log.info("[zoom] Transient redirect to Zoom Sign-In detected; reloading guest URL once.")
                await asyncio.sleep(1.2)
                try:
                    await self.worker.open_url(retry_url)
                except Exception:
                    pass
                await asyncio.sleep(0.6)
                continue
            if await self._check_join_blocked():
                return False
            if await self.is_in_call():
                return True
            for frame in self._candidate_frames():
                try:
                    await frame.evaluate(
                        "() => { const b = document.querySelector('#onetrust-accept-btn-handler'); if (b && b.offsetParent !== null) b.click(); }"
                    )
                except Exception:
                    pass
                if await self._fast_any_visible(join_sels, frame=frame, timeout_ms=250):
                    return True
            await asyncio.sleep(0.4)
        return False

    async def _rename_self_in_call(self, target_name: str) -> None:
        try:
            for frame in self._candidate_frames():
                if not await self._click_first(['button[aria-label*="Participants" i]', 'button:has-text("Participants")'], frame=frame, timeout_ms=2000):
                    continue
                await asyncio.sleep(0.8)
                me_row = frame.locator('li:has-text("(Host, me)"), li:has-text("(Me)")').first
                if await me_row.is_visible(timeout=2000):
                    await me_row.hover()
                    await asyncio.sleep(0.3)
                    if await self._click_first(['button:has-text("More")', 'button[aria-label*="More" i]'], frame=frame, timeout_ms=1500):
                        if await self._click_first(['a:has-text("Rename")', 'button:has-text("Rename")', '[role="menuitem"]:has-text("Rename")'], frame=frame, timeout_ms=1500):
                            inp = frame.locator('#newname, input[id*="name" i], input[type="text"]').last
                            if await inp.is_visible(timeout=1500):
                                await inp.click()
                                await self.page.keyboard.press("Control+A")
                                await inp.fill(target_name)
                                await self._click_first(['button:has-text("Change")', 'button:has-text("OK")', 'button:has-text("Save")'], frame=frame, timeout_ms=1500)
                await self._click_first(['button[aria-label*="Participants" i]'], frame=frame, timeout_ms=1000)
                return
        except Exception:
            pass

    async def _click_join_button(self, join_btn_sels: List[str]) -> bool:
        for frame in self._candidate_frames():
            for sel in join_btn_sels:
                try:
                    loc = frame.locator(sel).first
                    if not await loc.is_visible(timeout=1200):
                        continue
                    cls = ""
                    disabled = False
                    try:
                        cls = (await loc.get_attribute("class", timeout=400) or "").lower()
                        disabled = not await loc.is_enabled(timeout=400)
                    except Exception:
                        pass
                    if disabled or "zm-btn--disabled" in cls:
                        return True
                    await loc.click(timeout=2000)
                    return True
                except Exception:
                    continue
        return False

    async def _is_join_in_progress(self, join_btn_sels: List[str]) -> bool:
        for frame in self._candidate_frames():
            for sel in join_btn_sels:
                try:
                    loc = frame.locator(sel).first
                    if await loc.is_visible(timeout=300):
                        cls = (await loc.get_attribute("class", timeout=300) or "").lower()
                        if "zm-btn--disabled" in cls or not await loc.is_enabled(timeout=300):
                            return True
                except Exception:
                    continue
        return False

    async def _click_sdk_preview_join_if_visible(self) -> bool:
        """Zoom Meeting SDK v6.x displays an in-SDK Mute/Video/Join preview bar before entering."""
        for sel in (
            "button.preview-join-button",
            "#joinBtn",
            'button.zm-btn:has-text("Join")',
            'button[aria-label="Join" i]',
        ):
            for frame in self._candidate_frames():
                try:
                    loc = frame.locator(sel).first
                    if await loc.is_visible(timeout=250) and await loc.is_enabled(timeout=250):
                        await loc.click(timeout=2000)
                        log.info("[zoom] Clicked Zoom Meeting SDK preview Join button (%s).", sel)
                        return True
                except Exception:
                    continue
        return False

    async def _wait_for_sdk_call_entry(self, timeout_sec: int = 180) -> bool:
        deadline = asyncio.get_running_loop().time() + max(1, int(timeout_sec))
        preview_clicked = False
        while asyncio.get_running_loop().time() < deadline:
            if self._is_aborted():
                self._set_join_error("aborted", "Aborted while waiting to enter meeting.")
                return False
            if await self.is_in_call():
                return True
            if await self._check_join_blocked():
                return False
            if not preview_clicked and await self._click_sdk_preview_join_if_visible():
                preview_clicked = True
                await asyncio.sleep(0.6)
                continue
            await asyncio.sleep(1.0)
        if not self.last_join_error:
            self._set_join_error(
                "lobby_timeout",
                f"Bot timed out waiting to be admitted into {self.platform_name} meeting ({timeout_sec}s).",
            )
        return False

    async def join(self, meeting_url: str, bot_name: Optional[str] = None, lobby_timeout_sec: int = 180) -> bool:
        self.bot_name = (bot_name or self.worker.config.bot_name or "AI Interviewer").strip()
        self.last_join_error = ""
        self.last_join_error_code = ""
        if "/meetings/zoom-sdk-bot" in (meeting_url or "").lower():
            await self.worker.open_url(meeting_url)
            if not await self._wait_for_sdk_call_entry(timeout_sec=lobby_timeout_sec):
                return False
            try:
                await asyncio.wait_for(
                    self.page.evaluate(
                        "() => window.__AI_ZOOM_SDK_BRIDGE__ && window.__AI_ZOOM_SDK_BRIDGE__.ensureMediaJoined()"
                    ),
                    timeout=4.0,
                )
            except Exception:
                pass
            await asyncio.sleep(0.8)
            for frame in self._candidate_frames():
                if await self._click_first(
                    ['button.join-audio-by-voip__join-btn', 'button:has-text("Join Audio by Computer")', 'button:has-text("Got it")'],
                    frame=frame,
                    timeout_ms=1200,
                ):
                    await asyncio.sleep(0.4)
                    break
            await self.set_mic_muted(True)
            await self.open_chat()
            return True

        web_url = to_zoom_web_client_url(meeting_url, bot_name=self.bot_name)
        is_host = "/start" in web_url or "zak=" in web_url
        await self.worker.open_url(web_url)
        await self._wait_for_zoom_preview(timeout_sec=35.0, retry_url=None if is_host else web_url)
        if self._is_aborted() or self.last_join_error:
            return False

        join_btn_sels = [
            "button.preview-join-button",
            "#joinBtn",
            'button:has-text("Join")',
            'button:has-text("Start")',
            'button[aria-label="Join" i]',
        ]
        if not await self.is_in_call():
            if not is_host:
                await self._fill_name_strict(self.bot_name, timeout_sec=15.0)
                if self._is_aborted():
                    return False
                pwd = (parse_qs(urlparse(web_url).query).get("pwd") or [""])[0]
                if pwd:
                    for frame in self._candidate_frames():
                        if await self._fill_first(["#input-for-pwd", 'input[type="password"]'], pwd, frame=frame, timeout_ms=1500):
                            break
                clicked = await self._click_join_button(join_btn_sels)
                await asyncio.sleep(2.5)
                if not self._is_aborted() and not await self.is_in_call() and not await self._is_join_in_progress(join_btn_sels):
                    # Retry once if still sitting unsubmitted on the preview form
                    for frame in self._candidate_frames():
                        if await self._any_visible(join_btn_sels, frame=frame, timeout_ms=600):
                            await self._fill_name_strict(self.bot_name, timeout_sec=3.0)
                            if await self._click_join_button(join_btn_sels) or clicked:
                                break
            else:
                for frame in self._candidate_frames():
                    if await self._click_first(["button.preview-join-button", 'button:has-text("Start")', 'button:has-text("Join")'], frame=frame, timeout_ms=4000):
                        break

        if not await self._wait_for_call_entry(timeout_sec=lobby_timeout_sec):
            return False

        # Wait briefly (max 10s) for Zoom's "Joining Meeting..." overlay / [0] participants state to finish settling
        settle_deadline = asyncio.get_running_loop().time() + 10.0
        while asyncio.get_running_loop().time() < settle_deadline:
            if self._is_aborted():
                return False
            for frame in self._candidate_frames():
                await self._click_first(['button:has-text("Got it")', "#onetrust-accept-btn-handler"], frame=frame, timeout_ms=300)
            body_low = ""
            for frame in self._candidate_frames():
                try:
                    body_low += " " + (await frame.evaluate("() => (document.body ? document.body.innerText : '')") or "").lower()
                except Exception:
                    pass
            p_cnt = await self.get_participant_count()
            if "joining meeting" not in body_low and (p_cnt is None or p_cnt >= 1):
                break
            await asyncio.sleep(0.5)
        for frame in self._candidate_frames():
            if await self._click_first(
                ['button.join-audio-by-voip__join-btn', 'button:has-text("Join Audio by Computer")'],
                frame=frame,
                timeout_ms=1500,
            ):
                break
            if await self._click_first(['button[aria-label*="Join Audio" i]'], frame=frame, timeout_ms=2000):
                await asyncio.sleep(0.8)
                await self._click_first(
                    ['button.join-audio-by-voip__join-btn', 'button:has-text("Join Audio by Computer")'],
                    frame=frame,
                    timeout_ms=2000,
                )
                break
        await asyncio.sleep(0.6)
        await self.set_mic_muted(True)
        if is_host:
            await self._rename_self_in_call(self.bot_name)
        await self.open_chat()
        return True

    async def is_in_call(self) -> bool:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None:
            if sdk_state.get("disconnected") or sdk_state.get("hostEnded") or sdk_state.get("removed"):
                return False
            if sdk_state.get("waitingRoom"):
                return False
            if sdk_state.get("joined"):
                return True
            if not sdk_state.get("sdkReady") or "/meetings/zoom-sdk-bot" in (self.page.url or "").lower():
                return False
        if self._is_signin_url():
            return False
        if await self._is_in_waiting_room():
            return False
        prejoin_sels = [
            "#input-for-name",
            "#inputname",
            "#email",
            "#signin_btn_next",
            "button.preview-join-button",
            "#joinBtn",
            "#preview-audio-control-button",
            "#preview-video-control-button",
            ".preview-video__control-button",
        ]
        for frame in self._candidate_frames():
            if await self._fast_any_visible(prejoin_sels, frame=frame, timeout_ms=250):
                return False
        in_call_sels = [
            'button[aria-label*="chat panel" i]',
            'button[aria-label="Chat" i]',
            'button[aria-label*="in-meeting chat" i]',
            'button[aria-label*="Participants" i]',
            'button[aria-label*="particpants" i]',
            'button[aria-label*="Share" i]',
            'div[feature-type="share"]',
            'button[aria-label*="Join Audio" i]',
            'button.join-audio-by-voip__join-btn',
            'button.footer__leave-btn',
            'button[aria-label="Leave" i]',
            'button[aria-label*="start my video" i]',
            'button[aria-label*="stop my video" i]',
            'button[aria-label*="mute my microphone" i]',
            'button[aria-label*="unmute my microphone" i]',
            "#meeting-info-indication",
            ".footer-button-base__button",
        ]
        for frame in self._candidate_frames():
            if await self._fast_any_visible(in_call_sels, frame=frame, timeout_ms=300):
                return True
        return False

    async def open_chat(self) -> bool:
        checks = ['.ProseMirror[contenteditable="true"]', '.tiptap[contenteditable="true"]', 'div[contenteditable="true"][aria-label*="message" i]', 'textarea[placeholder*="Type message" i]', '[data-testid="chat-input"]']
        for frame in self._candidate_frames():
            if await self._any_visible(checks, frame=frame, timeout_ms=500):
                return True
        for frame in self._candidate_frames():
            if await self._click_first(['button[aria-label*="open the chat pane" i]', 'button[aria-label*="chat panel" i]', 'button[aria-label="Chat" i]', 'button:has-text("Chat")'], frame=frame, timeout_ms=2000):
                await asyncio.sleep(0.8)
                return True
        return False

    async def send_chat(self, text: str) -> bool:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None and sdk_state.get("joined"):
            try:
                res = await self.page.evaluate(
                    "(msg) => window.__AI_ZOOM_SDK_BRIDGE__ ? window.__AI_ZOOM_SDK_BRIDGE__.sendChat(msg) : null",
                    text,
                )
                if isinstance(res, dict) and res.get("ok"):
                    self._record_sent_message(text)
                    return True
            except Exception:
                pass
        await self.open_chat()
        sels = ['.ProseMirror[contenteditable="true"]', '.tiptap[contenteditable="true"]', 'div[contenteditable="true"][aria-label*="message" i]', 'div[contenteditable="true"][role="textbox"]', 'textarea[placeholder*="Type message" i]', 'div[contenteditable="true"]']
        btns = ['button.chat-rtf-box__send', 'button[aria-label="send" i]', 'button[aria-label*="Send" i]', 'button[data-testid="send-chat"]']
        for frame in self._candidate_frames():
            if await self._type_and_send(input_selectors=sels, text=text, frame=frame, send_button_selectors=btns):
                return True
        return False

    async def set_mic_muted(self, muted: bool) -> bool:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None and sdk_state.get("joined"):
            try:
                res = await asyncio.wait_for(
                    self.page.evaluate(
                        "(m) => window.__AI_ZOOM_SDK_BRIDGE__ && window.__AI_ZOOM_SDK_BRIDGE__.setMuted ? window.__AI_ZOOM_SDK_BRIDGE__.setMuted(m) : null",
                        bool(muted),
                    ),
                    timeout=4.0,
                )
                if isinstance(res, dict) and res.get("ok"):
                    return True
                if isinstance(res, dict):
                    log.debug("[zoom] SDK setMuted(%s) returned %s; falling back to DOM toggle.", muted, res)
            except asyncio.TimeoutError:
                log.warning("[zoom] SDK setMuted(%s) timed out; falling back to DOM toggle.", muted)
            except Exception:
                pass
        try:
            await self.page.mouse.move(640, 680)
        except Exception:
            pass
        return await super().set_mic_muted(muted)

    async def read_new_messages(self) -> List[ChatMessage]:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None:
            try:
                sdk_items = await asyncio.wait_for(
                    self.page.evaluate(
                        "() => window.__AI_ZOOM_SDK_BRIDGE__ ? window.__AI_ZOOM_SDK_BRIDGE__.drainIncomingChats() : []"
                    ),
                    timeout=4.0,
                )
                if isinstance(sdk_items, list) and sdk_items:
                    raw = [
                        {
                            "id": str(item.get("id") or ""),
                            "sender": str(item.get("sender") or "Candidate").strip(),
                            "text": str(item.get("text") or "").strip(),
                        }
                        for item in sdk_items
                        if isinstance(item, dict) and str(item.get("text") or "").strip()
                    ]
                    if raw:
                        return self._filter_new_messages(raw)
                if "/meetings/zoom-sdk-bot" in (self.page.url or "").lower():
                    return []
            except Exception:
                pass
        try:
            now_ts = asyncio.get_running_loop().time()
            last_try = float(getattr(self, "_last_open_chat_try", 0.0) or 0.0)
            if now_ts - last_try >= 4.0:
                chat_open = False
                input_sels = [
                    '.ProseMirror[contenteditable="true"]',
                    '.tiptap[contenteditable="true"]',
                    'div[contenteditable="true"][aria-label*="message" i]',
                    'textarea[placeholder*="Type message" i]',
                    '[data-testid="chat-input"]',
                ]
                for frame in self._candidate_frames():
                    if await self._fast_any_visible(input_sels, frame=frame, timeout_ms=200):
                        chat_open = True
                        break
                if not chat_open:
                    self._last_open_chat_try = now_ts
                    await self.open_chat()
        except Exception:
            pass
        for frame in self._candidate_frames():
            try:
                raw_items = await frame.evaluate("""() => {
                    const out = [];
                    document.querySelectorAll('.chat-item__chat-info, .new-chat-message__container, .chat-message__container, [data-testid="chat-message"]').forEach((el) => {
                        const s = el.querySelector('.chat-item__sender, .new-chat-message__sender, [data-testid="chat-sender"]');
                        const b = el.querySelector('.chat-message__text-content, .new-chat-message__text-content, [data-testid="chat-text"], [class*="chat-message__text"], [class*="message-content"], [class*="text-content"]');
                        const sender = (s ? s.innerText : "").trim();
                        let text = (b ? b.innerText : "").trim();
                        if (!text) {
                            const rawLines = String(el.innerText || "").split("\\n").map((x) => x.trim()).filter(Boolean);
                            const filtered = rawLines.filter((line) => {
                                if (sender && line.toLowerCase() === sender.toLowerCase()) return false;
                                if (/^\\d{1,2}:\\d{2}(\\s*[ap]m)?$/i.test(line)) return false;
                                if (/^from\\s+.+\\s+to\\s+/i.test(line)) return false;
                                return true;
                            });
                            text = (filtered.length ? filtered[filtered.length - 1] : rawLines.join(" ")).trim();
                        }
                        if (!text) return;
                        if (!el.dataset.botMid) { window.__botSeq = (window.__botSeq || 0) + 1; el.dataset.botMid = "zm_" + window.__botSeq; }
                        out.push({ id: el.getAttribute("data-id") || el.id || el.dataset.botMid, sender, text });
                    });
                    return out;
                }""")
                if raw_items:
                    return self._filter_new_messages(raw_items)
            except Exception:
                pass
        return []

    async def start_screen_share(self) -> bool:
        if await self.worker.is_screen_share_active():
            return True
        try:
            await self.page.mouse.move(640, 680)
        except Exception:
            pass
        is_sdk_runner = "/meetings/zoom-sdk-bot" in (self.page.url or "").lower()
        # Click the outer Zoom wrapper <div feature-type="share"> first on web client because inner button can have pointer-events: none
        share_btns = [
            'div[feature-type="share"]',
            'div.sharing-entry-button-container',
            '#sharing-entry-button-container-dropdown',
            'button[aria-label*="Share Screen" i]',
            'button[aria-label="Share" i]',
            'button.sharing-entry-button__btn',
        ]
        confirm_sels = [
            'button:has-text("Share")',
            'button:has-text("Entire Screen")',
            '[role="menuitem"]:has-text("Screen")',
            '[role="menuitem"]:has-text("Share")',
            'button:has-text("Continue")',
            'button:has-text("Screen")',
            '[role="button"]:has-text("Screen")',
        ]
        for frame in self._candidate_frames():
            await self._click_first(['button:has-text("Got it")', 'button.whiteboard-window__close'], frame=frame, timeout_ms=250)
            share_disabled = False
            wait_checks = 6 if is_sdk_runner else 1
            for chk in range(wait_checks):
                try:
                    share_disabled = bool(
                        await frame.evaluate(
                            "() => !!document.querySelector('div[feature-type=\"share\"] .footer-button--disable, #sharing-entry-button-container-dropdown.footer-button--disable')"
                        )
                    )
                except Exception:
                    share_disabled = False
                if not share_disabled or chk == wait_checks - 1:
                    break
                await asyncio.sleep(0.5)
            if share_disabled:
                log.info("[zoom] Screen share is currently disabled by meeting host policy; skipping share click.")
                return False

            if is_sdk_runner:
                try:
                    sdk_clicked = bool(
                        await frame.evaluate(
                            """() => {
                                const btn = document.querySelector('#sharing-entry-button-container-dropdown button, div[feature-type="share"] button[aria-label*="Share" i], button[aria-label="Share" i]');
                                if (!btn || btn.offsetParent === null) return false;
                                btn.click();
                                return true;
                            }"""
                        )
                    )
                except Exception:
                    sdk_clicked = False
                if sdk_clicked:
                    await asyncio.sleep(0.4)
                    if await self.worker.wait_for_screen_share(timeout_sec=2.5):
                        log.info("[zoom] Screen share started cleanly via Zoom SDK toggle.")
                        return True

            clicked = await self._click_first(share_btns, frame=frame, timeout_ms=700)
            if not clicked:
                try:
                    clicked = bool(
                        await frame.evaluate(
                            """() => {
                                const el = document.querySelector('#sharing-entry-button-container-dropdown button, div[feature-type="share"] button, div[feature-type="share"], div.sharing-entry-button-container, button[aria-label="Share" i], button[aria-label*="Share Screen" i]');
                                if (!el || el.offsetParent === null) return false;
                                if (el.querySelector && el.querySelector('.footer-button--disable')) return false;
                                el.click();
                                return true;
                            }"""
                        )
                    )
                except Exception:
                    clicked = False
            if not clicked:
                continue
            await asyncio.sleep(0.4)
            if await self._any_body_phrase(
                ("host disabled participant screen sharing", "disabled participant screen", "only host can share"),
                frames=self._candidate_frames(),
            ):
                await self._click_first(['button:has-text("OK")', 'button:has-text("Close")'], frame=frame, timeout_ms=700)
                return False
            if await self.worker.wait_for_screen_share(timeout_sec=1.5):
                log.info("[zoom] Screen share started cleanly.")
                return True
            for c_frame in self._candidate_frames():
                await self._click_first(confirm_sels, frame=c_frame, timeout_ms=700)
            if await self.worker.wait_for_screen_share(timeout_sec=2.0):
                log.info("[zoom] Screen share started cleanly after confirmation click.")
                return True
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None and sdk_state.get("joined"):
            try:
                res = await self.page.evaluate(
                    "() => window.__AI_ZOOM_SDK_BRIDGE__ ? window.__AI_ZOOM_SDK_BRIDGE__.startScreenShare() : null"
                )
                if isinstance(res, dict) and res.get("ok") and await self.worker.wait_for_screen_share(timeout_sec=2.0):
                    return True
            except Exception:
                pass
        return False

    async def get_participant_count(self) -> Optional[int]:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None and sdk_state.get("joined"):
            try:
                attendees = await self.page.evaluate(
                    "() => window.__AI_ZOOM_SDK_BRIDGE__ ? window.__AI_ZOOM_SDK_BRIDGE__.refreshAttendees(true) : []"
                )
                if isinstance(attendees, list) and len(attendees) > 0:
                    return len(attendees)
            except Exception:
                pass
        sels = [
            ".footer-button__number-counter",
            'span[class*="number-counter"]',
            'button[aria-label*="Participants" i]',
            'button[aria-label*="particpants" i]',
            '[data-testid="participant-count"]',
        ]
        for frame in self._candidate_frames():
            cnt = await self._extract_count_from_selectors(sels, frame=frame, allow_hidden=True)
            if cnt is not None:
                return cnt
        # Wake auto-hiding Zoom toolbar and retry once
        try:
            await self.page.mouse.move(640, 680)
        except Exception:
            pass
        for frame in self._candidate_frames():
            cnt = await self._extract_count_from_selectors(sels, frame=frame, allow_hidden=True)
            if cnt is not None:
                return cnt
        return None

    async def has_everyone_else_left(self) -> bool:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None:
            if sdk_state.get("hostEnded") or sdk_state.get("removed") or sdk_state.get("disconnected"):
                return True
        for frame in self._candidate_frames():
            if await self._any_visible(
                [
                    ':has-text("You are the only participant")',
                    ':has-text("Waiting for others to join")',
                    ':has-text("This meeting has been ended by host")',
                ],
                frame=frame,
                timeout_ms=250,
            ):
                return True
        return False

    async def admit_waiting_participants(self) -> bool:
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None and sdk_state.get("joined"):
            try:
                res = await self.page.evaluate(
                    "() => window.__AI_ZOOM_SDK_BRIDGE__ ? window.__AI_ZOOM_SDK_BRIDGE__.admitAll() : null"
                )
                if isinstance(res, dict) and res.get("ok"):
                    return True
            except Exception:
                pass
        for frame in self._candidate_frames():
            if await self._click_first(['button:has-text("Admit all")', 'button:has-text("Admit")'], frame=frame, timeout_ms=400):
                return True
        return False

    async def leave(self) -> None:
        try:
            stop_fn = getattr(self.worker, "stop_screen_share", None)
            if callable(stop_fn):
                await stop_fn()
        except Exception:
            pass
        sdk_state = await self._get_sdk_state()
        if sdk_state is not None:
            try:
                await asyncio.wait_for(
                    self.page.evaluate(
                        "() => window.__AI_ZOOM_SDK_BRIDGE__ ? window.__AI_ZOOM_SDK_BRIDGE__.leave() : null"
                    ),
                    timeout=2.5,
                )
                await asyncio.sleep(0.3)
                return
            except Exception:
                pass
        try:
            await self.page.mouse.move(640, 680)
        except Exception:
            pass
        for frame in self._candidate_frames():
            await self._click_first(['button:has-text("Stop Share")', 'button[aria-label*="Stop Share" i]'], frame=frame, timeout_ms=500)
            if await self._click_first(['button[aria-label*="Leave" i]', 'button[aria-label*="End" i]', 'button.footer__leave-btn'], frame=frame, timeout_ms=2000):
                await asyncio.sleep(0.5)
                await self._click_first(['button:has-text("End Meeting for All")', 'button:has-text("Leave Meeting")', 'button:has-text("Leave")'], frame=frame, timeout_ms=2000)
                return
