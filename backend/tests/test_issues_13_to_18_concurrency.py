"""Automated tests for Issues #13-#18 (Session isolation, WS/RTC stability, cookie guard, staggered timetables)."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_ROOT_DIR = _BACKEND_DIR.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.admin import routes as admin_routes
from app.auth import routes as auth_routes
from app.auth.jwt import create_access_token
from app.meetings import routes as meeting_routes
from app.realtime.screen_manager import LiveScreenManager
from app.realtime.webrtc_signaling import WebRtcSignalingManager
from app.services import evaluation_service, exam_session_service, proctoring_service, timetable_service


def _matches(doc: Dict[str, Any], filt: Dict[str, Any]) -> bool:
    for k, cond in (filt or {}).items():
        val = doc.get(k)
        if isinstance(cond, dict):
            if "$ne" in cond and val == cond["$ne"]:
                return False
            if "$in" in cond and val not in cond["$in"]:
                return False
            if "$gt" in cond and not (isinstance(val, (int, float)) and val > cond["$gt"]):
                return False
            if "$lt" in cond and not (isinstance(val, (int, float)) and val < cond["$lt"]):
                return False
        else:
            if val != cond:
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

    def delete_one(self, filt: Dict[str, Any]) -> _FakeRes:
        for i, d in enumerate(self.docs):
            if _matches(d, filt):
                self.docs.pop(i)
                return _FakeRes(1)
        return _FakeRes(0)

    def delete_many(self, filt: Dict[str, Any]) -> _FakeRes:
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _matches(d, filt)]
        return _FakeRes(before - len(self.docs))


class _FakeDB:
    def __init__(self) -> None:
        self.users = _FakeCol()
        self.exam_sessions = _FakeCol()
        self.live_exams = _FakeCol()
        self.submissions = _FakeCol()
        self.proctoring_logs = _FakeCol()
        self.proctoring_evidence = _FakeCol()
        self.session_logs = _FakeCol()
        self.sessions = _FakeCol()
        self.timetables = _FakeCol()
        self.batches = _FakeCol()
        self.tenants = _FakeCol()
        self.tenant_settings = _FakeCol()


class _DummyWS:
    def __init__(self) -> None:
        self.accepted = False
        self.sent: List[Dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, data: Dict[str, Any]) -> None:
        self.sent.append(data)


class TestIssues13To18Concurrency(unittest.IsolatedAsyncioTestCase):
    def test_issue_13_session_isolation_atomic_claim_and_stale_proctor_guard(self) -> None:
        db = _FakeDB()
        db.users.insert_one(
            {
                "tenant_id": "t1",
                "username": "stu1",
                "name": "Student 1",
                "role": "student",
                "face_registered": True,
                "attempts_taken": 0,
            }
        )
        with (
            patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 1}),
            patch.object(exam_session_service, "resolve_student_timetable", return_value={"can_take_exam": True, "schedule": {"conferencing_provider": "web_portal"}}),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(proctoring_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(evaluation_service.admin_ws_manager, "schedule_broadcast", return_value=None),
        ):
            s1 = exam_session_service.start_exam_session(db, "t1", "stu1", 5)
            sid1 = s1["session_id"]

            # Second start on max_attempts=1 MUST fail cleanly without inflating attempts_taken
            with self.assertRaises(HTTPException) as ctx:
                exam_session_service.start_exam_session(db, "t1", "stu1", 5)
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertEqual(db.users.find_one({"username": "stu1"})["attempts_taken"], 1)

            # Admin terminates live exam -> closes exam_sessions & blocks late answers
            evaluation_service.force_terminate_live_exam(db, "t1", "stu1")
            sess1_after = db.exam_sessions.find_one({"session_id": sid1})
            assert sess1_after
            self.assertEqual(sess1_after["status"], "terminated")

            with self.assertRaises(HTTPException) as sub_ctx:
                exam_session_service.submit_question_answer(db, "t1", "stu1", sid1, 1, "Q1", "Tech", "Ans", 1, 2)
            self.assertEqual(sub_ctx.exception.status_code, 409)

            # Give user 2nd attempt & start session 2, then test stale proctor event from sid1 cannot taint sid2
            db.users.update_one({"username": "stu1"}, {"$set": {"is_terminated": False}})
            with patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 2}):
                s2 = exam_session_service.start_exam_session(db, "t1", "stu1", 5)
            sid2 = s2["session_id"]
            self.assertNotEqual(sid1, sid2)

            res_stale = proctoring_service.record_proctor_event(
                db,
                "t1",
                "stu1",
                sid1,
                "tab_switch",
                detail="Old tab delayed event",
                event_id="ev_old_1",
            )
            self.assertTrue(res_stale.get("stale_session"))
            live2 = db.live_exams.find_one({"tenant_id": "t1", "username": "stu1", "session_id": sid2})
            assert live2
            self.assertEqual(live2["warnings"], 0)

    async def test_issue_14_webrtc_disconnect_and_screen_cache_clearing(self) -> None:
        mgr = WebRtcSignalingManager()
        ws_old = _DummyWS()
        ws_new = _DummyWS()
        ws_admin = _DummyWS()
        await mgr.register_admin("t1", "stu1", ws_admin)  # type: ignore[arg-type]
        await mgr.register_student("t1", "stu1", ws_old)  # type: ignore[arg-type]
        await mgr.register_student("t1", "stu1", ws_new)  # type: ignore[arg-type]

        # Old tab disconnecting MUST return False so Admin does not receive a false offline status
        self.assertFalse(mgr.unregister_student("t1", "stu1", ws_old))  # type: ignore[arg-type]
        # Active tab disconnecting without bot MUST return True
        self.assertTrue(mgr.unregister_student("t1", "stu1", ws_new))  # type: ignore[arg-type]

        sm = LiveScreenManager()
        await sm.broadcast_camera_frame("t1", "stu1", "data:image/jpeg;base64,OLD_CAM")
        await sm.broadcast_screen_frame("t1", "stu1", "data:image/jpeg;base64,OLD_SCR")
        await sm.broadcast_screen_frame("t1", "stu2", "data:image/jpeg;base64,STU2_SCR")
        sm.clear_user_frames("t1", "stu1")
        self.assertNotIn("t1::stu1", sm.latest_camera_frame)
        self.assertNotIn("t1::stu1", sm.latest_screen_frame)
        self.assertIn("t1::stu2", sm.latest_screen_frame)

    def test_issue_15_logout_preserves_other_tab_cookie(self) -> None:
        app = FastAPI()
        app.include_router(auth_routes.router, prefix="/auth")
        client = TestClient(app)

        db = _FakeDB()
        now = datetime.now(timezone.utc)
        db.users.insert_one({"tenant_id": "t1", "username": "stu1", "role": "student", "is_active": True})
        db.users.insert_one({"tenant_id": "t1", "username": "stu2", "role": "student", "is_active": True})
        db.sessions.insert_one({"session_id": "sid_1", "tenant_id": "t1", "username": "stu1", "is_revoked": False, "expires_at": now + timedelta(hours=1)})
        db.sessions.insert_one({"session_id": "sid_2", "tenant_id": "t1", "username": "stu2", "is_revoked": False, "expires_at": now + timedelta(hours=1)})

        tok1 = create_access_token({"sub": "stu1", "role": "student", "tenant_id": "t1", "sid": "sid_1"})
        tok2 = create_access_token({"sub": "stu2", "role": "student", "tenant_id": "t1", "sid": "sid_2"})

        with patch("app.auth.dependencies.get_db", return_value=db), patch.object(auth_routes, "get_db", return_value=db):
            # Tab 1 logs out while browser cookie currently holds Tab 2's token -> cookie must NOT be cleared
            resp_diff = client.post(
                "/auth/logout",
                headers={"Authorization": f"Bearer {tok1}"},
                cookies={"access_token": tok2},
            )
            self.assertEqual(resp_diff.status_code, 200)
            self.assertNotIn("set-cookie", {k.lower(): v for k, v in resp_diff.headers.items()})

            # Tab 2 logs out when cookie holds Tab 2's own token -> cookie IS cleared
            resp_same = client.post(
                "/auth/logout",
                headers={"Authorization": f"Bearer {tok2}"},
                cookies={"access_token": tok2},
            )
            self.assertEqual(resp_same.status_code, 200)
            self.assertIn("access_token", resp_same.headers.get("set-cookie", ""))

    async def test_issue_17_staggered_timetable_bulk_isolation_and_ghost_conflicts(self) -> None:
        db = _FakeDB()
        now = datetime.now(timezone.utc)
        started_ago = (now - timedelta(minutes=15)).isoformat()
        new_end = (now + timedelta(minutes=45)).isoformat()

        # Brand-new past schedule still rejected
        with patch.object(timetable_service, "get_org_exam_settings", return_value={"conferencing_provider": "web_portal"}):
            with self.assertRaises(HTTPException):
                timetable_service.save_timetable(db, "t1", "stu1", started_ago, new_end, ["DSA"])

            # Existing already-started schedule CAN have end_time extended without changing start_time
            db.timetables.insert_one({"tenant_id": "t1", "target_id": "stu1", "start_time": started_ago, "end_time": (now + timedelta(minutes=10)).isoformat()})
            updated = timetable_service.save_timetable(db, "t1", "stu1", started_ago, new_end, ["DSA"])
            self.assertEqual(updated["end_time"], new_end)

        # Ghost live_exams entries (failed bot or >3h old) must NOT block staggered room re-use
        shared_url = "https://teams.cloud.microsoft/l/meetup-join/19%3ameeting_shared/0"
        rk = meeting_routes.normalize_meeting_room_key("teams", shared_url)
        db.live_exams.insert_one(
            {"tenant_id": "t1", "username": "old_failed", "is_live": True, "mode": "teams", "meeting_url": shared_url, "room_key": rk, "bot_status": "failed", "updated_at": now.isoformat()}
        )
        db.live_exams.insert_one(
            {"tenant_id": "t1", "username": "old_ghost", "is_live": True, "mode": "teams", "meeting_url": shared_url, "room_key": rk, "updated_at": (now - timedelta(hours=4)).isoformat()}
        )
        self.assertIsNone(meeting_routes._find_active_room_conflict(db, "t1", "stu_next", "teams", shared_url))

        db.live_exams.insert_one(
            {"tenant_id": "t1", "username": "active_now", "is_live": True, "mode": "teams", "meeting_url": shared_url, "room_key": rk, "updated_at": now.isoformat()}
        )
        self.assertIsNotNone(meeting_routes._find_active_room_conflict(db, "t1", "stu_next", "teams", shared_url))

        # Bulk timetable isolates 1 bad student cleanly
        db.users.insert_one({"tenant_id": "t1", "username": "good1", "role": "student"})
        db.users.insert_one({"tenant_id": "t1", "username": "good2", "role": "student"})

        async def _fake_save_target(**kwargs):
            if kwargs["target_id"] == "good2":
                raise HTTPException(status_code=400, detail="Simulated target error")
            return {"emails_sent": 0, "recipients_count": 0}

        body = admin_routes.BulkTimetablePayload(
            usernames=["good1", "missing", "good2"],
            start_time=(now + timedelta(minutes=5)).isoformat(),
            end_time=(now + timedelta(minutes=65)).isoformat(),
            topics=["Python"],
            send_email=False,
        )
        with (
            patch.object(admin_routes, "get_db", return_value=db),
            patch.object(admin_routes, "is_smtp_configured", return_value=False),
            patch.object(admin_routes, "_save_and_dispatch_timetable_target", side_effect=_fake_save_target),
        ):
            bulk_res = await admin_routes.bulk_set_timetables(body, {"tenant_id": "t1", "email": "admin@t1.com"})
        self.assertEqual(bulk_res["scheduled"], ["good1"])
        self.assertEqual(len(bulk_res["failed"]), 2)

    def test_issue_16_mobile_ua_classification_logic(self) -> None:
        proctor_ts = _ROOT_DIR / "frontend" / "src" / "app" / "services" / "proctor-engine.service.ts"
        src = proctor_ts.read_text(encoding="utf-8")
        # Extract isMobileUserAgent regex directly to verify Windows touchscreen laptop UA returns false
        self.assertIn("export function isMobileUserAgent", src)
        probe = r"""
        const fs = require('fs');
        const tsSrc = fs.readFileSync(process.argv[1], 'utf8');
        const m = tsSrc.match(/export function isMobileUserAgent\(ua: string\): boolean \{\s*return ([^;]+);/);
        if (!m) throw new Error('isMobileUserAgent not found');
        const fn = new Function('ua', 'return ' + m[1]);
        console.log(JSON.stringify({
          winTouchDesktop: fn('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0'),
          androidPhone: fn('Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile Safari/537.36'),
          iPhone: fn('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)')
        }));
        """
        out = subprocess.check_output(["node", "-e", probe, str(proctor_ts)], text=True)
        res = json.loads(out.strip())
        self.assertFalse(res["winTouchDesktop"])
        self.assertTrue(res["androidPhone"])
        self.assertTrue(res["iPhone"])

    def test_group_schedule_clears_and_supersedes_student_overrides(self) -> None:
        db = _FakeDB()
        now = datetime.now(timezone.utc)
        db.batches.insert_one({"tenant_id": "t1", "group_id": "grp_s15", "name": "S-15"})
        db.users.insert_one({"tenant_id": "t1", "username": "Ningamma", "role": "student", "group_id": "grp_s15"})
        db.users.insert_one({"tenant_id": "t1", "username": "Fatima", "role": "student", "group_id": "grp_s15"})
        db.users.insert_one({"tenant_id": "t1", "username": "Guru", "role": "student", "group_id": "grp_s15"})

        # Older static-link override for Ningamma and Fatima, plus expired override for Guru
        old_ts = (now - timedelta(minutes=30)).isoformat()
        new_ts = (now - timedelta(minutes=5)).isoformat()
        db.timetables.insert_one(
            {
                "tenant_id": "t1",
                "target_id": "Fatima",
                "start_time": (now - timedelta(hours=1)).isoformat(),
                "end_time": (now + timedelta(hours=3)).isoformat(),
                "is_active": True,
                "conferencing_provider": "zoom",
                "meeting_link": "https://us05web.zoom.us/j/82840201604",
                "auto_create_room": False,
                "created_at": old_ts,
                "updated_at": old_ts,
            }
        )
        db.timetables.insert_one(
            {
                "tenant_id": "t1",
                "target_id": "Guru",
                "start_time": (now - timedelta(hours=4)).isoformat(),
                "end_time": (now - timedelta(hours=1)).isoformat(),
                "is_active": True,
                "conferencing_provider": "zoom",
                "meeting_link": "https://us05web.zoom.us/j/82840201604",
                "auto_create_room": False,
                "created_at": old_ts,
                "updated_at": old_ts,
            }
        )
        db.timetables.insert_one(
            {
                "tenant_id": "t1",
                "target_id": "grp_s15",
                "start_time": (now - timedelta(minutes=20)).isoformat(),
                "end_time": (now + timedelta(hours=4)).isoformat(),
                "is_active": True,
                "conferencing_provider": "zoom",
                "meeting_link": "",
                "auto_create_room": True,
                "created_at": new_ts,
                "updated_at": new_ts,
            }
        )

        # Even before re-saving group, newer active group schedule supersedes older/expired student overrides
        res_fatima = timetable_service.resolve_student_timetable(db, "t1", {"username": "Fatima", "group_id": "grp_s15"})
        self.assertTrue(res_fatima["can_take_exam"])
        self.assertEqual(res_fatima["source"], "group")
        self.assertTrue(res_fatima["schedule"]["auto_create_room"])

        res_guru = timetable_service.resolve_student_timetable(db, "t1", {"username": "Guru", "group_id": "grp_s15"})
        self.assertTrue(res_guru["can_take_exam"])
        self.assertEqual(res_guru["source"], "group")
        self.assertTrue(res_guru["schedule"]["auto_create_room"])

        # Re-saving the group schedule removes stale member overrides from db.timetables
        timetable_service.save_timetable(
            db,
            "t1",
            "grp_s15",
            start_time=(now - timedelta(minutes=10)).isoformat(),
            end_time=(now + timedelta(hours=4)).isoformat(),
            topics=[],
            is_active=True,
            conferencing_provider="zoom",
            meeting_link="",
            auto_create_room=True,
        )
        self.assertIsNone(db.timetables.find_one({"tenant_id": "t1", "target_id": "Fatima"}))
        self.assertIsNone(db.timetables.find_one({"tenant_id": "t1", "target_id": "Guru"}))
        self.assertIsNotNone(db.timetables.find_one({"tenant_id": "t1", "target_id": "grp_s15"}))

        # Saving an individual override AFTER group schedule makes individual override win again
        timetable_service.save_timetable(
            db,
            "t1",
            "Fatima",
            start_time=(now + timedelta(minutes=1)).isoformat(),
            end_time=(now + timedelta(hours=2)).isoformat(),
            topics=[],
            is_active=True,
            conferencing_provider="zoom",
            meeting_link="https://us05web.zoom.us/j/99900011122",
            auto_create_room=False,
        )
        res_fatima_after = timetable_service.resolve_student_timetable(db, "t1", {"username": "Fatima", "group_id": "grp_s15"})
        self.assertEqual(res_fatima_after["source"], "student")
        self.assertEqual(res_fatima_after["schedule"]["meeting_link"], "https://us05web.zoom.us/j/99900011122")


if __name__ == "__main__":
    unittest.main()
