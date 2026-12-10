"""Automated tests for WebRTC/WS streaming stability, event-loop unblocking, and 2-step face/audio grace."""
from __future__ import annotations

import asyncio
import base64
import copy
from datetime import datetime, timedelta, timezone
import inspect
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.admin import routes as admin_routes
from app.auth import routes as auth_routes
from app.auth.dependencies import get_current_user, require_admin, require_student
from app.realtime import routes as realtime_routes
from app.realtime.admin_ws_manager import AdminLiveWsManager
from app.realtime.screen_manager import screen_manager
from app.services import exam_session_service, face_service, proctoring_service
from app.services.speaker_monitor_service import (
    SAMPLE_RATE,
    SessionAudioMonitor,
    VOICE_STRONG_MISMATCH_THRESHOLD,
    cosine_similarity,
)
from app.student import routes as student_routes


def _matches(doc: Dict[str, Any], filt: Dict[str, Any]) -> bool:
    for k, cond in (filt or {}).items():
        val = doc.get(k)
        if isinstance(cond, dict):
            if "$ne" in cond and val == cond["$ne"]:
                return False
            if "$gt" in cond and not (isinstance(val, (int, float)) and val > cond["$gt"]):
                return False
            if "$lt" in cond and not (isinstance(val, (int, float)) and val < cond["$lt"]):
                return False
        elif val != cond:
            return False
    return True


def _apply_update(doc: Dict[str, Any], upd: Dict[str, Any]) -> None:
    if "$set" in upd:
        for k, v in upd["$set"].items():
            doc[k] = copy.deepcopy(v)
    if "$unset" in upd:
        for k in upd["$unset"].keys():
            doc.pop(k, None)
    if "$inc" in upd:
        for k, delta in upd["$inc"].items():
            doc[k] = (doc.get(k) or 0) + delta


class _FakeRes:
    def __init__(self, matched_count: int = 0) -> None:
        self.matched_count = matched_count


class _FakeCol:
    def __init__(self) -> None:
        self.docs: List[Dict[str, Any]] = []

    def insert_one(self, doc: Dict[str, Any]) -> None:
        self.docs.append(copy.deepcopy(doc))

    def find_one(self, filt: Dict[str, Any], proj: Optional[Dict[str, int]] = None) -> Optional[Dict[str, Any]]:
        for d in self.docs:
            if _matches(d, filt):
                return copy.deepcopy(d)
        return None

    def find(self, filt: Dict[str, Any], proj: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
        return [copy.deepcopy(d) for d in self.docs if _matches(d, filt)]

    def count_documents(self, filt: Dict[str, Any]) -> int:
        return sum(1 for d in self.docs if _matches(d, filt))

    def update_one(self, filt: Dict[str, Any], upd: Dict[str, Any], upsert: bool = False) -> _FakeRes:
        for d in self.docs:
            if _matches(d, filt):
                _apply_update(d, upd)
                return _FakeRes(1)
        if upsert:
            new_doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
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


class _FakeDB:
    def __init__(self) -> None:
        self.users = _FakeCol()
        self.exam_sessions = _FakeCol()
        self.live_exams = _FakeCol()
        self.proctoring_logs = _FakeCol()
        self.proctoring_evidence = _FakeCol()
        self.tenant_settings = _FakeCol()
        self.submissions = _FakeCol()
        self.batches = _FakeCol()
        self.session_logs = _FakeCol()
        self.sessions = _FakeCol()


class _DummyWS:
    def __init__(self) -> None:
        self.accepted = False
        self.sent: List[Dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, data: Dict[str, Any]) -> None:
        self.sent.append(data)


def _norm_vec(index: int, dim: int = 128) -> List[float]:
    vec = [0.0] * dim
    vec[index] = 1.0
    return vec


def _norm_np(index: int, dim: int = 20) -> np.ndarray:
    arr = np.zeros(dim, dtype=np.float32)
    arr[index] = 1.0
    return arr


class TestPortalStreamingAndStability(unittest.IsolatedAsyncioTestCase):
    def test_face_verify_two_step_confirm_strike_via_service_and_route(self) -> None:
        db = _FakeDB()
        registered = _norm_vec(0, 128)
        impostor = _norm_vec(1, 128)
        db.users.insert_one(
            {
                "tenant_id": "t1",
                "username": "stu1",
                "role": "student",
                "face_registered": True,
                "face_descriptor": registered,
                "face_descriptors": [registered],
            }
        )
        db.exam_sessions.insert_one(
            {"tenant_id": "t1", "username": "stu1", "session_id": "sess_face", "status": "in_progress"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "t1",
                "username": "stu1",
                "session_id": "sess_face",
                "identity_status": "verified",
                "warnings": 0,
                "is_live": True,
            }
        )
        tiny_snap = "data:image/jpeg;base64," + base64.b64encode(b"fakejpeg").decode("ascii")

        app = FastAPI()
        app.include_router(student_routes.router, prefix="/api/student")
        app.dependency_overrides[require_student] = lambda: {
            "tenant_id": "t1",
            "username": "stu1",
            "role": "student",
        }

        with (
            tempfile.TemporaryDirectory() as tmp_dir,
            patch.object(student_routes, "get_db", return_value=db),
            patch.object(student_routes, "get_org_exam_settings", return_value={"max_warnings": 3}),
            patch.object(proctoring_service, "settings", SimpleNamespace(uploads_dir=Path(tmp_dir))),
            patch.object(proctoring_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(student_routes, "end_exam_session", return_value={"ended": True}),
        ):
            client = TestClient(app)

            # Frame 1 (confirm_strike=False): detects mismatch but defers strike & snapshot write
            r1 = client.post(
                "/api/student/verify-face",
                json={"face_descriptor": impostor, "session_id": "sess_face", "context": "continuous", "confirm_strike": False},
            )
            self.assertEqual(r1.status_code, 200)
            d1 = r1.json()
            self.assertFalse(d1["matched"])
            self.assertTrue(d1.get("strike_deferred"))
            self.assertEqual(db.proctoring_logs.count_documents({}), 0)
            self.assertEqual(db.proctoring_evidence.count_documents({}), 0)
            self.assertEqual(db.live_exams.find_one({"session_id": "sess_face"})["identity_status"], "verified")

            # Frame 2 (confirm_strike=True + snapshot): records formal strike, logs evidence & flips status
            r2 = client.post(
                "/api/student/verify-face",
                json={
                    "face_descriptor": impostor,
                    "session_id": "sess_face",
                    "context": "continuous",
                    "snapshot_b64": tiny_snap,
                    "confirm_strike": True,
                },
            )
            self.assertEqual(r2.status_code, 200)
            d2 = r2.json()
            self.assertFalse(d2["matched"])
            self.assertFalse(d2.get("should_terminate"))
            self.assertEqual(d2["warnings"], 1)
            self.assertEqual(db.proctoring_logs.count_documents({"event": "face_mismatch"}), 1)
            self.assertEqual(db.proctoring_evidence.count_documents({"event_name": "face_mismatch"}), 1)
            self.assertEqual(db.live_exams.find_one({"session_id": "sess_face"})["identity_status"], "mismatch")

            # Verify default confirm_strike=True in face_service preserves backward compatibility
            direct = face_service.verify_student_face(
                db, "t1", "stu1", impostor, session_id="sess_face", context="continuous", max_warnings=3
            )
            self.assertFalse(direct["matched"])
            self.assertEqual(direct["warnings"], 2)

    async def test_voice_mismatch_requires_two_consecutive_chunks_and_runs_off_event_loop(self) -> None:
        db = _FakeDB()
        baseline = _norm_np(0, 20)
        different_voice = _norm_np(1, 20)
        # Ensure similarity would have tripped the old 1-chunk severe bypass (< 0.45)
        self.assertLess(cosine_similarity(baseline, different_voice), VOICE_STRONG_MISMATCH_THRESHOLD)

        db.live_exams.insert_one(
            {
                "tenant_id": "t1",
                "username": "stu1",
                "session_id": "sess_audio",
                "identity_status": "verified",
                "voice_status": "calibrated",
                "warnings": 0,
                "is_live": True,
            }
        )
        monitor = SessionAudioMonitor("t1", "stu1", "sess_audio", max_warnings=5)
        monitor.set_baseline_embedding(baseline, source="enrolled")

        loop_tid = threading.get_ident()
        prepare_tids: List[int] = []
        record_tids: List[int] = []

        orig_prepare = monitor._prepare_pcm_chunk_sync

        def _wrapped_prepare(d: Any, pcm: bytes, sr: int):
            prepare_tids.append(threading.get_ident())
            return (False, b"voiced_pcm_payload")

        def _wrapped_record(d: Any, ev_type: str, detail: str):
            record_tids.append(threading.get_ident())
            return {"event": ev_type, "detail": detail, "warnings": 1, "should_terminate": False}

        with (
            patch.object(monitor, "_prepare_pcm_chunk_sync", side_effect=_wrapped_prepare),
            patch.object(monitor, "_record_event", side_effect=_wrapped_record),
        ):
            # 1) Chunk 1 mismatch + Chunk 2 matches -> ZERO warning, streak resets to 0
            with patch.object(monitor, "_embed_pcm_sync", return_value=different_voice):
                ev1 = await monitor.process_pcm_chunk(db, b"\x01\x00" * 640, source_sr=SAMPLE_RATE)
            self.assertEqual(ev1, [])
            self.assertEqual(monitor._consecutive_voice_mismatch, 1)

            with patch.object(monitor, "_embed_pcm_sync", return_value=baseline):
                ev_recover = await monitor.process_pcm_chunk(db, b"\x01\x00" * 640, source_sr=SAMPLE_RATE)
            self.assertEqual(ev_recover, [])
            self.assertEqual(monitor._consecutive_voice_mismatch, 0)
            self.assertEqual(db.live_exams.find_one({"session_id": "sess_audio"})["voice_status"], "verified")

            # 2) Two consecutive mismatches -> Chunk 1 silent, Chunk 2 emits voice_mismatch
            with patch.object(monitor, "_embed_pcm_sync", return_value=different_voice):
                ev_a = await monitor.process_pcm_chunk(db, b"\x01\x00" * 640, source_sr=SAMPLE_RATE)
                self.assertEqual(ev_a, [])
                self.assertEqual(monitor._consecutive_voice_mismatch, 1)

                ev_b = await monitor.process_pcm_chunk(db, b"\x01\x00" * 640, source_sr=SAMPLE_RATE)
                self.assertEqual(len(ev_b), 1)
                self.assertEqual(ev_b[0]["event"], "voice_mismatch")
                self.assertEqual(monitor._consecutive_voice_mismatch, 0)

        self.assertGreaterEqual(len(prepare_tids), 4)
        self.assertTrue(all(tid != loop_tid for tid in prepare_tids))
        self.assertEqual(len(record_tids), 1)
        self.assertNotEqual(record_tids[0], loop_tid)

    async def test_sync_route_threadpool_dispatch_and_admin_ws_nonblocking_payload(self) -> None:
        student_sync_handlers = [
            student_routes.student_profile,
            student_routes.student_exam_status,
            student_routes.student_register_face,
            student_routes.student_verify_face,
            student_routes.get_student_exam_questions,
            student_routes.student_start_exam,
            student_routes.student_submit_answer,
            student_routes.student_proctor_event,
            student_routes.student_end_exam,
            student_routes.student_get_evaluation,
        ]
        admin_sync_handlers = [
            admin_routes.admin_profile,
            admin_routes.dashboard_stats,
            admin_routes.list_students,
            admin_routes.get_student_profile,
            admin_routes.update_student,
            admin_routes.reset_student_attempts,
            admin_routes.delete_student,
            admin_routes.list_questions,
            admin_routes.delete_question,
            admin_routes.question_availability,
            admin_routes.list_categories,
            admin_routes.list_scoped_categories,
            admin_routes.add_category,
            admin_routes.delete_category,
            admin_routes.list_classes,
            admin_routes.add_class,
            admin_routes.get_timetables,
            admin_routes.get_single_timetable,
            admin_routes.remove_timetable,
            admin_routes.get_tenant_exam_settings,
            admin_routes.save_tenant_exam_settings,
            admin_routes.reset_tenant_exam_settings,
            admin_routes.list_submissions,
            admin_routes.list_live_exams,
            admin_routes.get_live_exam_logs,
            admin_routes.get_attempt_preview,
            admin_routes.download_bulk_template,
        ]
        for fn in student_sync_handlers + admin_sync_handlers:
            self.assertFalse(
                inspect.iscoroutinefunction(fn),
                f"Sync PyMongo handler {fn.__name__} must be def (not async def) so FastAPI runs it in worker threadpool",
            )

        mgr = AdminLiveWsManager()
        ws = _DummyWS()
        loop_tid = threading.get_ident()
        observed_tids: List[int] = []

        def _build_off_loop(db: Any, tid: str) -> Dict[str, Any]:
            observed_tids.append(threading.get_ident())
            return {"type": "live-exams", "tenant_id": tid, "exams": []}

        with patch.object(mgr, "_build_payload", side_effect=_build_off_loop):
            await mgr.connect(ws, "t1", db=object())
            await mgr.broadcast_live_exams(object(), "t1")

        self.assertEqual(len(observed_tids), 2)
        self.assertTrue(all(tid != loop_tid for tid in observed_tids))
        self.assertEqual(len(ws.sent), 2)

    def test_stale_live_exams_reaper_clears_abandoned_and_keeps_active_sessions(self) -> None:
        db = _FakeDB()
        now = datetime.now(timezone.utc)
        stale_ts = (now - timedelta(minutes=31)).isoformat()
        fresh_ts = (now - timedelta(seconds=15)).isoformat()
        meeting_active_ts = (now - timedelta(minutes=12)).isoformat()

        # 1) Phantom portal student who joined & quit without submitting -> stale & no WS open
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "Ningamma", "session_id": "sess_stale", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "Ningamma",
                "session_id": "sess_stale",
                "is_live": True,
                "status": "active",
                "mode": "web_portal",
                "started_at": stale_ts,
                "updated_at": stale_ts,
            }
        )
        # 2) Portal student whose updated_at is old (>90s) BUT still has an active student WS connected -> KEEP
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "active_ws", "session_id": "sess_ws", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "active_ws",
                "session_id": "sess_ws",
                "is_live": True,
                "status": "active",
                "mode": "web_portal",
                "started_at": stale_ts,
                "updated_at": stale_ts,
            }
        )
        # 3) Portal student who just started/heartbeated 15s ago -> KEEP
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "fresh_stu", "session_id": "sess_fresh", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "fresh_stu",
                "session_id": "sess_fresh",
                "is_live": True,
                "status": "active",
                "mode": "web_portal",
                "started_at": fresh_ts,
                "updated_at": fresh_ts,
            }
        )
        # 4) Zoom meeting student active for 12m -> KEEP; Failed Zoom bot -> CLOSE
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "zoom_ok", "session_id": "sess_zoom", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "zoom_ok",
                "session_id": "sess_zoom",
                "is_live": True,
                "status": "active",
                "mode": "zoom",
                "bot_status": "in_progress",
                "started_at": meeting_active_ts,
                "updated_at": meeting_active_ts,
            }
        )
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "zoom_fail", "session_id": "sess_zfail", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "zoom_fail",
                "session_id": "sess_zfail",
                "is_live": True,
                "status": "active",
                "mode": "zoom",
                "bot_status": "failed",
                "started_at": fresh_ts,
                "updated_at": fresh_ts,
            }
        )

        app = FastAPI()
        app.include_router(admin_routes.router, prefix="/api/admin")
        app.dependency_overrides[require_admin] = lambda: {
            "tenant_id": "12345",
            "username": "admin",
            "role": "admin",
        }

        screen_manager.portal_sockets.clear()
        screen_manager.register_portal_socket("12345", "active_ws")
        try:
            with patch.object(admin_routes, "get_db", return_value=db):
                client = TestClient(app)
                res = client.get("/api/admin/live-exams")
                self.assertEqual(res.status_code, 200)
                live_usernames = sorted(row["username"] for row in res.json()["exams"])
                self.assertEqual(live_usernames, ["active_ws", "fresh_stu", "zoom_ok"])

            ningamma_sess = db.exam_sessions.find_one({"session_id": "sess_stale"})
            self.assertEqual(ningamma_sess["status"], "abandoned")
            ningamma_live = db.live_exams.find_one({"session_id": "sess_stale"})
            self.assertFalse(ningamma_live["is_live"])
            zfail_live = db.live_exams.find_one({"session_id": "sess_zfail"})
            self.assertFalse(zfail_live["is_live"])

            # Verify AdminLiveWsManager payload also filters stale entries when pushing initial WS state
            mgr = AdminLiveWsManager()
            payload = mgr._build_payload(db, "12345")
            self.assertEqual(sorted(e["username"] for e in payload["exams"]), ["active_ws", "fresh_stu", "zoom_ok"])
        finally:
            screen_manager.portal_sockets.clear()

    async def test_ws_disconnect_grace_reaper_logout_abandon_and_idempotency(self) -> None:
        self.assertFalse(inspect.iscoroutinefunction(student_routes.student_heartbeat))
        db = _FakeDB()
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "Ningamma", "session_id": "sess_disc", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "Ningamma",
                "session_id": "sess_disc",
                "is_live": True,
                "status": "active",
                "mode": "web_portal",
                "started_at": old_ts,
                "updated_at": old_ts,
            }
        )

        # 1) Case-sensitive username Ningamma preserved across WS disconnect reaper
        screen_manager.portal_sockets.clear()
        realtime_routes._disconnect_tasks.clear()
        try:
            with (
                patch.object(realtime_routes, "get_db", return_value=db),
                patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            ):
                # Simulate reconnect before grace expires -> must NOT close
                screen_manager.register_portal_socket("12345", "Ningamma")
                await realtime_routes._abandon_after_disconnect_grace("12345", "Ningamma", delay_seconds=0.02)
                self.assertTrue(db.live_exams.find_one({"session_id": "sess_disc"})["is_live"])

                # Simulate last WS closed -> grace runs out -> closes abandoned session cleanly
                self.assertEqual(screen_manager.unregister_portal_socket("12345", "Ningamma"), 0)
                await realtime_routes._abandon_after_disconnect_grace("12345", "Ningamma", delay_seconds=0.02)
                self.assertFalse(db.live_exams.find_one({"session_id": "sess_disc"})["is_live"])
                self.assertEqual(db.exam_sessions.find_one({"session_id": "sess_disc"})["status"], "abandoned")
        finally:
            screen_manager.portal_sockets.clear()
            realtime_routes._disconnect_tasks.clear()

        # 2) Idempotency guard: completed exam cannot be overwritten as abandoned by late unload
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "stu_done", "session_id": "sess_done", "status": "completed", "ended_at": old_ts}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "stu_done",
                "session_id": "sess_done",
                "is_live": False,
                "status": "completed",
                "mode": "web_portal",
            }
        )
        with patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None):
            idem = exam_session_service.end_exam_session(
                db, "12345", "stu_done", "sess_done", completed=False, termination_reason=""
            )
        self.assertTrue(idem.get("already_ended"))
        self.assertEqual(db.exam_sessions.find_one({"session_id": "sess_done"})["status"], "completed")

        # 3) Student heartbeat + Logout auto-abandon
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "stu_quit", "session_id": "sess_quit", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "stu_quit",
                "session_id": "sess_quit",
                "is_live": True,
                "status": "active",
                "mode": "web_portal",
                "started_at": old_ts,
                "updated_at": old_ts,
            }
        )
        app = FastAPI()
        app.include_router(student_routes.router, prefix="/student")
        app.include_router(auth_routes.router, prefix="/auth")
        stu_user = {"tenant_id": "12345", "username": "stu_quit", "role": "student", "session_id": "jwt_sid_1"}
        app.dependency_overrides[require_student] = lambda: stu_user
        app.dependency_overrides[get_current_user] = lambda: stu_user

        with (
            patch.object(student_routes, "get_db", return_value=db),
            patch.object(auth_routes, "get_db", return_value=db),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
        ):
            client = TestClient(app)
            hb = client.post("/student/heartbeat", json={"session_id": "sess_quit"})
            self.assertEqual(hb.status_code, 200)
            self.assertTrue(hb.json()["active"])

            lo = client.post("/auth/logout")
            self.assertEqual(lo.status_code, 200)
            self.assertFalse(db.live_exams.find_one({"session_id": "sess_quit"})["is_live"])
            self.assertEqual(db.exam_sessions.find_one({"session_id": "sess_quit"})["status"], "abandoned")

            hb_after = client.post("/student/heartbeat", json={"session_id": "sess_quit"})
            self.assertEqual(hb_after.status_code, 200)
            self.assertFalse(hb_after.json()["active"])

    def test_main_app_imports_without_circular_import(self) -> None:
        import importlib
        import app.main as main_mod

        importlib.reload(main_mod)
        self.assertTrue(hasattr(main_mod, "app"))

    def test_atomic_end_exam_session_and_schedule_broadcast_no_stale_scan(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        db = _FakeDB()
        now_ts = datetime.now(timezone.utc).isoformat()
        db.exam_sessions.insert_one(
            {"tenant_id": "12345", "username": "Ankush", "session_id": "sess_cas", "status": "started"}
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "12345",
                "username": "Ankush",
                "session_id": "sess_cas",
                "is_live": True,
                "status": "active",
                "mode": "web_portal",
                "started_at": now_ts,
                "updated_at": now_ts,
            }
        )

        # Simulate concurrent pagehide + ngOnDestroy race using lock-free find_one_and_update CAS
        with patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(
                    pool.map(
                        lambda _: exam_session_service.end_exam_session(
                            db, "12345", "Ankush", "sess_cas", completed=False, termination_reason=""
                        ),
                        range(4),
                    )
                )
        # Exactly one non-already_ended winner, zero duplicate session_logs rows
        self.assertEqual(db.session_logs.count_documents({"session_id": "sess_cas", "action": "exam_abandoned"}), 1)
        self.assertEqual(sum(1 for r in results if not r.get("already_ended")), 1)

        # Verify schedule_broadcast skips expensive stale cleanup scan on hot submit/proctor path
        mgr = AdminLiveWsManager()
        mgr.connections["12345"] = [_DummyWS()]
        with (
            patch.object(exam_session_service, "cleanup_stale_live_exams") as mock_cleanup,
            patch.object(mgr, "_push_payload", return_value=None),
        ):
            mgr.schedule_broadcast(db, "12345")
            mock_cleanup.assert_not_called()

        # Verify clearing stale termination_reason on student reset
        db.users.insert_one(
            {
                "tenant_id": "12345",
                "username": "Ankush",
                "role": "student",
                "attempts_taken": 4,
                "is_terminated": True,
                "termination_reason": "Old termination reason",
                "terminated_at": now_ts,
            }
        )
        from app.services.student_service import update_student_record

        updated = update_student_record(db, "12345", "Ankush", reset_attempts=True)
        self.assertEqual(updated["attempts_taken"], 0)
        self.assertFalse(updated["is_terminated"])
        self.assertEqual(updated["termination_reason"], "")

    def test_update_student_max_attempts_respects_attempts_taken_and_bounds(self) -> None:
        from fastapi import HTTPException
        from app.services.student_service import update_student_record

        db = _FakeDB()
        db.users.insert_one(
            {
                "tenant_id": "12345",
                "username": "stu_taken",
                "role": "student",
                "attempts_taken": 4,
                "max_attempts": 4,
            }
        )

        # Cannot decrease max_attempts below attempts_taken (4)
        with self.assertRaises(HTTPException) as ctx_low:
            update_student_record(db, "12345", "stu_taken", max_attempts=3)
        self.assertEqual(ctx_low.exception.status_code, 400)
        self.assertIn("4", ctx_low.exception.detail)

        # Cannot exceed 20
        with self.assertRaises(HTTPException) as ctx_high:
            update_student_record(db, "12345", "stu_taken", max_attempts=21)
        self.assertEqual(ctx_high.exception.status_code, 400)

        # Can increase and decrease back down to attempts_taken (4)
        inc = update_student_record(db, "12345", "stu_taken", max_attempts=6)
        self.assertEqual(inc["max_attempts"], 6)
        dec = update_student_record(db, "12345", "stu_taken", max_attempts=4)
        self.assertEqual(dec["max_attempts"], 4)

        # Resetting attempts allows lowering max_attempts back to 1
        reset = update_student_record(db, "12345", "stu_taken", max_attempts=1, reset_attempts=True)
        self.assertEqual(reset["attempts_taken"], 0)
        self.assertEqual(reset["max_attempts"], 1)

    async def test_webrtc_ws_intercom_two_way_binary_relay_and_tenant_isolation(self) -> None:
        from app.realtime.webrtc_signaling import WebRtcSignalingManager

        class _BinaryWS(_DummyWS):
            def __init__(self) -> None:
                super().__init__()
                self.bytes_sent: List[bytes] = []

            async def send_bytes(self, data: bytes) -> None:
                self.bytes_sent.append(data)

        mgr = WebRtcSignalingManager()
        stu_ws = _BinaryWS()
        adm_ws = _BinaryWS()
        other_adm_ws = _BinaryWS()

        await mgr.register_intercom_student("12345", "Guru1", stu_ws)
        await mgr.register_intercom_admin("12345", "Guru1", adm_ws)
        await mgr.register_intercom_admin("99999", "Guru1", other_adm_ws)

        await mgr.relay_intercom_from_student("12345", "Guru1", b"\x01\x02\x03\x04")
        await mgr.relay_intercom_from_admin("12345", "Guru1", b"\x05\x06\x07\x08")

        self.assertEqual(adm_ws.bytes_sent, [b"\x01\x02\x03\x04"])
        self.assertEqual(stu_ws.bytes_sent, [b"\x05\x06\x07\x08"])
        self.assertEqual(other_adm_ws.bytes_sent, [])

        mgr.unregister_intercom_admin("12345", "Guru1", adm_ws)
        mgr.unregister_intercom_student("12345", "Guru1", stu_ws)
        self.assertNotIn("12345::guru1", mgr.intercom_admins)
        self.assertNotIn("12345::guru1", mgr.intercom_students)

    async def test_voice_check_strict_desktop_mobile_and_deepgram_network_guards(self) -> None:
        import io
        from fastapi import HTTPException, UploadFile
        from app.services.voice_check_service import VoiceCheckNetworkError, verify_voice_check_transcript

        # 1) Strict web portal (desktop): exact sentence + fuzzy name pass; wrong words/names fail
        ok_exact = verify_voice_check_transcript("My name is Guru and I am ready for the test.", "Guru", is_mobile=False)
        self.assertTrue(ok_exact["verified"])
        self.assertEqual(ok_exact["mode"], "strict_web")

        ok_fuzzy = verify_voice_check_transcript("My name is Gooru, I'm ready for the test!", "Guru", is_mobile=False)
        self.assertTrue(ok_fuzzy["verified"])

        ok_ankush = verify_voice_check_transcript(
            "My name is Ankoosh Kumar and I am ready for the test", "Ankush Kumar", is_mobile=False
        )
        self.assertTrue(ok_ankush["verified"])

        bad_user_example = verify_voice_check_transcript("Hello, my name is this one, I study", "Guru", is_mobile=False)
        self.assertFalse(bad_user_example["verified"])

        bad_wrong_name = verify_voice_check_transcript(
            "My name is Rahul and I am ready for the test", "Guru", is_mobile=False
        )
        self.assertFalse(bad_wrong_name["verified"])
        self.assertEqual(bad_wrong_name["reason"], "name_mismatch")

        bad_partial = verify_voice_check_transcript("I am ready for the test", "Guru", is_mobile=False)
        self.assertFalse(bad_partial["verified"])

        bad_order = verify_voice_check_transcript("test ready for my name is Guru", "Guru", is_mobile=False)
        self.assertFalse(bad_order["verified"])

        # 2) Mobile (phone): 3-4 key prompt words pass cleanly, unrelated "I study" still fails
        mob_ok_short = verify_voice_check_transcript("My name Guru ready test", "Guru", is_mobile=True)
        self.assertTrue(mob_ok_short["verified"])
        self.assertEqual(mob_ok_short["mode"], "mobile")

        mob_ok_phrase = verify_voice_check_transcript("I am ready for the test", "Guru", is_mobile=True)
        self.assertTrue(mob_ok_phrase["verified"])

        mob_bad_unrelated = verify_voice_check_transcript(
            "Hello, my name is this one, I study", "Guru", is_mobile=True
        )
        self.assertFalse(mob_bad_unrelated["verified"])

        # 3) Route /enroll-voice enforces Deepgram transcript + blocks slow-network bypass with 503
        async def _call_enroll(dg_side_effect: Any, *, is_mobile: bool = False) -> Dict[str, Any]:
            upload = UploadFile(filename="voice_check.wav", file=io.BytesIO(b"RIFF" + b"\x00" * 64))
            fake_db = _FakeDB()
            fake_eff = {
                "stt_provider": "deepgram",
                "deepgram_api_key": "dg_test_key",
                "deepgram_model": "nova-3",
                "deepgram_language": "en",
            }
            student_user = {"tenant_id": "12345", "username": "Guru1", "name": "Guru", "role": "student"}
            with (
                patch.object(student_routes, "get_effective_settings", return_value=fake_eff),
                patch.object(student_routes, "get_db", return_value=fake_db),
                patch.object(student_routes, "transcribe_voice_check_with_deepgram", side_effect=dg_side_effect),
                patch.object(
                    student_routes,
                    "enroll_student_voice",
                    return_value={"enrolled": True, "voiced_sec": 2.4},
                ) as mock_enroll,
            ):
                res = await student_routes.student_enroll_voice(
                    audio=upload,
                    session_id="",
                    spoken_transcript="",
                    student_name="Guru",
                    is_mobile=is_mobile,
                    stt_source="web_speech",
                    student=student_user,
                )
                return {"res": res, "enroll_calls": mock_enroll.call_count}

        # Valid Deepgram audio -> succeeds & enrolls
        ok_route = await _call_enroll(["My name is Guru and I am ready for the test."])
        self.assertTrue(ok_route["res"]["verified"])
        self.assertTrue(ok_route["res"]["enrolled"])
        self.assertEqual(ok_route["enroll_calls"], 1)

        # Wrong spoken audio -> 422 even if client lied
        with self.assertRaises(HTTPException) as ctx_422:
            await _call_enroll(["Hello my name is this one I study"])
        self.assertEqual(ctx_422.exception.status_code, 422)

        # Slow / unreachable Deepgram internet -> 503 (never bypassed!)
        with self.assertRaises(HTTPException) as ctx_503:
            await _call_enroll([VoiceCheckNetworkError("timeout")])
        self.assertEqual(ctx_503.exception.status_code, 503)

    def test_multiple_screens_detected_proctoring_strike_and_penalty(self) -> None:
        from app.evaluation.ai_evaluation import compute_behavior_analysis
        from app.services.proctoring_service import CRITICAL_PROCTOR_EVENTS, record_proctor_event

        self.assertIn("multiple_screens_detected", CRITICAL_PROCTOR_EVENTS)

        class _Col:
            def __init__(self, rows=None):
                self.rows = list(rows or [])

            def find_one(self, filt, proj=None):
                for doc in self.rows:
                    if all(doc.get(k) == v for k, v in filt.items()):
                        return dict(doc)
                return None

            def insert_one(self, doc):
                self.rows.append(dict(doc))

            def update_one(self, filt, upd):
                for doc in self.rows:
                    if all(doc.get(k) == v for k, v in filt.items()):
                        for k, v in upd.get("$set", {}).items():
                            doc[k] = v
                        for k, inc in upd.get("$inc", {}).items():
                            doc[k] = int(doc.get(k, 0)) + int(inc)

        db = type("_Db", (), {})()
        db.proctoring_logs = _Col()
        db.proctoring_evidence = _Col()
        db.exam_sessions = _Col([{"tenant_id": "t1", "username": "u1", "session_id": "s1", "status": "active"}])
        db.live_exams = _Col([{"tenant_id": "t1", "username": "u1", "session_id": "s1", "warnings": 4}])

        with patch("app.services.proctoring_service.admin_ws_manager.schedule_broadcast"):
            res = record_proctor_event(
                db=db,
                tenant_id="t1",
                username="u1",
                session_id="s1",
                event_type="multiple_screens_detected",
                detail="External or secondary display detected",
                event_id="ev_ms_1",
                max_warnings=5,
            )

        self.assertFalse(res["duplicate"])
        self.assertEqual(res["warnings"], 5)
        self.assertTrue(res["should_terminate"])
        self.assertEqual(db.live_exams.rows[0].get("display_alert"), "External or secondary display detected")

        ba = compute_behavior_analysis(
            [{"event": "multiple_screens_detected", "timestamp": 1000.0}, {"event": "multiple_screens_detected", "timestamp": 1010.0}]
        )
        self.assertEqual(ba["classification"], "Malpractices")
        self.assertEqual(ba["critical_count"], 2)
        self.assertEqual(ba["penalty_percentage"], 10)

    def test_student_profile_history_assigns_unique_sequential_attempt_numbers(self) -> None:
        from app.services.student_service import get_student_full_profile

        class _Cursor:
            def __init__(self, rows):
                self._rows = list(rows)

            def sort(self, key, direction=1):
                self._rows.sort(key=lambda d: str(d.get(key) or ""), reverse=(direction < 0))
                return self

            def __iter__(self):
                return iter(self._rows)

        class _Col:
            def __init__(self, rows=None):
                self.rows = list(rows or [])

            def find_one(self, filt, proj=None):
                for doc in self.rows:
                    if all(doc.get(k) == v for k, v in filt.items()):
                        return dict(doc)
                return None

            def find(self, filt, proj=None):
                return _Cursor([dict(doc) for doc in self.rows if all(doc.get(k) == v for k, v in filt.items())])

        db = type("_Db", (), {})()
        db.users = _Col([{"tenant_id": "12345", "username": "Ankush", "name": "Ankush Kumar", "role": "student", "attempts_taken": 1, "max_attempts": 3}])
        # Mimic 4 refunded sessions all saved with duplicate attempt_number=2 after attempt 1
        db.exam_sessions = _Col([
            {"tenant_id": "12345", "username": "Ankush", "session_id": "s_old", "attempt_number": 1, "status": "terminated", "started_at": "2026-12-07T09:54:00Z", "ended_at": "2026-12-07T09:55:00Z"},
            {"tenant_id": "12345", "username": "Ankush", "session_id": "s_r1", "attempt_number": 2, "status": "abandoned", "started_at": "2026-12-09T09:46:00Z", "ended_at": "2026-12-09T09:46:20Z"},
            {"tenant_id": "12345", "username": "Ankush", "session_id": "s_r2", "attempt_number": 2, "status": "abandoned", "started_at": "2026-12-09T09:59:00Z", "ended_at": "2026-12-09T09:59:20Z"},
            {"tenant_id": "12345", "username": "Ankush", "session_id": "s_r3", "attempt_number": 2, "status": "abandoned", "started_at": "2026-12-09T10:11:00Z", "ended_at": "2026-12-09T10:11:20Z"},
        ])
        db.submissions = _Col([{"tenant_id": "12345", "username": "Ankush", "session_id": "s_old", "score": 0, "decision": "Rejected", "submitted_at": "2026-12-07T09:55:00Z"}])
        # Even if s_old was re-evaluated later, it must stay Attempt 1
        db.evaluations = _Col([{"tenant_id": "12345", "username": "Ankush", "session_id": "s_old", "evaluated_at": "2026-12-10T01:00:00Z", "final_result": {"adjusted_score": 0, "decision": "Rejected"}, "status": "done"}])
        db.categories = _Col([])

        with (
            patch("app.services.student_service.resolve_student_timetable", return_value={"schedule": None}),
            patch("app.services.student_service.get_scoped_category_metadata", return_value=[]),
            patch("app.services.student_service.resolve_effective_student_settings", return_value={}),
            patch("app.services.student_service.get_question_availability_counts", return_value={}),
        ):
            prof = get_student_full_profile(db, "12345", "Ankush")

        hist = prof["history"]
        self.assertEqual([h["attempt_number"] for h in hist], [4, 3, 2, 1])
        self.assertEqual([h["session_id"] for h in hist], ["s_r3", "s_r2", "s_r1", "s_old"])


if __name__ == "__main__":
    unittest.main()
