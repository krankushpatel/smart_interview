"""Phase 2 tests: Zoom multi-host leasing, multi-link schedule pool, and FIFO waiting queue."""
from __future__ import annotations

import asyncio
import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import main as app_main
from app.meetings import routes as meeting_routes
from app.services import exam_session_service, meeting_service, platform_settings, timetable_service


class _SimpleCol:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def _matches(self, doc, filt):
        for k, cond in (filt or {}).items():
            val = doc.get(k)
            if isinstance(cond, dict):
                if "$ne" in cond and val == cond["$ne"]:
                    return False
                if "$in" in cond and val not in cond["$in"]:
                    return False
                if "$lt" in cond and not (val is not None and val < cond["$lt"]):
                    return False
            elif val != cond:
                return False
        return True

    def find_one(self, filt, proj=None):
        for doc in self.rows:
            if self._matches(doc, filt):
                return copy.deepcopy(doc)
        return None

    def find(self, filt=None, proj=None):
        return [copy.deepcopy(doc) for doc in self.rows if self._matches(doc, filt)]

    def insert_one(self, doc):
        self.rows.append(copy.deepcopy(doc))

    def update_one(self, filt, upd, upsert=False):
        for doc in self.rows:
            if self._matches(doc, filt):
                for k, v in (upd.get("$set") or {}).items():
                    doc[k] = copy.deepcopy(v)
                for k in (upd.get("$unset") or {}).keys():
                    doc.pop(k, None)
                return type("Res", (), {"matched_count": 1})()
        if upsert:
            base = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            for k, v in (upd.get("$set") or {}).items():
                base[k] = copy.deepcopy(v)
            for k, v in (upd.get("$setOnInsert") or {}).items():
                base.setdefault(k, copy.deepcopy(v))
            self.rows.append(base)
        return type("Res", (), {"matched_count": 0})()

    def update_many(self, filt, upd):
        cnt = 0
        for doc in self.rows:
            if self._matches(doc, filt):
                cnt += 1
                for k, v in (upd.get("$set") or {}).items():
                    doc[k] = copy.deepcopy(v)
        return type("Res", (), {"matched_count": cnt})()

    def delete_one(self, filt):
        for i, doc in enumerate(self.rows):
            if self._matches(doc, filt):
                self.rows.pop(i)
                return type("Res", (), {"deleted_count": 1})()
        return type("Res", (), {"deleted_count": 0})()

    def delete_many(self, filt):
        before = len(self.rows)
        self.rows = [d for d in self.rows if not self._matches(d, filt)]
        return type("Res", (), {"deleted_count": before - len(self.rows)})()

    def find_one_and_update(self, filt, upd, return_document=None, projection=None):
        for doc in self.rows:
            if self._matches(doc, filt):
                before = copy.deepcopy(doc)
                for k, v in (upd.get("$set") or {}).items():
                    doc[k] = copy.deepcopy(v)
                for k, v in (upd.get("$inc") or {}).items():
                    doc[k] = (doc.get(k) or 0) + v
                return before
        return None


class _FakeDB:
    def __init__(self):
        self._cols = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._cols:
            self._cols[name] = _SimpleCol()
        return self._cols[name]


class TestPhase2ZoomPoolAndQueue(unittest.TestCase):
    def setUp(self) -> None:
        meeting_service._zoom_hosts_cache = {"key": "", "hosts": [], "expires_at": 0.0}
        meeting_service._zoom_host_inflight.clear()

    def test_platform_settings_zoom_pool_fields(self) -> None:
        payload = platform_settings.PlatformSettingsPayload(
            zoom_max_concurrent_per_host=20,
            zoom_host_pool="host1@acme.com, host2@acme.com",
        )
        self.assertEqual(payload.zoom_max_concurrent_per_host, 20)
        self.assertEqual(payload.zoom_host_pool, "host1@acme.com, host2@acme.com")
        self.assertEqual(platform_settings.API_KEY_ENV_MAP.get("zoom_host_pool"), "ZOOM_HOST_POOL")
        defaults = platform_settings.get_env_defaults()
        self.assertGreaterEqual(defaults["zoom_max_concurrent_per_host"], 1)

    def test_list_zoom_hosts_oauth_sorting_and_configured_pool(self) -> None:
        eff_cfg = {
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "sec1",
            "zoom_host_pool": "h2@co.com\nh1@co.com, h2@co.com",
        }
        with patch.object(meeting_service, "get_effective_settings", return_value=eff_cfg):
            hosts = asyncio.run(meeting_service.list_zoom_hosts(force_refresh=True))
        self.assertEqual([h["id"] for h in hosts], ["h2@co.com", "h1@co.com"])

        eff_auto = {
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "sec1",
            "zoom_host_pool": "",
        }
        calls = {"n": 0}

        class _FakeResp:
            status_code = 200

            def json(self):
                return {
                    "users": [
                        {"id": "u_basic", "email": "basic@co.com", "type": 1, "status": "active"},
                        {"id": "u_inactive", "email": "old@co.com", "type": 2, "status": "inactive"},
                        {"id": "u_pro1", "email": "pro1@co.com", "type": 2, "status": "active"},
                        {"id": "u_pro2", "email": "pro2@co.com", "type": 2, "status": "active"},
                    ]
                }

        class _FakeHttpClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, headers=None):
                calls["n"] += 1
                return _FakeResp()

        async def _fake_tok():
            return "tok"

        with (
            patch.object(meeting_service, "get_effective_settings", return_value=eff_auto),
            patch.object(meeting_service, "_get_zoom_access_token", side_effect=_fake_tok),
            patch.object(meeting_service.httpx, "AsyncClient", _FakeHttpClient),
        ):
            hosts1 = asyncio.run(meeting_service.list_zoom_hosts(force_refresh=True))
            hosts2 = asyncio.run(meeting_service.list_zoom_hosts(force_refresh=False))

        self.assertEqual([h["id"] for h in hosts1], ["u_pro1", "u_pro2", "u_basic"])
        self.assertEqual(hosts1, hosts2)
        self.assertEqual(calls["n"], 1)

    def test_reserve_zoom_host_slot_balances_and_caps_concurrently(self) -> None:
        db = _FakeDB()
        hosts = [
            {"id": "h1", "email": "h1@co.com", "type": 2},
            {"id": "h2", "email": "h2@co.com", "type": 2},
            {"id": "h3", "email": "h3@co.com", "type": 2},
        ]

        async def _fake_hosts():
            return hosts

        async def _run():
            with patch.object(meeting_service, "list_zoom_hosts", side_effect=_fake_hosts):
                return await asyncio.gather(
                    *[meeting_service.reserve_zoom_host_slot(db, max_per_host=2) for _ in range(8)]
                )

        res = asyncio.run(_run())
        chosen = [r["id"] for r in res if r is not None]
        none_count = sum(1 for r in res if r is None)
        self.assertEqual(len(chosen), 6)
        self.assertEqual(none_count, 2)
        self.assertEqual(chosen.count("h1"), 2)
        self.assertEqual(chosen.count("h2"), 2)
        self.assertEqual(chosen.count("h3"), 2)

        for hid in chosen:
            meeting_service.release_zoom_host_reservation(hid)

    def test_multi_host_auto_create_queues_overflow_and_promotes_when_slot_frees(self) -> None:
        db = _FakeDB()
        db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme", "is_active": True})
        for i in (1, 2, 3):
            db.users.insert_one(
                {
                    "tenant_id": "acme",
                    "username": f"stu{i}",
                    "name": f"Student {i}",
                    "role": "student",
                    "face_registered": True,
                    "attempts_taken": 0,
                    "max_attempts": 3,
                }
            )

        hosts = [
            {"id": "hostA", "email": "hostA@co.com", "type": 2},
            {"id": "hostB", "email": "hostB@co.com", "type": 2},
        ]
        created_calls = []

        async def _fake_hosts():
            return hosts

        async def _fake_create_zoom(**kwargs):
            n = len(created_calls) + 1
            hid = kwargs.get("host_user_id", "me")
            created_calls.append({"host": hid, "topic": kwargs.get("topic")})
            return {
                "provider": "zoom",
                "host_user_id": hid,
                "meeting_id": f"880000000{n}",
                "join_url": f"https://zoom.us/j/880000000{n}?pwd=pw{n}",
                "host_url": f"https://zoom.us/s/880000000{n}?zak=zk{n}",
            }

        async def _fake_launch(payload):
            return {"dispatched": True, "session_id": payload["session_id"]}

        eff = {
            "zoom_bot_join_as_host": False,
            "zoom_max_concurrent_per_host": 1,
            "bot_max_concurrent": 10,
        }
        now = datetime.now(timezone.utc)
        sched = {
            "can_take_exam": True,
            "schedule": {
                "conferencing_provider": "zoom",
                "auto_create_room": True,
                "start_time": (now - timedelta(minutes=5)).isoformat(),
                "end_time": (now + timedelta(minutes=55)).isoformat(),
            },
        }

        async def _dispatch_three():
            with (
                patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
                patch.object(meeting_routes, "get_effective_settings", return_value=eff),
                patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Q1"}]}),
                patch.object(meeting_routes, "is_zoom_oauth_configured", return_value=True),
                patch.object(meeting_service, "list_zoom_hosts", side_effect=_fake_hosts),
                patch.object(meeting_routes, "create_zoom_meeting", side_effect=_fake_create_zoom),
                patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
                patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
                patch.object(exam_session_service, "resolve_student_timetable", return_value=sched),
                patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
                patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
            ):
                return await asyncio.gather(
                    *[
                        meeting_routes.prepare_and_dispatch_meeting(
                            db=db,
                            tenant_id="acme",
                            username=f"stu{i}",
                            student_doc=db.users.find_one({"tenant_id": "acme", "username": f"stu{i}"}),
                            effective={"max_attempts": 3, "question_timer_sec": 300},
                            sched_info=sched,
                        )
                        for i in (1, 2, 3)
                    ]
                )

        r1, r2, r3 = asyncio.run(_dispatch_three())
        self.assertFalse(r1.get("queued", False))
        self.assertFalse(r2.get("queued", False))
        self.assertTrue(r3.get("queued"))
        self.assertEqual(r3["queue_position"], 1)
        self.assertEqual(sorted(c["host"] for c in created_calls), ["hostA", "hostB"])
        self.assertEqual(db.users.find_one({"username": "stu3"})["attempts_taken"], 0)

        # End stu1's interview -> stu3 should automatically promote via /meetings/session-status!
        exam_session_service.end_exam_session(
            db, "acme", "stu1", r1["session_id"], completed=True
        )
        with (
            patch.object(app_main, "ensure_indexes", return_value=None),
            patch.object(meeting_routes, "get_db", return_value=db),
            patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
            patch.object(meeting_routes, "get_effective_settings", return_value=eff),
            patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Q1"}]}),
            patch.object(meeting_routes, "is_zoom_oauth_configured", return_value=True),
            patch.object(meeting_service, "list_zoom_hosts", side_effect=_fake_hosts),
            patch.object(meeting_routes, "create_zoom_meeting", side_effect=_fake_create_zoom),
            patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
            patch.object(meeting_routes, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
            patch.object(meeting_routes, "resolve_student_timetable", return_value=sched),
            patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
            patch.object(exam_session_service, "resolve_student_timetable", return_value=sched),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
        ):
            tok3 = meeting_service.sign_session_room_token("acme", "stu3", r3["queue_id"])
            with TestClient(app_main.app) as client:
                room_res = client.get(
                    "/meetings/session-room",
                    params={"tenant_id": "acme", "username": "stu3", "session_id": r3["queue_id"], "token": tok3},
                )
                self.assertEqual(room_res.status_code, 200)
                self.assertIn("Waiting in Interview Queue", room_res.text)

                st_res = client.get(
                    "/meetings/session-status",
                    params={"tenant_id": "acme", "username": "stu3", "session_id": r3["queue_id"], "token": tok3},
                )
                self.assertEqual(st_res.status_code, 200)
                st_json = st_res.json()
                self.assertEqual(st_json["state"], "promoted")
                self.assertIn("/meetings/session-room?", st_json["redirect_url"])

                # Attempt counter stays 0 while candidate waits on "Connecting your interview room",
                # and increments to 1 only when live interview begins (bot-callback in_progress).
                self.assertEqual(db.users.find_one({"username": "stu3"})["attempts_taken"], 0)
                from urllib.parse import parse_qs, urlparse
                promo_sid = parse_qs(urlparse(st_json["redirect_url"]).query)["session_id"][0]
                cb_res = client.post(
                    "/meetings/bot-callback",
                    headers={"X-Bot-Secret": meeting_service.bot_internal_secret()},
                    json={
                        "event": "status",
                        "tenant_id": "acme",
                        "username": "stu3",
                        "session_id": promo_sid,
                        "status": "in_progress",
                    },
                )
                self.assertEqual(cb_res.status_code, 200)

        self.assertEqual(db.users.find_one({"username": "stu3"})["attempts_taken"], 1)
        self.assertEqual(created_calls[-1]["host"], "hostA")

    def test_schedule_multi_link_pool_assigns_distinct_links_and_queues_overflow(self) -> None:
        db = _FakeDB()
        db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme", "is_active": True})
        db.batches.insert_one({"tenant_id": "acme", "group_id": "grp_1", "name": "Batch A"})
        for i in (1, 2, 3):
            db.users.insert_one(
                {
                    "tenant_id": "acme",
                    "username": f"stu{i}",
                    "name": f"Student {i}",
                    "group_id": "grp_1",
                    "role": "student",
                    "face_registered": True,
                    "attempts_taken": 0,
                    "max_attempts": 3,
                }
            )

        now = datetime.now(timezone.utc)
        with patch.object(timetable_service, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}):
            saved = timetable_service.save_timetable(
                db,
                "acme",
                "grp_1",
                (now + timedelta(minutes=10)).isoformat(),
                (now + timedelta(minutes=70)).isoformat(),
                ["Python", "SQL"],
                conferencing_provider="zoom",
                meeting_link="https://zoom.us/j/111111111?pwd=a\nhttps://zoom.us/j/222222222?pwd=b",
            )
        self.assertEqual(saved["meeting_link"], "https://zoom.us/j/111111111?pwd=a")
        self.assertEqual(
            saved["meeting_links"],
            ["https://zoom.us/j/111111111?pwd=a", "https://zoom.us/j/222222222?pwd=b"],
        )

        # Activate window directly so dispatch tests run cleanly
        db.timetables.update_one(
            {"tenant_id": "acme", "target_id": "grp_1"},
            {"$set": {"start_time": (now - timedelta(minutes=5)).isoformat()}},
        )

        dispatched = []

        async def _fake_launch(payload):
            dispatched.append(copy.deepcopy(payload))
            return {"dispatched": True, "session_id": payload["session_id"]}

        with (
            patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
            patch.object(meeting_routes, "get_effective_settings", return_value={"zoom_bot_join_as_host": False, "bot_max_concurrent": 10}),
            patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Q1"}]}),
            patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
            patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
        ):
            async def _dispatch():
                out = []
                for i in (1, 2, 3):
                    sdoc = db.users.find_one({"tenant_id": "acme", "username": f"stu{i}"})
                    sched = timetable_service.resolve_student_timetable(db, "acme", sdoc)
                    with patch.object(exam_session_service, "resolve_student_timetable", return_value=sched):
                        res = await meeting_routes.prepare_and_dispatch_meeting(
                            db=db,
                            tenant_id="acme",
                            username=f"stu{i}",
                            student_doc=sdoc,
                            effective={"max_attempts": 3, "question_timer_sec": 300},
                            sched_info=sched,
                        )
                    out.append(res)
                return out

            o1, o2, o3 = asyncio.run(_dispatch())

        self.assertFalse(o1.get("queued", False))
        self.assertFalse(o2.get("queued", False))
        self.assertTrue(o3.get("queued"))
        self.assertEqual(len(dispatched), 2)
        self.assertIn("111111111", dispatched[0]["meeting_url"])
        self.assertIn("222222222", dispatched[1]["meeting_url"])

    def test_stale_queue_heartbeat_expires_and_admin_route_saves_pool(self) -> None:
        from app.admin import routes as admin_routes
        from app.auth.dependencies import require_admin
        from app.services import meeting_queue_service

        db = _FakeDB()
        db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme", "is_active": True})
        q1 = meeting_queue_service.enqueue_or_refresh_candidate(
            db, tenant_id="acme", username="stale_stu", provider="zoom", scope="zoom:oauth"
        )
        # Age out stale_stu's heartbeat beyond QUEUE_STALE_HEARTBEAT_SEC
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=meeting_queue_service.QUEUE_STALE_HEARTBEAT_SEC + 30)).isoformat()
        db.meeting_queue.update_one(
            {"tenant_id": "acme", "username": "stale_stu"},
            {"$set": {"updated_at": old_ts}},
        )
        q2 = meeting_queue_service.enqueue_or_refresh_candidate(
            db, tenant_id="acme", username="fresh_stu", provider="zoom", scope="zoom:oauth"
        )
        self.assertEqual(q2["queue_position"], 1)
        self.assertTrue(meeting_queue_service.is_candidate_head_of_queue(db, queue_id=q2["queue_id"], scope="zoom:oauth"))
        self.assertNotEqual(q1["queue_id"], q2["queue_id"])

        now = datetime.now(timezone.utc)
        app_main.app.dependency_overrides[require_admin] = lambda: {"tenant_id": "acme", "username": "admin1", "role": "admin"}
        try:
            with (
                patch.object(app_main, "ensure_indexes", return_value=None),
                patch.object(admin_routes, "get_db", return_value=db),
                patch.object(admin_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
                patch.object(timetable_service, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
            ):
                with TestClient(app_main.app) as client:
                    res = client.post(
                        "/api/admin/timetable",
                        json={
                            "target_id": "global",
                            "start_time": (now + timedelta(minutes=10)).isoformat(),
                            "end_time": (now + timedelta(minutes=70)).isoformat(),
                            "topics": ["Python"],
                            "conferencing_provider": "zoom",
                            "meeting_links": ["https://zoom.us/j/555111222?pwd=p1", "https://zoom.us/j/555111333?pwd=p2"],
                        },
                    )
                    self.assertEqual(res.status_code, 200)
                    row = db.timetables.find_one({"tenant_id": "acme", "target_id": "global"})
                    self.assertEqual(row["meeting_link"], "https://zoom.us/j/555111222?pwd=p1")
                    self.assertEqual(len(row["meeting_links"]), 2)
        finally:
            app_main.app.dependency_overrides.pop(require_admin, None)


if __name__ == "__main__":
    unittest.main()
