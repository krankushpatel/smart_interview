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

    async def join(self, meeting_url: str, bot_name: Optional[str] = None, lobby_timeout_sec: int = 180) -> bool:
        self.bot_name = bot_name or self.worker.config.bot_name
        await self.worker.open_url(meeting_url)
        await asyncio.sleep(2.5)
        await self._click_first(['button:has-text("Got it")', 'button:has-text("Dismiss")'], timeout_ms=1500)

        deadline = asyncio.get_running_loop().time() + 20.0
        while asyncio.get_running_loop().time() < deadline:
            if self._is_aborted():
                return False
            if await self._fill_first(['input[aria-label="Your name"]', 'input[placeholder*="Your name" i]', 'input[type="text"]'], self.bot_name, timeout_ms=800):
                break
            if await self._any_visible(['button:has-text("Join now")', 'button:has-text("Ask to join")'], timeout_ms=400):
                break
            await asyncio.sleep(0.4)

        if self._is_aborted():
            return False

        await self._click_first(['button:has-text("Join now")', 'button:has-text("Ask to join")', 'button:has-text("Join anyway")', 'button[jsname="Qx7uuf"]'], timeout_ms=5000)
        if not await self._wait_for_call_entry(timeout_sec=lobby_timeout_sec):
            return False
        await asyncio.sleep(1.0)
        await self._click_first(['button:has-text("Got it")'], timeout_ms=1200)
        await self.set_mic_muted(True)
        await self.open_chat()
        return True

    async def is_in_call(self) -> bool:
        return await self._any_visible(['button[aria-label*="Leave call" i]', 'button[aria-label*="Chat" i]', 'button[aria-label*="messages" i]', 'button[aria-label*="Show everyone" i]', 'button[data-testid="leave-call"]'], timeout_ms=700)

    async def is_chat_open(self) -> bool:
        try:
            return bool(await self.page.evaluate("""() => {
                const i = document.querySelector('textarea[name="chatTextInput"], textarea[aria-label*="message" i], [data-testid="chat-input"]');
                return Boolean(i && i.offsetParent !== null);
            }"""))
        except Exception:
            return False

    async def open_chat(self) -> bool:
        if await self.is_chat_open():
            return True
        ok = await self._click_first(['button[aria-label*="In-call messages" i]', 'button[aria-label*="Chat" i]', 'button[data-panel-id="2"]', 'button[jsname="A5il2e"]'], timeout_ms=1500)
        if ok:
            await asyncio.sleep(0.4)
        return ok

    async def send_chat(self, text: str) -> bool:
        await self.open_chat()
        return await self._type_and_send(
            input_selectors=['textarea[aria-label*="Send a message" i]', 'textarea[aria-label*="message" i]', 'textarea[name="chatTextInput"]', 'textarea'],
            text=text,
            send_button_selectors=['button[aria-label*="Send a message" i]', 'button[aria-label*="Send" i]', 'button[jsname="sohScb"]'],
        )

    async def read_new_messages(self) -> List[ChatMessage]:
        try:
            raw_items = await self.page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('.oIy2qc, [data-message-text], [data-testid="chat-text"], [jsname="W297wb"]').forEach((b) => {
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

    async def start_screen_share(self) -> bool:
        if not await self._click_first(['button[aria-label*="Present now" i]', 'button[aria-label*="Share screen" i]'], timeout_ms=2000):
            return False
        await asyncio.sleep(0.6)
        await self._click_first(['[role="menuitem"]:has-text("entire screen")', 'span:has-text("Your entire screen")'], timeout_ms=1500)
        return True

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
        return await self._extract_count_from_button_parents(
            'button[aria-label*="People" i], button[aria-label*="Show everyone" i]'
        )

    async def admit_waiting_participants(self) -> bool:
        return await self._click_first(['button:has-text("Admit all")', 'button:has-text("Admit")'], timeout_ms=400)

    async def leave(self) -> None:
        if await self._click_first(['button[aria-label*="Leave call" i]', 'button[data-testid="leave-call"]'], timeout_ms=2500):
            await asyncio.sleep(0.4)
            await self._click_first(['button:has-text("Just leave the call")', 'button:has-text("Leave call")'], timeout_ms=1000)


class TeamsWebAdapter(BasePlatformAdapter):
    platform_name = "teams"

    async def join(self, meeting_url: str, bot_name: Optional[str] = None, lobby_timeout_sec: int = 180) -> bool:
        self.bot_name = bot_name or self.worker.config.bot_name
        await self.worker.open_url(meeting_url)
        await asyncio.sleep(2.5)
        await self._click_first(['button[data-tid="joinOnWeb"]', 'button:has-text("Continue on this browser")', 'button:has-text("Join on the web instead")'], timeout_ms=6000)
        if self._is_aborted():
            return False
        await asyncio.sleep(2.0)
        await self._click_first(['button:has-text("Accept")'], timeout_ms=1000)
        await self._fill_first(['input[data-tid="prejoin-display-name-input"]', 'input[placeholder*="Type your name" i]', 'input[type="text"]'], self.bot_name, timeout_ms=12000)
        if self._is_aborted():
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
        return await self._any_visible(['#hangup-button', 'button[data-tid="hangup-main-btn"]', '#chat-button', 'button[data-tid="chat-button"]', 'button[data-testid="leave-call"]'], timeout_ms=700)

    async def open_chat(self) -> bool:
        if await self._any_visible(['div[contenteditable="true"][data-tid="ckeditor"]', 'div[contenteditable="true"][role="textbox"]', '[data-testid="chat-input"]'], timeout_ms=600):
            return True
        ok = await self._click_first(['#chat-button', 'button[data-tid="chat-button"]', 'button[aria-label*="Chat" i]'], timeout_ms=2500)
        if ok:
            await asyncio.sleep(0.8)
        return ok

    async def send_chat(self, text: str) -> bool:
        await self.open_chat()
        return await self._type_and_send(
            input_selectors=['div[contenteditable="true"][data-tid="ckeditor"]', 'div[contenteditable="true"][role="textbox"]', 'textarea[placeholder*="Type a message" i]', '[data-testid="chat-input"]'],
            text=text,
            send_button_selectors=['button[data-tid="newMessageCommands-send"]', 'button[aria-label="Send" i]', 'button[name="send"]'],
        )

    async def read_new_messages(self) -> List[ChatMessage]:
        try:
            raw_items = await self.page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('[data-tid="chat-pane-message"], [data-tid="chat-pane-item"], [data-testid="chat-message"]').forEach((node) => {
                    const s = node.querySelector('[data-tid="message-author-name"], [data-testid="chat-sender"]');
                    const b = node.querySelector('[data-tid="messageBodyContent"], [data-testid="chat-text"]');
                    const text = (b ? b.innerText : node.innerText || "").trim();
                    if (text) out.push({ id: node.getAttribute("data-mid") || node.id || "", sender: (s ? s.innerText : "").trim(), text });
                });
                return out;
            }""")
            return self._filter_new_messages(raw_items or [])
        except Exception:
            return []

    async def start_screen_share(self) -> bool:
        return await self._click_first(['#share-button', 'button[data-tid="share-button"]', 'button[aria-label*="Share" i]'], timeout_ms=2000)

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
    if hint == "teams" or "teams.microsoft.com" in url or "teams.live.com" in url:
        return TeamsWebAdapter(worker)
    return ZoomWebAdapter(worker)
