"""Phase 1 tests: Official Zoom Meeting SDK (General App) auth, ZAK, runner page, and dispatch."""
from __future__ import annotations

import asyncio
import copy
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from jose import jwt

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import main as app_main
from app.meetings import routes as meeting_routes
from app.services import exam_session_service, meeting_service, platform_settings, zoom_sdk_runner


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
                return
        if upsert:
            base = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            for k, v in (upd.get("$set") or {}).items():
                base[k] = copy.deepcopy(v)
            self.rows.append(base)

    def delete_one(self, filt):
        for i, doc in enumerate(self.rows):
            if self._matches(doc, filt):
                self.rows.pop(i)
                return

    def find_one_and_update(self, filt, upd, return_document=None, projection=None):
        for doc in self.rows:
            if self._matches(doc, filt):
                for k, v in (upd.get("$set") or {}).items():
                    doc[k] = copy.deepcopy(v)
                for k, v in (upd.get("$inc") or {}).items():
                    doc[k] = (doc.get(k) or 0) + v
                return copy.deepcopy(doc)
        return None

    def update_many(self, filt, upd):
        for doc in self.rows:
            if self._matches(doc, filt):
                for k, v in (upd.get("$set") or {}).items():
                    doc[k] = copy.deepcopy(v)


class _FakeDB:
    def __init__(self):
        self._cols = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in self._cols:
            self._cols[name] = _SimpleCol()
        return self._cols[name]


class TestPhase1ZoomMeetingSDK(unittest.TestCase):
    def test_platform_settings_general_app_sdk_fields_and_masking(self) -> None:
        raw = {
            "zoom_account_id": "acc-1",
            "zoom_client_id": "s2s-cid",
            "zoom_client_secret": "s2s-sec",
            "zoom_meeting_sdk_client_id": "msdk-general-id",
            "zoom_meeting_sdk_client_secret": "msdk-general-secret-999",
        }
        self.assertIn("zoom_meeting_sdk_client_secret", platform_settings.SECRET_SETTINGS_KEYS)
        self.assertEqual(
            platform_settings.API_KEY_ENV_MAP.get("zoom_meeting_sdk_client_id"),
            "ZOOM_MEETING_SDK_CLIENT_ID",
        )
        self.assertEqual(
            platform_settings.API_KEY_ENV_MAP.get("zoom_meeting_sdk_client_secret"),
            "ZOOM_MEETING_SDK_CLIENT_SECRET",
        )

        with patch.object(platform_settings, "get_effective_settings", return_value=raw):
            status = platform_settings.build_secrets_status(raw)
            masked = platform_settings.mask_platform_settings(raw)

        self.assertTrue(status["zoom_meeting_sdk_configured"])
        self.assertTrue(status["zoom_meeting_sdk_client_secret"])
        self.assertEqual(masked["zoom_meeting_sdk_client_id"], "msdk-general-id")
        self.assertEqual(masked["zoom_meeting_sdk_client_secret"], "")

    def test_generate_meeting_sdk_signature_prefers_general_app_keys(self) -> None:
        eff = {
            "zoom_client_id": "s2s-only-cid",
            "zoom_client_secret": "s2s-only-secret",
            "zoom_meeting_sdk_client_id": "general-app-sdk-id",
            "zoom_meeting_sdk_client_secret": "general-app-sdk-secret",
        }
        with patch.object(meeting_service, "get_effective_settings", return_value=eff):
            self.assertTrue(meeting_service.is_zoom_meeting_sdk_configured())
            sig = meeting_service.generate_meeting_sdk_signature(
                meeting_number="872-2643-2420",
                role=0,
                duration_seconds=300,
            )

        self.assertTrue(sig["using_general_app"])
        self.assertEqual(sig["sdk_key"], "general-app-sdk-id")
        self.assertEqual(sig["meeting_number"], "87226432420")
        claims = jwt.decode(sig["signature"], "general-app-sdk-secret", algorithms=["HS256"])
        self.assertEqual(claims["appKey"], "general-app-sdk-id")
        self.assertEqual(claims["sdkKey"], "general-app-sdk-id")
        self.assertEqual(claims["mn"], "87226432420")
        self.assertEqual(claims["role"], 0)
        self.assertGreaterEqual(int(claims["exp"]) - int(claims["iat"]), 1800)

    def test_parse_zoom_meeting_credentials(self) -> None:
        mn, pwd = meeting_service.parse_zoom_meeting_credentials(
            "https://us05web.zoom.us/j/87226432420?pwd=TestPass123&uname=Bot"
        )
        self.assertEqual(mn, "87226432420")
        self.assertEqual(pwd, "TestPass123")

        mn2, pwd2 = meeting_service.parse_zoom_meeting_credentials(
            "https://app.zoom.us/wc/9988776655/join?pwd=xyz",
            fallback_meeting_id="998-877-6655",
        )
        self.assertEqual(mn2, "9988776655")
        self.assertEqual(pwd2, "xyz")

    def test_get_zoom_user_zak_fetches_via_s2s_oauth(self) -> None:
        called = {}

        class _FakeResp:
            status_code = 200
            content = b'{"token":"zak_abc_123"}'

            def json(self):
                return {"token": "zak_abc_123"}

        class _FakeHttpClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, params=None, headers=None):
                called["url"] = url
                called["params"] = params
                called["headers"] = headers
                return _FakeResp()

        async def _fake_tok():
            return "s2s-access-token"

        with (
            patch.object(meeting_service, "is_zoom_oauth_configured", return_value=True),
            patch.object(meeting_service, "_get_zoom_access_token", side_effect=_fake_tok),
            patch.object(meeting_service.httpx, "AsyncClient", _FakeHttpClient),
        ):
            zak = asyncio.run(meeting_service.get_zoom_user_zak("host@example.com"))

        self.assertEqual(zak, "zak_abc_123")
        self.assertIn("/users/host%40example.com/token", called["url"])
        self.assertEqual(called["params"], {"type": "zak"})
        self.assertEqual(called["headers"], {"Authorization": "Bearer s2s-access-token"})

    def test_zoom_sdk_bot_endpoint_token_security_and_html_render(self) -> None:
        db = _FakeDB()
        db.live_exams.insert_one({
            "tenant_id": "acme",
            "username": "stu1",
            "session_id": "sess-zoom-1",
            "meeting_url": "https://zoom.us/j/87226432420?pwd=pass99",
            "meeting_id": "87226432420",
        })
        eff = {
            "bot_name": "Interviewer</script><script>alert(1)</script>",
            "zoom_bot_join_as_host": False,
            "zoom_meeting_sdk_client_id": "general-cid",
            "zoom_meeting_sdk_client_secret": "general-secret",
        }
        good_tok = meeting_service.sign_zoom_sdk_bot_token("acme", "stu1", "sess-zoom-1")
        with (
            patch.object(app_main, "ensure_indexes", return_value=None),
            patch.object(meeting_routes, "get_db", return_value=db),
            patch.object(meeting_routes, "get_effective_settings", return_value=eff),
            patch.object(meeting_service, "get_effective_settings", return_value=eff),
        ):
            with TestClient(app_main.app) as client:
                bad_res = client.get(
                    "/meetings/zoom-sdk-bot",
                    params={
                        "tenant_id": "acme",
                        "username": "stu1",
                        "session_id": "sess-zoom-1",
                        "token": "invalid.token",
                    },
                )
                self.assertEqual(bad_res.status_code, 403)

                miss_tok = meeting_service.sign_zoom_sdk_bot_token("acme", "stu1", "sess-missing")
                miss_res = client.get(
                    "/meetings/zoom-sdk-bot",
                    params={
                        "tenant_id": "acme",
                        "username": "stu1",
                        "session_id": "sess-missing",
                        "token": miss_tok,
                    },
                )
                self.assertEqual(miss_res.status_code, 404)

                ok_res = client.get(
                    "/meetings/zoom-sdk-bot",
                    params={
                        "tenant_id": "acme",
                        "username": "stu1",
                        "session_id": "sess-zoom-1",
                        "token": good_tok,
                    },
                )
                self.assertEqual(ok_res.status_code, 200)
                body = ok_res.text
                self.assertIn("window.__AI_ZOOM_SDK_BRIDGE__", body)
                self.assertIn("ZoomMtg.init(", body)
                self.assertNotIn("<script>alert(1)</script>", body)

                m = re.search(
                    r'<script id="zoom-sdk-bot-config" type="application/json">(.*?)</script>',
                    body,
                    re.DOTALL,
                )
                self.assertIsNotNone(m)
                assert m is not None
                cfg = json.loads(m.group(1))
                self.assertEqual(cfg["meetingNumber"], "87226432420")
                self.assertEqual(cfg["passWord"], "pass99")
                self.assertEqual(cfg["sdkKey"], "general-cid")
                self.assertEqual(cfg["role"], 0)
                self.assertEqual(cfg["zak"], "")
                if zoom_sdk_runner.resolve_zoom_sdk_dist_dir() is not None:
                    self.assertTrue(cfg["useLocalLib"])
                    js_res = client.get("/zoom-sdk-lib/zoom-meeting-6.10.5.min.js")
                    css_res = client.get("/zoom-sdk-lib/ui/zoom-meetingsdk.css")
                    react_res = client.get("/zoom-sdk-lib/lib/vendor/react.min.js")
                    self.assertEqual(js_res.status_code, 200)
                    self.assertEqual(css_res.status_code, 200)
                    self.assertEqual(react_res.status_code, 200)

    def test_prepare_and_dispatch_meeting_emits_sdk_bot_url_when_configured(self) -> None:
        db = _FakeDB()
        db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme", "is_active": True})
        stu_doc = {
            "tenant_id": "acme",
            "username": "stu1",
            "name": "Student One",
            "role": "student",
            "face_registered": True,
            "attempts_taken": 0,
        }
        db.users.insert_one(stu_doc)
        dispatched = []

        async def _fake_launch(payload):
            dispatched.append(copy.deepcopy(payload))
            return {"dispatched": True, "session_id": payload["session_id"]}

        common_patches = [
            patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom", "zoom_meeting_link": "https://zoom.us/j/87226432420?pwd=abc"}),
            patch.object(meeting_routes, "get_effective_settings", return_value={"zoom_bot_join_as_host": False, "bot_max_concurrent": 5}),
            patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Q1"}]}),
            patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
            patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
            patch.object(exam_session_service, "resolve_student_timetable", return_value={"can_take_exam": True, "schedule": {"conferencing_provider": "zoom"}}),
            patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
            patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
        ]

        async def _run_case(sdk_enabled: bool):
            with (
                common_patches[0],
                common_patches[1],
                common_patches[2],
                common_patches[3],
                common_patches[4],
                common_patches[5],
                common_patches[6],
                common_patches[7],
                patch.object(meeting_routes, "is_zoom_meeting_sdk_configured", return_value=sdk_enabled),
            ):
                db.live_exams.delete_one({"tenant_id": "acme", "username": "stu1"})
                await meeting_routes.prepare_and_dispatch_meeting(
                    db=db,
                    tenant_id="acme",
                    username="stu1",
                    student_doc=stu_doc,
                    effective={"max_attempts": 3, "question_timer_sec": 300},
                    sched_info={"can_take_exam": True, "schedule": {"conferencing_provider": "zoom", "meeting_link": "https://zoom.us/j/87226432420?pwd=abc"}},
                )

        asyncio.run(_run_case(True))
        asyncio.run(_run_case(False))

        self.assertEqual(len(dispatched), 2)
        self.assertIn("sdk_bot_url", dispatched[0])
        self.assertIn("/meetings/zoom-sdk-bot?", dispatched[0]["sdk_bot_url"])
        self.assertEqual(dispatched[0]["zoom_meeting_number"], "87226432420")
        self.assertNotIn("sdk_bot_url", dispatched[1])

    def test_zoom_sdk_bot_response_sets_coop_coep_headers(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        db = _FakeDB()
        db.live_exams.insert_one(
            {
                "tenant_id": "acme",
                "username": "stu1",
                "session_id": "s_hdr",
                "meeting_url": "https://zoom.us/j/87226432420?pwd=abc",
                "meeting_id": "87226432420",
            }
        )
        app = FastAPI()
        app.include_router(meeting_routes.router, prefix="/meetings")
        client = TestClient(app)
        tok = meeting_service.sign_zoom_sdk_bot_token("acme", "stu1", "s_hdr")
        with (
            patch.object(meeting_routes, "get_db", return_value=db),
            patch.object(meeting_routes, "get_effective_settings", return_value={"zoom_bot_join_as_host": False, "bot_name": "Interviewer"}),
            patch.object(meeting_routes, "generate_meeting_sdk_signature", return_value={"meeting_number": "87226432420", "signature": "sig", "sdk_key": "k"}),
        ):
            res = client.get(f"/meetings/zoom-sdk-bot?tenant_id=acme&username=stu1&session_id=s_hdr&token={tok}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("cross-origin-opener-policy"), "same-origin")
        self.assertEqual(res.headers.get("cross-origin-embedder-policy"), "credentialless")

    def test_zoom_sdk_runner_mute_passes_user_id_and_has_sync_timeout_guards(self) -> None:
        html_doc = zoom_sdk_runner.build_zoom_sdk_bot_html(
            meeting_number="87226432420",
            passcode="abc",
            signature="sig",
            sdk_key="sdk-key",
            bot_name="AI Interviewer",
        )
        self.assertIn("userId: uid", html_doc)
        self.assertIn("sdk_mute_rejected", html_doc)
        self.assertIn("sdk_mute_timeout", html_doc)
        self.assertNotIn("ZoomMtg.mute({ mute: false })", html_doc)


if __name__ == "__main__":
    unittest.main()
