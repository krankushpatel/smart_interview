"""Automated tests for Super Admin Overview, Demo Replies, Organization Edit & Deactivation."""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.auth import dependencies as auth_deps
from app.auth import routes as auth_routes
from app.auth.password import hash_password
from app.meetings import routes as meeting_routes
from app.services import exam_session_service, platform_settings
from app.student import routes as student_routes
from app.super_admin import routes as super_admin_routes


def _matches(doc: Dict[str, Any], filt: Dict[str, Any]) -> bool:
    for k, cond in (filt or {}).items():
        val = doc.get(k)
        if isinstance(cond, dict):
            if "$ne" in cond and val == cond["$ne"]:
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
    if "$unset" in upd:
        for k in upd["$unset"].keys():
            doc.pop(k, None)
    if "$inc" in upd:
        for k, delta in upd["$inc"].items():
            doc[k] = (doc.get(k) or 0) + delta


class _FakeRes:
    def __init__(self, matched_count: int = 0) -> None:
        self.matched_count = matched_count


class _FakeCursor:
    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key: str, direction: int = 1) -> "_FakeCursor":
        def _sort_key(d: Dict[str, Any]) -> str:
            val = d.get(key)
            if isinstance(val, datetime):
                return val.isoformat()
            return str(val or "")

        self._docs.sort(key=_sort_key, reverse=(direction < 0))
        return self

    def __iter__(self):
        return iter(self._docs)


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: List[Dict[str, Any]] = []

    def insert_one(self, doc: Dict[str, Any]) -> None:
        stored = copy.deepcopy(doc)
        if "_id" not in stored:
            stored["_id"] = ObjectId()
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
            new_doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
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
        for idx, d in enumerate(self.docs):
            if _matches(d, filt):
                self.docs.pop(idx)
                return _FakeRes(1)
        return _FakeRes(0)


class _FakeDB:
    def __init__(self) -> None:
        self.users = _FakeCollection()
        self.tenants = _FakeCollection()
        self.demo_requests = _FakeCollection()
        self.sessions = _FakeCollection()
        self.login_attempts = _FakeCollection()
        self.live_exams = _FakeCollection()
        self.exam_sessions = _FakeCollection()
        self.session_logs = _FakeCollection()
        self.platform_settings = _FakeCollection()
        self.tenant_settings = _FakeCollection()
        self.timetables = _FakeCollection()
        self.batches = _FakeCollection()
        self.questions = _FakeCollection()
        self.categories = _FakeCollection()
        self.classes = _FakeCollection()
        self.submissions = _FakeCollection()
        self.evaluations = _FakeCollection()


class TestSuperAdminPortal(unittest.TestCase):
    def setUp(self) -> None:
        self.db = _FakeDB()
        self.db.users.insert_one(
            {
                "tenant_id": "default",
                "username": "superadmin",
                "name": "Platform Owner",
                "email": "owner@example.com",
                "role": "super_admin",
                "password_hash": hash_password("superpass123"),
                "is_active": True,
            }
        )
        self.app = FastAPI()
        self.app.include_router(auth_routes.router, prefix="/auth")
        self.app.include_router(super_admin_routes.router, prefix="/api/super-admin")
        self.app.include_router(student_routes.router, prefix="/student")
        self.app.include_router(meeting_routes.router, prefix="/meetings")
        self.client = TestClient(self.app)

    def _patch_dbs(self):
        return (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
            patch.object(student_routes, "get_db", return_value=self.db),
            patch.object(meeting_routes, "get_db", return_value=self.db),
            patch.object(platform_settings, "get_db", return_value=self.db),
        )

    def _login(self, username: str, password: str, tenant_id: str = "default"):
        return self.client.post(
            "/auth/login",
            json={"username": username, "password": password, "tenant_id": tenant_id},
            headers={"user-agent": "test-agent"},
        )

    def test_bots_summary_active_vs_allotted_excludes_inactive_orgs(self) -> None:
        self.db.tenants.insert_one(
            {
                "tenant_id": "acme",
                "org_name": "Acme",
                "org_type": "company",
                "max_concurrent_bots": 8,
                "is_active": True,
                "created_at": datetime.now(timezone.utc),
            }
        )
        self.db.tenants.insert_one(
            {
                "tenant_id": "beta",
                "org_name": "Beta",
                "org_type": "college",
                "max_concurrent_bots": 12,
                "is_active": False,
                "created_at": datetime.now(timezone.utc),
            }
        )
        self.db.live_exams.insert_one(
            {"tenant_id": "acme", "username": "stu1", "is_live": True, "mode": "zoom"}
        )
        self.db.live_exams.insert_one(
            {"tenant_id": "acme", "username": "stu2", "is_live": True, "mode": "web_portal"}
        )

        with (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
            patch.object(platform_settings, "get_db", return_value=self.db),
        ):
            tok = self._login("superadmin", "superpass123").json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}", "user-agent": "test-agent"}

            class _MockResp:
                status_code = 200

                def json(self) -> Dict[str, Any]:
                    return {"active_sessions": 3, "max_concurrent": 10}

            with patch.object(super_admin_routes.httpx, "AsyncClient") as mock_client:
                mock_client.return_value.__aenter__.return_value.get = AsyncMock(return_value=_MockResp())
                res = self.client.get("/api/super-admin/bots/summary", headers=hdr)
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertEqual(data["active_bots"], 3)
            self.assertEqual(data["total_allotted_bots"], 8)
            self.assertEqual(data["active_organizations"], 1)
            self.assertTrue(data["worker_online"])

            with patch.object(super_admin_routes.httpx, "AsyncClient") as mock_client:
                mock_client.return_value.__aenter__.return_value.get = AsyncMock(side_effect=RuntimeError("offline"))
                fallback = self.client.get("/api/super-admin/bots/summary", headers=hdr)
            self.assertEqual(fallback.status_code, 200)
            fb_data = fallback.json()
            self.assertFalse(fb_data["worker_online"])
            self.assertEqual(fb_data["active_bots"], 1)
            self.assertEqual(fb_data["total_allotted_bots"], 8)

    def test_demo_request_rejected_and_email_reply_history(self) -> None:
        oid = ObjectId()
        self.db.demo_requests.insert_one(
            {
                "_id": oid,
                "name": "Ravi Kumar",
                "email": "ravi@acme.com",
                "description": "Need 50 interviews per month.",
                "status": "pending",
                "created_at": datetime.now(timezone.utc),
            }
        )

        with (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
            patch.object(platform_settings, "get_db", return_value=self.db),
        ):
            tok = self._login("superadmin", "superpass123").json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}", "user-agent": "test-agent"}

            rej = self.client.patch(f"/api/super-admin/demo-requests/{oid}", json={"status": "rejected"}, headers=hdr)
            self.assertEqual(rej.status_code, 200)
            self.assertEqual(rej.json()["status"], "rejected")

            with patch.object(super_admin_routes, "is_smtp_configured", return_value=False):
                no_smtp = self.client.post(
                    f"/api/super-admin/demo-requests/{oid}/reply",
                    json={"subject": "Account Ready", "message": "Hello sir, created.", "mark_contacted": True},
                    headers=hdr,
                )
            self.assertEqual(no_smtp.status_code, 400)

            send_mock = AsyncMock(return_value=True)
            with (
                patch.object(super_admin_routes, "is_smtp_configured", return_value=True),
                patch.object(super_admin_routes, "send_email_async", send_mock),
            ):
                rep1 = self.client.post(
                    f"/api/super-admin/demo-requests/{oid}/reply",
                    json={
                        "subject": "Your Login Credentials",
                        "message": "Hello sir, this is your email ID created.",
                        "mark_contacted": True,
                    },
                    headers=hdr,
                )
                self.assertEqual(rep1.status_code, 200)
                self.assertEqual(rep1.json()["status"], "contacted")
                self.assertEqual(len(rep1.json()["replies"]), 1)

                conv_patch = self.client.patch(f"/api/super-admin/demo-requests/{oid}", json={"status": "converted"}, headers=hdr)
                self.assertEqual(conv_patch.status_code, 200)
                self.assertEqual(conv_patch.json()["status"], "contacted")
                arch_patch = self.client.patch(f"/api/super-admin/demo-requests/{oid}", json={"status": "archived"}, headers=hdr)
                self.assertEqual(arch_patch.status_code, 200)
                self.assertEqual(arch_patch.json()["status"], "archived")
                rep2 = self.client.post(
                    f"/api/super-admin/demo-requests/{oid}/reply",
                    json={"subject": "Follow-up", "message": "Sharing onboarding steps.", "mark_contacted": True},
                    headers=hdr,
                )
                self.assertEqual(rep2.status_code, 200)
                self.assertEqual(rep2.json()["status"], "contacted")
                self.assertEqual(len(rep2.json()["replies"]), 2)

            self.assertEqual(send_mock.await_count, 2)
            listed = self.client.get("/api/super-admin/demo-requests", headers=hdr).json()["requests"]
            self.assertEqual(len(listed[0]["replies"]), 2)

    def test_edit_tenant_and_inactive_organization_blocks_all_functionality(self) -> None:
        with (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
            patch.object(student_routes, "get_db", return_value=self.db),
            patch.object(meeting_routes, "get_db", return_value=self.db),
            patch.object(platform_settings, "get_db", return_value=self.db),
        ):
            sa_tok = self._login("superadmin", "superpass123").json()["access_token"]
            sa_hdr = {"Authorization": f"Bearer {sa_tok}", "user-agent": "test-agent"}

            create_res = self.client.post(
                "/api/super-admin/tenants",
                json={
                    "tenant_id": "acme",
                    "org_name": "Acme Corp",
                    "org_type": "company",
                    "admin_username": "acme_admin",
                    "admin_name": "Acme HR",
                    "admin_email": "hr@acme.com",
                    "admin_password": "password1",
                    "max_concurrent_bots": 4,
                },
                headers=sa_hdr,
            )
            self.assertEqual(create_res.status_code, 201)

            self.db.users.insert_one(
                {
                    "tenant_id": "acme",
                    "username": "stu1",
                    "name": "Student One",
                    "email": "stu1@acme.com",
                    "role": "student",
                    "password_hash": hash_password("student123"),
                    "is_active": True,
                    "face_registered": True,
                    "attempts_taken": 0,
                    "max_attempts": 3,
                }
            )
            self.db.live_exams.insert_one(
                {
                    "tenant_id": "acme",
                    "username": "stu1",
                    "session_id": "sess_live_1",
                    "is_live": True,
                    "mode": "zoom",
                }
            )
            self.db.exam_sessions.insert_one(
                {
                    "tenant_id": "acme",
                    "username": "stu1",
                    "session_id": "sess_live_1",
                    "status": "started",
                }
            )

            admin_login = self._login("acme_admin", "password1", tenant_id="acme")
            self.assertEqual(admin_login.status_code, 200)
            stu_login = self._login("stu1", "student123", tenant_id="acme")
            self.assertEqual(stu_login.status_code, 200)
            stu_hdr = {"Authorization": f"Bearer {stu_login.json()['access_token']}", "user-agent": "test-agent"}

            edit_res = self.client.patch(
                "/api/super-admin/tenants/acme",
                json={
                    "org_name": "Acme Industries",
                    "org_type": "institute",
                    "max_concurrent_bots": 10,
                    "admin_name": "HR Director",
                    "admin_email": "director@acme.com",
                },
                headers=sa_hdr,
            )
            self.assertEqual(edit_res.status_code, 200)
            self.assertEqual(edit_res.json()["tenant"]["org_name"], "Acme Industries")
            self.assertEqual(edit_res.json()["tenant"]["max_concurrent_bots"], 10)
            self.assertEqual(edit_res.json()["tenant"]["admin_name"], "HR Director")

            stop_mock = AsyncMock(return_value=True)
            with patch.object(super_admin_routes, "stop_bot_worker_session", stop_mock):
                deact = self.client.patch(
                    "/api/super-admin/tenants/acme",
                    json={"is_active": False},
                    headers=sa_hdr,
                )
            self.assertEqual(deact.status_code, 200)
            self.assertFalse(deact.json()["tenant"]["is_active"])
            stop_mock.assert_awaited_once_with("acme", "stu1")

            # Existing sessions are invalidated and tokens rejected immediately
            self.assertEqual(self.client.get("/student/me", headers=stu_hdr).status_code, 401)
            self.assertEqual(self.client.get("/auth/me", headers={"Authorization": f"Bearer {admin_login.json()['access_token']}", "user-agent": "test-agent"}).status_code, 401)

            # Logins are blocked for both admin and student, while Super Admin still works
            self.assertEqual(self._login("acme_admin", "password1", tenant_id="acme").status_code, 403)
            self.assertEqual(self._login("stu1", "student123", tenant_id="acme").status_code, 403)
            self.assertEqual(self._login("superadmin", "superpass123").status_code, 200)

            # Meeting launch, face register page, and exam start are blocked
            launch_res = self.client.get("/meetings/launch?tenant_id=acme&username=stu1")
            self.assertEqual(launch_res.status_code, 403)
            self.assertIn("Organization Inactive", launch_res.text)

            face_res = self.client.get("/meetings/face-register-page?tenant_id=acme&username=stu1")
            self.assertEqual(face_res.status_code, 403)

            with self.assertRaises(Exception):
                exam_session_service.start_exam_session(self.db, "acme", "stu1", 5)

            # Live exam was stopped on deactivation
            live_after = self.db.live_exams.find_one({"tenant_id": "acme", "username": "stu1"})
            self.assertFalse(live_after["is_live"])

            # Reactivating restores access
            react = self.client.patch(
                "/api/super-admin/tenants/acme",
                json={"is_active": True, "admin_password": "newpassword2"},
                headers=sa_hdr,
            )
            self.assertEqual(react.status_code, 200)
            self.assertTrue(react.json()["tenant"]["is_active"])
            self.assertEqual(self._login("acme_admin", "password1", tenant_id="acme").status_code, 401)
            self.assertEqual(self._login("acme_admin", "newpassword2", tenant_id="acme").status_code, 200)
            self.assertEqual(self._login("stu1", "student123", tenant_id="acme").status_code, 200)

    def test_google_meet_and_teams_connection_test_endpoints(self) -> None:
        with (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_effective_settings", return_value={
                "google_meet_client_secret": "saved-gm-sec",
                "google_meet_refresh_token": "saved-gm-ref",
                "teams_client_secret": "saved-teams-sec",
                "teams_organizer_user_id": "interviews@acme.com",
            }),
            patch.object(super_admin_routes, "exchange_google_meet_access_token", AsyncMock(return_value=("gm-tok", 3600))) as mock_gm,
            patch.object(super_admin_routes, "exchange_teams_access_token", AsyncMock(return_value=("tm-tok", 3600))) as mock_tm,
        ):
            sa_tok = self._login("superadmin", "superpass123").json()["access_token"]
            sa_hdr = {"Authorization": f"Bearer {sa_tok}", "user-agent": "test-agent"}

            r_gm = self.client.post(
                "/api/super-admin/google-meet/test",
                json={"google_meet_client_id": "gm-client-id", "google_meet_client_secret": "", "google_meet_refresh_token": ""},
                headers=sa_hdr,
            )
            self.assertEqual(r_gm.status_code, 200)
            self.assertTrue(r_gm.json()["success"])
            mock_gm.assert_awaited_once_with("gm-client-id", "saved-gm-sec", "saved-gm-ref")

            r_tm = self.client.post(
                "/api/super-admin/teams/test",
                json={"teams_tenant_id": "t-id", "teams_client_id": "c-id", "teams_client_secret": "", "teams_organizer_user_id": ""},
                headers=sa_hdr,
            )
            self.assertEqual(r_tm.status_code, 200)
            self.assertTrue(r_tm.json()["success"])
            mock_tm.assert_awaited_once_with("t-id", "c-id", "saved-teams-sec")

    def test_google_meet_bot_session_upload_masking_test_delete_and_zoom_isolation(self) -> None:
        import asyncio as _asyncio
        future_exp = int(datetime.now(timezone.utc).timestamp()) + 86400 * 30
        expired_exp = int(datetime.now(timezone.utc).timestamp()) - 3600

        def _make_state(sid_val: str, *, exp: int = future_exp, domain: str = ".google.com") -> str:
            import json as _json
            return _json.dumps({
                "cookies": [
                    {"name": "SID", "value": sid_val, "domain": domain, "path": "/", "expires": exp},
                    {"name": "OTZ", "value": "otz_val", "domain": "meet.google.com", "path": "/", "expires": exp},
                ],
                "origins": [],
            })

        with (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
            patch.object(platform_settings, "get_db", return_value=self.db),
            patch.object(
                super_admin_routes,
                "test_google_meet_bot_session_via_worker",
                AsyncMock(side_effect=[
                    {"signed_in": True, "account": "bot1@example.com", "message": "Signed in! Active Google Meet session (bot1@example.com)."},
                    {"signed_in": False, "message": "Session expired or invalid: Google redirected to Sign-In."},
                ]),
            ),
        ):
            sa_tok = self._login("superadmin", "superpass123").json()["access_token"]
            sa_hdr = {"Authorization": f"Bearer {sa_tok}", "user-agent": "test-agent"}

            # Rejects non-JSON extension, non-Google cookies, and expired auth cookies
            bad_ext = self.client.post(
                "/api/super-admin/google-meet/bot-sessions",
                files={"file": ("bad.txt", b"{}", "text/plain")},
                headers=sa_hdr,
            )
            self.assertEqual(bad_ext.status_code, 400)

            bad_dom = self.client.post(
                "/api/super-admin/google-meet/bot-sessions",
                files={"file": ("other.json", _make_state("tok", domain=".example.com").encode(), "application/json")},
                headers=sa_hdr,
            )
            self.assertEqual(bad_dom.status_code, 400)

            bad_exp = self.client.post(
                "/api/super-admin/google-meet/bot-sessions",
                files={"file": ("expired.json", _make_state("tok", exp=expired_exp).encode(), "application/json")},
                headers=sa_hdr,
            )
            self.assertEqual(bad_exp.status_code, 400)

            # Upload 2 valid sessions (Bot Pool)
            up1 = self.client.post(
                "/api/super-admin/google-meet/bot-sessions",
                files={"file": ("bot1.json", _make_state("secret_sid_value_1").encode(), "application/json")},
                headers=sa_hdr,
            )
            self.assertEqual(up1.status_code, 200)
            up2 = self.client.post(
                "/api/super-admin/google-meet/bot-sessions",
                files={"file": ("bot2.json", _make_state("secret_sid_value_2").encode(), "application/json")},
                headers=sa_hdr,
            )
            self.assertEqual(up2.status_code, 200)
            self.assertEqual(len(up2.json()["sessions"]), 2)

            # GET /settings masks raw cookie values completely while exposing safe status metadata
            get_set = self.client.get("/api/super-admin/settings", headers=sa_hdr)
            self.assertEqual(get_set.status_code, 200)
            raw_text = get_set.text
            self.assertNotIn("secret_sid_value_1", raw_text)
            self.assertNotIn("secret_sid_value_2", raw_text)
            self.assertTrue(get_set.json()["secrets_status"]["google_meet_bot_session_configured"])
            self.assertEqual(get_set.json()["secrets_status"]["google_meet_bot_session_count"], 2)

            # Round-robin alternates cleanly between uploaded sessions
            p1 = platform_settings.pick_google_meet_storage_state(self.db)
            p2 = platform_settings.pick_google_meet_storage_state(self.db)
            assert p1 is not None and p2 is not None
            self.assertNotEqual(p1["cookies"][0]["value"], p2["cookies"][0]["value"])

            # Verify test endpoint active + expired
            t_ok = self.client.post("/api/super-admin/google-meet/bot-sessions/test", json={}, headers=sa_hdr)
            self.assertEqual(t_ok.status_code, 200)
            self.assertTrue(t_ok.json()["signed_in"])

            t_fail = self.client.post("/api/super-admin/google-meet/bot-sessions/test", json={}, headers=sa_hdr)
            self.assertEqual(t_fail.status_code, 400)

            # Verify prepare_and_dispatch_meeting passes storage_state ONLY for google_meet, NEVER for zoom
            self.db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme", "is_active": True})
            self.db.users.insert_one({
                "tenant_id": "acme",
                "username": "stu1",
                "name": "Stu One",
                "role": "student",
                "face_registered": True,
                "attempts_taken": 0,
            })
            dispatched: List[Dict[str, Any]] = []

            async def _fake_launch(payload: Dict[str, Any]) -> Dict[str, Any]:
                dispatched.append(copy.deepcopy(payload))
                return {"dispatched": True, "session_id": payload["session_id"]}

            with (
                patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom", "zoom_meeting_link": "https://zoom.us/j/9911223344", "google_meet_link": "https://meet.google.com/abc-defg-hij"}),
                patch.object(meeting_routes, "get_effective_settings", return_value={"zoom_bot_join_as_host": False, "bot_max_concurrent": 5}),
                patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Q1"}]}),
                patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
                patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
                patch.object(exam_session_service, "resolve_student_timetable", return_value={"can_take_exam": True, "schedule": {"conferencing_provider": "zoom"}}),
                patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
                patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
            ):
                stu_doc = self.db.users.find_one({"tenant_id": "acme", "username": "stu1"})
                assert stu_doc is not None

                async def _dispatch_both() -> None:
                    await meeting_routes.prepare_and_dispatch_meeting(
                        db=self.db,
                        tenant_id="acme",
                        username="stu1",
                        student_doc=stu_doc,
                        effective={"max_attempts": 3, "question_timer_sec": 300},
                        sched_info={"can_take_exam": True, "schedule": {"conferencing_provider": "zoom", "meeting_link": "https://zoom.us/j/9911223344"}},
                    )
                    self.db.live_exams.delete_one({"tenant_id": "acme", "username": "stu1"})
                    await meeting_routes.prepare_and_dispatch_meeting(
                        db=self.db,
                        tenant_id="acme",
                        username="stu1",
                        student_doc=stu_doc,
                        effective={"max_attempts": 3, "question_timer_sec": 300},
                        sched_info={"can_take_exam": True, "schedule": {"conferencing_provider": "google_meet", "meeting_link": "https://meet.google.com/abc-defg-hij"}},
                    )

                _asyncio.run(_dispatch_both())

            self.assertEqual(len(dispatched), 2)
            self.assertNotIn("storage_state", dispatched[0])
            self.assertIn("storage_state", dispatched[1])

            # Delete one session cleanly
            sid1 = up1.json()["session"]["id"]
            del_res = self.client.delete(f"/api/super-admin/google-meet/bot-sessions/{sid1}", headers=sa_hdr)
            self.assertEqual(del_res.status_code, 200)
            self.assertEqual(len(del_res.json()["sessions"]), 1)

    def test_super_admin_190307_global_access_and_reserved_tenant(self) -> None:
        self.db.users.update_one(
            {"tenant_id": "default", "username": "superadmin", "role": "super_admin"},
            {"$set": {"tenant_id": "190307"}},
        )
        self.db.tenants.insert_one(
            {
                "tenant_id": "acme",
                "org_name": "Acme Corp",
                "org_type": "company",
                "max_concurrent_bots": 5,
                "is_active": True,
                "created_at": datetime.now(timezone.utc),
            }
        )
        with (
            patch.object(auth_deps, "get_db", return_value=self.db),
            patch.object(auth_routes, "get_db", return_value=self.db),
            patch.object(super_admin_routes, "get_db", return_value=self.db),
        ):
            login_res = self._login("superadmin", "superpass123", tenant_id="190307")
            self.assertEqual(login_res.status_code, 200)
            body = login_res.json()
            self.assertEqual(body["role"], "super_admin")
            self.assertEqual(body["tenant_id"], "190307")
            hdr = {"Authorization": f"Bearer {body['access_token']}", "user-agent": "test-agent"}

            # Global access across all organizations preserved
            tenants_res = self.client.get("/api/super-admin/tenants", headers=hdr)
            self.assertEqual(tenants_res.status_code, 200)
            self.assertTrue(any(t["tenant_id"] == "acme" for t in tenants_res.json()["tenants"]))

            # Old default tenant no longer authenticates moved superadmin
            self.assertEqual(self._login("superadmin", "superpass123", tenant_id="default").status_code, 401)

            # Reserved ID 190307 cannot be created or edited as a regular company tenant
            create_reserved = self.client.post(
                "/api/super-admin/tenants",
                json={
                    "tenant_id": "190307",
                    "org_name": "Reserved Test",
                    "org_type": "company",
                    "admin_username": "adm",
                    "admin_name": "Admin",
                    "admin_email": "adm@example.com",
                    "admin_password": "password123",
                },
                headers=hdr,
            )
            self.assertEqual(create_reserved.status_code, 422)
            edit_reserved = self.client.patch(
                "/api/super-admin/tenants/190307",
                json={"org_name": "Nope"},
                headers=hdr,
            )
            self.assertEqual(edit_reserved.status_code, 400)

    def test_admin_dashboard_grade_breakdown_respects_thresholds_and_terminations(self) -> None:
        from app.admin import routes as admin_routes

        self.db.tenant_settings.insert_one(
            {"tenant_id": "acme", "pass_score_threshold": 50, "excellent_score_threshold": 80}
        )
        for idx in range(1, 6):
            self.db.users.insert_one({"tenant_id": "acme", "username": f"s{idx}", "role": "student"})

        # s1: Excellent (85 >= 80)
        self.db.exam_sessions.insert_one({"tenant_id": "acme", "username": "s1", "session_id": "s1_1", "status": "completed", "started_at": "2026-12-06T10:00:00Z"})
        self.db.evaluations.insert_one({"tenant_id": "acme", "username": "s1", "session_id": "s1_1", "status": "done", "final_result": {"adjusted_score": 85, "decision": "Selected", "grade": "Excellent"}})

        # s2: Pass (65 in 50..79)
        self.db.exam_sessions.insert_one({"tenant_id": "acme", "username": "s2", "session_id": "s2_1", "status": "completed", "started_at": "2026-12-06T10:00:00Z"})
        self.db.evaluations.insert_one({"tenant_id": "acme", "username": "s2", "session_id": "s2_1", "status": "done", "final_result": {"adjusted_score": 65, "decision": "Selected", "grade": "Good"}})

        # s3: Needs Review (score 40 < 50)
        self.db.exam_sessions.insert_one({"tenant_id": "acme", "username": "s3", "session_id": "s3_1", "status": "completed", "started_at": "2026-12-06T10:00:00Z"})
        self.db.evaluations.insert_one({"tenant_id": "acme", "username": "s3", "session_id": "s3_1", "status": "done", "final_result": {"adjusted_score": 40, "decision": "Rejected", "grade": "Fair"}})

        # s4: Terminated session takes latest status even if earlier session passed; s5 abandoned only -> excluded
        self.db.exam_sessions.insert_one({"tenant_id": "acme", "username": "s4", "session_id": "s4_1", "status": "completed", "started_at": "2026-12-05T10:00:00Z"})
        self.db.evaluations.insert_one({"tenant_id": "acme", "username": "s4", "session_id": "s4_1", "status": "done", "final_result": {"adjusted_score": 90, "decision": "Selected"}})
        self.db.exam_sessions.insert_one({"tenant_id": "acme", "username": "s4", "session_id": "s4_2", "status": "terminated", "started_at": "2026-12-06T10:00:00Z"})
        self.db.exam_sessions.insert_one({"tenant_id": "acme", "username": "s5", "session_id": "s5_1", "status": "abandoned", "started_at": "2026-12-06T10:00:00Z"})

        with patch.object(admin_routes, "get_db", return_value=self.db):
            res = admin_routes.dashboard_stats({"tenant_id": "acme", "role": "admin"})

        gb = res["grade_breakdown"]
        self.assertEqual(gb["excellent"], 1)
        self.assertEqual(gb["pass"], 1)
        self.assertEqual(gb["needs_review"], 1)
        self.assertEqual(gb["flagged_terminated"], 1)
        self.assertEqual(gb["total_graded"], 4)
        self.assertEqual(gb["pass_threshold"], 50)
        self.assertEqual(gb["excellent_threshold"], 80)

    def test_tenant_admin_head_photo_upload_replace_delete_and_admin_me(self) -> None:
        import tempfile
        from app.admin import routes as admin_routes

        self.db.tenants.insert_one(
            {
                "tenant_id": "acme",
                "org_name": "Acme Corp",
                "org_type": "company",
                "admin_username": "acme_adm",
                "admin_name": "Acme Head",
                "admin_email": "head@acme.com",
                "max_concurrent_bots": 5,
                "is_active": True,
                "created_at": datetime.now(timezone.utc),
            }
        )
        self.db.users.insert_one(
            {
                "tenant_id": "acme",
                "username": "acme_adm",
                "name": "Acme Head",
                "email": "head@acme.com",
                "role": "admin",
                "password_hash": hash_password("admPass123"),
                "is_active": True,
            }
        )

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 32

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            orig_uploads_dir = super_admin_routes.settings.uploads_dir
            try:
                object.__setattr__(super_admin_routes.settings, "uploads_dir", tmp_path)
                with (
                    patch.object(auth_deps, "get_db", return_value=self.db),
                    patch.object(auth_routes, "get_db", return_value=self.db),
                    patch.object(super_admin_routes, "get_db", return_value=self.db),
                    patch.object(admin_routes, "get_db", return_value=self.db),
                ):
                    sa_tok = self._login("superadmin", "superpass123").json()["access_token"]
                    sa_hdr = {"Authorization": f"Bearer {sa_tok}", "user-agent": "test-agent"}

                    # Invalid non-image rejected
                    bad = self.client.post(
                        "/api/super-admin/tenants/acme/admin-photo",
                        files={"file": ("evil.png", b"NOT_A_PNG", "image/png")},
                        headers=sa_hdr,
                    )
                    self.assertEqual(bad.status_code, 400)

                    # Reserved tenant rejected
                    resv = self.client.post(
                        "/api/super-admin/tenants/190307/admin-photo",
                        files={"file": ("head.png", png_bytes, "image/png")},
                        headers=sa_hdr,
                    )
                    self.assertEqual(resv.status_code, 400)

                    # Upload valid PNG
                    up1 = self.client.post(
                        "/api/super-admin/tenants/acme/admin-photo",
                        files={"file": ("head.png", png_bytes, "image/png")},
                        headers=sa_hdr,
                    )
                    self.assertEqual(up1.status_code, 200)
                    p1 = up1.json()["admin_photo_path"]
                    self.assertTrue(p1.startswith("/uploads/avatars/acme/head_"))
                    f1 = tmp_path / p1.removeprefix("/uploads/")
                    self.assertTrue(f1.exists())

                    # List tenants and /auth/login + /api/admin/me reflect the photo
                    tenants_res = self.client.get("/api/super-admin/tenants", headers=sa_hdr)
                    self.assertEqual(tenants_res.status_code, 200)
                    self.assertEqual(tenants_res.json()["tenants"][0]["admin_photo_path"], p1)

                    adm_login = self._login("acme_adm", "admPass123", tenant_id="acme").json()
                    self.assertEqual(adm_login["admin_photo_path"], p1)

                    adm_doc = self.db.users.find_one({"tenant_id": "acme", "username": "acme_adm"})
                    me_res = admin_routes.admin_profile(adm_doc)
                    self.assertEqual(me_res["admin"]["admin_photo_path"], p1)

                    # Replace with JPG -> old PNG deleted from disk
                    up2 = self.client.post(
                        "/api/super-admin/tenants/acme/admin-photo",
                        files={"file": ("head2.jpg", jpg_bytes, "image/jpeg")},
                        headers=sa_hdr,
                    )
                    self.assertEqual(up2.status_code, 200)
                    p2 = up2.json()["admin_photo_path"]
                    self.assertNotEqual(p1, p2)
                    self.assertFalse(f1.exists())
                    f2 = tmp_path / p2.removeprefix("/uploads/")
                    self.assertTrue(f2.exists())

                    # Delete photo -> cleared in DB & deleted from disk
                    del_res = self.client.delete("/api/super-admin/tenants/acme/admin-photo", headers=sa_hdr)
                    self.assertEqual(del_res.status_code, 200)
                    self.assertEqual(del_res.json()["admin_photo_path"], "")
                    self.assertFalse(f2.exists())
                    self.assertEqual(self._login("acme_adm", "admPass123", tenant_id="acme").json()["admin_photo_path"], "")
            finally:
                object.__setattr__(super_admin_routes.settings, "uploads_dir", orig_uploads_dir)


if __name__ == "__main__":
    unittest.main()
