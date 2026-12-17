"""Tests for Zoom 32/35m & Google Meet 52/55m duration guards and unpadded partial answers on cutoff."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_BOT_DIR = Path(__file__).resolve().parents[1]
if str(_BOT_DIR) not in sys.path:
    sys.path.insert(0, str(_BOT_DIR))

from app.config import BotWorkerSettings
from app.orchestrator import InterviewOrchestrator


class _DummyAdapter:
    def set_abort_check(self, fn) -> None:
        return None

    async def join(self, *a, **kw) -> bool:
        return True

    async def start_screen_share(self) -> bool:
        return True

    async def open_chat(self) -> bool:
        return True

    async def send_chat(self, text: str) -> bool:
        return True

    async def read_new_messages(self):
        return []

    async def is_in_call(self) -> bool:
        return True

    async def leave(self) -> None:
        return None


class TestDurationCutoffAndMeetGuard(unittest.TestCase):
    def test_default_thresholds_zoom_and_meet(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BotWorkerSettings(
                uploads_dir=Path(td),
                audio_dir=Path(td) / "aud",
                zoom_session_warn_minutes=32,
                zoom_session_hard_end_minutes=35,
                meet_session_warn_minutes=52,
                meet_session_hard_end_minutes=55,
            )
            orch = InterviewOrchestrator(
                session_id="s1",
                tenant_id="t1",
                username="u1",
                candidate_name="User 1",
                provider="google_meet",
                meeting_url="https://meet.google.com/abc-defg-hij",
                questions=[{"question_id": 1, "question": "Q1", "category": "Tech", "time_limit_sec": 60}],
                expected_descriptors=[],
                config=cfg,
            )
            self.assertEqual(orch._zoom_guard_thresholds_sec(), (32 * 60.0, 35 * 60.0))
            self.assertEqual(orch._meet_guard_thresholds_sec(), (52 * 60.0, 55 * 60.0))

    def test_cutoff_skips_padding_unshown_questions_and_flags_duration_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BotWorkerSettings(uploads_dir=Path(td), audio_dir=Path(td) / "aud", ready_buffer_sec=0)
            emitted = []

            async def _on_ev(ev):
                emitted.append(ev)

            qs = [
                {"question_id": 101, "question": "Q1", "category": "Python", "time_limit_sec": 60},
                {"question_id": 102, "question": "Q2", "category": "Python", "time_limit_sec": 60},
                {"question_id": 103, "question": "Q3", "category": "Python", "time_limit_sec": 60},
                {"question_id": 104, "question": "Q4", "category": "Python", "time_limit_sec": 60},
            ]
            orch = InterviewOrchestrator(
                session_id="s_meet_cut",
                tenant_id="t1",
                username="cand1",
                candidate_name="Cand 1",
                provider="google_meet",
                meeting_url="https://meet.google.com/abc-defg-hij",
                questions=qs,
                expected_descriptors=[],
                config=cfg,
                on_event_cb=_on_ev,
            )

            async def _noop(*a, **kw):
                return None

            async def _true(*a, **kw):
                return True

            async def _stop_seg(save_path=None):
                return {"saved_path": str(save_path) if save_path else None, "voicedFrames": 2, "maxRms": 0.05}

            async def _fake_wait_q(q_idx, q, q_started_at):
                if q_idx == 0:
                    return "submitted"
                orch._duration_limit_ended = True
                return "ended"

            async def _fake_transcribe(p: Path):
                from app.transcriber import TranscriptionResult

                return TranscriptionResult(text=f"Spoken {p.name}", provider="deepgram", word_count=2)

            orch.worker.start = _noop  # type: ignore[assignment]
            orch.worker.stop = _noop  # type: ignore[assignment]
            orch.worker.show_welcome = _noop  # type: ignore[assignment]
            orch.worker.show_question = _noop  # type: ignore[assignment]
            orch.worker.show_transition = _noop  # type: ignore[assignment]
            orch.worker.show_completed = _noop  # type: ignore[assignment]
            orch.worker.start_screencast_stream = _noop  # type: ignore[assignment]
            orch.worker.stop_screencast_stream = _noop  # type: ignore[assignment]
            orch.worker.start_live_pcm_stream = _noop  # type: ignore[assignment]
            orch.worker.stop_live_pcm_stream = _noop  # type: ignore[assignment]
            orch.worker.start_audio_segment = _noop  # type: ignore[assignment]
            orch.worker.stop_audio_segment = _stop_seg  # type: ignore[assignment]
            orch._sync_visual_feed = _noop  # type: ignore[assignment]
            orch._wait_for_candidate = _true  # type: ignore[assignment]
            orch._wait_question_outcome = _fake_wait_q  # type: ignore[assignment]
            orch.transcriber.transcribe_file = _fake_transcribe  # type: ignore[assignment]

            with patch("app.orchestrator.create_adapter_for_url", return_value=_DummyAdapter()):
                asyncio.run(orch.run())

            completed_ev = [e for e in emitted if e.get("event") == "completed"][-1]
            self.assertTrue(completed_ev.get("duration_limit_ended"))
            # Only displayed questions Q1 & Q2 are emitted; undisplayed Q3 & Q4 are NOT padded
            self.assertEqual([a["question_id"] for a in completed_ev["answers"]], [101, 102])


if __name__ == "__main__":
    unittest.main()
