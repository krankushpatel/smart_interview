"""Google Meet & Microsoft Teams Web Adapters + URL Router."""
from __future__ import annotations

import asyncio
import logging
from typing import List, Optional

from .base import BasePlatformAdapter, ChatMessage
from .zoom_web import ZoomWebAdapter

log = logging.getLogger("bot_worker.adapters.meet_teams")


class GoogleMeetAdapter(BasePlatformAdapter):
    platform_name = "google_meet"

    def _has_google_session_configured(self) -> bool:
        cfg = getattr(self.worker, "config", None)
        if not cfg:
            return False
        return bool(
            isinstance(getattr(cfg, "storage_state", None), dict)
            or (getattr(cfg, "storage_state_path", "") or "").strip()
        )

    async def _is_in_waiting_room(self) -> bool:
        return await self._any_body_phrase(
            (
                "asking to be let in",
                "you'll join the call when someone lets you in",
                "someone will let you in soon",
            )
        )

    async def _check_join_blocked(self) -> bool:
        cur_url = ""
        try:
            cur_url = (self.page.url or "").lower()
        except Exception:
            cur_url = ""
        if any(tok in cur_url for tok in ("accounts.google.com", "/v3/signin", "/signin")):
            msg = (
                "Google Meet redirected to Google Sign-In (uploaded bot session expired — please re-upload session JSON in Super Admin)."
                if self._has_google_session_configured()
                else "Google Meet redirected to Google Sign-In (guest access disabled by organizer)."
            )
            self._set_join_error("auth_required", msg)
            return True
        join_blocked_msg = (
            "Google Meet blocked the bot from joining this video call (uploaded Google session may be expired or signed out — re-upload via save_gmeet_session.bat and click Test Bot Session)."
            if self._has_google_session_configured()
            else "Google Meet blocked the bot from joining this video call (upload a signed-in Google Meet session JSON in Super Admin)."
        )
        fatal_phrases = (
            ("you can't join this video call", "join_blocked", join_blocked_msg),
            ("asking to be let in isn't available", "auth_required", "Google Meet disabled guest knocking; signed-in account required."),
            ("no one responded to your request", "admit_denied", "No host admitted the bot into the Google Meet call."),
            ("your request to join was denied", "admit_denied", "Host denied the bot's request to join Google Meet."),
            ("check your meeting code", "invalid_meeting", "Google Meet reported an invalid meeting code."),
            ("this call has ended", "meeting_ended", "Google Meet call has already ended."),
            ("verify it's you", "captcha_blocked", "Google requested account verification."),
            ("not a robot", "captcha_blocked", "Google triggered a CAPTCHA / anti-bot verification check."),
        )
        if await self._match_blocker_phrases(fatal_phrases):
            return True

        try:
            body_l = (await self.page.evaluate("() => (document.body ? document.body.innerText : '')") or "").lower()
        except Exception:
            body_l = ""
        if "sign in to join" in body_l:
            has_guest_btn = "continue as guest" in body_l
            if self._has_google_session_configured():
                self._set_join_error(
                    "auth_required",
                    "Google Meet bot session expired or not signed in — re-upload fresh session JSON in Super Admin.",
                )
                return True
            if not has_guest_btn:
                self._set_join_error("auth_required", "Google Meet requires a signed-in Google account.")
                return True
        return False

    async def join(self, meeting_url: str, bot_name: Optional[str] = None, lobby_timeout_sec: int = 180) -> bool:
        self.bot_name = bot_name or self.worker.config.bot_name
        self.last_join_error = ""
        self.last_join_error_code = ""
        log.info("[GoogleMeet] Opening meeting URL: %s", meeting_url)
        await self.worker.open_url(meeting_url)
        await asyncio.sleep(1.5)
        if await self._check_join_blocked():
            return False
        await self._click_first(['button:has-text("Got it")', 'button:has-text("Dismiss")'], timeout_ms=1500)

        name_selectors = [
            'input[aria-label="Your name"]',
            'input[aria-label="Enter your name"]',
            'input[placeholder*="Your name" i]',
            'input[placeholder*="Enter your name" i]',
            'input[type="text"]',
        ]
        join_btn_selectors = [
            'button:has-text("Join now")',
            'button:has-text("Ask to join")',
            'button:has-text("Join anyway")',
            'button[jsname="Qx7uuf"]',
        ]

        loop = asyncio.get_running_loop()
        started_at = loop.time()
        deadline = started_at + 20.0
        while loop.time() < deadline:
            if self._is_aborted() or await self._check_join_blocked():
                return False
            if not self._has_google_session_configured():
                if await self._click_first(['button:has-text("Continue as guest")', '[role="button"]:has-text("Continue as guest")'], timeout_ms=400):
                    await asyncio.sleep(0.6)
            if await self._fill_first(name_selectors, self.bot_name, timeout_ms=800, type_delay_ms=75):
                break
            still_loading = await self._any_body_phrase(("getting ready...",))
            if (not still_loading or (loop.time() - started_at) >= 3.0) and await self._any_visible(
                ['button:has-text("Join now")', 'button:has-text("Ask to join")'],
                timeout_ms=400,
            ):
                break
            await asyncio.sleep(0.4)

        await asyncio.sleep(1.0)
        if self._is_aborted() or await self._check_join_blocked():
            return False

        clicked_join = await self._click_first(join_btn_selectors, timeout_ms=5000)
        log.info("[GoogleMeet] Join button clicked=%s; waiting for call entry (timeout=%ss)", clicked_join, lobby_timeout_sec)
        if not await self._wait_for_call_entry(timeout_sec=lobby_timeout_sec):
            return False
        log.info("[GoogleMeet] Entered call UI successfully")
        await asyncio.sleep(1.0)
        try:
            await asyncio.wait_for(
                self._click_first(
                    ['button:has-text("Got it")', 'button:has-text("Dismiss")', 'button[aria-label="Close" i][jsname="plIjzf"]'],
                    timeout_ms=1200,
                ),
                timeout=6.0,
            )
        except Exception as exc:
            log.warning("[GoogleMeet] Post-join dismiss timed out/skipped: %s", exc)
        try:
            muted_ok = await asyncio.wait_for(self.set_mic_muted(True), timeout=8.0)
            log.info("[GoogleMeet] Initial mic mute ok=%s", muted_ok)
        except Exception as exc:
            log.warning("[GoogleMeet] Initial mic mute timed out/skipped: %s", exc)
        try:
            chat_ok = await asyncio.wait_for(self.open_chat(), timeout=8.0)
            log.info("[GoogleMeet] Initial open_chat ok=%s", chat_ok)
        except Exception as exc:
            log.warning("[GoogleMeet] Initial open_chat timed out/skipped: %s", exc)
        return True

    async def is_in_call(self) -> bool:
        if await self._is_in_waiting_room():
            return False
        return await self._any_visible(
            [
                'button[aria-label*="Leave call" i]',
                'button[aria-label*="Chat with everyone" i]',
                'button[aria-label*="In-call messages" i]',
                'button[aria-label*="Share screen" i]',
                'button[aria-label*="Show everyone" i]',
                'button[aria-label*="Present now" i]',
                'button[data-testid="leave-call"]',
            ],
            timeout_ms=700,
        )

    async def is_chat_open(self) -> bool:
        try:
            return bool(await self.page.evaluate("""() => {
                const i = document.querySelector(
                    'textarea[name="chatTextInput"], textarea[aria-label*="Send a message" i], textarea[aria-label*="message" i], textarea[jsname="YPqjbf"], [data-testid="chat-input"]'
                );
                return Boolean(i && i.offsetParent !== null);
            }"""))
        except Exception:
            return False

    async def open_chat(self) -> bool:
        if await self.is_chat_open():
            return True
        chat_btn_sels = [
            'button[aria-label*="Chat with everyone" i]',
            'button[aria-label*="In-call messages" i]',
            'button[data-panel-id="2"]',
            'button[aria-label*="Chat" i]',
        ]
        ok = await self._click_first(chat_btn_sels, timeout_ms=1500)
        if ok:
            await asyncio.sleep(0.45)
            if await self.is_chat_open():
                return True
        await self._click_first(
            ['button[aria-label="Close" i][jsname="plIjzf"]', 'button:has-text("Got it")', 'button:has-text("Dismiss")'],
            timeout_ms=600,
        )
        if await self._click_first(chat_btn_sels, timeout_ms=1200):
            await asyncio.sleep(0.45)
        return await self.is_chat_open()

    async def send_chat(self, text: str) -> bool:
        await self.open_chat()
        return await self._type_and_send(
            input_selectors=[
                'textarea[aria-label*="Send a message" i]',
                'textarea[jsname="YPqjbf"]',
                'textarea[aria-label*="message" i]',
                'textarea[name="chatTextInput"]',
                'textarea',
            ],
            text=text,
            send_button_selectors=[
                'button[aria-label*="Send a message" i]',
                'button[jsname="SoqoBf"]',
                'button[aria-label*="Send" i]',
                'button[jsname="sohScb"]',
            ],
        )

    async def read_new_messages(self) -> List[ChatMessage]:
        try:
            if not await self.is_chat_open():
                now_ts = asyncio.get_running_loop().time()
                last_try = float(getattr(self, "_last_open_chat_try", 0.0) or 0.0)
                if now_ts - last_try >= 3.0:
                    self._last_open_chat_try = now_ts
                    await self.open_chat()

            raw_items = await self.page.evaluate("""() => {
                const out = [];
                const seenBodyEls = new Set();

                // Current Google Meet DOM (2025/2026): div[data-message-id] > ... > [jsname="dTKtvb"]
                document.querySelectorAll('div[data-message-id], [role="listitem"][data-message-id]').forEach((wrap) => {
                    const msgId = wrap.getAttribute("data-message-id") || "";
                    const bodyEl =
                        wrap.querySelector('[jsname="dTKtvb"], .oIy2qc, [data-message-text], [data-testid="chat-text"], [jsname="W297wb"]') ||
                        wrap.querySelector('.ptNLrf');
                    if (!bodyEl) return;
                    seenBodyEls.add(bodyEl);
                    const text = (bodyEl.getAttribute("data-message-text") || bodyEl.innerText || "").trim();
                    if (!text) return;

                    const group = wrap.closest('.aops0b, [data-sender-name], [role="listitem"]');
                    let sender = wrap.getAttribute("data-sender-name") || (group ? (group.getAttribute("data-sender-name") || "") : "");
                    if (!sender && group) {
                        const hdr = group.querySelector('.HNucUd, .poLwUe, .YTbUzc');
                        if (hdr) {
                            const clone = hdr.cloneNode(true);
                            clone.querySelectorAll('.MuzmKe, [jsname="biJjHb"]').forEach((t) => t.remove());
                            sender = (clone.innerText || "").trim();
                        }
                    }
                    out.push({ id: msgId, sender: sender || "Candidate", text });
                });

                // Legacy Meet selector fallback
                document.querySelectorAll('.oIy2qc, [data-message-text], [data-testid="chat-text"], [jsname="W297wb"]').forEach((b) => {
                    if (seenBodyEls.has(b) || b.closest('div[data-message-id]')) return;
                    const text = (b.getAttribute("data-message-text") || b.innerText || "").trim();
                    if (!text) return;
                    if (!b.dataset.botMid) { window.__botSeq = (window.__botSeq || 0) + 1; b.dataset.botMid = "gm_" + window.__botSeq; }
                    const parent = b.closest('[data-sender-name], [role="listitem"]') || b.parentElement;
                    const sender = parent ? (parent.getAttribute("data-sender-name") || "") : "";
                    out.push({ id: b.getAttribute("data-message-id") || b.dataset.botMid, sender: sender || "Candidate", text });
                });

                return out;
            }""")
            return self._filter_new_messages(raw_items or [])
        except Exception:
            return []

    async def has_everyone_else_left(self) -> bool:
        return await self._any_visible(
            [
                ':has-text("You\'re the only one here")',
                ':has-text("Everyone else has left")',
                ':has-text("No one else is here")',
            ],
            timeout_ms=300,
        )

    async def _dismiss_infinity_mirror(self, timeout_ms: int = 2500) -> bool:
        sel = 'button:has-text("Show my screen anyway")'
        try:
            loc = self.page.locator(sel).first
            if hasattr(loc, "wait_for"):
                await loc.wait_for(state="visible", timeout=timeout_ms)
                await loc.click(timeout=1500)
                return True
        except Exception:
            pass
        return await self._click_first([sel], timeout_ms=min(800, timeout_ms))

    async def start_screen_share(self) -> bool:
        if await self.worker.is_screen_share_active() or await self._any_visible(
            ['button:has-text("Stop presenting")', '[aria-label*="Stop presenting" i]'],
            timeout_ms=400,
        ):
            await self._dismiss_infinity_mirror(timeout_ms=400)
            return True
        if not await self._click_first(['button[aria-label*="Present now" i]', 'button[aria-label*="Share screen" i]'], timeout_ms=2500):
            return False
        await asyncio.sleep(0.5)
        if await self.worker.wait_for_screen_share(timeout_sec=1.5):
            await self._dismiss_infinity_mirror(timeout_ms=2500)
            return True
        await self._click_first(
            [
                '[role="menuitem"]:has-text("entire screen")',
                'span:has-text("Your entire screen")',
                'span:has-text("Entire screen")',
                '[role="menuitem"]:has-text("window")',
                '[role="menuitem"]:has-text("tab")',
            ],
            timeout_ms=1800,
        )
        ok = await self.worker.wait_for_screen_share(timeout_sec=3.0)
        if ok:
            await self._dismiss_infinity_mirror(timeout_ms=2500)
        return ok

    async def get_participant_count(self) -> Optional[int]:
        if await self.has_everyone_else_left():
            return 1
        cnt = await self._extract_count_from_selectors(
            [
                '[data-testid="participant-count"]',
                '[data-participant-count]',
                'button[aria-label*="Show everyone" i]',
                'button[aria-label*="People" i]',
                'button[aria-label*="People" i] ~ div',
                '.uGOf1d',
            ],
            allow_hidden=True,
        )
        if cnt is not None:
            return cnt
        cnt = await self._extract_count_from_button_parents(
            'button[aria-label*="People" i], button[aria-label*="Show everyone" i]'
        )
        if cnt is not None:
            return cnt
        try:
            raw = await self.page.evaluate(
                """() => {
                    const pills = Array.from(document.querySelectorAll('div[jsname="ocqpFe"], button[jsname="ocqpFe"]'));
                    let countVal = null;
                    for (const el of pills) {
                        const r = el.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const txt = (el.innerText || '').trim();
                        if (/^\\d{1,4}$/.test(txt)) {
                            const n = parseInt(txt, 10);
                            if (n >= 1) { countVal = n; break; }
                        }
                    }
                    if (countVal === null) return null;
                    const bodyL = (document.body ? document.body.innerText : '').toLowerCase();
                    const selfPresenting = bodyL.includes('(you, presenting') || bodyL.includes('you are presenting');
                    return selfPresenting ? Math.max(1, countVal - 1) : countVal;
                }"""
            )
            if isinstance(raw, int) and raw >= 1:
                return raw
        except Exception:
            pass
        return None

    async def admit_waiting_participants(self) -> bool:
        return await self._click_first(['button:has-text("Admit all")', 'button:has-text("Admit")'], timeout_ms=400)

    async def leave(self) -> None:
        if await self._click_first(['button[aria-label*="Leave call" i]', 'button[data-testid="leave-call"]'], timeout_ms=2500):
            await asyncio.sleep(0.4)
            await self._click_first(['button:has-text("Just leave the call")', 'button:has-text("Leave call")'], timeout_ms=1000)


class TeamsWebAdapter(BasePlatformAdapter):
    platform_name = "teams"

    async def _is_in_lobby(self) -> bool:
        return await self._any_body_phrase(
            (
                "someone in the meeting should let you in",
                "wait until someone lets you in",
                "we've let people in the meeting know",
                "wait for someone to admit you",
                "in the lobby",
            )
        )

    async def _check_join_blocked(self) -> bool:
        cur_url = ""
        try:
            cur_url = (self.page.url or "").lower()
        except Exception:
            cur_url = ""
        if any(tok in cur_url for tok in ("login.microsoftonline.com", "login.live.com")):
            self._set_join_error(
                "auth_required",
                "Microsoft Teams redirected to Microsoft Sign-In (guest access disabled).",
            )
            return True
        fatal_phrases = (
            ("anonymous users can't join", "auth_required", "Microsoft Teams meeting does not allow anonymous guest participants."),
            ("you'll need to sign in", "auth_required", "Microsoft Teams requires sign-in to join this meeting."),
            ("sign in to join", "auth_required", "Microsoft Teams requires an authenticated Microsoft account."),
            ("sorry, we couldn't connect you", "connection_failed", "Microsoft Teams could not connect the bot to the meeting."),
            ("this meeting has ended", "meeting_ended", "Microsoft Teams meeting has already ended."),
            ("meeting link is invalid", "invalid_meeting", "Microsoft Teams meeting link is invalid."),
            ("check your link", "invalid_meeting", "Microsoft Teams reported an invalid meeting link."),
        )
        return await self._match_blocker_phrases(fatal_phrases)

    async def join(self, meeting_url: str, bot_name: Optional[str] = None, lobby_timeout_sec: int = 180) -> bool:
        self.bot_name = bot_name or self.worker.config.bot_name
        self.last_join_error = ""
        self.last_join_error_code = ""
        await self.worker.open_url(meeting_url)
        await asyncio.sleep(1.5)
        if await self._check_join_blocked():
            return False

        await self._click_first(
            [
                'button[data-tid="joinOnWeb"]',
                'button:has-text("Join on this browser")',
                'button:has-text("Continue on this browser")',
                'button:has-text("Join on the web instead")',
            ],
            timeout_ms=6000,
        )
        if self._is_aborted() or await self._check_join_blocked():
            return False

        await self._click_first(['button:has-text("Accept")'], timeout_ms=1200)
        name_sels = [
            'input[data-tid="prejoin-display-name-input"]',
            'input[aria-label*="Type your name" i]',
            'input[placeholder*="Type your name" i]',
            'input[type="text"]',
        ]
        deadline = asyncio.get_running_loop().time() + 18.0
        while asyncio.get_running_loop().time() < deadline:
            if self._is_aborted() or await self._check_join_blocked():
                return False
            if await self._fill_first(name_sels, self.bot_name, timeout_ms=1000):
                break
            if await self._any_visible(['button[data-tid="prejoin-join-button"]', 'button:has-text("Join now")'], timeout_ms=400):
                break
            await asyncio.sleep(0.5)

        if self._is_aborted() or await self._check_join_blocked():
            return False
        await self._click_first(['label:has-text("Computer audio")', 'input[data-tid="prejoin-audio-computer-radio"]'], timeout_ms=1200)
        await self._click_first(['button[data-tid="prejoin-join-button"]', 'button:has-text("Join now")'], timeout_ms=5000)
        if not await self._wait_for_call_entry(timeout_sec=lobby_timeout_sec):
            return False
        await asyncio.sleep(1.5)
        await self.set_mic_muted(True)
        await self.open_chat()
        return True

    async def is_in_call(self) -> bool:
        if await self._is_in_lobby():
            return False
        if await self._any_visible(
            [
                'input[data-tid="prejoin-display-name-input"]',
                'button[data-tid="prejoin-join-button"]',
                'button[data-tid="joinOnWeb"]',
            ],
            timeout_ms=250,
        ):
            return False
        return await self._any_visible(
            [
                '#chat-button',
                'button[data-tid="chat-button"]',
                'button[aria-label*="Chat" i]',
                '#roster-button',
                'button[data-tid="roster-button"]',
                '#share-button',
                'button[data-tid="share-button"]',
                '#mic-button',
                'button[data-tid="microphone-button"]',
                '#hangup-button',
                'button[data-tid="hangup-main-btn"]',
                'button[aria-label*="Leave" i]',
            ],
            timeout_ms=700,
        )

    async def is_chat_open(self) -> bool:
        try:
            return bool(await self.page.evaluate("""() => {
                const i = document.querySelector(
                    'div[contenteditable="true"][data-tid="ckeditor"], div[contenteditable="true"][role="textbox"], textarea[placeholder*="Type a message" i], [data-testid="chat-input"]'
                );
                return Boolean(i && i.offsetParent !== null);
            }"""))
        except Exception:
            return False

    async def open_chat(self) -> bool:
        if await self.is_chat_open():
            return True
        ok = await self._click_first(['#chat-button', 'button[data-tid="chat-button"]', 'button[aria-label*="Chat" i]'], timeout_ms=2500)
        if ok:
            await asyncio.sleep(0.8)
        return await self.is_chat_open() or ok

    async def send_chat(self, text: str) -> bool:
        await self.open_chat()
        return await self._type_and_send(
            input_selectors=['div[contenteditable="true"][data-tid="ckeditor"]', 'div[contenteditable="true"][role="textbox"]', 'textarea[placeholder*="Type a message" i]', '[data-testid="chat-input"]'],
            text=text,
            send_button_selectors=['button[data-tid="newMessageCommands-send"]', 'button[aria-label="Send" i]', 'button[name="send"]'],
        )

    async def read_new_messages(self) -> List[ChatMessage]:
        try:
            if not await self.is_chat_open():
                now_ts = asyncio.get_running_loop().time()
                last_try = float(getattr(self, "_last_open_chat_try", 0.0) or 0.0)
                if now_ts - last_try >= 3.0:
                    self._last_open_chat_try = now_ts
                    await self.open_chat()

            raw_items = await self.page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('[data-tid="chat-pane-message"], [data-tid="chat-pane-item"], [data-testid="chat-message"]').forEach((node) => {
                    const s = node.querySelector('[data-tid="message-author-name"], [data-testid="chat-sender"]');
                    const sender = (s ? s.innerText : "").trim();
                    const b = node.querySelector('[data-tid="messageBodyContent"], [data-testid="chat-text"], [id^="content-"], [dir="auto"]:not([data-tid="message-author-name"]):not([data-testid="chat-sender"]), [class*="message-content"], [class*="text-content"]');
                    let text = (b ? b.innerText : "").trim();
                    if (!text) {
                        const clone = node.cloneNode(true);
                        clone.querySelectorAll('[data-tid="message-author-name"], [data-testid="chat-sender"], time, [class*="time" i], [class*="timestamp" i], [class*="header" i]').forEach((el) => el.remove());
                        const rawLines = String(clone.innerText || "").split("\\n").map((x) => x.trim()).filter(Boolean);
                        text = (rawLines.length ? rawLines[rawLines.length - 1] : "").trim();
                    }
                    if (!text) return;
                    if (!node.dataset.botMid) { window.__botSeq = (window.__botSeq || 0) + 1; node.dataset.botMid = "tm_" + window.__botSeq; }
                    out.push({ id: node.getAttribute("data-mid") || node.id || node.dataset.botMid, sender, text });
                });
                return out;
            }""")
            return self._filter_new_messages(raw_items or [])
        except Exception:
            return []

    async def start_screen_share(self) -> bool:
        if await self.worker.is_screen_share_active():
            return True
        if not await self._click_first(['#share-button', 'button[data-tid="share-button"]', 'button[aria-label*="Share" i]'], timeout_ms=2500):
            return False
        await asyncio.sleep(0.6)
        if await self.worker.wait_for_screen_share(timeout_sec=1.5):
            return True
        await self._click_first(
            [
                'button[data-tid="share-screen"]',
                'button[aria-label*="Share screen" i]',
                '[role="menuitem"]:has-text("Screen")',
                'button:has-text("Screen")',
                'button:has-text("Desktop")',
                'button:has-text("Entire screen")',
            ],
            timeout_ms=2200,
        )
        return await self.worker.wait_for_screen_share(timeout_sec=3.0)

    async def has_everyone_else_left(self) -> bool:
        return await self._any_visible(
            [
                ':has-text("Waiting for others to join")',
                ':has-text("You\'re the only one here")',
                ':has-text("No one else is in this meeting")',
            ],
            timeout_ms=300,
        )

    async def get_participant_count(self) -> Optional[int]:
        if await self.has_everyone_else_left():
            return 1
        cnt = await self._extract_count_from_selectors(
            [
                '#roster-button [data-tid*="count"]',
                '[data-tid="roster-badge"]',
                '#roster-button',
                'button[data-tid="roster-button"]',
                'button[aria-label*="People" i]',
                'button[aria-label*="Participants" i]',
            ],
            allow_hidden=True,
        )
        if cnt is not None:
            return cnt
        return await self._extract_count_from_button_parents(
            '#roster-button, button[data-tid="roster-button"], button[aria-label*="People" i], button[aria-label*="Participants" i]'
        )

    async def admit_waiting_participants(self) -> bool:
        return await self._click_first(['button[data-tid="lobby-admit-all-btn"]', 'button:has-text("Admit all")', 'button:has-text("Admit")'], timeout_ms=400)

    async def leave(self) -> None:
        if await self._click_first(['#hangup-button', 'button[data-tid="hangup-main-btn"]', 'button[aria-label*="Leave" i]'], timeout_ms=2500):
            await asyncio.sleep(0.4)
            await self._click_first(['button[data-tid="leave-btn"]', 'button:has-text("Leave")'], timeout_ms=1000)


def create_adapter_for_url(meeting_url: str, worker, provider_hint: Optional[str] = None) -> BasePlatformAdapter:
    hint = (provider_hint or "").lower()
    url = (meeting_url or "").lower()
    if hint == "google_meet" or "meet.google.com" in url:
        return GoogleMeetAdapter(worker)
    if hint == "teams" or any(d in url for d in ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")):
        return TeamsWebAdapter(worker)
    return ZoomWebAdapter(worker)
