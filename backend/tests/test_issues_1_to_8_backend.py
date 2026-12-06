"""Automated tests for Issues #1, #6, and #8 (Backend join policy, normalization, and attempt refund)."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.meetings import routes as meeting_routes
from app.services import exam_session_service, meeting_service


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


class _FakeCollection:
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

    def update_one(self, filt: Dict[str, Any], upd: Dict[str, Any], upsert: bool = False) -> None:
        for d in self.docs:
            if _matches(d, filt):
                _apply_update(d, upd)
                return
        if upsert:
            new_doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            _apply_update(new_doc, upd)
            self.docs.append(new_doc)

    def update_many(self, filt: Dict[str, Any], upd: Dict[str, Any]) -> None:
        for d in self.docs:
            if _matches(d, filt):
                _apply_update(d, upd)

    def find_one_and_update(self, filt: Dict[str, Any], upd: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for d in self.docs:
            if _matches(d, filt):
                before = copy.deepcopy(d)
                _apply_update(d, upd)
                return before
        return None


class _FakeDB:
    def __init__(self) -> None:
        self.users = _FakeCollection()
        self.exam_sessions = _FakeCollection()
        self.live_exams = _FakeCollection()
        self.submissions = _FakeCollection()
        self.session_logs = _FakeCollection()
        self.exam_recordings = _FakeCollection()
        self.screen_recordings = _FakeCollection()


class TestBackendIssues1And6And8(unittest.IsolatedAsyncioTestCase):
    async def test_issue_1_zoom_defaults_to_guest_join_url_for_concurrent_students(self) -> None:
        db = _FakeDB()
        for idx in (1, 2):
            db.users.insert_one(
                {
                    "tenant_id": "acme",
                    "username": f"stu{idx}",
                    "name": f"Student {idx}",
                    "role": "student",
                    "face_registered": True,
                    "attempts_taken": 0,
                }
            )

        counter = {"n": 0}

        async def _fake_create_zoom(**kwargs):
            counter["n"] += 1
            n = counter["n"]
            return {
                "provider": "zoom",
                "meeting_id": f"880000000{n}",
                "join_url": f"https://zoom.us/j/880000000{n}?pwd=secret{n}",
                "host_url": f"https://zoom.us/s/880000000{n}?zak=hosttok{n}",
            }

        dispatched_payloads: List[Dict[str, Any]] = []

        async def _fake_launch(payload: Dict[str, Any]) -> Dict[str, Any]:
            dispatched_payloads.append(copy.deepcopy(payload))
            return {"dispatched": True, "session_id": payload["session_id"]}

        fresh_host_mock = AsyncMock(return_value="https://zoom.us/s/999?zak=should_not_use")

        with (
            patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
            patch.object(meeting_routes, "get_effective_settings", return_value={"zoom_bot_join_as_host": False, "bot_max_concurrent": 5}),
            patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Explain HTTP"}]}),
            patch.object(meeting_routes, "is_zoom_oauth_configured", return_value=True),
            patch.object(meeting_routes, "create_zoom_meeting", side_effect=_fake_create_zoom),
            patch.object(meeting_routes, "get_fresh_zoom_start_url", fresh_host_mock),
            patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
            patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
            patch.object(exam_session_service, "resolve_student_timetable", return_value={"can_take_exam": True, "schedule": {"conferencing_provider": "zoom"}}),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
        ):
            for idx in (1, 2):
                s_doc = db.users.find_one({"username": f"stu{idx}"})
                assert s_doc is not None
                await meeting_routes.prepare_and_dispatch_meeting(
                    db=db,
                    tenant_id="acme",
                    username=f"stu{idx}",
                    student_doc=s_doc,
                    effective={"max_attempts": 3, "question_timer_sec": 300},
                    sched_info={"can_take_exam": True, "schedule": {"conferencing_provider": "zoom"}},
                )

        self.assertEqual(len(dispatched_payloads), 2)
        self.assertEqual(dispatched_payloads[0]["meeting_url"], "https://zoom.us/j/8800000001?pwd=secret1")
        self.assertEqual(dispatched_payloads[1]["meeting_url"], "https://zoom.us/j/8800000002?pwd=secret2")
        self.assertTrue(all("zak=" not in p["meeting_url"] and "/s/" not in p["meeting_url"] for p in dispatched_payloads))
        fresh_host_mock.assert_not_awaited()

    async def test_issue_1_zoom_host_opt_in_uses_start_url(self) -> None:
        fresh_host_mock = AsyncMock(return_value="https://zoom.us/s/123456789?zak=freshzak")
        with patch.object(meeting_routes, "get_fresh_zoom_start_url", fresh_host_mock):
            chosen = await meeting_routes._resolve_zoom_bot_meeting_url(
                "zoom",
                "https://zoom.us/j/123456789?pwd=abc",
                host_url="https://zoom.us/s/123456789?zak=old",
                meeting_id="123456789",
                join_as_host=True,
            )
        self.assertEqual(chosen, "https://zoom.us/s/123456789?zak=freshzak")

    def test_issue_6_teams_cloud_microsoft_normalization_and_conflict(self) -> None:
        u1 = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_XYZ123%40thread.v2/0?context=%7B%7D&anon=true"
        u2 = "https://teams.cloud.microsoft/l/meetup-join/19:meeting_xyz123@thread.v2/0?deeplinkId=999&launchAgent=join"
        u3 = "https://teams.live.com/meet/93711223344?p=secret&anon=true"
        u4 = "https://teams.cloud.microsoft/meet/93711223344?p=secret"

        self.assertEqual(
            meeting_service.normalize_meeting_room_key("teams", u1),
            meeting_service.normalize_meeting_room_key("teams", u2),
        )
        self.assertEqual(
            meeting_service.normalize_meeting_room_key("teams", u3),
            meeting_service.normalize_meeting_room_key("teams", u4),
        )

        db = _FakeDB()
        db.live_exams.insert_one(
            {
                "tenant_id": "acme",
                "username": "alice",
                "is_live": True,
                "mode": "teams",
                "meeting_url": u1,
                "room_key": meeting_service.normalize_meeting_room_key("teams", u1),
            }
        )
        conflict = meeting_routes._find_active_room_conflict(db, "acme", "bob", "teams", u2)
        self.assertIsNotNone(conflict)

    def test_issue_8_idempotent_post_dispatch_refund_and_no_show_policy(self) -> None:
        app = FastAPI()
        app.include_router(meeting_routes.router, prefix="/meetings")
        client = TestClient(app)
        db = _FakeDB()

        # Student 1: post-dispatch failure via both status + duplicate completed callbacks -> single refund
        db.users.insert_one({"tenant_id": "t1", "username": "u_fail", "role": "student", "attempts_taken": 1})
        db.exam_sessions.insert_one({"tenant_id": "t1", "username": "u_fail", "session_id": "s_fail", "attempt_refunded": False})
        db.live_exams.insert_one({"tenant_id": "t1", "username": "u_fail", "session_id": "s_fail", "is_live": True})

        # Student 2: candidate no_show -> attempt stays consumed, reason still logged
        db.users.insert_one({"tenant_id": "t1", "username": "u_noshow", "role": "student", "attempts_taken": 1})
        db.exam_sessions.insert_one({"tenant_id": "t1", "username": "u_noshow", "session_id": "s_noshow", "attempt_refunded": False})
        db.live_exams.insert_one({"tenant_id": "t1", "username": "u_noshow", "session_id": "s_noshow", "is_live": True})

        # Student 3: failed after submitting Q1 answer -> attempt must NOT be refunded
        db.users.insert_one({"tenant_id": "t1", "username": "u_partial", "role": "student", "attempts_taken": 1})
        db.exam_sessions.insert_one({"tenant_id": "t1", "username": "u_partial", "session_id": "s_partial", "attempt_refunded": False})
        db.live_exams.insert_one({"tenant_id": "t1", "username": "u_partial", "session_id": "s_partial", "is_live": True})
        db.submissions.insert_one({"tenant_id": "t1", "username": "u_partial", "session_id": "s_partial", "question_id": 1, "answer": "My answer"})

        hdrs = {"X-Bot-Secret": meeting_service.bot_internal_secret()}

        with (
            patch.object(meeting_routes, "get_db", return_value=db),
            patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
        ):
            r1 = client.post(
                "/meetings/bot-callback",
                headers=hdrs,
                json={
                    "event": "status",
                    "tenant_id": "t1",
                    "username": "u_fail",
                    "session_id": "s_fail",
                    "status": "failed",
                    "failure_code": "auth_required",
                    "reason": "Google Meet requires signed-in account.",
                },
            )
            self.assertEqual(r1.status_code, 200)

            r2 = client.post(
                "/meetings/bot-callback",
                headers=hdrs,
                json={
                    "event": "completed",
                    "tenant_id": "t1",
                    "username": "u_fail",
                    "session_id": "s_fail",
                    "status": "failed",
                    "failure_code": "auth_required",
                    "reason": "Google Meet requires signed-in account.",
                    "answers": [],
                },
            )
            self.assertEqual(r2.status_code, 200)

            r3 = client.post(
                "/meetings/bot-callback",
                headers=hdrs,
                json={
                    "event": "completed",
                    "tenant_id": "t1",
                    "username": "u_noshow",
                    "session_id": "s_noshow",
                    "status": "no_show",
                    "reason": "Candidate did not join within 300s.",
                    "answers": [],
                },
            )
            self.assertEqual(r3.status_code, 200)

            r4 = client.post(
                "/meetings/bot-callback",
                headers=hdrs,
                json={
                    "event": "completed",
                    "tenant_id": "t1",
                    "username": "u_partial",
                    "session_id": "s_partial",
                    "status": "failed",
                    "reason": "Mid-interview disconnect.",
                    "answers": [{"question_id": 1, "answer": "My answer"}],
                },
            )
            self.assertEqual(r4.status_code, 200)

        u_fail = db.users.find_one({"username": "u_fail"})
        s_fail = db.exam_sessions.find_one({"session_id": "s_fail"})
        live_fail = db.live_exams.find_one({"session_id": "s_fail"})
        assert u_fail and s_fail and live_fail
        self.assertEqual(u_fail["attempts_taken"], 0)
        self.assertTrue(s_fail["attempt_refunded"])
        self.assertEqual(live_fail["bot_error"], "Google Meet requires signed-in account.")
        self.assertEqual(live_fail["failure_code"], "auth_required")

        u_noshow = db.users.find_one({"username": "u_noshow"})
        live_noshow = db.live_exams.find_one({"session_id": "s_noshow"})
        assert u_noshow and live_noshow
        self.assertEqual(u_noshow["attempts_taken"], 1)
        self.assertIn("did not join", live_noshow["bot_error"])

        u_partial = db.users.find_one({"username": "u_partial"})
        assert u_partial
        self.assertEqual(u_partial["attempts_taken"], 1)

    async def test_teams_graph_auto_create_meeting_and_provision(self) -> None:
        captured: list[tuple[str, Any, Any]] = []

        class _FakeResp:
            def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
                self.status_code = status_code
                self._payload = payload
                self.text = str(payload)

            def json(self) -> Dict[str, Any]:
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url: str, data=None, json=None, headers=None):
                captured.append((url, data, json))
                if "oauth2/v2.0/token" in url:
                    return _FakeResp(200, {"access_token": "graph-tok-123", "expires_in": 3600})
                return _FakeResp(
                    201,
                    {
                        "id": "teams-mtg-99",
                        "joinWebUrl": "https://teams.microsoft.com/l/meetup-join/19%3ameeting_auto/0",
                    },
                )

        eff = {
            "teams_tenant_id": "tenant-guid-1",
            "teams_client_id": "app-client-1",
            "teams_client_secret": "app-secret-1",
            "teams_organizer_user_id": "interviews@acme.com",
        }
        meeting_service._teams_token_cache.update({"key": "", "token": "", "expires_at": 0.0})
        with (
            patch.object(meeting_service, "get_effective_settings", return_value=eff),
            patch.object(meeting_service.httpx, "AsyncClient", _FakeAsyncClient),
        ):
            self.assertTrue(meeting_service.is_teams_api_configured())
            j_url, h_url, mid = await meeting_routes._provision_private_room(
                "teams", "acme", "stu1", "Student One"
            )

        self.assertEqual(mid, "teams-mtg-99")
        self.assertEqual(j_url, "https://teams.microsoft.com/l/meetup-join/19%3ameeting_auto/0")
        self.assertEqual(h_url, j_url)
        self.assertEqual(len(captured), 2)
        self.assertIn("tenant-guid-1/oauth2/v2.0/token", captured[0][0])
        self.assertIn("/v1.0/users/interviews%40acme.com/onlineMeetings", captured[1][0])
        self.assertEqual(captured[1][2]["lobbyBypassSettings"]["scope"], "everyone")
        self.assertEqual(captured[1][2]["allowedPresenters"], "everyone")


if __name__ == "__main__":
    unittest.main()
