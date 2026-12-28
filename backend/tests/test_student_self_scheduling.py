"""Tests for Org Timetable, Student Self-Scheduling, Slot Locking, Late-Join Overflow, and Cutoff Evaluation."""
from __future__ import annotations

import copy
import re
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.admin import routes as admin_routes
from app.auth import dependencies as auth_deps
from app.meetings import routes as meeting_routes
from app.services import (
    email_service,
    evaluation_service,
    exam_session_service,
    meeting_service,
    settings_resolver,
    student_service,
    timetable_service,
)
from app.student import routes as student_routes

IST = timezone(timedelta(hours=5, minutes=30))


def _matches(doc: Dict[str, Any], filt: Dict[str, Any]) -> bool:
    for k, cond in (filt or {}).items():
        val = doc.get(k)
        if isinstance(cond, dict):
            if "$ne" in cond and val == cond["$ne"]:
                return False
            if "$in" in cond and val not in cond["$in"]:
                return False
            if "$lt" in cond and not (isinstance(val, (int, float)) and val < cond["$lt"]):
                return False
            if "$gt" in cond and not (isinstance(val, (int, float)) and val > cond["$gt"]):
                return False
        elif val != cond:
            return False
    return True


def _apply_update(doc: Dict[str, Any], upd: Dict[str, Any]) -> None:
    if "$set" in upd:
        for k, v in upd["$set"].items():
            doc[k] = copy.deepcopy(v)
    if "$setOnInsert" in upd and "_inserted_once" not in doc:
        for k, v in upd["$setOnInsert"].items():
            doc.setdefault(k, copy.deepcopy(v))
    if "$unset" in upd:
        for k in upd["$unset"].keys():
            doc.pop(k, None)
    if "$inc" in upd:
        for k, delta in upd["$inc"].items():
            doc[k] = (doc.get(k) or 0) + delta
    if "$pull" in upd:
        for k, target in upd["$pull"].items():
            if isinstance(doc.get(k), list):
                doc[k] = [x for x in doc[k] if x != target]


class _FakeRes:
    def __init__(self, matched_count: int = 0, deleted_count: int = 0) -> None:
        self.matched_count = matched_count
        self.modified_count = matched_count
        self.deleted_count = deleted_count


class _FakeCursor:
    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key: str, direction: int = 1) -> "_FakeCursor":
        self._docs.sort(key=lambda d: str(d.get(key) or ""), reverse=(direction < 0))
        return self

    def __iter__(self):
        return iter(self._docs)


class _FakeCollection:
    def __init__(self, *, unique_keys: Optional[List[tuple[str, ...]]] = None) -> None:
        self.docs: List[Dict[str, Any]] = []
        self._unique_keys = unique_keys or []

    def insert_one(self, doc: Dict[str, Any]) -> None:
        stored = copy.deepcopy(doc)
        for u_fields in self._unique_keys:
            for existing in self.docs:
                if all(existing.get(f) == stored.get(f) for f in u_fields):
                    raise DuplicateKeyError(f"Duplicate key on {u_fields}")
        stored.setdefault("_id", ObjectId())
        self.docs.append(stored)

    def find_one(self, filt: Dict[str, Any], proj: Optional[Dict[str, int]] = None) -> Optional[Dict[str, Any]]:
        for d in self.docs:
            if _matches(d, filt):
                out = copy.deepcopy(d)
                if proj and proj.get("_id") == 0:
                    out.pop("_id", None)
                return out
        return None

    def find(self, filt: Dict[str, Any], proj: Optional[Dict[str, int]] = None) -> _FakeCursor:
        rows = []
        for d in self.docs:
            if _matches(d, filt):
                out = copy.deepcopy(d)
                if proj and proj.get("_id") == 0:
                    out.pop("_id", None)
                rows.append(out)
        return _FakeCursor(rows)

    def count_documents(self, filt: Dict[str, Any]) -> int:
        return sum(1 for d in self.docs if _matches(d, filt))

    def update_one(self, filt: Dict[str, Any], upd: Dict[str, Any], upsert: bool = False) -> _FakeRes:
        for d in self.docs:
            if _matches(d, filt):
                _apply_update(d, upd)
                return _FakeRes(1)
        if upsert:
            new_doc = {k: copy.deepcopy(v) for k, v in filt.items() if not isinstance(v, dict)}
            new_doc.setdefault("_id", ObjectId())
            _apply_update(new_doc, upd)
            self.docs.append(new_doc)
            return _FakeRes(1)
        return _FakeRes(0)

    def update_many(self, filt: Dict[str, Any], upd: Dict[str, Any]) -> _FakeRes:
        cnt = 0
        for d in self.docs:
            if _matches(d, filt):
                _apply_update(d, upd)
                cnt += 1
        return _FakeRes(cnt)

    def find_one_and_update(self, filt: Dict[str, Any], upd: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for d in self.docs:
            if _matches(d, filt):
                before = copy.deepcopy(d)
                _apply_update(d, upd)
                return before
        return None

    def delete_one(self, filt: Dict[str, Any]) -> _FakeRes:
        for i, d in enumerate(self.docs):
            if _matches(d, filt):
                self.docs.pop(i)
                return _FakeRes(deleted_count=1)
        return _FakeRes(deleted_count=0)

    def delete_many(self, filt: Dict[str, Any]) -> _FakeRes:
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _matches(d, filt)]
        return _FakeRes(deleted_count=before - len(self.docs))


class _FakeDB:
    def __init__(self) -> None:
        self.users = _FakeCollection()
        self.tenants = _FakeCollection()
        self.tenant_settings = _FakeCollection()
        self.platform_settings = _FakeCollection()
        self.timetables = _FakeCollection()
        self.timetable_slot_locks = _FakeCollection(
            unique_keys=[("tenant_id", "provider", "slot_start")]
        )
        self.batches = _FakeCollection()
        self.questions = _FakeCollection()
        self.categories = _FakeCollection()
        self.classes = _FakeCollection()
        self.exam_sessions = _FakeCollection()
        self.live_exams = _FakeCollection()
        self.submissions = _FakeCollection()
        self.evaluations = _FakeCollection()
        self.session_logs = _FakeCollection()
        self.proctoring_logs = _FakeCollection()
        self.exam_recordings = _FakeCollection()
        self.screen_recordings = _FakeCollection()
        self.meeting_queue = _FakeCollection()

    def __getitem__(self, name: str) -> _FakeCollection:
        return getattr(self, name)


def _next_working_day_ist(from_utc: Optional[datetime] = None, skip_sunday: bool = True) -> date:
    base = (from_utc or datetime.now(timezone.utc)).astimezone(IST).date() + timedelta(days=1)
    if skip_sunday and base.weekday() == 6:
        base += timedelta(days=1)
    return base


class TestStudentSelfSchedulingAndEvaluations(unittest.TestCase):
    def setUp(self) -> None:
        self.db = _FakeDB()
        self.tid = "acme"
        self.db.tenants.insert_one({"tenant_id": self.tid, "org_name": "Acme Corp", "is_active": True})
        self.db.tenant_settings.insert_one(
            {
                "tenant_id": self.tid,
                "schedule_selection_mode": "student",
                "conferencing_provider": "web_portal",
                "zoom_meeting_link": "https://zoom.us/j/1234567890",
                "google_meet_link": "https://meet.google.com/abc-defg-hij",
                "org_timetable": {
                    "timezone": "Asia/Kolkata",
                    "working_days": [0, 1, 2, 3, 4, 5],
                    "start_time": "09:00",
                    "end_time": "18:00",
                    "advance_booking_days": 15,
                    "portal_max_duration_minutes": 180,
                    "slot_gap_minutes": 5,
                },
            }
        )
        for uname, name in [("alice", "Alice A"), ("bob", "Bob B"), ("charlie", "Charlie C")]:
            self.db.users.insert_one(
                {
                    "tenant_id": self.tid,
                    "username": uname,
                    "role": "student",
                    "name": name,
                    "email": f"{uname}@example.com",
                    "attempts_taken": 0,
                    "max_attempts": 3,
                    "face_registered": True,
                    "face_descriptor": [0.1] * 128,
                    "is_terminated": False,
                }
            )
        for qid in range(1, 11):
            self.db.questions.insert_one(
                {
                    "tenant_id": self.tid,
                    "question_id": qid,
                    "question": f"Technical Question {qid}",
                    "category": "Python",
                    "difficulty": "Medium",
                }
            )

    def test_configured_modes_and_grid_slots(self) -> None:
        with (
            patch.object(timetable_service, "is_zoom_oauth_configured", return_value=False),
            patch.object(timetable_service, "is_google_meet_api_configured", return_value=False),
            patch.object(timetable_service, "is_teams_api_configured", return_value=False),
        ):
            modes = timetable_service.get_configured_student_modes(self.db, self.tid)
            ids = [m["id"] for m in modes]
            self.assertEqual(ids, ["web_portal", "zoom", "google_meet"])
            self.assertEqual(modes[0]["label"], "Web Portal")
            self.assertNotIn("teams", ids)

            # With Teams auto OAuth configured, Teams appears; without Zoom/Meet links/OAuth, they stay hidden.
        self.db.tenant_settings.update_one(
            {"tenant_id": self.tid},
            {"$set": {"zoom_meeting_link": "", "google_meet_link": ""}},
        )
        with (
            patch.object(timetable_service, "is_zoom_oauth_configured", return_value=False),
            patch.object(timetable_service, "is_google_meet_api_configured", return_value=False),
            patch.object(timetable_service, "is_teams_api_configured", return_value=True),
        ):
            modes2 = timetable_service.get_configured_student_modes(self.db, self.tid)
            self.assertEqual([m["id"] for m in modes2], ["web_portal", "teams"])

    def test_exclusive_zoom_meet_slot_locks_vs_chrome_unlimited(self) -> None:
        work_day = _next_working_day_ist()
        with (
            patch.object(timetable_service, "is_zoom_oauth_configured", return_value=False),
            patch.object(timetable_service, "is_google_meet_api_configured", return_value=False),
            patch.object(timetable_service, "is_teams_api_configured", return_value=True),
        ):
            zoom_av = timetable_service.get_available_slots_for_date(self.db, self.tid, "zoom", work_day.isoformat())
            self.assertFalse(zoom_av["unlimited"])
            self.assertEqual(zoom_av["slot_minutes"], 40)
            self.assertEqual(zoom_av["gap_minutes"], 5)
            self.assertGreater(len(zoom_av["slots"]), 5)
            # First slot 09:00 - 09:40 IST, second 09:45 - 10:25 IST (5-min gap)
            self.assertEqual(zoom_av["slots"][0]["start_label"], "9:00 AM")
            self.assertEqual(zoom_av["slots"][0]["end_label"], "9:40 AM")
            self.assertEqual(zoom_av["slots"][1]["start_label"], "9:45 AM")

            meet_av = timetable_service.get_available_slots_for_date(
                self.db, self.tid, "google_meet", work_day.isoformat()
            )
            self.assertEqual(meet_av["slot_minutes"], 55)
            self.assertEqual(meet_av["slots"][0]["start_label"], "9:00 AM")
            self.assertEqual(meet_av["slots"][0]["end_label"], "9:55 AM")
            self.assertEqual(meet_av["slots"][1]["start_label"], "10:00 AM")

            # Alice books first Zoom slot
            s0 = zoom_av["slots"][0]
            alice_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "alice"})
            booked = timetable_service.book_student_timetable_slot(
                self.db,
                self.tid,
                alice_doc,
                conferencing_provider="zoom",
                start_time=s0["start_time"],
                end_time=s0["end_time"],
            )
            self.assertEqual(booked["booked_by"], "student")
            self.assertEqual(booked["slot_status"], "active")

            # Now slot 0 reports Full for Bob, while slot 1 stays Available
            zoom_av_after = timetable_service.get_available_slots_for_date(
                self.db, self.tid, "zoom", work_day.isoformat()
            )
            self.assertTrue(zoom_av_after["slots"][0]["is_full"])
            self.assertFalse(zoom_av_after["slots"][0]["available"])
            self.assertTrue(zoom_av_after["slots"][1]["available"])

            # Bob attempting to claim Alice's exact slot raises 409
            bob_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "bob"})
            with self.assertRaises(HTTPException) as ctx:
                timetable_service.book_student_timetable_slot(
                    self.db,
                    self.tid,
                    bob_doc,
                    conferencing_provider="zoom",
                    start_time=s0["start_time"],
                    end_time=s0["end_time"],
                )
            self.assertEqual(ctx.exception.status_code, 409)

            # Chrome (Web Portal) & Teams generate 1-hour unlimited slots & block > 60 min windows
            chrome_av = timetable_service.get_available_slots_for_date(
                self.db, self.tid, "web_portal", work_day.isoformat()
            )
            self.assertTrue(chrome_av["unlimited"])
            self.assertEqual(chrome_av["slot_minutes"], 60)
            self.assertEqual(len(chrome_av["slots"]), 9)
            self.assertEqual(chrome_av["slots"][0]["start_label"], "9:00 AM")
            self.assertEqual(chrome_av["slots"][0]["end_label"], "10:00 AM")

            t_start = datetime(work_day.year, work_day.month, work_day.day, 10, 0, tzinfo=IST).isoformat()
            t_end = datetime(work_day.year, work_day.month, work_day.day, 11, 0, tzinfo=IST).isoformat()
            t_long_end = datetime(work_day.year, work_day.month, work_day.day, 15, 0, tzinfo=IST).isoformat()
            charlie_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "charlie"})
            timetable_service.book_student_timetable_slot(
                self.db, self.tid, bob_doc, conferencing_provider="web_portal", start_time=t_start, end_time=t_end
            )
            timetable_service.book_student_timetable_slot(
                self.db, self.tid, charlie_doc, conferencing_provider="teams", start_time=t_start, end_time=t_end
            )
            dave = {"username": "dave", "tenant_id": self.tid, "role": "student"}
            with self.assertRaises(HTTPException) as long_ctx:
                timetable_service.book_student_timetable_slot(
                    self.db, self.tid, dave, conferencing_provider="web_portal", start_time=t_start, end_time=t_long_end
                )
            self.assertEqual(long_ctx.exception.status_code, 400)

            # Exceeding 15-day IRCTC advance booking window fails cleanly
            far_day = date.today() + timedelta(days=17)
            far_start = datetime(far_day.year, far_day.month, far_day.day, 10, 0, tzinfo=IST).isoformat()
            far_end = datetime(far_day.year, far_day.month, far_day.day, 11, 0, tzinfo=IST).isoformat()
            with self.assertRaises(HTTPException) as far_ctx:
                timetable_service.book_student_timetable_slot(
                    self.db, self.tid, dave, conferencing_provider="web_portal", start_time=far_start, end_time=far_end
                )
            self.assertEqual(far_ctx.exception.status_code, 400)

    def test_late_join_overflow_reserves_next_slot_or_blocks_conflict(self) -> None:
        now_utc = datetime(2026, 12, 21, 3, 30, tzinfo=timezone.utc)  # Mon 09:00 IST
        day = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
        s0_start = day.isoformat()
        s0_end = (day + timedelta(minutes=40)).isoformat()
        s1_start = (day + timedelta(minutes=45)).isoformat()
        s1_end = (day + timedelta(minutes=85)).isoformat()

        alice_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "alice"})
        bob_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "bob"})

        with patch.object(timetable_service, "is_zoom_oauth_configured", return_value=False):
            timetable_service.book_student_timetable_slot(
                self.db, self.tid, alice_doc, conferencing_provider="zoom", start_time=s0_start, end_time=s0_end, now_utc=now_utc
            )
            # Case 1: Next slot is EMPTY and Alice joins at 09:15 IST (15 min late > 10m grace)
            sched_a = timetable_service.resolve_student_timetable(self.db, self.tid, alice_doc, now_utc=day + timedelta(minutes=15))
            late_ok = timetable_service.check_and_reserve_late_join(
                self.db, self.tid, alice_doc, sched_a, now_utc=day + timedelta(minutes=15)
            )
            self.assertTrue(late_ok["allowed"])
            self.assertTrue(late_ok["overflow_reserved"])

            # Now Bob CANNOT book the 09:45-10:25 overflow-reserved slot
            with self.assertRaises(HTTPException) as ctx:
                timetable_service.book_student_timetable_slot(
                    self.db, self.tid, bob_doc, conferencing_provider="zoom", start_time=s1_start, end_time=s1_end, now_utc=now_utc
                )
            self.assertEqual(ctx.exception.status_code, 409)

            # Case 2: Clear Alice and let Bob book slot 1 FIRST -> Alice joins 15m late -> Blocked + Missed + Email notice flag
            timetable_service.delete_timetable(self.db, self.tid, "alice")
            timetable_service.book_student_timetable_slot(
                self.db, self.tid, bob_doc, conferencing_provider="zoom", start_time=s1_start, end_time=s1_end, now_utc=now_utc
            )
            timetable_service.book_student_timetable_slot(
                self.db, self.tid, alice_doc, conferencing_provider="zoom", start_time=s0_start, end_time=s0_end, now_utc=now_utc
            )
            sched_a2 = timetable_service.resolve_student_timetable(self.db, self.tid, alice_doc, now_utc=day + timedelta(minutes=15))
            late_blk = timetable_service.check_and_reserve_late_join(
                self.db, self.tid, alice_doc, sched_a2, now_utc=day + timedelta(minutes=15)
            )
            self.assertFalse(late_blk["allowed"])
            self.assertTrue(late_blk["notify_late_conflict"])
            sched_after_miss = timetable_service.resolve_student_timetable(self.db, self.tid, alice_doc, now_utc=day + timedelta(minutes=16))
            self.assertEqual(sched_after_miss["slot_state"], "missed")

    def test_attempt_end_consumes_slot_and_bot_refund_restores(self) -> None:
        now_utc = datetime(2026, 12, 21, 3, 25, tzinfo=timezone.utc)  # Mon 08:55 IST
        day = datetime(2026, 12, 21, 9, 0, tzinfo=IST)
        s0_start = day.isoformat()
        s0_end = (day + timedelta(minutes=40)).isoformat()
        alice_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "alice"})

        with patch.object(timetable_service, "is_zoom_oauth_configured", return_value=False):
            timetable_service.book_student_timetable_slot(
                self.db, self.tid, alice_doc, conferencing_provider="zoom", start_time=s0_start, end_time=s0_end, now_utc=now_utc
            )
        with patch.object(
            exam_session_service,
            "resolve_student_timetable",
            return_value={
                "can_take_exam": True,
                "schedule": {
                    "conferencing_provider": "zoom",
                    "booked_by": "student",
                    "start_time": s0_start,
                    "end_time": s0_end,
                },
            },
        ):
            started = exam_session_service.start_exam_session(self.db, self.tid, "alice", total_questions=5)
        sid = started["session_id"]
        exam_session_service.end_exam_session(self.db, self.tid, "alice", sid, completed=False, termination_reason="")

        # Slot is consumed after attempt -> student prompts to choose fresh slot for attempt 2
        res_after_end = timetable_service.resolve_student_timetable(self.db, self.tid, alice_doc, now_utc=day + timedelta(minutes=5))
        self.assertEqual(res_after_end["slot_state"], "no_timetable")
        self.assertEqual(self.db.timetable_slot_locks.count_documents({"tenant_id": self.tid, "username": "alice"}), 0)

        # Simulate bot crash technical refund -> slot restores to active (if end_time hasn't passed)
        with patch.object(timetable_service, "datetime", wraps=datetime) as mock_dt:
            mock_dt.now.return_value = day + timedelta(minutes=5)
            exam_session_service.refund_failed_attempt_if_eligible(
                self.db, self.tid, "alice", sid, reason="bot crashed", failure_code="failed"
            )
        tt_row = self.db.timetables.find_one({"tenant_id": self.tid, "target_id": "alice"})
        self.assertEqual(tt_row["slot_status"], "active")

    def test_cutoff_scores_displayed_only_while_early_exit_scores_full_assigned(self) -> None:
        import asyncio

        assigned = [
            {"question_id": i, "question": f"Technical Question {i}", "category": "Python"}
            for i in range(1, 5)
        ]

        async def _fake_batch(items: List[Dict[str, Any]]) -> Dict[str, Any]:
            res = {}
            for it in items:
                res[str(it["id"])] = {
                    "score": 8.0,
                    "correctness": 8,
                    "completeness": 8,
                    "clarity": 8,
                    "feedback": "Good",
                    "topic": "Python",
                    "ai_used": True,
                    "answer_original": it["answer"],
                    "answer_corrected": None,
                    "needs_human_review": False,
                    "review_reasons": [],
                    "scoring_engine_version": evaluation_service.SCORING_ENGINE_VERSION,
                }
            return {"results": res, "summary": "Solid performance."}

        # Session 1: Zoom/Meet time_limit_cutoff with 2 of 4 displayed (score 8.0 each -> 80%, NOT 40%)
        self.db.exam_sessions.insert_one(
            {
                "tenant_id": self.tid,
                "username": "alice",
                "session_id": "sess_cutoff",
                "attempt_number": 1,
                "status": "completed",
                "ended_reason": "time_limit_cutoff",
                "total_questions": 4,
                "assigned_questions": assigned,
            }
        )
        for qid in (1, 2):
            self.db.submissions.insert_one(
                {
                    "tenant_id": self.tid,
                    "username": "alice",
                    "session_id": "sess_cutoff",
                    "question_id": qid,
                    "question_order": qid,
                    "question_text": f"Technical Question {qid}",
                    "question_category": "Python",
                    "answer": "Complete technical explanation here.",
                }
            )

        # Session 2: early_exit on Web Portal / Meet /end with 2 of 4 answered -> 2 skipped 0 -> 40%
        self.db.exam_sessions.insert_one(
            {
                "tenant_id": self.tid,
                "username": "bob",
                "session_id": "sess_early",
                "attempt_number": 1,
                "status": "abandoned",
                "ended_reason": "early_exit",
                "total_questions": 4,
                "assigned_questions": assigned,
            }
        )
        for qid in (1, 2):
            self.db.submissions.insert_one(
                {
                    "tenant_id": self.tid,
                    "username": "bob",
                    "session_id": "sess_early",
                    "question_id": qid,
                    "question_order": qid,
                    "question_text": f"Technical Question {qid}",
                    "question_category": "Python",
                    "answer": "Complete technical explanation here.",
                }
            )

        with (
            patch.object(evaluation_service, "evaluate_batch_with_summary", side_effect=_fake_batch),
            patch.object(evaluation_service, "align_summary_with_final_result", side_effect=lambda s, *a: s),
        ):
            ev_cutoff = asyncio.run(
                evaluation_service.run_session_ai_evaluation(self.db, self.tid, "alice", "sess_cutoff")
            )
            ev_early = asyncio.run(
                evaluation_service.run_session_ai_evaluation(self.db, self.tid, "bob", "sess_early")
            )

        self.assertEqual(ev_cutoff["final_result"]["scoring_scope"], "displayed_only")
        self.assertEqual(len(ev_cutoff["questions"]), 2)
        self.assertEqual(ev_cutoff["final_result"]["adjusted_score"], 80)

        self.assertEqual(ev_early["final_result"]["scoring_scope"], "full_assigned")
        self.assertEqual(len(ev_early["questions"]), 4)
        self.assertEqual(ev_early["final_result"]["adjusted_score"], 40)

        # Verify _compute_grade_breakdown respects time_limit_cutoff vs early_exit when raw fallback runs
        self.db.exam_sessions.insert_one(
            {
                "tenant_id": self.tid,
                "username": "charlie",
                "session_id": "sess_cut_raw",
                "attempt_number": 1,
                "status": "completed",
                "ended_reason": "time_limit_cutoff",
                "total_questions": 20,
            }
        )
        self.db.submissions.insert_one(
            {
                "tenant_id": self.tid,
                "username": "charlie",
                "session_id": "sess_cut_raw",
                "attempt_number": 1,
                "question_id": 1,
                "score": 80,
            }
        )
        gb = admin_routes._compute_grade_breakdown(self.db, self.tid)
        self.assertEqual(gb["avg_score"], 66.7)
        self.assertEqual(gb["excellent"], 2)
        self.assertEqual(gb["needs_review"], 1)

    def test_credentials_and_late_slot_emails(self) -> None:
        import asyncio

        sent_payloads: List[Dict[str, Any]] = []

        async def _fake_send(to_email: str, subject: str, body: str, **kwargs):
            sent_payloads.append({"to": to_email, "subject": subject, "body": body, **kwargs})
            return True

        fake_cfg = {
            "host": "smtp.example.com",
            "port": 587,
            "user": "noreply@example.com",
            "password": "secret",
            "from_addr": "noreply@example.com",
            "app_name": "SmartInterview",
            "configured": True,
        }
        with (
            patch.object(email_service, "_get_smtp_config", return_value=fake_cfg),
            patch.object(email_service, "send_email_async", side_effect=_fake_send),
        ):
            ok1 = asyncio.run(
                email_service.send_student_credentials_email_async(
                    to_email="stu@example.com",
                    candidate_name="Stu One",
                    org_name="Acme",
                    tenant_id=self.tid,
                    username="stu1",
                    raw_password="pw",
                    schedule_selection_mode="student",
                    org_timetable_summary="Mon, Tue, 9:00 AM - 6:00 PM IST",
                )
            )
            ok2 = asyncio.run(
                email_service.send_late_slot_blocked_email_async(
                    to_email="stu@example.com",
                    candidate_name="Stu One",
                    org_name="Acme",
                    tenant_id=self.tid,
                    username="stu1",
                    provider="zoom",
                    next_slot_start="2026-12-21T04:15:00+00:00",
                    reply_to="hr@acme.com",
                )
            )
        self.assertTrue(ok1 and ok2)
        self.assertIn("Register Face ID &amp; Choose Slot", sent_payloads[0]["html_body"])
        self.assertIn("Step 1 & 2: Register Your Face ID and select your Exam Mode & Time Slot", sent_payloads[0]["body"])
        self.assertIn("Mon, Tue, 9:00 AM - 6:00 PM IST", sent_payloads[0]["body"])
        self.assertIn("10-minute", sent_payloads[1]["body"])
        self.assertIn("hr@acme.com", sent_payloads[1]["body"])

    def test_fastapi_onboarding_and_student_endpoints(self) -> None:
        app = FastAPI()
        app.include_router(admin_routes.router, prefix="/api/admin")
        app.include_router(student_routes.router, prefix="/student")
        app.include_router(meeting_routes.router, prefix="/meetings")

        # Prepare a fresh student without Face ID in 'student' mode
        self.db.users.insert_one(
            {
                "tenant_id": self.tid,
                "username": "newstu",
                "role": "student",
                "name": "New Student",
                "email": "newstu@example.com",
                "attempts_taken": 0,
                "max_attempts": 3,
                "face_registered": False,
                "is_terminated": False,
            }
        )
        tok = meeting_service.sign_face_page_token(self.tid, "newstu")
        work_day = _next_working_day_ist()

        app.dependency_overrides[auth_deps.require_admin] = lambda: {
            "username": "admin1",
            "tenant_id": self.tid,
            "role": "admin",
            "email": "hr@acme.com",
        }
        app.dependency_overrides[auth_deps.require_student] = lambda: {
            "username": "newstu",
            "tenant_id": self.tid,
            "role": "student",
        }

        with (
            patch.object(meeting_routes, "get_db", return_value=self.db),
            patch.object(student_routes, "get_db", return_value=self.db),
            patch.object(admin_routes, "get_db", return_value=self.db),
            patch.object(timetable_service, "is_zoom_oauth_configured", return_value=False),
            patch.object(timetable_service, "is_google_meet_api_configured", return_value=False),
            patch.object(timetable_service, "is_teams_api_configured", return_value=False),
            patch.object(meeting_routes, "send_booking_confirmation_email_async", new=AsyncMock(return_value=True)) as confirm_meet_mock,
            patch.object(student_routes, "send_booking_confirmation_email_async", new=AsyncMock(return_value=True)) as confirm_stu_mock,
        ):
            client = TestClient(app)
            # 1. Student portal initially sees needs_slot_selection=True
            st_res = client.get("/student/exam-status")
            self.assertEqual(st_res.status_code, 200)
            st_data = st_res.json()
            self.assertTrue(st_data["needs_slot_selection"])
            self.assertEqual(st_data["slot_state"], "no_timetable")
            self.assertIn("Web Portal", [m["label"] for m in st_data["configured_modes"]])

            # 2. Onboarding Step 2 fetches available slots & books Zoom slot (+ confirmation email triggered)
            opt_res = client.get(
                f"/meetings/slot-options?tenant_id={self.tid}&username=newstu&token={tok}&provider=zoom&date={work_day.isoformat()}"
            )
            self.assertEqual(opt_res.status_code, 200)
            first_zoom = opt_res.json()["availability"]["slots"][0]

            book_res = client.post(
                "/meetings/book-slot",
                json={
                    "tenant_id": self.tid,
                    "username": "newstu",
                    "token": tok,
                    "conferencing_provider": "zoom",
                    "start_time": first_zoom["start_time"],
                    "end_time": first_zoom["end_time"],
                },
            )
            self.assertEqual(book_res.status_code, 200)
            self.assertEqual(confirm_meet_mock.call_count, 1)

            # 3. Admin students list & profile reflect Self-Booked slot + per-student timer override
            list_res = client.get("/api/admin/students")
            self.assertEqual(list_res.status_code, 200)
            stu_row = next(s for s in list_res.json()["students"] if s["username"] == "newstu")
            self.assertEqual(stu_row["schedule_summary"]["booked_by"], "student")
            self.assertEqual(stu_row["schedule_summary"]["conferencing_provider"], "zoom")

            timer_res = client.put("/api/admin/students/newstu", json={"question_timer_sec": 120})
            self.assertEqual(timer_res.status_code, 200)
            self.assertEqual(timer_res.json()["student"]["question_timer_sec"], 120)

            # 4. Admin clears slot -> needs_slot_selection returns True -> student books 1h Chrome slot -> email sent
            del_res = client.delete("/api/admin/timetable/newstu")
            self.assertEqual(del_res.status_code, 200)
            st_after = client.get("/student/exam-status").json()
            self.assertTrue(st_after["needs_slot_selection"])

            portal_opt = client.get(f"/student/slot-options?provider=web_portal&date={work_day.isoformat()}").json()
            first_chrome = portal_opt["availability"]["slots"][0]
            self.assertEqual(first_chrome["duration_minutes"], 60)
            stu_book = client.post(
                "/student/book-slot",
                json={
                    "conferencing_provider": "web_portal",
                    "start_time": first_chrome["start_time"],
                    "end_time": first_chrome["end_time"],
                },
            )
            self.assertEqual(stu_book.status_code, 200)
            self.assertEqual(confirm_stu_mock.call_count, 1)

    def test_default_send_email_and_three_day_advance_reminder_dispatch(self) -> None:
        import asyncio

        # Verify CreateStudentRequest defaults send_email=True
        req = admin_routes.CreateStudentRequest(name="Ravi Kumar", email="ravi@example.com")
        self.assertTrue(req.send_email)

        now_utc = datetime(2026, 12, 21, 3, 30, tzinfo=timezone.utc)  # Mon 09:00 IST
        # Alice books 2 days ahead (within 3 days -> no reminder needed)
        day_near = datetime(2026, 12, 23, 10, 0, tzinfo=IST)
        # Bob books 5 days ahead (> 3 days -> reminder scheduled 3 days before exam)
        day_far = datetime(2026, 12, 26, 10, 0, tzinfo=IST)

        alice_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "alice"})
        bob_doc = self.db.users.find_one({"tenant_id": self.tid, "username": "bob"})

        booked_near = timetable_service.book_student_timetable_slot(
            self.db,
            self.tid,
            alice_doc,
            conferencing_provider="web_portal",
            start_time=day_near.isoformat(),
            end_time=(day_near + timedelta(minutes=60)).isoformat(),
            now_utc=now_utc,
        )
        booked_far = timetable_service.book_student_timetable_slot(
            self.db,
            self.tid,
            bob_doc,
            conferencing_provider="web_portal",
            start_time=day_far.isoformat(),
            end_time=(day_far + timedelta(minutes=60)).isoformat(),
            now_utc=now_utc,
        )
        self.assertFalse(booked_near["reminder_required"])
        self.assertTrue(booked_far["reminder_required"])

        sent_mails: List[Dict[str, Any]] = []

        async def _fake_send(to_email: str, subject: str, body: str, **kwargs):
            sent_mails.append({"to": to_email, "subject": subject, "body": body, **kwargs})
            return True

        fake_cfg = {
            "host": "smtp.example.com",
            "port": 587,
            "user": "noreply@example.com",
            "password": "secret",
            "from_addr": "noreply@example.com",
            "app_name": "SmartInterview",
            "configured": True,
        }
        with (
            patch.object(email_service, "_get_smtp_config", return_value=fake_cfg),
            patch.object(email_service, "send_email_async", side_effect=_fake_send),
        ):
            # 1 day later (still 4 days out): too early, 0 reminders sent
            early_cnt = asyncio.run(
                email_service.dispatch_due_interview_reminders(self.db, now_utc=now_utc + timedelta(days=1))
            )
            self.assertEqual(early_cnt, 0)

            # At exactly T-3 days: Bob gets 1 reminder email
            due_cnt = asyncio.run(
                email_service.dispatch_due_interview_reminders(
                    self.db, now_utc=day_far.astimezone(timezone.utc) - timedelta(days=3)
                )
            )
            self.assertEqual(due_cnt, 1)
            self.assertEqual(len(sent_mails), 1)
            self.assertEqual(sent_mails[0]["to"], "bob@example.com")
            self.assertIn("Reminder: Interview in 3 Days", sent_mails[0]["subject"])

            # Re-running sweeper does not duplicate email
            dup_cnt = asyncio.run(
                email_service.dispatch_due_interview_reminders(
                    self.db, now_utc=day_far.astimezone(timezone.utc) - timedelta(days=2)
                )
            )
            self.assertEqual(dup_cnt, 0)
            self.assertEqual(len(sent_mails), 1)

    def test_launch_unavailable_shows_server_busy_without_bot_leaks(self) -> None:
        app = FastAPI()
        app.include_router(meeting_routes.router, prefix="/meetings")

        now_utc = datetime.now(timezone.utc)
        start_iso = (now_utc - timedelta(minutes=2)).isoformat()
        end_iso = (now_utc + timedelta(minutes=38)).isoformat()
        self.db.timetables.insert_one(
            {
                "tenant_id": self.tid,
                "target_id": "alice",
                "start_time": start_iso,
                "end_time": end_iso,
                "conferencing_provider": "zoom",
                "meeting_link": "https://zoom.us/j/1234567890",
                "is_active": True,
                "booked_by": "student",
                "slot_status": "active",
            }
        )
        nonce = "testnonce"
        self.db.users.update_one(
            {"tenant_id": self.tid, "username": "alice"},
            {"$set": {"voice_pass_nonce": nonce, "voice_registered": True}},
        )
        self.db.tenants.update_one(
            {"tenant_id": self.tid},
            {"$set": {"max_concurrent_bots": 3}},
            upsert=True,
        )
        vpass = meeting_service.sign_voice_pass_token(self.tid, "alice", nonce)
        raw_docker_err = 'Bot worker returned HTTP 503: {"detail":"Failed to launch bot container: failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine"}'
        mock_launch = AsyncMock(return_value={"dispatched": False, "error": raw_docker_err})

        with (
            patch.object(meeting_routes, "get_db", return_value=self.db),
            patch.object(
                meeting_routes,
                "launch_bot_worker_session",
                new=mock_launch,
            ),
        ):
            client = TestClient(app)
            res = client.get(f"/meetings/launch?tenant_id={self.tid}&username=alice&voice_pass={vpass}")
        self.assertEqual(mock_launch.await_args.args[0]["tenant_max_concurrent"], 3)
        self.assertEqual(res.status_code, 503)
        html_out = res.text
        visible_html = re.sub(r"<style>.*?</style>", "", html_out, flags=re.S | re.I)
        self.assertIn("Server is currently busy", visible_html)
        self.assertIn("kindly contact your company/institution", visible_html)
        self.assertNotRegex(visible_html.lower(), r"\bbot\b")
        for forbidden in ("bot worker", "bot container", "docker", "container", "npipe", "503"):
            self.assertNotIn(forbidden, visible_html.lower())
        # Internal admin/log diagnostic remains intact in db.live_exams
        live_row = self.db.live_exams.find_one({"tenant_id": self.tid, "username": "alice"})
        self.assertIn("docker", str((live_row or {}).get("bot_error") or "").lower())

    def test_admin_scheduled_expired_slot_marks_missed_unless_attended(self) -> None:
        now_utc = datetime(2026, 12, 24, 13, 0, tzinfo=timezone.utc)
        sched_map = {
            "stu_missed": {
                "target_id": "stu_missed",
                "booked_by": "admin",
                "slot_status": "active",
                "is_active": True,
                "conferencing_provider": "google_meet",
                "start_time": "2026-12-24T10:00:00+00:00",
                "end_time": "2026-12-24T11:00:00+00:00",
            },
            "stu_done": {
                "target_id": "stu_done",
                "booked_by": "admin",
                "slot_status": "active",
                "is_active": True,
                "conferencing_provider": "zoom",
                "start_time": "2026-12-24T10:00:00+00:00",
                "end_time": "2026-12-24T11:00:00+00:00",
            },
            "stu_future": {
                "target_id": "stu_future",
                "booked_by": "admin",
                "slot_status": "active",
                "is_active": True,
                "conferencing_provider": "web_portal",
                "start_time": "2026-12-24T14:00:00+00:00",
                "end_time": "2026-12-24T15:00:00+00:00",
            },
        }
        missed_summary = admin_routes._summarize_student_schedule(
            {"username": "stu_missed", "group_id": None},
            sched_map,
            "admin",
            now_utc,
            [],
        )
        self.assertEqual(missed_summary["slot_status"], "missed")

        done_summary = admin_routes._summarize_student_schedule(
            {"username": "stu_done", "group_id": None, "attempts_taken": 1},
            sched_map,
            "admin",
            now_utc,
            [{"status": "completed", "started_at": "2026-12-24T10:15:00+00:00"}],
        )
        self.assertEqual(done_summary["slot_status"], "completed")

        future_summary = admin_routes._summarize_student_schedule(
            {"username": "stu_future", "group_id": None},
            sched_map,
            "admin",
            now_utc,
            [],
        )
        self.assertEqual(future_summary["slot_status"], "active")


if __name__ == "__main__":
    unittest.main()
