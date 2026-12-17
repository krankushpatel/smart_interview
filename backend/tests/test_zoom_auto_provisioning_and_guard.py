"""Tests for on-demand Zoom Basic host auto-provisioning, atomic locks, and 37-minute guard."""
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
from app.auth.dependencies import require_super_admin
from app.meetings import routes as meeting_routes
from app.services import exam_session_service, meeting_service, platform_settings
from app.super_admin import routes as super_admin_routes


def _match_expr(doc: dict, filt: dict) -> bool:
    for k, cond in (filt or {}).items():
        if k == "$or":
            if not any(_match_expr(doc, clause) for clause in cond):
                return False
            continue
        if k == "$and":
            if not all(_match_expr(doc, clause) for clause in cond):
                return False
            continue
        exists = k in doc
        val = doc.get(k)
        if isinstance(cond, dict):
            if "$exists" in cond:
                if bool(cond["$exists"]) != exists:
                    return False
            if "$ne" in cond and val == cond["$ne"]:
                return False
            if "$in" in cond and val not in cond["$in"]:
                return False
            if "$lt" in cond:
                cmp_v = cond["$lt"]
                if val is None or not (val < cmp_v):
                    return False
            if "$lte" in cond:
                cmp_v = cond["$lte"]
                if val is None or not (val <= cmp_v):
                    return False
        elif val != cond:
            return False
    return True


def _apply_upd(doc: dict, upd: dict) -> None:
    for k, v in (upd.get("$set") or {}).items():
        doc[k] = copy.deepcopy(v)
    for k, v in (upd.get("$inc") or {}).items():
        doc[k] = (doc.get(k) or 0) + v
    for k in (upd.get("$unset") or {}).keys():
        doc.pop(k, None)


class _MongoLikeCol:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def count_documents(self, filt=None):
        return sum(1 for d in self.rows if _match_expr(d, filt or {}))

    def find_one(self, filt=None, proj=None):
        for doc in self.rows:
            if _match_expr(doc, filt or {}):
                return copy.deepcopy(doc)
        return None

    def find(self, filt=None, proj=None):
        return [copy.deepcopy(doc) for doc in self.rows if _match_expr(doc, filt or {})]

    def insert_one(self, doc):
        self.rows.append(copy.deepcopy(doc))

    def update_one(self, filt, upd, upsert=False):
        for doc in self.rows:
            if _match_expr(doc, filt):
                _apply_upd(doc, upd)
                return type("Res", (), {"matched_count": 1})()
        if upsert:
            base = {k: v for k, v in filt.items() if not isinstance(v, dict) and not k.startswith("$")}
            for k, v in (upd.get("$setOnInsert") or {}).items():
                base.setdefault(k, copy.deepcopy(v))
            _apply_upd(base, upd)
            self.rows.append(base)
        return type("Res", (), {"matched_count": 0})()

    def update_many(self, filt, upd):
        cnt = 0
        for doc in self.rows:
            if _match_expr(doc, filt):
                cnt += 1
                _apply_upd(doc, upd)
        return type("Res", (), {"matched_count": cnt})()

    def find_one_and_update(self, filt, upd, upsert=False, sort=None, return_document=None):
        matches = [d for d in self.rows if _match_expr(d, filt)]
        if matches and sort:
            for field, direction in reversed(sort):
                matches.sort(
                    key=lambda x: (0, x.get(field)) if x.get(field) is not None else (1, ""),
                    reverse=(direction < 0),
                )
        if matches:
            target = matches[0]
            _apply_upd(target, upd)
            return copy.deepcopy(target)
        if upsert:
            base = {k: v for k, v in filt.items() if not isinstance(v, dict) and not k.startswith("$")}
            for k, v in (upd.get("$setOnInsert") or {}).items():
                base.setdefault(k, copy.deepcopy(v))
            _apply_upd(base, upd)
            self.rows.append(base)
            return copy.deepcopy(base)
        return None


class _FakeDB:
    def __init__(self):
        self._cols = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._cols:
            self._cols[name] = _MongoLikeCol()
        return self._cols[name]


class TestZoomAutoProvisioningAndGuard(unittest.TestCase):
    def test_settings_schema_secrets_and_env_mapping(self) -> None:
        self.assertIn("proxy_password", platform_settings.SECRET_SETTINGS_KEYS)
        for field_name, env_name in (
            ("zoom_host_email_domain", "ZOOM_HOST_EMAIL_DOMAIN"),
            ("zoom_host_email_prefix", "ZOOM_HOST_EMAIL_PREFIX"),
            ("zoom_user_create_action", "ZOOM_USER_CREATE_ACTION"),
            ("proxy_gateway_url", "PROXY_GATEWAY_URL"),
            ("proxy_username", "PROXY_USERNAME"),
            ("proxy_password", "PROXY_PASSWORD"),
        ):
            self.assertEqual(platform_settings.API_KEY_ENV_MAP.get(field_name), env_name)

        eff = {
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "sec1",
            "zoom_host_email_domain": "acme.edu",
            "proxy_enabled": True,
            "proxy_gateway_url": "http://gw.proxy.local:22225",
            "proxy_username": "acme_user",
            "proxy_password": "top-secret-password",
        }
        masked = platform_settings.mask_platform_settings(eff)
        self.assertEqual(masked["proxy_password"], "")
        status_flags = platform_settings.build_secrets_status(eff)
        self.assertTrue(status_flags["zoom_auto_provision_configured"])
        self.assertTrue(status_flags["proxy_password"])
        self.assertTrue(status_flags["proxy_configured"])

    def test_acquire_or_provision_recovers_stale_resets_daily_and_scales_atomically(self) -> None:
        db = _FakeDB()
        now_utc = datetime.now(timezone.utc)
        stale_dt = now_utc - timedelta(minutes=50)
        fresh_dt = now_utc - timedelta(minutes=5)

        # Host 1: stale lock >45m and expired 24h daily reset with 96 meetings -> should reset to 0 & be acquired first!
        db.zoom_hosts.insert_one({
            "zoom_user_id": "z_host_1",
            "email": "interview-host-1@acme.edu",
            "user_type": 1,
            "is_active": True,
            "is_in_use": True,
            "locked_at": stale_dt,
            "daily_meetings_created": 96,
            "daily_reset_at": now_utc - timedelta(hours=1),
            "source": "auto_provisioned",
        })
        # Host 2: already at 95 daily meetings inside active 24h window -> must be skipped!
        db.zoom_hosts.insert_one({
            "zoom_user_id": "z_host_2",
            "email": "interview-host-2@acme.edu",
            "user_type": 1,
            "is_active": True,
            "is_in_use": False,
            "locked_at": None,
            "daily_meetings_created": 95,
            "daily_reset_at": now_utc + timedelta(hours=12),
            "source": "auto_provisioned",
        })
        # Host 3: actively locked within 5m -> busy!
        db.zoom_hosts.insert_one({
            "zoom_user_id": "z_host_3",
            "email": "interview-host-3@acme.edu",
            "user_type": 1,
            "is_active": True,
            "is_in_use": True,
            "locked_at": fresh_dt,
            "daily_meetings_created": 10,
            "daily_reset_at": now_utc + timedelta(hours=12),
            "source": "auto_provisioned",
        })
        db.counters.insert_one({"_id": "zoom_host_seq", "seq": 3})

        eff = {
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "sec1",
            "zoom_host_email_domain": "acme.edu",
            "zoom_host_email_prefix": "interview-host",
            "zoom_user_create_action": "autoCreate",
            "zoom_max_auto_hosts": 5,
        }
        post_payloads = []
        get_lookups = []

        class _Resp:
            def __init__(self, status_code, body):
                self.status_code = status_code
                self._body = body
                self.content = b"x"
                self.text = str(body)

            def json(self):
                return self._body

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                post_payloads.append((url, json))
                email = json["user_info"]["email"]
                # Simulate existing Zoom user on index 4 (should sync via GET /v2/users/{email})
                if "interview-host-4@" in email:
                    return _Resp(409, {"code": 1005, "message": "User already exists in the account."})
                return _Resp(
                    201,
                    {
                        "id": f"z_new_{email.split('@')[0]}",
                        "email": email,
                        "type": 1,
                        "first_name": json["user_info"]["first_name"],
                        "last_name": json["user_info"]["last_name"],
                    },
                )

            async def get(self, url, headers=None, params=None):
                get_lookups.append(url)
                return _Resp(
                    200,
                    {
                        "id": "z_existing_4",
                        "email": "interview-host-4@acme.edu",
                        "type": 1,
                        "status": "active",
                        "first_name": "Interview",
                        "last_name": "Host 4",
                    },
                )

        async def _tok():
            return "tok"

        async def _run():
            with (
                patch.object(meeting_service, "get_effective_settings", return_value=eff),
                patch.object(meeting_service, "_get_zoom_access_token", side_effect=_tok),
                patch.object(meeting_service.httpx, "AsyncClient", _FakeClient),
            ):
                # Launch 4 concurrent acquire requests:
                # 1 gets stale Host 1 (after daily reset to 0),
                # 1 triggers index 4 ("already exists" -> synced z_existing_4),
                # 1 creates index 5 (z_new_interview-host-5),
                # 1 hits ZOOM_MAX_AUTO_HOSTS=5 cap -> returns None!
                return await asyncio.gather(
                    meeting_service.acquire_or_provision_zoom_host(db, session_id="s1"),
                    meeting_service.acquire_or_provision_zoom_host(db, session_id="s2"),
                    meeting_service.acquire_or_provision_zoom_host(db, session_id="s3"),
                    meeting_service.acquire_or_provision_zoom_host(db, session_id="s4"),
                )

        results = asyncio.run(_run())
        non_null = [r for r in results if r is not None]
        self.assertEqual(len(non_null), 3)
        self.assertEqual(results.count(None), 1)
        got_ids = {r["id"] for r in non_null}
        self.assertEqual(got_ids, {"z_host_1", "z_existing_4", "z_new_interview-host-5"})
        self.assertEqual(len(get_lookups), 1)
        self.assertIn("interview-host-4", get_lookups[0])
        # Host 5 must include strong random password in autoCreate mode
        p5 = [p for _, p in post_payloads if "interview-host-5" in p["user_info"]["email"]][0]
        self.assertEqual(p5["action"], "autoCreate")
        self.assertEqual(p5["user_info"]["type"], 1)
        self.assertGreaterEqual(len(p5["user_info"]["password"]), 12)

        # Releasing s1 unlocks z_host_1 cleanly
        released = meeting_service.release_zoom_host_lock(db, host_user_id="z_host_1", session_id="s1")
        self.assertTrue(released)
        h1_after = db.zoom_hosts.find_one({"zoom_user_id": "z_host_1"})
        self.assertFalse(h1_after["is_in_use"])
        self.assertIsNone(h1_after["locked_at"])

    def test_cust_create_omits_password_and_sync_endpoint_imports_users(self) -> None:
        db = _FakeDB()
        eff = {
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "sec1",
            "zoom_host_email_domain": "acme.edu",
            "zoom_host_email_prefix": "bot-host",
            "zoom_user_create_action": "custCreate",
            "zoom_max_auto_hosts": 10,
        }
        seen_posts = []

        class _Resp:
            def __init__(self, status_code, body):
                self.status_code = status_code
                self._body = body
                self.content = b"x"
                self.text = str(body)

            def json(self):
                return self._body

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                seen_posts.append(json)
                return _Resp(201, {"id": "cust_1", "email": json["user_info"]["email"], "type": 1})

            async def get(self, url, headers=None, params=None):
                return _Resp(
                    200,
                    {
                        "users": [
                            {"id": "u_sync_1", "email": "s1@acme.edu", "type": 1, "status": "active", "first_name": "A", "last_name": "B"},
                            {"id": "u_sync_2", "email": "s2@acme.edu", "type": 2, "status": "active", "first_name": "C", "last_name": "D"},
                        ],
                        "next_page_token": "",
                    },
                )

        async def _tok():
            return "tok"

        with (
            patch.object(meeting_service, "get_effective_settings", return_value=eff),
            patch.object(meeting_service, "_get_zoom_access_token", side_effect=_tok),
            patch.object(meeting_service.httpx, "AsyncClient", _FakeClient),
        ):
            acq = asyncio.run(meeting_service.acquire_or_provision_zoom_host(db, session_id="sess_cust"))
            self.assertEqual(acq["id"], "cust_1")
            self.assertNotIn("password", seen_posts[0]["user_info"])
            self.assertEqual(seen_posts[0]["action"], "custCreate")

        app_main.app.dependency_overrides[require_super_admin] = lambda: {"username": "sa", "role": "super_admin"}
        try:
            with (
                patch.object(app_main, "ensure_indexes", return_value=None),
                patch.object(super_admin_routes, "get_db", return_value=db),
                patch.object(meeting_service, "get_effective_settings", return_value=eff),
                patch.object(meeting_service, "_get_zoom_access_token", side_effect=_tok),
                patch.object(meeting_service.httpx, "AsyncClient", _FakeClient),
            ):
                with TestClient(app_main.app) as client:
                    sync_res = client.post("/api/super-admin/zoom/sync-hosts")
                    self.assertEqual(sync_res.status_code, 200)
                    self.assertEqual(sync_res.json()["synced"], 2)

                    list_res = client.get("/api/super-admin/zoom/hosts")
                    self.assertEqual(list_res.status_code, 200)
                    self.assertEqual(list_res.json()["total"], 3)
                    self.assertEqual(list_res.json()["in_use"], 1)
                    self.assertEqual(list_res.json()["free"], 2)
        finally:
            app_main.app.dependency_overrides.pop(require_super_admin, None)

    def test_meeting_creation_duration_38_and_37m_guard_ends_zoom_meeting(self) -> None:
        db = _FakeDB()
        db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme", "is_active": True})
        db.users.insert_one({
            "tenant_id": "acme",
            "username": "cand1",
            "name": "Cand One",
            "role": "student",
            "face_registered": True,
            "attempts_taken": 0,
            "max_attempts": 3,
        })
        now = datetime.now(timezone.utc)
        sched = {
            "can_take_exam": True,
            "schedule": {
                "conferencing_provider": "zoom",
                "auto_create_room": True,
                "start_time": (now - timedelta(minutes=2)).isoformat(),
                "end_time": (now + timedelta(minutes=55)).isoformat(),
            },
        }
        db.zoom_hosts.insert_one({
            "zoom_user_id": "z_u1",
            "email": "host1@acme.edu",
            "user_type": 1,
            "is_active": True,
            "is_in_use": False,
            "locked_at": None,
            "daily_meetings_created": 4,
            "daily_reset_at": now + timedelta(hours=10),
        })

        created_payloads = []
        ended_meetings = []
        notices_sent = []
        stop_calls = []
        eval_calls = []

        class _ZoomApiClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                created_payloads.append((url, json))
                return type(
                    "R",
                    (),
                    {
                        "status_code": 201,
                        "content": b"x",
                        "text": "ok",
                        "json": staticmethod(
                            lambda: {
                                "id": 9900112233,
                                "password": "pw1",
                                "join_url": "https://zoom.us/j/9900112233?pwd=pw1",
                                "start_url": "https://zoom.us/s/9900112233?zak=z1",
                            }
                        ),
                    },
                )()

            async def put(self, url, headers=None, json=None):
                ended_meetings.append((url, json))
                return type("R", (), {"status_code": 204, "content": b"", "text": ""})()

        async def _tok():
            return "tok"

        async def _fake_launch(payload):
            return {"dispatched": True, "session_id": payload["session_id"]}

        async def _fake_chat(tid, uname, msg):
            notices_sent.append((tid, uname, msg))
            return {"sent": True}

        async def _fake_stop(tid, uname):
            stop_calls.append((tid, uname))
            return True

        async def _fake_eval(tid, uname, sid):
            eval_calls.append((tid, uname, sid))

        eff = {
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "sec1",
            "zoom_bot_join_as_host": False,
            "zoom_max_concurrent_per_host": 1,
            "bot_max_concurrent": 5,
            "zoom_host_email_domain": "acme.edu",
            "proxy_enabled": True,
            "proxy_gateway_url": "http://proxy.local:22225",
            "proxy_username": "puser",
            "proxy_password": "ppass",
            "proxy_session_ttl_minutes": 45,
        }

        async def _run():
            with (
                patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
                patch.object(meeting_routes, "get_effective_settings", return_value=eff),
                patch.object(meeting_service, "get_effective_settings", return_value=eff),
                patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Q1"}]}),
                patch.object(meeting_routes, "is_zoom_oauth_configured", return_value=True),
                patch.object(meeting_service, "is_zoom_oauth_configured", return_value=True),
                patch.object(meeting_service, "_get_zoom_access_token", side_effect=_tok),
                patch.object(meeting_service.httpx, "AsyncClient", _ZoomApiClient),
                patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
                patch.object(meeting_service, "send_bot_chat_notice", side_effect=_fake_chat),
                patch.object(meeting_service, "stop_bot_worker_session", side_effect=_fake_stop),
                patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
                patch.object(exam_session_service, "resolve_student_timetable", return_value=sched),
                patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
                patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
            ):
                # Cancel real long-duration timer spawned inside prepare_and_dispatch, then run accelerated guard!
                res = await meeting_routes.prepare_and_dispatch_meeting(
                    db=db,
                    tenant_id="acme",
                    username="cand1",
                    student_doc=db.users.find_one({"tenant_id": "acme", "username": "cand1"}),
                    effective={"max_attempts": 3, "question_timer_sec": 300},
                    sched_info=sched,
                )
                sid = res["session_id"]
                meeting_service.cancel_zoom_duration_guard(sid)

                # Verify meeting payload duration=38 and host daily count incremented from 4 -> 5
                self.assertEqual(created_payloads[0][1]["duration"], 38)
                self.assertFalse(created_payloads[0][1]["settings"]["mute_upon_entry"])
                self.assertTrue(db.zoom_hosts.find_one({"zoom_user_id": "z_u1"})["is_in_use"])
                self.assertEqual(db.zoom_hosts.find_one({"zoom_user_id": "z_u1"})["daily_meetings_created"], 5)

                # Add a submission row so eval triggers at 37m hard-end
                db.submissions.insert_one({"tenant_id": "acme", "username": "cand1", "session_id": sid, "question_id": 1, "answer": "My answer"})

                task = meeting_service.schedule_zoom_duration_guard(
                    db=db,
                    tenant_id="acme",
                    username="cand1",
                    session_id=sid,
                    meeting_id="9900112233",
                    host_user_id="z_u1",
                    warn_seconds=0.05,
                    hard_end_seconds=0.15,
                    on_finalize_eval=_fake_eval,
                )
                await task
                return sid

        sid = asyncio.run(_run())
        self.assertGreaterEqual(len(notices_sent), 2)
        self.assertTrue(any("3 minutes remaining" in m for _, _, m in notices_sent))
        self.assertEqual(stop_calls, [("acme", "cand1")])
        self.assertEqual(eval_calls, [("acme", "cand1", sid)])
        self.assertEqual(len(ended_meetings), 1)
        self.assertIn("/meetings/9900112233/status", ended_meetings[0][0])
        self.assertEqual(ended_meetings[0][1], {"action": "end"})
        self.assertFalse(db.zoom_hosts.find_one({"zoom_user_id": "z_u1"})["is_in_use"])


if __name__ == "__main__":
    unittest.main()
