"""Autonomous Multi-Tenant Interview Orchestrator for Self-Hosted Bot Worker."""
from __future__ import annotations

import asyncio
import base64
import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .adapters import BasePlatformAdapter, ChatMessage, create_adapter_for_url
from .browser_worker import BrowserWorker, resolve_and_log_outbound_ip
from .config import BotWorkerSettings
from .transcriber import AudioTranscriber, TranscriptionResult

log = logging.getLogger("bot_worker.orchestrator")


@dataclass
class InterviewQuestion:
    question_id: int
    text: str
    time_limit_sec: int = 300
    category: str = "Technical"


@dataclass
class QuestionAnswerRecord:
    question_id: int
    question_text: str
    category: str
    status: str
    question_order: int = 0
    answer: str = ""
    word_count: int = 0
    duration_sec: int = 0
    audio_path: Optional[str] = None


@dataclass
class InterviewResult:
    tenant_id: str
    username: str
    session_id: str
    candidate_name: str
    platform: str
    status: str
    answers: List[QuestionAnswerRecord] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    error: Optional[str] = None
    video_file: Optional[str] = None
    size_mb: float = 0.0


def parse_chat_command(text: str) -> Optional[str]:
    clean = (text or "").strip().lower().rstrip(".,!? ")
    if not clean:
        return None
    if clean.startswith("@"):
        slash_idx = clean.find(" /")
        if slash_idx != -1:
            clean = clean[slash_idx + 1:].strip()
    if clean in ("/submit", "/next", "submit", "next") or clean.startswith("/submit") or clean.startswith("/next"):
        return "/submit"
    if clean in ("/skip", "skip") or clean.startswith("/skip"):
        return "/skip"
    if clean in ("/repeat", "repeat") or clean.startswith("/repeat"):
        return "/repeat"
    if clean in ("/help", "help") or clean.startswith("/help"):
        return "/help"
    if clean in ("/end", "/exit", "end", "exit") or clean.startswith("/end") or clean.startswith("/exit"):
        return "/end"
    return None


def _fmt_mmss(sec: float) -> str:
    s = max(0, int(round(sec)))
    m, r = divmod(s, 60)
    return f"{m}:{r:02d}"


class InterviewOrchestrator:
    def __init__(
        self,
        *,
        tenant_id: str,
        username: str,
        session_id: str,
        candidate_name: str,
        meeting_url: str,
        sdk_bot_url: str = "",
        provider: str,
        questions: List[Dict[str, Any]],
        config: BotWorkerSettings,
        expected_descriptors: Optional[List[List[float]]] = None,
        on_event_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_frame_cb: Optional[Callable[[str, str], Awaitable[None]]] = None,
        on_webrtc_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_audio_pcm_cb: Optional[Callable[[str, int, Optional[str]], Awaitable[Optional[Dict[str, Any]]]]] = None,
        on_intercom_pcm_cb: Optional[Callable[[str, int], Awaitable[None]]] = None,
        start_control_cb: Optional[Callable[[], Awaitable[None]]] = None,
        stop_control_cb: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        self.tenant_id = tenant_id
        self.username = username
        self.session_id = session_id
        self.candidate_name = candidate_name or username
        self.meeting_url = meeting_url
        self.sdk_bot_url = (sdk_bot_url or "").strip()
        self.provider = provider
        self.config = config
        self.on_event_cb = on_event_cb
        self.on_webrtc_cb = on_webrtc_cb
        self.on_audio_pcm_cb = on_audio_pcm_cb
        self.on_intercom_pcm_cb = on_intercom_pcm_cb
        self._start_control_cb = start_control_cb
        self._stop_control_cb = stop_control_cb
        self._admin_talking = False
        self._admin_talking_until = 0.0
        self._intercom_listeners_active = False

        self.questions: List[InterviewQuestion] = [
            InterviewQuestion(
                question_id=int(q.get("question_id") or (i + 1)),
                text=str(q.get("question") or "").strip(),
                time_limit_sec=int(q.get("time_limit_sec") or config.default_time_limit_sec),
                category=str(q.get("category") or "Technical"),
            )
            for i, q in enumerate(questions)
            if str(q.get("question") or "").strip()
        ]
        if not self.questions:
            self.questions = [
                InterviewQuestion(1, "Please introduce yourself and your technical background.", config.default_time_limit_sec, "General")
            ]

        self.transcriber = AudioTranscriber(config)
        self.worker = BrowserWorker(
            config,
            tenant_id=tenant_id,
            username=username,
            session_id=session_id,
            expected_descriptors=expected_descriptors,
            on_frame_cb=on_frame_cb,
            on_webrtc_signal_cb=on_webrtc_cb,
            on_audio_pcm_cb=self._on_candidate_audio_pcm,
            on_intercom_pcm_cb=on_intercom_pcm_cb,
        )
        self.adapter: Optional[BasePlatformAdapter] = None
        self._abort_requested = False
        self._session_mono_start = time.monotonic()
        self._duration_warned = False
        self._duration_limit_ended = False
        self._last_identity_seq = 0
        self._last_identity_warn_ts = 0.0
        self._last_multi_face_warn_ts = 0.0
        self._last_voice_warn_ts = 0.0
        self._pcm_first_logged = False
        self._pcm_upload_lock = asyncio.Lock()
        self._face_missing_since = 0.0
        self._face_missing_streak = 0
        self._last_face_warn_ts = 0.0
        self._screen_share_active = False
        self._left_meeting = False
        self._unmute_retry_task: Optional[asyncio.Task[None]] = None
        self.status = "created"
        self.current_index = -1

    def request_abort(self) -> None:
        self._abort_requested = True
        if self._unmute_retry_task is not None and not self._unmute_retry_task.done():
            self._unmute_retry_task.cancel()

    async def _leave_meeting_immediately(self) -> None:
        """Immediately stop screen sharing and leave the meeting call so terminated bots drop cleanly."""
        if self._left_meeting:
            return
        self._left_meeting = True
        self._screen_share_active = False
        try:
            stop_sc = getattr(self.worker, "stop_screencast_stream", None)
            if callable(stop_sc):
                await stop_sc()
        except Exception:
            pass
        try:
            stop_share = getattr(self.worker, "stop_screen_share", None)
            if callable(stop_share):
                await stop_share()
        except Exception:
            pass
        if self.adapter is not None:
            leave_fn = getattr(self.adapter, "leave", None)
            if callable(leave_fn):
                try:
                    await asyncio.wait_for(leave_fn(), timeout=4.0)
                except Exception:
                    pass

    async def _apply_join_jitter(self) -> float:
        """Apply randomized 2-to-12s anti-burst jitter before Zoom join requests."""
        lo = max(0.0, float(getattr(self.config, "join_jitter_min_sec", 2.0) or 0.0))
        hi = max(lo, float(getattr(self.config, "join_jitter_max_sec", 12.0) or lo))
        if hi <= 0.0:
            return 0.0
        delay = random.uniform(lo, hi)
        log.info("[Bot:%s] Applying startup join jitter delay=%.2fs before Zoom join.", self.session_id, delay)
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if self._abort_requested:
                break
            await asyncio.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
        return delay

    def _zoom_guard_thresholds_sec(self) -> tuple[float, float]:
        warn_min = max(1, int(getattr(self.config, "zoom_session_warn_minutes", 32) or 32))
        end_min = max(warn_min + 1, int(getattr(self.config, "zoom_session_hard_end_minutes", 35) or 35))
        return float(warn_min * 60), float(end_min * 60)

    def _meet_guard_thresholds_sec(self) -> tuple[float, float]:
        warn_min = max(1, int(getattr(self.config, "meet_session_warn_minutes", 52) or 52))
        end_min = max(warn_min + 1, int(getattr(self.config, "meet_session_hard_end_minutes", 55) or 55))
        return float(warn_min * 60), float(end_min * 60)

    async def force_abort_now(self) -> None:
        """Signal abort first so run() unwinds, flushes saved answers/recordings, and closes cleanly."""
        self._abort_requested = True
        for _ in range(45):
            if self.status in ("completed", "failed", "aborted", "no_show") or self.worker.page is None:
                return
            await asyncio.sleep(0.2)
        try:
            await self.worker.stop()
        except Exception:
            pass

    def _pad_remaining_questions(self, records: List[QuestionAnswerRecord]) -> None:
        """Fill unasked questions as skipped in exact interview serial order."""
        seen_orders = {r.question_order for r in records if r.question_order > 0}
        seen_ids = {r.question_id for r in records}
        for q_idx, q in enumerate(self.questions):
            q_order = q_idx + 1
            if q_order in seen_orders or (not seen_orders and q.question_id in seen_ids):
                continue
            records.append(
                QuestionAnswerRecord(
                    question_id=q.question_id,
                    question_text=q.text,
                    category=q.category,
                    status="skipped",
                    question_order=q_order,
                )
            )

    @staticmethod
    def _serialize_records(records: List[QuestionAnswerRecord]) -> List[Dict[str, Any]]:
        ordered = sorted(
            records,
            key=lambda r: (0, r.question_order) if r.question_order > 0 else (1, r.question_id),
        )
        return [
            {
                "question_order": r.question_order or (idx + 1),
                "question_id": r.question_id,
                "question_text": r.question_text,
                "category": r.category,
                "answer": r.answer,
                "status": r.status,
            }
            for idx, r in enumerate(ordered)
        ]

    async def send_proctor_chat(self, text: str) -> bool:
        """Allow Admin Live View ('Talk to Student') to post an immediate chat alert into the call."""
        if not self.adapter:
            return False
        await self.worker.update_display({"statusText": text[:120]})
        return await self.adapter.send_chat(text)

    async def handle_admin_webrtc_signal(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """Handle live WebRTC intercom signaling and meeting mic mute/unmute from Admin."""
        sig_type = str(signal.get("type") or "")
        if sig_type == "talk-state":
            was_talking = self._admin_talking
            self._admin_talking = bool(signal.get("talking"))
            if self._admin_talking:
                self._admin_talking_until = time.monotonic() + 2.5
            elif was_talking:
                self._admin_talking_until = time.monotonic() + 2.5
        elif sig_type == "admin-left":
            if self._admin_talking:
                self._admin_talking_until = time.monotonic() + 2.5
            self._admin_talking = False
        res = await self.worker.handle_webrtc_signal(signal)
        if sig_type == "admin-joined" and self._intercom_listeners_active:
            try:
                await self.worker.set_intercom_pcm_enabled(True)
            except Exception:
                pass
        if self.adapter:
            try:
                if sig_type == "talk-state":
                    if self._unmute_retry_task is not None and not self._unmute_retry_task.done():
                        self._unmute_retry_task.cancel()
                        self._unmute_retry_task = None
                    unmuted_ok = bool(await self.adapter.set_mic_muted(not self._admin_talking))
                    if self._admin_talking and not unmuted_ok:
                        async def _retry_unmute() -> None:
                            try:
                                await asyncio.sleep(1.1)
                                if self._admin_talking and not self._abort_requested and self.adapter:
                                    await self.adapter.set_mic_muted(False)
                            except asyncio.CancelledError:
                                pass
                            except Exception:
                                pass

                        self._unmute_retry_task = asyncio.create_task(_retry_unmute())
                elif sig_type == "admin-left":
                    if self._unmute_retry_task is not None and not self._unmute_retry_task.done():
                        self._unmute_retry_task.cancel()
                        self._unmute_retry_task = None
                    await self.adapter.set_mic_muted(True)
            except Exception:
                pass
        return res

    async def set_intercom_listeners_active(self, active: bool) -> None:
        self._intercom_listeners_active = bool(active)
        try:
            await self.worker.set_intercom_pcm_enabled(self._intercom_listeners_active)
        except Exception:
            pass

    async def handle_admin_intercom_pcm(self, pcm_bytes: bytes, sample_rate: int = 16000) -> bool:
        if not pcm_bytes or not self._admin_talking:
            return False
        b64 = base64.b64encode(pcm_bytes).decode("ascii")
        return await self.worker.push_admin_talk_pcm(b64, sample_rate=sample_rate)

    async def _emit_webrtc(self, payload: Dict[str, Any]) -> None:
        if self.on_webrtc_cb:
            try:
                await self.on_webrtc_cb(payload)
            except Exception:
                pass

    async def _emit(self, payload: Dict[str, Any]) -> None:
        if self.on_event_cb:
            try:
                await self.on_event_cb({"tenant_id": self.tenant_id, "username": self.username, "session_id": self.session_id, **payload})
            except Exception:
                pass

    async def _on_candidate_audio_pcm(self, pcm_b64: str, sample_rate: int) -> None:
        """Forward live meeting audio PCM to backend voice monitor and surface warnings/termination."""
        if self.status != "in_progress" or self._abort_requested or not self.on_audio_pcm_cb:
            return
        if self._admin_talking or time.monotonic() < self._admin_talking_until:
            return
        async with self._pcm_upload_lock:
            if self.status != "in_progress" or self._abort_requested:
                return
            if self._admin_talking or time.monotonic() < self._admin_talking_until:
                return
            try:
                snap = await self.worker.get_latest_snapshot()
                res = await self.on_audio_pcm_cb(pcm_b64, sample_rate, snap)
                if not self._pcm_first_logged:
                    self._pcm_first_logged = True
                    log.info("[Orchestrator:%s] Live meeting PCM stream active (sr=%s).", self.session_id, sample_rate)
            except Exception as exc:
                log.warning("[Orchestrator:%s] Live audio PCM check failed: %s", self.session_id, exc)
                return
            if not isinstance(res, dict):
                return
            alerts = res.get("alerts") or []
            now = time.monotonic()
            if alerts and self.adapter and (self._last_voice_warn_ts == 0.0 or now - self._last_voice_warn_ts >= 12.0):
                self._last_voice_warn_ts = now
                for alert in alerts:
                    ev = str(alert.get("event") or "")
                    if ev == "voice_mismatch":
                        await self.adapter.send_chat(
                            "⚠️ Voice mismatch detected. Only the registered candidate may speak during this interview."
                        )
                        break
                    if ev == "multiple_speakers_detected":
                        await self.adapter.send_chat(
                            "⚠️ Multiple speakers detected in audio. Please ensure nobody else is speaking nearby."
                        )
                        break
            if res.get("should_terminate"):
                log.warning("[Orchestrator:%s] Terminated by backend voice/speaker proctoring.", self.session_id)
                if self.adapter:
                    await self.adapter.send_chat(
                        "⛔ Interview terminated: maximum voice/speaker proctoring warnings exceeded."
                    )
                self.request_abort()
                await self._leave_meeting_immediately()

    async def run(self) -> InterviewResult:
        started_at = time.time()
        audio_dir = self.config.audio_dir / self.tenant_id / self.session_id
        audio_dir.mkdir(parents=True, exist_ok=True)
        rec_rel = f"recordings/{self.tenant_id}/{self.session_id}.webm"
        rec_path = self.config.uploads_dir / rec_rel
        screen_rel = f"recordings/{self.tenant_id}/screen_{self.session_id}.webm"
        screen_path = self.config.uploads_dir / screen_rel
        aud_rel = f"recordings/{self.tenant_id}/aud_{self.session_id}.webm"
        aud_path = self.config.uploads_dir / aud_rel

        records: List[QuestionAnswerRecord] = []
        pending_answer_tasks: List[asyncio.Task[None]] = []
        final_status = "completed"
        err_msg: Optional[str] = None

        try:
            self.status = "joining"
            self._session_mono_start = time.monotonic()
            await self._emit({"event": "status", "status": "joining"})
            if hasattr(self.worker, "set_identity_monitoring_enabled"):
                await self.worker.set_identity_monitoring_enabled(False)
            await self.worker.start()
            if self._start_control_cb:
                try:
                    await self._start_control_cb()
                except Exception as exc:
                    log.debug("[Orchestrator:%s] control channel start error: %s", self.session_id, exc)

            await resolve_and_log_outbound_ip(
                self.session_id,
                getattr(self.worker, "_proxy_cfg", None),
                ttl_minutes=int(getattr(self.config, "proxy_session_ttl_minutes", 45) or 45),
            )
            if self.provider == "zoom" and not self._abort_requested:
                await self._apply_join_jitter()

            if self._abort_requested:
                self.status = "aborted"
                await self._emit({
                    "event": "completed",
                    "status": "aborted",
                    "failure_code": "aborted",
                    "reason": "Interview aborted before joining meeting.",
                    "answers": [],
                })
                return InterviewResult(self.tenant_id, self.username, self.session_id, self.candidate_name, self.provider, "aborted", error="Interview aborted before joining meeting.", started_at=started_at, finished_at=time.time())

            self.adapter = create_adapter_for_url(self.meeting_url, self.worker, provider_hint=self.provider)
            self.adapter.set_abort_check(lambda: self._abort_requested)
            first_topic = self.questions[0].category
            await self.worker.show_welcome(self.candidate_name, len(self.questions), topic=first_topic)

            join_target_url = self.sdk_bot_url or self.meeting_url
            log.info("[Orchestrator:%s] Adapter join starting (provider=%s)", self.session_id, self.provider)
            joined = await self.adapter.join(
                join_target_url,
                bot_name=self.config.bot_name,
                lobby_timeout_sec=self.config.lobby_wait_timeout_sec,
            )
            if not joined:
                final_status = "aborted" if self._abort_requested else "failed"
                reason_detail = getattr(self.adapter, "last_join_error", "") or ""
                failure_code = "aborted" if self._abort_requested else (getattr(self.adapter, "last_join_error_code", "") or "join_failed")
                err_msg = (
                    "Interview aborted before bot entered meeting."
                    if self._abort_requested
                    else (reason_detail or f"Bot was not admitted into {self.provider} call.")
                )
                self.status = final_status
                await self._emit({
                    "event": "completed",
                    "status": final_status,
                    "failure_code": failure_code,
                    "reason": err_msg,
                    "error": err_msg,
                    "answers": [],
                })
                return InterviewResult(self.tenant_id, self.username, self.session_id, self.candidate_name, self.provider, final_status, error=err_msg, started_at=started_at, finished_at=time.time())

            log.info("[Orchestrator:%s] Adapter joined call; preparing welcome feed & chat", self.session_id)
            try:
                await asyncio.wait_for(
                    self.worker.show_welcome(self.candidate_name, len(self.questions), topic=first_topic),
                    timeout=8.0,
                )
            except Exception as exc:
                log.warning("[Orchestrator:%s] show_welcome timed out/skipped: %s", self.session_id, exc)
            try:
                shared = bool(await asyncio.wait_for(self._sync_visual_feed(try_share=True), timeout=18.0))
            except Exception as exc:
                log.warning("[Orchestrator:%s] _sync_visual_feed timed out/skipped: %s", self.session_id, exc)
                shared = False
            self._screen_share_active = shared
            log.info("[Orchestrator:%s] Visual feed synced (screen_share=%s)", self.session_id, shared)
            try:
                await asyncio.wait_for(self.adapter.open_chat(), timeout=8.0)
            except Exception as exc:
                log.warning("[Orchestrator:%s] open_chat timed out/skipped: %s", self.session_id, exc)
            try:
                await asyncio.wait_for(self.worker.start_screencast_stream(), timeout=10.0)
            except Exception as exc:
                log.warning("[Orchestrator:%s] start_screencast_stream timed out/skipped: %s", self.session_id, exc)
            log.info("[Orchestrator:%s] Emitting status=waiting_for_candidate", self.session_id)
            await self._emit({"event": "status", "status": "waiting_for_candidate"})
            await self._emit_webrtc({"type": "peer-status", "role": "bot", "status": "online", "username": self.username})

            if not await self._wait_for_candidate():
                final_status = "aborted" if self._abort_requested else "no_show"
                err_msg = (
                    "Interview aborted before candidate joined."
                    if self._abort_requested
                    else f"Candidate did not join within {self.config.candidate_wait_timeout_sec}s."
                )
                await self.worker.stop_screencast_stream()
                if await self.adapter.is_in_call():
                    try:
                        await self.adapter.send_chat("No candidate joined within the wait window. Leaving the meeting.")
                    except Exception:
                        pass
                    await self.adapter.leave()
                await self._emit({
                    "event": "completed",
                    "status": final_status,
                    "reason": err_msg,
                    "answers": [],
                })
                return InterviewResult(
                    self.tenant_id,
                    self.username,
                    self.session_id,
                    self.candidate_name,
                    self.provider,
                    final_status,
                    started_at=started_at,
                    finished_at=time.time(),
                    error=err_msg,
                )

            if self.config.record_camera:
                await self.worker.start_candidate_video_recording(self.candidate_name, rec_path)
            elif self.config.record_screen:
                await self.worker.start_session_audio_recording()
            if self.config.record_screen:
                await self.worker.start_screen_recording(screen_path)

            if not self._screen_share_active:
                self._screen_share_active = await self._sync_visual_feed(try_share=True)

            await self._send_chat_reliable(
                f"Welcome {self.candidate_name}! We have {len(self.questions)} question(s). Speak clearly and type /submit when ready for the next question (or /skip to skip)."
            )
            await asyncio.sleep(min(8.0, float(self.config.ready_buffer_sec)))

            self.status = "in_progress"
            if hasattr(self.worker, "set_identity_monitoring_enabled"):
                await self.worker.set_identity_monitoring_enabled(True)
            await self.worker.start_live_pcm_stream()
            if self._intercom_listeners_active:
                await self.worker.set_intercom_pcm_enabled(True)
            await self._emit({"event": "status", "status": "in_progress"})
            await self.adapter.read_new_messages()

            total = len(self.questions)
            for idx, q in enumerate(self.questions):
                if self._abort_requested:
                    final_status = "aborted"
                    break
                self.current_index = idx
                await self._emit({"event": "progress", "question_index": idx, "question_text": q.text})
                await self.worker.show_question(
                    candidate_name=self.candidate_name,
                    q_index=idx,
                    total_questions=total,
                    question_text=q.text,
                    time_limit_sec=q.time_limit_sec,
                    topic=q.category,
                )
                await self._send_chat_reliable(
                    f"Question {idx + 1} of {total} ({q.category}):\n{q.text}\n\nType /submit when done or /skip to skip."
                )
                try:
                    await self.adapter.read_new_messages()
                except Exception:
                    pass
                q_start = time.time()
                await self.worker.start_live_pcm_stream()
                if self._intercom_listeners_active:
                    await self.worker.set_intercom_pcm_enabled(True)
                await self.worker.start_audio_segment(idx)
                outcome = await self._wait_question_outcome(idx, q, q_start)
                elapsed = max(1, int(round(time.time() - q_start)))

                # Do not transcribe an incomplete current question if the candidate directly cut/left the call.
                q_audio = audio_dir / f"q{idx + 1}.webm"
                should_save_audio = outcome not in ("skipped", "disconnected")
                stop_info = await self.worker.stop_audio_segment(save_path=q_audio if should_save_audio else None)
                saved_audio = stop_info.get("saved_path")
                voiced_frames = stop_info.get("voicedFrames")
                max_rms = float(stop_info.get("maxRms") or 0)
                noise_only_audio = (
                    voiced_frames is not None
                    and int(voiced_frames) == 0
                    and max_rms < 0.016
                )
                rec_status = "skipped" if outcome == "disconnected" else outcome
                rec = QuestionAnswerRecord(
                    question_id=q.question_id,
                    question_text=q.text,
                    category=q.category,
                    status=rec_status,
                    question_order=idx + 1,
                    duration_sec=elapsed,
                    audio_path=saved_audio,
                )
                records.append(rec)

                async def _finalize_and_emit_question(
                    target_rec: QuestionAnswerRecord = rec,
                    audio_file_path: Optional[str] = saved_audio,
                    should_stt: bool = (outcome in ("submitted", "auto_submitted", "ended") and not noise_only_audio),
                    answered_idx: int = idx + 1,
                ) -> None:
                    if should_stt and audio_file_path:
                        try:
                            tr = await asyncio.wait_for(
                                self.transcriber.transcribe_file(Path(audio_file_path)),
                                timeout=60.0,
                            )
                            target_rec.answer = tr.text
                            target_rec.word_count = tr.word_count
                        except Exception as exc:
                            log.warning("[Orchestrator:%s] Q%s live STT failed: %s", self.session_id, answered_idx, exc)
                    await self._emit(
                        {
                            "event": "question_answer",
                            "question_order": target_rec.question_order,
                            "question_id": target_rec.question_id,
                            "question_text": target_rec.question_text,
                            "category": target_rec.category,
                            "answer": target_rec.answer,
                            "status": target_rec.status,
                            "answered_count": answered_idx,
                            "total_questions": total,
                        }
                    )

                if outcome != "disconnected":
                    pending_answer_tasks.append(asyncio.create_task(_finalize_and_emit_question()))

                if outcome == "ended":
                    if not self._abort_requested:
                        await self.adapter.send_chat("Interview ended. Generating evaluation...")
                    break
                if outcome == "disconnected":
                    break
                if idx + 1 < total and not self._abort_requested:
                    if outcome == "skipped":
                        await self.worker.show_transition(
                            f"Question {idx + 1} Skipped",
                            "Loading next question...",
                            icon="⏭️",
                            color="#f59e0b",
                        )
                    else:
                        await self.worker.show_transition(f"Question {idx + 1} Recorded", "Loading next question...")
                    await asyncio.sleep(2.0)

            if not self._duration_limit_ended:
                self._pad_remaining_questions(records)

            if self._abort_requested:
                await self._leave_meeting_immediately()

            if not self._abort_requested and not self._left_meeting and self.worker.page is not None and await self.adapter.is_in_call():
                await self.worker.show_completed(self.candidate_name)
                await self.adapter.send_chat("All questions completed! Generating your evaluation report.")
                await asyncio.sleep(2.0)

            await self.worker.stop_screencast_stream()
            saved_vid_rel: Optional[str] = None
            size_mb = 0.0
            if self.config.record_camera:
                vid_info = await self.worker.stop_candidate_video_recording(rec_path)
                if vid_info.get("saved_path"):
                    saved_vid_rel = rec_rel
                    size_mb = round(float(vid_info.get("sizeBytes") or 0) / (1024 * 1024), 2)

            saved_screen_rel: Optional[str] = None
            saved_audio_rel: Optional[str] = None
            screen_size_mb = 0.0
            if self.config.record_screen:
                if not self.config.record_camera:
                    saved_aud = await self.worker.stop_session_audio_recording(aud_path)
                    if saved_aud:
                        saved_audio_rel = aud_rel
                scr_info = await self.worker.stop_screen_recording(screen_path)
                if scr_info.get("saved_path"):
                    saved_screen_rel = screen_rel
                    screen_size_mb = round(float(scr_info.get("sizeBytes") or 0) / (1024 * 1024), 2)

            await self._leave_meeting_immediately()

            if pending_answer_tasks:
                await asyncio.gather(*pending_answer_tasks, return_exceptions=True)

            if self._abort_requested and not self._duration_limit_ended:
                final_status = "aborted"
            self.status = final_status
            result = InterviewResult(
                tenant_id=self.tenant_id,
                username=self.username,
                session_id=self.session_id,
                candidate_name=self.candidate_name,
                platform=self.provider,
                status=final_status,
                answers=records,
                started_at=started_at,
                finished_at=time.time(),
                video_file=saved_vid_rel,
                size_mb=size_mb,
            )
            await self._emit({
                "event": "completed",
                "status": final_status,
                **({"duration_limit_ended": True} if self._duration_limit_ended else {}),
                **({"failure_code": "aborted", "reason": "Interview aborted by system."} if final_status == "aborted" else {}),
                "video_file": saved_vid_rel,
                "audio_file": saved_audio_rel,
                "size_mb": size_mb,
                "screen_file": saved_screen_rel,
                "screen_size_mb": screen_size_mb,
                "duration_sec": int(max(1, result.finished_at - result.started_at)),
                "answers": self._serialize_records(records),
            })
            return result
        except Exception as exc:
            if pending_answer_tasks:
                try:
                    await asyncio.wait_for(asyncio.gather(*pending_answer_tasks, return_exceptions=True), timeout=15.0)
                except Exception:
                    pass
            has_prior_records = any(bool((r.answer or "").strip()) or r.status in ("submitted", "auto_submitted", "ended") for r in records)
            if has_prior_records:
                if not self._duration_limit_ended:
                    self._pad_remaining_questions(records)
                serialized_partial = self._serialize_records(records)
            else:
                serialized_partial = []

            if self._abort_requested:
                self.status = "aborted"
                await self._emit({
                    "event": "completed",
                    "status": "aborted",
                    **({"duration_limit_ended": True} if self._duration_limit_ended else {}),
                    "failure_code": "aborted",
                    "reason": "Interview session stopped.",
                    "answers": serialized_partial,
                })
                return InterviewResult(self.tenant_id, self.username, self.session_id, self.candidate_name, self.provider, "aborted", answers=records if has_prior_records else [], error="Interview session stopped.", started_at=started_at, finished_at=time.time())
            log.exception("[Orchestrator:%s] Fatal error", self.session_id)
            self.status = "failed"
            err_msg = str(exc)
            await self._emit({
                "event": "completed",
                "status": "failed",
                "failure_code": "bot_crash",
                "reason": err_msg,
                "error": err_msg,
                "answers": serialized_partial,
            })
            return InterviewResult(self.tenant_id, self.username, self.session_id, self.candidate_name, self.provider, "failed", answers=records if has_prior_records else [], error=err_msg, started_at=started_at, finished_at=time.time())
        finally:
            if self._unmute_retry_task is not None and not self._unmute_retry_task.done():
                self._unmute_retry_task.cancel()
            await self.worker.stop_live_pcm_stream()
            await self._leave_meeting_immediately()
            await self._emit_webrtc({"type": "peer-status", "role": "bot", "status": "offline", "username": self.username})
            if self._stop_control_cb:
                try:
                    await self._stop_control_cb()
                except Exception:
                    pass
            await self.worker.stop()

    async def _wait_for_candidate(self) -> bool:
        assert self.adapter is not None
        wait_sec = max(10, int(self.config.candidate_wait_timeout_sec))
        deadline = time.time() + wait_sec
        last_alive = time.time()
        last_share_retry = time.time()
        confirmed_multi_streak = 0
        await self.worker.update_display({
            "statusText": f"Waiting for {self.candidate_name} to join (timeout {wait_sec}s)..."
        })
        log.info(
            "[Orchestrator:%s] Waiting up to %ss for candidate on %s (requires >= 2 participants)",
            self.session_id,
            wait_sec,
            self.provider,
        )
        while time.time() < deadline:
            if self._abort_requested:
                return False
            await self.adapter.admit_waiting_participants()
            alone = await self.adapter.has_everyone_else_left()
            cnt = await self.adapter.get_participant_count()
            if alone:
                confirmed_multi_streak = 0
            elif cnt is not None:
                if cnt >= 2:
                    confirmed_multi_streak += 1
                    if confirmed_multi_streak >= 2:
                        log.info(
                            "[Orchestrator:%s] Candidate detected on %s (participants=%s). Starting exam.",
                            self.session_id,
                            self.provider,
                            cnt,
                        )
                        return True
                else:
                    confirmed_multi_streak = 0
            else:
                # Only if participant count selector is unavailable, accept active speech or non-bot chat
                confirmed_multi_streak = 0
                audio_st = await self.worker.get_audio_status()
                ms_speech = audio_st.get("msSinceSpeech")
                if (ms_speech is not None and ms_speech < 5000) or await self.adapter.read_new_messages():
                    log.info(
                        "[Orchestrator:%s] Candidate activity fallback triggered on %s (count unavailable).",
                        self.session_id,
                        self.provider,
                    )
                    return True
            if time.time() - last_alive >= 5.0:
                last_alive = time.time()
                if not await self.adapter.is_in_call():
                    return False
            if not self._screen_share_active and (time.time() - last_share_retry) >= 4.0:
                last_share_retry = time.time()
                self._screen_share_active = await self._sync_visual_feed(try_share=True)
            await asyncio.sleep(1.0)
        log.info(
            "[Orchestrator:%s] No candidate joined within %ss on %s. Leaving meeting.",
            self.session_id,
            wait_sec,
            self.provider,
        )
        return False

    async def _wait_question_outcome(self, q_idx: int, q: InterviewQuestion, q_started_at: float) -> str:
        assert self.adapter is not None
        deadline = q_started_at + q.time_limit_sec
        warned = False
        nudged = False
        last_alive = time.time()
        last_share_check = time.time()
        left_since = 0.0

        while time.time() < deadline:
            if self._abort_requested:
                return "ended"
            now = time.time()
            rem = deadline - now
            elapsed = now - q_started_at

            for msg in await self.adapter.read_new_messages():
                cmd = parse_chat_command(msg.text)
                if not cmd:
                    continue
                if cmd == "/submit":
                    return "submitted"
                if cmd == "/skip":
                    return "skipped"
                if cmd == "/end":
                    return "ended"
                if cmd == "/repeat":
                    await self._send_chat_reliable(f"Q{q_idx + 1} ({_fmt_mmss(rem)} left): {q.text}")
                elif cmd == "/help":
                    await self.adapter.send_chat("Commands: /submit, /skip, /repeat, /end")

            if not warned and q.time_limit_sec > self.config.warn_before_sec + 15 and rem <= self.config.warn_before_sec:
                warned = True
                await self.adapter.send_chat(f"{_fmt_mmss(rem)} remaining for Question {q_idx + 1}. Type /submit when done.")

            if not nudged and elapsed >= self.config.silence_timeout_sec and rem > self.config.warn_before_sec:
                st = await self.worker.get_audio_status()
                ms_sil = st.get("msSinceSpeech")
                if ms_sil is None or ms_sil >= self.config.silence_timeout_sec * 1000:
                    nudged = True
                    await self.adapter.send_chat(f"Still thinking? {_fmt_mmss(rem)} left. Speak your answer or type /skip.")

            if self.provider in ("zoom", "google_meet"):
                warn_cap_sec, end_cap_sec = (
                    self._zoom_guard_thresholds_sec()
                    if self.provider == "zoom"
                    else self._meet_guard_thresholds_sec()
                )
                sess_elapsed = time.monotonic() - self._session_mono_start
                if not self._duration_warned and sess_elapsed >= warn_cap_sec:
                    self._duration_warned = True
                    await self.adapter.send_chat("⏳ 3 minutes remaining before this interview session concludes automatically.")
                if sess_elapsed >= end_cap_sec:
                    self._duration_limit_ended = True
                    log.warning(
                        "[Orchestrator:%s] Reached %.0fs %s session limit; concluding interview gracefully.",
                        self.session_id,
                        end_cap_sec,
                        self.provider,
                    )
                    return "ended"

            if now - last_alive >= 3.0:
                last_alive = now
                if not await self.adapter.is_in_call():
                    return "disconnected"
                alone = False
                if hasattr(self.adapter, "has_everyone_else_left"):
                    try:
                        alone = await self.adapter.has_everyone_else_left()
                    except Exception:
                        pass
                cnt = await self.adapter.get_participant_count()
                if (cnt is not None and cnt <= 1) or alone:
                    if left_since == 0.0:
                        left_since = now
                    elif now - left_since >= 10.0:
                        return "disconnected"
                else:
                    left_since = 0.0

                await self._check_face_presence(now)
                await self.worker.start_live_pcm_stream()

            if now - last_share_check >= 15.0:
                last_share_check = now
                if not self._screen_share_active:
                    self._screen_share_active = await self._sync_visual_feed(try_share=True)
                elif not await self.worker.is_screen_share_active():
                    # Double-check once after a short pause so transient JS busyness never toggles camera/share off.
                    await asyncio.sleep(0.8)
                    if not await self.worker.is_screen_share_active():
                        log.info("[Orchestrator:%s] Screen share stopped mid-call; restoring bot camera fallback.", self.session_id)
                        self._screen_share_active = await self._sync_visual_feed(try_share=False)

            await self._check_identity(now)
            await asyncio.sleep(0.5)
        return "auto_submitted"

    async def _send_chat_reliable(self, text: str, *, retries: int = 2) -> bool:
        """Retry critical chat messages (welcome, questions, /repeat) when meeting UI momentarily stalls."""
        if not self.adapter:
            return False
        for attempt in range(retries + 1):
            try:
                if await self.adapter.send_chat(text):
                    return True
            except Exception as exc:
                log.warning("[Orchestrator:%s] send_chat error (attempt %s/%s): %s", self.session_id, attempt + 1, retries + 1, exc)
            if attempt < retries:
                await asyncio.sleep(0.6)
                try:
                    await asyncio.wait_for(self.adapter.open_chat(), timeout=5.0)
                except Exception:
                    pass
        log.warning("[Orchestrator:%s] send_chat dropped after %s attempts: %s", self.session_id, retries + 1, text[:80])
        return False

    async def _sync_visual_feed(self, *, try_share: bool) -> bool:
        """Keep either Question Card screen share active or fall back to bot virtual camera cleanly."""
        if not self.adapter:
            return False
        shared = await self.worker.is_screen_share_active()
        if not shared and try_share:
            try:
                shared = bool(await self.adapter.start_screen_share())
            except Exception:
                shared = False
        # Keep bot camera OFF only while verified screen share is running so platforms don't duplicate feeds.
        try:
            await self.adapter.set_camera_enabled(not shared)
        except Exception:
            pass
        return shared

    async def _emit_multi_face(
        self,
        now: float,
        face_count: int,
        detail: str,
        snapshot_b64: Optional[str] = None,
    ) -> None:
        if self._last_multi_face_warn_ts != 0.0 and now - self._last_multi_face_warn_ts < 15.0:
            return
        self._last_multi_face_warn_ts = now
        snap = snapshot_b64 or await self.worker.get_latest_snapshot()
        await self._emit({
            "event": "proctor",
            "proctor_event": "multiple_faces_detected",
            "detail": detail,
            "face_count": face_count,
            "snapshot_b64": snap,
        })
        if self.adapter:
            await self.adapter.send_chat("⚠️ Multiple faces detected on camera. Only the registered candidate is allowed.")

    async def _check_identity(self, now: float) -> None:
        events = self.worker.pop_identity_events()
        if not events:
            return
        for payload in events:
            if not payload or payload.get("seq", 0) <= self._last_identity_seq:
                continue
            self._last_identity_seq = payload["seq"]

            face_count = int(payload.get("faceCount") or (2 if payload.get("multipleFaces") else (1 if payload.get("hasFace", True) else 0)))
            if payload.get("hasFace") is False or face_count == 0:
                continue

            if payload.get("match") is False:
                if self._last_identity_warn_ts == 0.0 or now - self._last_identity_warn_ts >= 15.0:
                    self._last_identity_warn_ts = now
                    log.info(
                        "[Orchestrator:%s] Identity mismatch detected (distance=%s, source=%s)",
                        self.session_id,
                        payload.get("distance"),
                        payload.get("context", "unknown"),
                    )
                    snap = payload.get("snapshotB64") or await self.worker.get_latest_snapshot()
                    await self._emit({
                        "event": "proctor",
                        "proctor_event": "face_mismatch",
                        "detail": f"Bot identity mismatch (distance={payload.get('distance')}, source={payload.get('context', 'unknown')})",
                        "snapshot_b64": snap,
                    })
                    if self.adapter:
                        await self.adapter.send_chat("⚠️ Identity mismatch detected. Registered candidate must remain on camera.")
                continue

            if payload.get("multipleFaces") or face_count > 1:
                self._face_missing_since = 0.0
                self._face_missing_streak = 0
                await self._emit_multi_face(
                    now,
                    face_count=face_count,
                    detail=f"Multiple faces detected ({face_count} faces, source={payload.get('context', 'unknown')})",
                    snapshot_b64=payload.get("snapshotB64"),
                )
                continue

    async def _check_face_presence(self, now: float) -> None:
        st = await self.worker.get_candidate_video_status()
        face_count = int(st.get("faceCount") or (1 if st.get("hasFace") else 0))

        if st.get("multipleFaces") or face_count > 1:
            self._face_missing_since = 0.0
            self._face_missing_streak = 0
            await self._emit_multi_face(
                now,
                face_count=face_count,
                detail=f"Multiple faces visible in meeting camera ({face_count} faces, source={st.get('faceSource', 'unknown')})",
            )
            return

        has_face = bool(st.get("hasActiveCandidateStream", False) and st.get("hasFace", False))
        if not has_face:
            self._face_missing_streak += 1
            if self._face_missing_since == 0.0:
                self._face_missing_since = now
                return
            stream_frozen = bool(st.get("streamFrozen", False))
            grace_sec = 22.0 if stream_frozen else 14.0
            if (
                self._face_missing_streak >= 4
                and now - self._face_missing_since >= grace_sec
                and (self._last_face_warn_ts == 0.0 or now - self._last_face_warn_ts >= 20.0)
            ):
                self._last_face_warn_ts = now
                snap = await self.worker.get_latest_snapshot()
                await self._emit({
                    "event": "proctor",
                    "proctor_event": "no_face_detected",
                    "detail": f"Candidate face not visible in meeting camera (source={st.get('faceSource', 'none')})",
                    "snapshot_b64": snap,
                })
                if self.adapter:
                    await self.adapter.send_chat("⚠️ Warning: Your face is not visible on camera.")
        else:
            self._face_missing_since = 0.0
            self._face_missing_streak = 0
