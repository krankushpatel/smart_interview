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

    def test_student_profile_history_matches_all_submissions_count_and_attempt_numbers(self) -> None:
        from app.admin.routes import _group_submissions_by_attempt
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
        db.users = _Col([{"tenant_id": "t1", "username": "Doraemon", "name": "Doraemon", "role": "student", "attempts_taken": 6, "max_attempts": 10}])
        db.exam_sessions = _Col([
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s1", "attempt_number": 1, "status": "completed", "mode": "web_portal", "started_at": "2026-12-20T01:00:00Z", "ended_at": "2026-12-20T01:10:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s2", "attempt_number": 2, "status": "completed", "mode": "zoom", "started_at": "2026-12-20T02:00:00Z", "ended_at": "2026-12-20T02:10:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s3", "attempt_number": 3, "status": "completed", "mode": "google_meet", "started_at": "2026-12-20T03:00:00Z", "ended_at": "2026-12-20T03:10:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s_ref", "attempt_number": 4, "status": "abandoned", "attempt_refunded": True, "started_at": "2026-12-20T04:00:00Z", "ended_at": "2026-12-20T04:01:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s4", "attempt_number": 4, "status": "completed", "mode": "teams", "started_at": "2026-12-20T05:00:00Z", "ended_at": "2026-12-20T05:10:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s5", "attempt_number": 5, "status": "terminated", "meeting_url": "https://meet.google.com/abc-defg-hij", "started_at": "2026-12-20T06:00:00Z", "ended_at": "2026-12-20T06:10:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s6", "attempt_number": 6, "status": "completed", "started_at": "2026-12-20T07:00:00Z", "ended_at": "2026-12-20T07:10:00Z"},
            {"tenant_id": "t1", "username": "Doraemon", "session_id": "s_started", "attempt_number": 7, "status": "started", "started_at": "2026-12-20T08:00:00Z"},
        ])
        db.submissions = _Col([
            {"tenant_id": "t1", "username": "Doraemon", "session_id": f"s{i}", "question_id": 1, "answer": f"Ans {i}", "score": i * 10, "submitted_at": f"2026-12-20T0{i}:05:00Z"}
            for i in range(1, 7)
        ])
        db.evaluations = _Col([])
        db.proctoring_logs = _Col([])
        db.categories = _Col([])

        all_subs = _group_submissions_by_attempt(db, "t1")
        with (
            patch("app.services.student_service.resolve_student_timetable", return_value={"schedule": None}),
            patch("app.services.student_service.get_scoped_category_metadata", return_value=[]),
            patch("app.services.student_service.resolve_effective_student_settings", return_value={}),
            patch("app.services.student_service.get_question_availability_counts", return_value={}),
        ):
            prof = get_student_full_profile(db, "t1", "Doraemon")

        hist = prof["history"]
        self.assertEqual(len(all_subs), 6)
        self.assertEqual(len(hist), 6)
        subs_map = {item["session_id"]: item["attempt_number"] for item in all_subs}
        hist_map = {item["session_id"]: item["attempt_number"] for item in hist}
        self.assertEqual(hist_map, subs_map)
        self.assertEqual(hist_map["s5"], 5)
        self.assertEqual([h["attempt_number"] for h in hist], [6, 5, 4, 3, 2, 1])
        plat_map = {item["session_id"]: item["platform"] for item in hist}
        subs_plat_map = {item["session_id"]: item["platform"] for item in all_subs}
        expected_plats = {"s1": "web_portal", "s2": "zoom", "s3": "google_meet", "s4": "teams", "s5": "google_meet", "s6": "web_portal"}
        self.assertEqual(plat_map, expected_plats)
        self.assertEqual(subs_plat_map, expected_plats)

    def test_admin_bulk_delete_students_deletes_multiple_and_isolates_tenant(self) -> None:
        from app.admin import routes as admin_routes

        class _Col:
            def __init__(self, rows=None):
                self.rows = list(rows or [])

            def find_one(self, filt, proj=None):
                for doc in self.rows:
                    if all(doc.get(k) == v for k, v in filt.items()):
                        return dict(doc)
                return None

            def find(self, filt, proj=None):
                return [dict(doc) for doc in self.rows if all(doc.get(k) == v for k, v in filt.items())]

            def delete_one(self, filt):
                for idx, doc in enumerate(self.rows):
                    if all(doc.get(k) == v for k, v in filt.items()):
                        self.rows.pop(idx)
                        return type("_Res", (), {"deleted_count": 1})()
                return type("_Res", (), {"deleted_count": 0})()

            def delete_many(self, filt):
                before = len(self.rows)
                self.rows = [doc for doc in self.rows if not all(doc.get(k) == v for k, v in filt.items())]
                return type("_Res", (), {"deleted_count": before - len(self.rows)})()

            def update_many(self, filt, upd):
                return type("_Res", (), {"matched_count": 0, "modified_count": 0})()

        db = type("_Db", (), {})()
        db.users = _Col([
            {"tenant_id": "t1", "username": "stu1", "role": "student"},
            {"tenant_id": "t1", "username": "stu2", "role": "student"},
            {"tenant_id": "t1", "username": "keep1", "role": "student"},
            {"tenant_id": "t2", "username": "stu1", "role": "student"},
        ])
        for attr in (
            "batches", "submissions", "exam_recordings", "screen_recordings", "exam_sessions",
            "proctoring_evidence", "live_exams", "proctoring_logs", "evaluations",
            "session_logs", "timetables", "slot_locks", "sessions", "login_attempts",
        ):
            setattr(db, attr, _Col())

        with patch.object(admin_routes, "get_db", return_value=db):
            res = admin_routes.bulk_delete_students(
                admin_routes.BulkDeleteStudentsRequest(usernames=["stu1", "stu2", "missing_u", "stu1"]),
                admin={"tenant_id": "t1", "username": "adm", "role": "admin"},
            )

        self.assertTrue(res["success"])
        self.assertEqual(res["deleted_count"], 2)
        self.assertEqual(res["deleted_usernames"], ["stu1", "stu2"])
        self.assertEqual(res["not_found"], ["missing_u"])
        remaining = [(d["tenant_id"], d["username"]) for d in db.users.rows]
        self.assertEqual(remaining, [("t1", "keep1"), ("t2", "stu1")])

        # Verify >500 students (e.g. 600) is accepted without a 500-item schema limit
        many = [f"bulk_{i}" for i in range(600)]
        db.users.rows.extend({"tenant_id": "t1", "username": u, "role": "student"} for u in many)
        with patch.object(admin_routes, "get_db", return_value=db):
            big_res = admin_routes.bulk_delete_students(
                admin_routes.BulkDeleteStudentsRequest(usernames=many),
                admin={"tenant_id": "t1", "username": "adm", "role": "admin"},
            )
        self.assertEqual(big_res["deleted_count"], 600)
        self.assertEqual([(d["tenant_id"], d["username"]) for d in db.users.rows], [("t1", "keep1"), ("t2", "stu1")])

    def test_meeting_launch_requires_prejoin_voice_enroll_every_attempt_and_consumes_pass(self) -> None:
        import io
        import wave
        from unittest.mock import AsyncMock
        from app.meetings import routes as meetings_routes

        app = FastAPI()
        app.include_router(meetings_routes.router, prefix="/meetings")
        client = TestClient(app)

        db = _FakeDB()
        db.users.insert_one(
            {
                "tenant_id": "t1",
                "username": "ankush",
                "name": "Ankush Kumar",
                "role": "student",
                "face_registered": True,
                "attempts_taken": 0,
                "max_attempts": 3,
            }
        )
        db.tenant_settings.insert_one({"tenant_id": "t1", "conferencing_provider": "zoom", "max_warnings": 5})

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x10\x05" * 16000)
        wav_bytes = buf.getvalue()

        dispatch_mock = AsyncMock(
            return_value={
                "provider": "zoom",
                "session_id": "sess_zoom_1",
                "redirect_url": "https://zoom.us/j/999888777?uname=Ankush",
                "bot_dispatched": True,
            }
        )

        with (
            patch.object(meetings_routes, "get_db", return_value=db),
            patch.object(meetings_routes, "is_tenant_active", return_value=True),
            patch.object(meetings_routes, "resolve_student_timetable", return_value={"can_take_exam": True, "schedule": None}),
            patch.object(meetings_routes, "prepare_and_dispatch_meeting", dispatch_mock),
            patch("app.services.voice_check_service.get_effective_settings", create=True),
            patch(
                "app.services.platform_settings.get_effective_settings",
                return_value={"stt_provider": "web_speech", "deepgram_api_key": ""},
            ),
            patch(
                "app.services.speaker_monitor_service.enroll_student_voice",
                return_value={"enrolled": True, "duration_sec": 2.0, "reason": "ok"},
            ),
        ):
            # Step 1: Clicking Join Zoom from email must redirect straight to Voice Register Page (no bot dispatch yet)
            r1 = client.get("/meetings/launch?tenant_id=t1&username=ankush", follow_redirects=False)
            self.assertEqual(r1.status_code, 302)
            loc = r1.headers.get("location", "")
            self.assertIn("/meetings/voice-register-page", loc)
            self.assertEqual(dispatch_mock.await_count, 0)

            # Extract page token from redirect URL and render voice page without portal login
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(loc).query)
            page_tok = q["token"][0]
            page_resp = client.get(f"/meetings/voice-register-page?tenant_id=t1&username=ankush&token={page_tok}")
            self.assertEqual(page_resp.status_code, 200)
            self.assertIn("My name is Ankush Kumar and I am ready for the test", page_resp.text)
            self.assertIn("2. Verify", page_resp.text)
            self.assertIn("Start Interview", page_resp.text)
            self.assertNotIn("Launching Bot", page_resp.text)

            # Step 2: Wrong token rejected; valid token + phrase verifies & returns join_url
            bad_enroll = client.post(
                "/meetings/enroll-voice",
                data={
                    "tenant_id": "t1",
                    "username": "ankush",
                    "token": "bad.token",
                    "spoken_transcript": "My name is Ankush Kumar and I am ready for the test",
                },
                files={"audio": ("voice.wav", wav_bytes, "audio/wav")},
            )
            self.assertEqual(bad_enroll.status_code, 403)

            good_enroll = client.post(
                "/meetings/enroll-voice",
                data={
                    "tenant_id": "t1",
                    "username": "ankush",
                    "token": page_tok,
                    "spoken_transcript": "My name is Ankush Kumar and I am ready for the test",
                },
                files={"audio": ("voice.wav", wav_bytes, "audio/wav")},
            )
            self.assertEqual(good_enroll.status_code, 200)
            payload = good_enroll.json()
            self.assertTrue(payload["verified"])
            self.assertTrue(payload["enrolled"])
            join_url = payload["join_url"]
            self.assertIn("voice_pass=", join_url)

            # Step 3: Clicking Join button opens join_url -> enters Session Room waiting lobby & consumes nonce
            r2 = client.get(join_url, follow_redirects=False)
            self.assertEqual(r2.status_code, 302)
            room_loc = r2.headers.get("location", "")
            self.assertIn("/meetings/session-room", room_loc)
            self.assertIn("session_id=sess_zoom_1", room_loc)
            self.assertEqual(dispatch_mock.await_count, 1)

            room_html = client.get(room_loc).text
            self.assertIn("Preparing Your Interview Room", room_html)
            self.assertNotIn("Bot", room_html)

            # Step 4: Reusing old join_url or launching repeat attempt MUST require fresh voice enrollment again!
            r_reuse = client.get(join_url, follow_redirects=False)
            self.assertEqual(r_reuse.status_code, 302)
            self.assertIn("/meetings/voice-register-page", r_reuse.headers.get("location", ""))
            r_repeat = client.get("/meetings/launch?tenant_id=t1&username=ankush", follow_redirects=False)
            self.assertEqual(r_repeat.status_code, 302)
            self.assertIn("/meetings/voice-register-page", r_repeat.headers.get("location", ""))
            self.assertEqual(dispatch_mock.await_count, 1)

    def test_bot_audio_chunk_triggers_voice_mismatch_snapshot_and_terminates_without_refund(self) -> None:
        from unittest.mock import AsyncMock
        from app.meetings import routes as meetings_routes
        from app.services.meeting_service import bot_internal_secret
        from app.services.speaker_monitor_service import release_bot_session_monitor

        app = FastAPI()
        app.include_router(meetings_routes.router, prefix="/meetings")
        client = TestClient(app)

        db = _FakeDB()
        baseline_vec = np.zeros(256, dtype=np.float32)
        baseline_vec[0] = 1.0
        intruder_vec = np.zeros(256, dtype=np.float32)
        intruder_vec[1] = 1.0

        db.users.insert_one(
            {
                "tenant_id": "t_bot",
                "username": "bob",
                "role": "student",
                "attempts_taken": 1,
                "max_attempts": 3,
                "voice_embedding": baseline_vec.tolist(),
            }
        )
        db.tenant_settings.insert_one({"tenant_id": "t_bot", "max_warnings": 1})
        db.exam_sessions.insert_one(
            {
                "tenant_id": "t_bot",
                "username": "bob",
                "session_id": "sess_bot_v1",
                "status": "active",
                "attempt_number": 1,
                "voice_embedding": baseline_vec.tolist(),
                "warnings": 0,
            }
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "t_bot",
                "username": "bob",
                "session_id": "sess_bot_v1",
                "warnings": 0,
                "is_live": True,
                "mode": "zoom",
            }
        )

        # Voiced 16 kHz Int16 PCM (2.5 seconds speech-like multi-harmonic signal so VAD + 2.2s window pass)
        t = np.linspace(0, 2.5, int(SAMPLE_RATE * 2.5), endpoint=False)
        env = 0.55 + 0.45 * np.sin(2 * np.pi * 4.2 * t)
        wave_f = env * (0.6 * np.sin(2 * np.pi * 155 * t) + 0.3 * np.sin(2 * np.pi * 310 * t) + 0.1 * np.sin(2 * np.pi * 680 * t))
        sig = np.clip(wave_f * 16000, -32767, 32767).astype(np.int16)
        pcm_b64 = base64.b64encode(sig.tobytes()).decode("ascii")
        sec_hdr = {"X-Bot-Secret": bot_internal_secret()}
        stop_bot_mock = AsyncMock(return_value={"stopped": True})

        class _FakeEncoder:
            @staticmethod
            def embed_utterance(_wav):
                return intruder_vec

        try:
            with (
                patch.object(meetings_routes, "get_db", return_value=db),
                patch.object(meetings_routes, "stop_bot_worker_session", stop_bot_mock),
                patch.object(meetings_routes.admin_ws_manager, "schedule_broadcast", lambda *a, **kw: None),
                patch("app.services.speaker_monitor_service.get_voice_encoder", return_value=_FakeEncoder()),
                patch("app.services.proctoring_service._save_evidence_snapshot", return_value="evidence/t_bot/snap2.jpg"),
                patch("webrtcvad.Vad.is_speech", return_value=True),
            ):
                # 1st mismatch chunk builds streak=1 (no strike yet)
                res1 = client.post(
                    "/meetings/bot-audio-chunk",
                    json={
                        "tenant_id": "t_bot",
                        "username": "bob",
                        "session_id": "sess_bot_v1",
                        "pcm_b64": pcm_b64,
                        "sample_rate": SAMPLE_RATE,
                        "snapshot_b64": "data:image/jpeg;base64,/9j/4AAQ",
                    },
                    headers=sec_hdr,
                )
                self.assertEqual(res1.status_code, 200)
                self.assertEqual(res1.json()["alerts"], [])
                self.assertFalse(res1.json()["should_terminate"])

                # 2nd consecutive mismatch chunk confirms intruder -> strike + snapshot + termination (max_warnings=1)
                res2 = client.post(
                    "/meetings/bot-audio-chunk",
                    json={
                        "tenant_id": "t_bot",
                        "username": "bob",
                        "session_id": "sess_bot_v1",
                        "pcm_b64": pcm_b64,
                        "sample_rate": SAMPLE_RATE,
                        "snapshot_b64": "data:image/jpeg;base64,/9j/4AAQ",
                    },
                    headers=sec_hdr,
                )
                self.assertEqual(res2.status_code, 200)
                body2 = res2.json()
                self.assertTrue(body2["should_terminate"])
                self.assertEqual(body2["alerts"][0]["event"], "voice_mismatch")
                self.assertGreaterEqual(stop_bot_mock.await_count, 1)

            sess_after = db.exam_sessions.find_one({"session_id": "sess_bot_v1"})
            self.assertEqual(sess_after["status"], "terminated")
            self.assertEqual(db.proctoring_logs.docs[0]["event"], "voice_mismatch")
            self.assertGreaterEqual(len(db.proctoring_evidence.docs), 1)

            # Terminated proctoring violation must NOT be refunded when bot reports abort later
            refunded = exam_session_service.refund_failed_attempt_if_eligible(
                db, "t_bot", "bob", "sess_bot_v1", reason="aborted", failure_code="aborted"
            )
            self.assertFalse(refunded)
            self.assertEqual(db.users.find_one({"username": "bob"})["attempts_taken"], 1)
        finally:
            release_bot_session_monitor("t_bot", "bob", "sess_bot_v1")

    def test_session_room_waits_for_ready_surfaces_simple_failure_and_sends_single_recovery_email(self) -> None:
        from unittest.mock import AsyncMock
        from app.meetings import routes as meetings_routes
        from app.services import email_service
        from app.services.meeting_service import bot_internal_secret, sign_session_room_token

        app = FastAPI()
        app.include_router(meetings_routes.router, prefix="/meetings")
        client = TestClient(app)

        db = _FakeDB()
        db.tenants = _FakeCol()
        db.tenants.insert_one({"tenant_id": "t_rec", "org_name": "Acme Campus", "is_active": True})
        db.users.insert_one(
            {
                "tenant_id": "t_rec",
                "username": "ria",
                "name": "Ria Sharma",
                "email": "ria@example.com",
                "role": "student",
                "attempts_taken": 1,
                "max_attempts": 3,
                "is_terminated": False,
            }
        )
        db.exam_sessions.insert_one(
            {
                "tenant_id": "t_rec",
                "username": "ria",
                "session_id": "sess_wait_1",
                "status": "active",
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        db.live_exams.insert_one(
            {
                "tenant_id": "t_rec",
                "username": "ria",
                "session_id": "sess_wait_1",
                "mode": "zoom",
                "bot_status": "launching",
                "candidate_join_url": "https://zoom.us/j/555111222?uname=Ria",
                "is_live": True,
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
        )

        tok = sign_session_room_token("t_rec", "ria", "sess_wait_1")
        sec_hdr = {"X-Bot-Secret": bot_internal_secret()}
        sent_emails: List[Dict[str, Any]] = []

        async def _fake_send_email(to_email: str, subject: str, body: str, **kwargs):
            sent_emails.append({"to": to_email, "subject": subject, "body": body, "html": kwargs.get("html_body", "")})
            return True

        with (
            patch.object(meetings_routes, "get_db", return_value=db),
            patch.object(meetings_routes, "is_tenant_active", return_value=True),
            patch.object(meetings_routes.admin_ws_manager, "schedule_broadcast", lambda *a, **kw: None),
            patch.object(email_service, "send_email_async", side_effect=_fake_send_email),
            patch.object(email_service, "_get_smtp_config", return_value={"configured": True, "app_name": "SmartInterview"}),
            patch("app.services.email_service.get_public_base_url", return_value="https://example.ngrok.dev"),
        ):
            # 1. Before interviewer enters room -> preparing & NO Zoom URL exposed yet
            s1 = client.get(f"/meetings/session-status?tenant_id=t_rec&username=ria&session_id=sess_wait_1&token={tok}")
            self.assertEqual(s1.status_code, 200)
            self.assertEqual(s1.json()["state"], "preparing")
            self.assertEqual(s1.json()["join_url"], "")

            # 2. Bot signals waiting_for_candidate -> state=ready & join_url unlocked
            cb_ready = client.post(
                "/meetings/bot-callback",
                json={"event": "status", "tenant_id": "t_rec", "username": "ria", "session_id": "sess_wait_1", "status": "waiting_for_candidate"},
                headers=sec_hdr,
            )
            self.assertEqual(cb_ready.status_code, 200)
            s2 = client.get(f"/meetings/session-status?tenant_id=t_rec&username=ria&session_id=sess_wait_1&token={tok}")
            self.assertEqual(s2.json()["state"], "ready")
            self.assertEqual(s2.json()["join_url"], "https://zoom.us/j/555111222?uname=Ria")

            # 3. Bot fails twice (status callback + completed callback) -> simple message, ZERO refund/bot words, only ONE email sent
            client.post(
                "/meetings/bot-callback",
                json={"event": "status", "tenant_id": "t_rec", "username": "ria", "session_id": "sess_wait_1", "status": "failed", "reason": "Bot was removed by host"},
                headers=sec_hdr,
            )
            client.post(
                "/meetings/bot-callback",
                json={"event": "completed", "tenant_id": "t_rec", "username": "ria", "session_id": "sess_wait_1", "status": "failed", "reason": "Bot exited"},
                headers=sec_hdr,
            )

            s3 = client.get(f"/meetings/session-status?tenant_id=t_rec&username=ria&session_id=sess_wait_1&token={tok}")
            self.assertEqual(s3.json()["state"], "failed")
            self.assertEqual(s3.json()["message"], "Technical issue detected — please try again.")
            self.assertNotIn("refund", s3.json()["message"].lower())
            self.assertNotIn("bot", s3.json()["message"].lower())

            self.assertEqual(len(sent_emails), 1)
            mail = sent_emails[0]
            self.assertEqual(mail["to"], "ria@example.com")
            self.assertIn("Technical issue detected", mail["html"])
            self.assertIn("Click here to resume", mail["html"])
            self.assertIn("/meetings/launch?tenant_id=t_rec&amp;username=ria", mail["html"])
            self.assertIn("/meetings/launch?tenant_id=t_rec&username=ria", mail["body"])
            import re

            self.assertNotIn("refund", (mail["html"] + mail["body"] + mail["subject"]).lower())
            self.assertIsNone(re.search(r"\bbot\b", mail["html"] + " " + mail["body"] + " " + mail["subject"], re.I))

    def test_serial_question_order_partial_save_before_cut_and_proctor_terminated_flush(self) -> None:
        from app.meetings import routes as meetings_routes
        from app.services import evaluation_service
        from app.services.meeting_service import bot_internal_secret

        db = _FakeDB()
        db.questions = _FakeCol()
        db.evaluations = _FakeCol()
        db.exam_recordings = _FakeCol()
        db.screen_recordings = _FakeCol()
        db.users.insert_one({"tenant_id": "t_ord", "username": "ankush", "name": "Ankush", "role": "student"})
        db.exam_sessions.insert_one({"tenant_id": "t_ord", "username": "ankush", "session_id": "s_ord", "attempt_number": 1, "status": "active"})
        db.live_exams.insert_one({"tenant_id": "t_ord", "username": "ankush", "session_id": "s_ord", "is_live": True, "bot_status": "in_progress"})
        db.tenant_settings.insert_one({"tenant_id": "t_ord", "max_warnings": 1})

        app = FastAPI()
        app.include_router(meetings_routes.router, prefix="/meetings")
        client = TestClient(app)
        sec_hdr = {"X-Bot-Secret": bot_internal_secret()}

        async def _fake_stop(*a, **kw):
            return True

        eval_tasks: List[tuple] = []

        with (
            patch.object(meetings_routes, "get_db", return_value=db),
            patch.object(meetings_routes.admin_ws_manager, "schedule_broadcast", lambda *a, **kw: None),
            patch.object(meetings_routes, "stop_bot_worker_session", side_effect=_fake_stop),
            patch.object(
                meetings_routes,
                "finalize_recording_file",
                return_value={"duration_sec": 45, "size_mb": 1.5, "has_audio": True, "seekable_fixed": True, "corrupted": False},
            ),
            patch.object(
                meetings_routes,
                "run_session_ai_evaluation_task",
                lambda *a, **kw: eval_tasks.append(a),
            ),
        ):
            # 1. Bot streams Q1 (id=18, order=1) and Q2 (id=4, order=2) live BEFORE Q3 cut/termination
            r1 = client.post(
                "/meetings/bot-callback",
                json={
                    "event": "question_answer",
                    "tenant_id": "t_ord",
                    "username": "ankush",
                    "session_id": "s_ord",
                    "question_order": 1,
                    "question_id": 18,
                    "question_text": "Explain microservices",
                    "category": "Architecture",
                    "answer": "Small independent services",
                    "answered_count": 1,
                    "total_questions": 4,
                },
                headers=sec_hdr,
            )
            r2 = client.post(
                "/meetings/bot-callback",
                json={
                    "event": "question_answer",
                    "tenant_id": "t_ord",
                    "username": "ankush",
                    "session_id": "s_ord",
                    "question_order": 2,
                    "question_id": 4,
                    "question_text": "What is indexing?",
                    "category": "Databases",
                    "answer": "B-tree lookup structure",
                    "answered_count": 2,
                    "total_questions": 4,
                },
                headers=sec_hdr,
            )
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(db.submissions.count_documents({"session_id": "s_ord"}), 2)

            # 2. Proctor terminates session while candidate is on Q3 -> status becomes "terminated"
            r_proc = client.post(
                "/meetings/bot-callback",
                json={
                    "event": "proctor",
                    "tenant_id": "t_ord",
                    "username": "ankush",
                    "session_id": "s_ord",
                    "proctor_event": "face_mismatch",
                    "detail": "Different person detected",
                },
                headers=sec_hdr,
            )
            self.assertEqual(r_proc.status_code, 200)
            sess_after_proc = db.exam_sessions.find_one({"session_id": "s_ord"})
            self.assertEqual(sess_after_proc["status"], "terminated")

            # 3. Bot finishes unwinding and sends completed (aborted) with partial answers & recordings -> NO 409!
            r_done = client.post(
                "/meetings/bot-callback",
                json={
                    "event": "completed",
                    "tenant_id": "t_ord",
                    "username": "ankush",
                    "session_id": "s_ord",
                    "status": "aborted",
                    "reason": "Interview aborted by system.",
                    "video_file": "recordings/t_ord/s_ord.webm",
                    "screen_file": "recordings/t_ord/screen_s_ord.webm",
                    "duration_sec": 45,
                    "answers": [
                        {"question_order": 1, "question_id": 18, "question_text": "Explain microservices", "category": "Architecture", "answer": "", "status": "submitted"},
                        {"question_order": 2, "question_id": 4, "question_text": "What is indexing?", "category": "Databases", "answer": "B-tree lookup structure", "status": "submitted"},
                        {"question_order": 3, "question_id": 11, "question_text": "Explain REST vs GraphQL", "category": "Backend", "answer": "", "status": "skipped"},
                        {"question_order": 4, "question_id": 7, "question_text": "Explain ACID", "category": "Databases", "answer": "", "status": "skipped"},
                    ],
                },
                headers=sec_hdr,
            )
            self.assertEqual(r_done.status_code, 200)

            # Verify non-empty Q1 answer was NOT overwritten by empty flush, session stayed terminated, & recordings saved
            sess_final = db.exam_sessions.find_one({"session_id": "s_ord"})
            self.assertEqual(sess_final["status"], "terminated")
            self.assertNotIn("failure_reason", sess_final)
            self.assertTrue(len(eval_tasks) >= 1)

            with patch.object(evaluation_service, "finalize_recording_file", return_value={"duration_sec": 45, "size_mb": 1.5, "has_audio": True, "seekable_fixed": True, "corrupted": False}):
                details = evaluation_service.get_attempt_full_details(db, "t_ord", "ankush", "s_ord")

            # Attempt Preview must preserve exact interview serial order 18 -> 4 -> 11 -> 7 (NOT sorted 4 -> 7 -> 11 -> 18)
            self.assertEqual([s["question_id"] for s in details["submissions"]], [18, 4, 11, 7])
            self.assertEqual(details["submissions"][0]["answer"], "Small independent services")
            self.assertEqual(details["submissions"][1]["answer"], "B-tree lookup structure")
            self.assertEqual(details["submissions"][2]["answer"], "")
            self.assertEqual(len(details["recordings"]), 1)
            self.assertEqual(len(details["screen_recordings"]), 1)

            collected, _ = evaluation_service._collect_attempt_inputs(db, "t_ord", "ankush", "s_ord")
            self.assertEqual([c["question_id"] for c in collected], [18, 4, 11, 7])

    def test_meeting_launch_defers_attempt_until_in_progress_and_retry_room_preserves_voice_pass(self) -> None:
        import io
        import wave
        from urllib.parse import parse_qs, urlparse
        from app.meetings import routes as meetings_routes
        from app.services import meeting_service

        app = FastAPI()
        app.include_router(meetings_routes.router, prefix="/meetings")
        client = TestClient(app)

        db = _FakeDB()
        db.tenants = _FakeCol()
        db.zoom_hosts = _FakeCol()
        db.timetables = _FakeCol()
        db.timetable_slot_locks = _FakeCol()
        db.tenants.insert_one({"tenant_id": "t_try", "org_name": "Acme", "is_active": True})
        db.users.insert_one(
            {
                "tenant_id": "t_try",
                "username": "ninga",
                "name": "Ningamma",
                "role": "student",
                "face_registered": True,
                "attempts_taken": 2,
                "max_attempts": 3,
                "is_terminated": False,
            }
        )
        db.tenant_settings.insert_one(
            {
                "tenant_id": "t_try",
                "conferencing_provider": "zoom",
                "zoom_meeting_link": "https://zoom.us/j/777666555?pwd=xyz",
                "max_warnings": 5,
            }
        )
        db.exam_sessions.insert_one(
            {
                "tenant_id": "t_try",
                "username": "ninga",
                "session_id": "s_old_1",
                "attempt_number": 1,
                "status": "completed",
                "attempt_committed": True,
            }
        )
        db.exam_sessions.insert_one(
            {
                "tenant_id": "t_try",
                "username": "ninga",
                "session_id": "s_old_2",
                "attempt_number": 2,
                "status": "terminated",
                "attempt_committed": True,
            }
        )

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x10\x05" * 16000)
        wav_bytes = buf.getvalue()

        stopped_calls: List[tuple] = []
        dispatched_sessions: List[str] = []

        async def _fake_stop_bot(tid: str, uname: str) -> bool:
            stopped_calls.append((tid, uname))
            return True

        async def _fake_launch_bot(payload: Dict[str, Any]) -> Dict[str, Any]:
            dispatched_sessions.append(str(payload["session_id"]))
            return {"dispatched": True, "session_id": payload["session_id"]}

        now_utc = datetime.now(timezone.utc)
        sched = {
            "can_take_exam": True,
            "schedule": {
                "conferencing_provider": "zoom",
                "meeting_link": "https://zoom.us/j/777666555?pwd=xyz",
                "start_time": (now_utc - timedelta(minutes=2)).isoformat(),
                "end_time": (now_utc + timedelta(minutes=38)).isoformat(),
            },
        }
        eff = {"max_attempts": 3, "question_timer_sec": 300}

        with (
            patch.object(meetings_routes, "get_db", return_value=db),
            patch.object(exam_session_service, "resolve_effective_student_settings", return_value=eff),
            patch.object(exam_session_service, "resolve_student_timetable", return_value=sched),
            patch.object(meetings_routes, "resolve_effective_student_settings", return_value=eff),
            patch.object(meetings_routes, "resolve_student_timetable", return_value=sched),
            patch.object(meetings_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Explain Python", "category": "Tech"}]}),
            patch.object(meetings_routes, "is_tenant_active", return_value=True),
            patch.object(exam_session_service, "is_tenant_active", return_value=True),
            patch.object(meetings_routes, "launch_bot_worker_session", side_effect=_fake_launch_bot),
            patch.object(meetings_routes, "stop_bot_worker_session", side_effect=_fake_stop_bot),
            patch.object(meetings_routes, "schedule_zoom_duration_guard", lambda *a, **kw: None),
            patch.object(meetings_routes.admin_ws_manager, "schedule_broadcast", lambda *a, **kw: None),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", lambda *a, **kw: None),
            patch("app.services.platform_settings.get_effective_settings", return_value={"stt_provider": "web_speech", "bot_max_concurrent": 10}),
            patch.object(meetings_routes, "get_effective_settings", return_value={"stt_provider": "web_speech", "bot_max_concurrent": 10}),
            patch("app.services.speaker_monitor_service.enroll_student_voice", return_value={"enrolled": True, "duration_sec": 2.0, "reason": "ok"}),
        ):
            # 1. Email launch -> voice page (attempts_taken still 2)
            r1 = client.get("/meetings/launch?tenant_id=t_try&username=ninga", follow_redirects=False)
            self.assertEqual(r1.status_code, 302)
            v_loc = r1.headers["location"]
            self.assertIn("/meetings/voice-register-page", v_loc)
            v_tok = parse_qs(urlparse(v_loc).query)["token"][0]
            self.assertEqual(db.users.find_one({"username": "ninga"})["attempts_taken"], 2)

            # 2. Voice verify + click Start Interview -> lands in session-room; attempts_taken MUST still be 2!
            enroll = client.post(
                "/meetings/enroll-voice",
                data={"tenant_id": "t_try", "username": "ninga", "token": v_tok, "spoken_transcript": "My name is Ningamma and I am ready for the test"},
                files={"audio": ("voice.wav", wav_bytes, "audio/wav")},
            )
            self.assertEqual(enroll.status_code, 200)
            r_join = client.get(enroll.json()["join_url"], follow_redirects=False)
            self.assertEqual(r_join.status_code, 302)
            room1_url = r_join.headers["location"]
            self.assertIn("/meetings/session-room", room1_url)
            q1 = parse_qs(urlparse(room1_url).query)
            sid1 = q1["session_id"][0]
            tok1 = q1["token"][0]
            self.assertEqual(db.users.find_one({"username": "ninga"})["attempts_taken"], 2)

            room1_html = client.get(room1_url).text
            self.assertIn("/meetings/retry-room", room1_html)

            # 3. Click "Taking too long? Click here to try again" -> aborts old bot & relaunches cleanly without repeat voice check or burning attempt
            retry_url = f"/meetings/retry-room?tenant_id=t_try&username=ninga&session_id={sid1}&token={tok1}"
            r_retry = client.get(retry_url, follow_redirects=False)
            self.assertEqual(r_retry.status_code, 302)
            retry_launch_loc = r_retry.headers["location"]
            self.assertIn("/meetings/launch", retry_launch_loc)
            self.assertIn("voice_pass=", retry_launch_loc)
            self.assertEqual(len(stopped_calls), 1)
            self.assertEqual(db.exam_sessions.find_one({"session_id": sid1})["status"], "abandoned")
            self.assertTrue(db.exam_sessions.find_one({"session_id": sid1})["attempt_refunded"])

            r_join2 = client.get(retry_launch_loc, follow_redirects=False)
            self.assertEqual(r_join2.status_code, 302)
            room2_url = r_join2.headers["location"]
            self.assertIn("/meetings/session-room", room2_url)
            sid2 = parse_qs(urlparse(room2_url).query)["session_id"][0]
            self.assertNotEqual(sid1, sid2)
            self.assertEqual(db.exam_sessions.find_one({"session_id": sid2})["attempt_number"], 3)
            self.assertEqual(db.users.find_one({"username": "ninga"})["attempts_taken"], 2)

            # 4. Replaying old retry-room URL must NOT bypass voice check a second time
            r_replay = client.get(retry_url, follow_redirects=False)
            self.assertEqual(r_replay.status_code, 302)
            self.assertNotIn("voice_pass=", r_replay.headers["location"])

            # 5. Live interview entry (in_progress) commits attempts_taken 2 -> 3 once
            sec_hdr = {"X-Bot-Secret": meeting_service.bot_internal_secret()}
            cb_live = client.post(
                "/meetings/bot-callback",
                headers=sec_hdr,
                json={"event": "status", "tenant_id": "t_try", "username": "ninga", "session_id": sid2, "status": "in_progress"},
            )
            self.assertEqual(cb_live.status_code, 200)
            self.assertEqual(db.users.find_one({"username": "ninga"})["attempts_taken"], 3)

            cb_prog = client.post(
                "/meetings/bot-callback",
                headers=sec_hdr,
                json={"event": "progress", "tenant_id": "t_try", "username": "ninga", "session_id": sid2, "question_index": 0, "question_text": "Explain Python"},
            )
            self.assertEqual(cb_prog.status_code, 200)
            self.assertEqual(db.users.find_one({"username": "ninga"})["attempts_taken"], 3)

    async def test_multi_speaker_no_single_chunk_trigger_no_double_count_and_no_cascade(self) -> None:
        from app.services.speaker_monitor_service import SAMPLE_RATE, SessionAudioMonitor

        db = _FakeDB()
        cand = _norm_np(0, 20)
        other = _norm_np(5, 20)
        monitor = SessionAudioMonitor("t1", "stu1", "sess_ms", max_warnings=5)
        monitor.set_baseline_embedding(cand, source="enrolled")

        clock = [100.0]
        next_emb = [cand]
        recorded: List[Tuple[str, str]] = []

        def _fake_prepare(_d: Any, _pcm: bytes, _sr: int):
            return (False, b"voiced_pcm")

        def _fake_record(_d: Any, ev_type: str, detail: str):
            recorded.append((ev_type, detail))
            return {"event": ev_type, "detail": detail, "warnings": len(recorded), "should_terminate": False}

        async def _send(vec: np.ndarray, ts: float):
            clock[0] = ts
            next_emb[0] = vec
            return await monitor.process_pcm_chunk(db, b"\x01\x00" * 640, source_sr=SAMPLE_RATE)

        with (
            patch("app.services.speaker_monitor_service.time.monotonic", side_effect=lambda: clock[0]),
            patch.object(monitor, "_prepare_pcm_chunk_sync", side_effect=_fake_prepare),
            patch.object(monitor, "_embed_pcm_sync", side_effect=lambda _chunk: next_emb[0]),
            patch.object(monitor, "_record_event", side_effect=_fake_record),
        ):
            # 1) Candidate speaks 3 chunks cleanly -> 0 alerts
            for ts in (100.0, 102.5, 105.0):
                self.assertEqual(await _send(cand, ts), [])

            # 2) Single 1-chunk outlier must NOT trigger "Second distinct speaker"
            self.assertEqual(await _send(other, 107.5), [])
            self.assertEqual(await _send(cand, 110.0), [])
            self.assertEqual(recorded, [])

            # 3) Confirmed 2nd speaker emits at most 1 strike (never both voice_mismatch + multiple_speakers_detected)
            #    Since `other` reached count=2 across 107.5 & 112.0, exactly 1 alert fires and secondary cluster resets.
            ev = await _send(other, 112.0)
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0]["event"], "multiple_speakers_detected")
            self.assertEqual(len(recorded), 1)
            self.assertEqual(len(monitor._clusters), 1)

            # 4) Even if brief distinct speech occurs during 25s cooldown (t=115, t=117), candidate speaking after cooldown (t=140)
            #    must NOT get hit by stale cooldown cascade!
            self.assertEqual(await _send(other, 115.0), [])
            self.assertEqual(await _send(other, 117.5), [])
            self.assertEqual(await _send(cand, 140.0), [])
            self.assertEqual(len(recorded), 1)

            # 5) Genuine fresh 2nd speaker chunk after cooldown expires (t=142) updates active secondary cluster -> counts strike #2
            ev2 = await _send(other, 142.0)
            self.assertEqual(len(ev2), 1)
            self.assertEqual(ev2[0]["event"], "multiple_speakers_detected")
            self.assertEqual(len(recorded), 2)

    async def test_deepgram_diarize_filtering_and_disjoint_voiced_windows(self) -> None:
        from app.services.speaker_monitor_service import SAMPLE_RATE, SessionAudioMonitor

        db = _FakeDB()
        monitor = SessionAudioMonitor("t1", "stu1", "sess_dg", max_warnings=5)
        clock = [50.0]
        recorded: List[str] = []

        def _fake_record(_d: Any, ev_type: str, detail: str):
            recorded.append(ev_type)
            return {"event": ev_type, "detail": detail, "warnings": len(recorded), "should_terminate": False}

        with (
            patch("app.services.speaker_monitor_service.time.monotonic", side_effect=lambda: clock[0]),
            patch.object(monitor, "_record_event", side_effect=_fake_record),
        ):
            # 1) Single low-conf / single-word speaker jitter must NOT trigger
            words_jitter = [
                {"word": "i", "speaker": 0, "confidence": 0.95},
                {"word": "think", "speaker": 0, "confidence": 0.94},
                {"word": "so", "speaker": 0, "confidence": 0.91},
                {"word": "uh", "speaker": 1, "confidence": 0.90},
            ]
            self.assertEqual(await monitor.process_deepgram_words(db, words_jitter), [])

            # 2) Single speaker-ID shift after pause must NOT immediately trigger (requires >= 2 switches)
            clock[0] = 52.0
            self.assertEqual(
                await monitor.process_deepgram_words(
                    db, [{"word": "yes", "speaker": 0, "confidence": 0.95}, {"word": "okay", "speaker": 0, "confidence": 0.95}]
                ),
                [],
            )
            clock[0] = 55.0
            self.assertEqual(
                await monitor.process_deepgram_words(
                    db, [{"word": "hello", "speaker": 1, "confidence": 0.95}, {"word": "world", "speaker": 1, "confidence": 0.95}]
                ),
                [],
            )

            # 3) Back-and-forth ping-pong switch triggers cleanly (1 event) & resets window
            clock[0] = 58.0
            res = await monitor.process_deepgram_words(
                db, [{"word": "continue", "speaker": 0, "confidence": 0.95}, {"word": "now", "speaker": 0, "confidence": 0.95}]
            )
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0]["event"], "multiple_speakers_detected")

        # 4) Disjoint 2.2s voiced windows: 2.5s voiced produces 1 chunk & leaves only 0.3s (no 1.0s overlap double-use)
        t = np.linspace(0, 2.5, int(SAMPLE_RATE * 2.5), endpoint=False)
        sig = (0.35 * np.sin(2 * np.pi * 180 * t) * 32767).astype(np.int16).tobytes()
        with patch.object(monitor._vad, "is_speech", return_value=True):
            _ov1, chunk1 = monitor._analyze_pcm_frames_sync(sig, SAMPLE_RATE)
            self.assertIsNotNone(chunk1)
            self.assertEqual(len(chunk1), int(SAMPLE_RATE * 2.2) * 2)
            # Only ~0.3s remained, so adding 1.0s more is 1.3s < 2.2s -> no second chunk yet!
            _ov2, chunk2 = monitor._analyze_pcm_frames_sync(sig[: int(SAMPLE_RATE * 1.0) * 2], SAMPLE_RATE)
            self.assertIsNone(chunk2)


if __name__ == "__main__":
    unittest.main()
