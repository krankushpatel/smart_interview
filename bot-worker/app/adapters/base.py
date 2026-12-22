"""Base Platform Adapter interface and resilient Playwright helpers."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, List, Optional, Sequence, Union

from playwright.async_api import Frame, Page

if TYPE_CHECKING:
    from ..browser_worker import BrowserWorker

log = logging.getLogger("bot_worker.adapters")
FrameOrPage = Union[Page, Frame]


@dataclass
class ChatMessage:
    sender: str
    text: str
    timestamp: float
    msg_id: str


class BasePlatformAdapter(ABC):
    platform_name: str = "generic"

    def __init__(self, worker: "BrowserWorker") -> None:
        self.worker = worker
        self.bot_name: str = worker.config.bot_name
        self._seen_msg_ids: set[str] = set()
        self._sent_texts: list[tuple[str, float]] = []
        self._abort_check: Optional[Callable[[], bool]] = None
        self.last_join_error: str = ""
        self.last_join_error_code: str = ""

    def _set_join_error(self, code: str, message: str) -> None:
        self.last_join_error_code = code
        self.last_join_error = message

    def _all_frames(self) -> List[FrameOrPage]:
        return [self.page]

    async def _any_body_phrase(
        self,
        needles: Sequence[str],
        *,
        frames: Optional[Sequence[FrameOrPage]] = None,
    ) -> bool:
        targets = frames if frames is not None else self._all_frames()
        low_needles = [n.lower() for n in needles if n]
        for frame in targets:
            try:
                body = (await frame.evaluate("() => (document.body ? document.body.innerText : '')") or "").lower()
            except Exception:
                continue
            if any(n in body for n in low_needles):
                return True
        return False

    async def _match_blocker_phrases(
        self,
        rules: Sequence[tuple[str, str, str]],
        *,
        frames: Optional[Sequence[FrameOrPage]] = None,
    ) -> bool:
        targets = frames if frames is not None else self._all_frames()
        for frame in targets:
            try:
                body = (await frame.evaluate("() => (document.body ? document.body.innerText : '')") or "").lower()
            except Exception:
                continue
            for needle, code, msg in rules:
                if needle.lower() in body:
                    self._set_join_error(code, msg)
                    log.warning("[%s] %s (%s)", self.platform_name, msg, code)
                    return True
        return False

    def set_abort_check(self, fn: Callable[[], bool]) -> None:
        self._abort_check = fn

    def _is_aborted(self) -> bool:
        try:
            return bool(self._abort_check and self._abort_check())
        except Exception:
            return False

    async def _check_join_blocked(self) -> bool:
        return False

    @property
    def page(self) -> Page:
        if not self.worker.page:
            raise RuntimeError("BrowserWorker page is not initialized")
        return self.worker.page

    def _active_frame(self) -> FrameOrPage:
        return self.page

    @abstractmethod
    async def join(self, meeting_url: str, bot_name: Optional[str] = None, lobby_timeout_sec: int = 180) -> bool:
        ...

    @abstractmethod
    async def open_chat(self) -> bool:
        ...

    @abstractmethod
    async def send_chat(self, text: str) -> bool:
        ...

    @abstractmethod
    async def read_new_messages(self) -> List[ChatMessage]:
        ...

    @abstractmethod
    async def is_in_call(self) -> bool:
        ...

    @abstractmethod
    async def leave(self) -> None:
        ...

    async def start_screen_share(self) -> bool:
        return False

    async def get_participant_count(self) -> Optional[int]:
        return None

    async def has_everyone_else_left(self) -> bool:
        return False

    async def admit_waiting_participants(self) -> bool:
        return False

    def _mic_frames(self) -> List[FrameOrPage]:
        return [self.page]

    async def set_camera_enabled(self, enabled: bool) -> bool:
        """Explicitly turn the bot's meeting camera on or off without blind toggling."""
        js_fn = """(wantOn) => {
            const sels = [
                'button[aria-label*="camera" i]',
                'button[aria-label*="video" i]',
                'button[data-tid="toggle-video"]',
                '#video-button',
                'button[jsname="BOHaEe"]'
            ];
            const seen = new Set();
            for (const sel of sels) {
                for (const el of Array.from(document.querySelectorAll(sel))) {
                    if (seen.has(el)) continue;
                    seen.add(el);
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0 || el.disabled) continue;
                    const label = (
                        el.getAttribute('aria-label') ||
                        el.getAttribute('title') ||
                        el.innerText ||
                        ''
                    ).toLowerCase().trim();
                    if (!label && el.id !== 'video-button') continue;
                    if (/video settings|more video|background|blur|effects|choose virtual|select camera/i.test(label)) {
                        continue;
                    }
                    const pressed = el.getAttribute('aria-pressed');
                    const turnOnAction = /\\b(?:start|enable)\\s+(?:my\\s+)?(?:video|camera)\\b|\\bturn\\s+on\\s+(?:my\\s+)?(?:camera|video)\\b|\\bturn\\s+(?:my\\s+)?(?:camera|video)\\s+on\\b/i.test(label);
                    const turnOffAction = /\\b(?:stop|disable)\\s+(?:my\\s+)?(?:video|camera)\\b|\\bturn\\s+off\\s+(?:my\\s+)?(?:camera|video)\\b|\\bturn\\s+(?:my\\s+)?(?:camera|video)\\s+off\\b/i.test(label);
                    const offMatch = turnOnAction || (!turnOffAction && /\\b(?:camera|video)(?:\\s+is)?\\s+off\\b/i.test(label));
                    const onMatch = turnOffAction || (!turnOnAction && /\\b(?:camera|video)(?:\\s+is)?\\s+on\\b/i.test(label));
                    const looksOff = (offMatch && !onMatch)
                        || (!onMatch && pressed === 'false' && /camera|video/i.test(label));
                    const looksOn = (onMatch && !offMatch)
                        || (!offMatch && pressed === 'true' && /camera|video/i.test(label));

                    if (wantOn && looksOff) {
                        el.click();
                        return { clicked: true, label, cameraOn: true };
                    }
                    if (!wantOn && looksOn) {
                        el.click();
                        return { clicked: true, label, cameraOn: false };
                    }
                }
            }
            return { clicked: false };
        }"""
        for target in self._mic_frames():
            try:
                res = await target.evaluate(js_fn, enabled)
                if isinstance(res, dict) and res.get("clicked"):
                    return True
            except Exception:
                continue
        return False

    async def set_mic_muted(self, muted: bool) -> bool:
        """Explicitly mute or unmute the bot's meeting microphone without blind toggling."""
        try:
            await self.page.mouse.move(640, 680)
        except Exception:
            pass
        js_fn = """(wantMuted) => {
            const sels = [
                'button[aria-label*="microphone" i]',
                'button[aria-label*="audio" i]',
                'button[aria-label*="mute" i]',
                'button[data-tid="toggle-mute"]',
                'button[data-tid="microphone-button"]',
                '#mic-button',
                '#microphone-button',
                'button[jsname="hw0c9"]'
            ];
            const seen = new Set();
            for (const sel of sels) {
                for (const el of Array.from(document.querySelectorAll(sel))) {
                    if (seen.has(el)) continue;
                    seen.add(el);
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0 || el.disabled) continue;
                    const label = (
                        el.getAttribute('aria-label') ||
                        el.getAttribute('title') ||
                        el.innerText ||
                        ''
                    ).toLowerCase().trim();
                    const isExplicitMicId = el.id === 'microphone-button' || el.id === 'mic-button' || el.getAttribute('data-tid') === 'microphone-button';
                    if (!label && !isExplicitMicId) continue;
                    if (/more audio|audio settings|join audio|leave audio|computer audio|switch audio|select microphone|audio option/i.test(label)) {
                        continue;
                    }
                    const pressed = el.getAttribute('aria-pressed');
                    const unmuteAction = /\\bunmute\\b|\\bturn\\s+on\\s+(?:my\\s+)?(?:mic|microphone|audio)\\b|\\bturn\\s+(?:my\\s+)?(?:mic|microphone|audio)\\s+on\\b/i.test(label);
                    const muteAction = /\\bmute\\b|\\bturn\\s+off\\s+(?:my\\s+)?(?:mic|microphone|audio)\\b|\\bturn\\s+(?:my\\s+)?(?:mic|microphone|audio)\\s+off\\b/i.test(label);
                    const mutedMatch = unmuteAction || (!muteAction && /\\b(?:mic|microphone|audio)(?:\\s+is)?\\s+off\\b|\\bmicrophone\\s+muted\\b|\\bmuted\\b/i.test(label));
                    const unmutedMatch = muteAction || (!unmuteAction && /\\b(?:mic|microphone|audio)(?:\\s+is)?\\s+on\\b/i.test(label));
                    const looksMuted = (mutedMatch && !unmutedMatch)
                        || (!unmutedMatch && pressed === 'true' && /mute|mic/i.test(label));
                    const looksUnmuted = (unmutedMatch && !mutedMatch)
                        || (!mutedMatch && pressed === 'false' && /mic|audio|mute/i.test(label));

                    if (!wantMuted && looksMuted) {
                        el.click();
                        return { clicked: true, label, muted: false };
                    }
                    if (wantMuted && looksUnmuted) {
                        el.click();
                        return { clicked: true, label, muted: true };
                    }
                }
            }
            return { clicked: false };
        }"""
        for target in self._mic_frames():
            try:
                res = await target.evaluate(js_fn, muted)
                if isinstance(res, dict) and res.get("clicked"):
                    return True
            except Exception:
                continue
        return False

    async def _extract_count_from_selectors(
        self,
        selectors: Sequence[str],
        *,
        frame: Optional[FrameOrPage] = None,
        allow_hidden: bool = False,
    ) -> Optional[int]:
        target = frame or self._active_frame()
        for sel in selectors:
            try:
                loc = target.locator(sel).first
                if not allow_hidden and not await loc.is_visible(timeout=350):
                    continue
                if allow_hidden and await loc.count() == 0:
                    continue
                raw_txt = (
                    await loc.text_content(timeout=350)
                    if allow_hidden
                    else await loc.inner_text(timeout=350)
                )
                txt = (raw_txt or "").strip()
                aria = (await loc.get_attribute("aria-label", timeout=350) or "").strip()
                for src in (txt, aria):
                    m = re.search(r"\b(\d+)\b", src or "")
                    if m:
                        val = int(m.group(1))
                        if val >= 1:
                            return val
            except Exception:
                continue
        return None

    async def _extract_count_from_button_parents(
        self,
        button_css: str,
        *,
        frame: Optional[FrameOrPage] = None,
    ) -> Optional[int]:
        target = frame or self._active_frame()
        try:
            val = await target.evaluate(
                """(css) => {
                    const btns = Array.from(document.querySelectorAll(css));
                    for (const b of btns) {
                        const wrap = b.parentElement;
                        const sources = [b.getAttribute("aria-label") || "", b.innerText || "", wrap ? (wrap.innerText || "") : ""];
                        for (const s of sources) {
                            const m = s.match(/\\b(\\d+)\\b/);
                            if (m) {
                                const n = parseInt(m[1], 10);
                                if (n >= 1) return n;
                            }
                        }
                    }
                    return null;
                }""",
                button_css,
            )
            if isinstance(val, int) and val >= 1:
                return val
        except Exception:
            pass
        return None

    async def _click_first(
        self,
        selectors: Sequence[str],
        *,
        frame: Optional[FrameOrPage] = None,
        timeout_ms: int = 2000,
    ) -> bool:
        target = frame or self._active_frame()
        for sel in selectors:
            try:
                loc = target.locator(sel).first
                if await loc.is_visible(timeout=timeout_ms):
                    await loc.click(timeout=timeout_ms)
                    return True
            except Exception:
                continue
        return False

    async def _fill_first(
        self,
        selectors: Sequence[str],
        value: str,
        *,
        frame: Optional[FrameOrPage] = None,
        timeout_ms: int = 2000,
        type_delay_ms: int = 0,
    ) -> bool:
        target = frame or self._active_frame()
        for sel in selectors:
            try:
                loc = target.locator(sel).first
                if await loc.is_visible(timeout=timeout_ms):
                    await loc.click(timeout=timeout_ms)
                    if type_delay_ms > 0 and hasattr(loc, "press_sequentially"):
                        await loc.fill("", timeout=timeout_ms)
                        await loc.press_sequentially(
                            value,
                            delay=type_delay_ms,
                            timeout=max(timeout_ms, len(value) * type_delay_ms + 2000),
                        )
                    else:
                        await loc.fill(value, timeout=timeout_ms)
                    return True
            except Exception:
                continue
        return False

    async def _any_visible(
        self,
        selectors: Sequence[str],
        *,
        frame: Optional[FrameOrPage] = None,
        timeout_ms: int = 600,
    ) -> bool:
        target = frame or self._active_frame()
        for sel in selectors:
            try:
                if await target.locator(sel).first.is_visible(timeout=timeout_ms):
                    return True
            except Exception:
                continue
        return False

    async def _fast_any_visible(
        self,
        selectors: Sequence[str],
        *,
        frame: Optional[FrameOrPage] = None,
        timeout_ms: int = 350,
    ) -> bool:
        """Check pure CSS selectors in a single JS round-trip, falling back to Playwright locators for mocks or :has-text."""
        target = frame or self._active_frame()
        css_sels = [s for s in selectors if ":has-text(" not in s and ":text(" not in s]
        pw_sels = [s for s in selectors if ":has-text(" in s or ":text(" in s]
        if css_sels:
            try:
                ev = await target.evaluate(
                    """(sels) => {
                        for (const sel of sels) {
                            try {
                                const els = document.querySelectorAll(sel);
                                for (const el of els) {
                                    const st = getComputedStyle(el);
                                    const r = el.getBoundingClientRect();
                                    if (st && st.visibility !== 'hidden' && st.display !== 'none' && r && r.width > 0 && r.height > 0) {
                                        return true;
                                    }
                                }
                            } catch {}
                        }
                        return false;
                    }""",
                    css_sels,
                )
                if ev is True:
                    return True
                if ev is False:
                    if not pw_sels:
                        return False
                    return await self._any_visible(pw_sels, frame=target, timeout_ms=timeout_ms)
            except Exception:
                pass
        return await self._any_visible(selectors, frame=target, timeout_ms=timeout_ms)

    async def _wait_for_call_entry(self, timeout_sec: int = 180, poll_interval: float = 2.0) -> bool:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if self._is_aborted():
                self._set_join_error("aborted", "Aborted while waiting to enter meeting.")
                return False
            if await self.is_in_call():
                return True
            if await self._check_join_blocked():
                return False
            await asyncio.sleep(poll_interval)
        if not self.last_join_error:
            self._set_join_error(
                "lobby_timeout",
                f"Bot timed out waiting to be admitted into {self.platform_name} meeting ({timeout_sec}s).",
            )
        return False

    def _record_sent_message(self, text: str) -> None:
        now = time.time()
        norm = " ".join(text.strip().lower().split())
        self._sent_texts.append((norm, now))
        self._sent_texts = [(t, ts) for t, ts in self._sent_texts if now - ts < 120]

    def _is_own_message(self, sender: str, text: str) -> bool:
        clean = (text or "").strip().lower().rstrip(".,!? ")
        if clean in ("/skip", "skip", "/submit", "submit", "/next", "next", "/repeat", "repeat", "/end", "end", "/start", "start"):
            return False
        s_low = (sender or "").strip().lower()
        b_low = (self.bot_name or "interviewer").strip().lower()
        if s_low in ("you", "me", b_low) or (b_low and b_low in s_low):
            return True
        norm = " ".join((text or "").strip().lower().split())
        if not norm:
            return True
        return any(norm == s or (len(norm) > 15 and norm in s) for s, _ in self._sent_texts)

    def _filter_new_messages(self, raw_items: List[dict[str, Any]]) -> List[ChatMessage]:
        new_msgs: List[ChatMessage] = []
        now = time.time()
        for idx, item in enumerate(raw_items):
            sender = str(item.get("sender") or "").strip()
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            raw_id = str(item.get("id") or "").strip()
            if not raw_id:
                raw_id = f"{self.platform_name}_{hashlib.sha1(f'{idx}|{sender}|{text}'.encode('utf-8')).hexdigest()[:16]}"
            if raw_id in self._seen_msg_ids:
                continue
            self._seen_msg_ids.add(raw_id)
            if self._is_own_message(sender, text):
                continue
            new_msgs.append(ChatMessage(sender=sender or "Candidate", text=text, timestamp=now, msg_id=raw_id))
        return new_msgs

    async def _type_and_send(
        self,
        input_selectors: Sequence[str],
        text: str,
        *,
        frame: Optional[FrameOrPage] = None,
        send_button_selectors: Sequence[str] = (),
    ) -> bool:
        target = frame or self._active_frame()
        for sel in input_selectors:
            try:
                loc = target.locator(sel).first
                if not await loc.is_visible(timeout=1500):
                    continue
                await loc.click(timeout=3000)
                await asyncio.sleep(0.1)
                tag = await loc.evaluate("(el) => el.tagName.toLowerCase()")
                is_ce = await loc.evaluate("(el) => Boolean(el.isContentEditable)")
                if tag in ("textarea", "input") and not is_ce:
                    await loc.fill(text, timeout=3000)
                else:
                    lines = text.splitlines()
                    for i, line in enumerate(lines):
                        if line:
                            await self.page.keyboard.insert_text(line)
                        if i < len(lines) - 1:
                            await self.page.keyboard.press("Shift+Enter")
                await asyncio.sleep(0.2)
                sent = False
                for btn_sel in send_button_selectors:
                    try:
                        btn = target.locator(btn_sel).first
                        if await btn.is_visible(timeout=800):
                            if not await btn.is_enabled(timeout=800):
                                await asyncio.sleep(0.2)
                            if await btn.is_enabled(timeout=800):
                                await btn.click(timeout=2000)
                                sent = True
                                break
                    except Exception:
                        continue
                if not sent:
                    await self.page.keyboard.press("Enter")
                self._record_sent_message(text)
                return True
            except Exception as exc:
                log.warning("[%s] _type_and_send failed for %s: %s", self.platform_name, sel, exc)
                continue
        log.warning("[%s] _type_and_send exhausted all selectors; message dropped.", self.platform_name)
        return False
