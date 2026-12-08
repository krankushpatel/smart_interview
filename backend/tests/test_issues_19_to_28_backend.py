"""Automated tests for Issues #19-#28 backend & security fixes."""
from __future__ import annotations

import asyncio
import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import httpx
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import main as app_main
from app.auth.jwt import create_access_token, create_media_token, decode_access_token
from app.config import settings
from app.evaluation import ai_client
from app.services import evaluation_service, face_service, meeting_service, platform_settings


def _matches(doc: Dict[str, Any], filt: Dict[str, Any]) -> bool:
    for k, cond in (filt or {}).items():
        val = doc.get(k)
        if isinstance(cond, dict):
            if "$ne" in cond and val == cond["$ne"]:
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


class _FakeCursor:
    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, key: str, direction: int = 1) -> "_FakeCursor":
        self._docs.sort(key=lambda d: d.get(key) or 0, reverse=(direction < 0))
        return self

    def __iter__(self):
        return iter(self._docs)


class _FakeCollection:
    def __init__(self, rows: Optional[List[Dict[str, Any]]] = None) -> None:
        self.rows: List[Dict[str, Any]] = rows or []

    def find_one(self, filt: Dict[str, Any], proj: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        for doc in self.rows:
            if _matches(doc, filt):
                return copy.deepcopy(doc)
        return None

    def find(self, filt: Dict[str, Any], proj: Optional[Dict[str, Any]] = None) -> _FakeCursor:
        return _FakeCursor([copy.deepcopy(doc) for doc in self.rows if _matches(doc, filt)])

    def count_documents(self, filt: Dict[str, Any]) -> int:
        return sum(1 for doc in self.rows if _matches(doc, filt))

    def insert_one(self, doc: Dict[str, Any]) -> None:
        self.rows.append(copy.deepcopy(doc))

    def update_one(self, filt: Dict[str, Any], upd: Dict[str, Any], upsert: bool = False) -> None:
        for doc in self.rows:
            if _matches(doc, filt):
                _apply_update(doc, upd)
                return
        if upsert:
            base = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            _apply_update(base, upd)
            self.rows.append(base)


class _FakeDb:
    def __init__(self) -> None:
        self.users = _FakeCollection()
        self.sessions = _FakeCollection()
        self.questions = _FakeCollection()
        self.submissions = _FakeCollection()
        self.evaluations = _FakeCollection()
        self.results = _FakeCollection()
        self.proctoring_logs = _FakeCollection()
        self.proctoring_evidence = _FakeCollection()
        self.exam_sessions = _FakeCollection()
        self.live_exams = _FakeCollection()
        self.tenant_settings = _FakeCollection()
        self.platform_settings = _FakeCollection()


class TestIssues19To28Backend(unittest.TestCase):
    def test_19_unified_face_thresholds(self) -> None:
        self.assertAlmostEqual(settings.face_match_threshold_pre_exam, 0.42, places=3)
        self.assertAlmostEqual(settings.face_match_threshold_continuous, 0.44, places=3)

        db = _FakeDb()
        base = [1.0] + [0.0] * 127
        # Vector at L2 distance ~0.43 from normalized base:
        # With unit vectors u, v where u . v = cos(theta), ||u - v||^2 = 2 - 2*cos(theta) = d^2
        # For d = 0.43 -> cos(theta) = 1 - 0.1849/2 = 0.90755, sin(theta) = sqrt(1 - cos^2)
        c_mid = 1.0 - (0.43 ** 2) / 2.0
        s_mid = (1.0 - c_mid ** 2) ** 0.5
        mid_vec = [c_mid, s_mid] + [0.0] * 126

        # Distance ~0.50 (used to pass old 0.55 bot check, now must fail both 0.42 & 0.44)
        c_far = 1.0 - (0.50 ** 2) / 2.0
        s_far = (1.0 - c_far ** 2) ** 0.5
        far_vec = [c_far, s_far] + [0.0] * 126

        db.users.insert_one({
            "tenant_id": "t1",
            "username": "alice",
            "role": "student",
            "face_registered": True,
            "face_descriptor": base,
            "face_descriptors": [base],
        })

        with patch("app.services.face_service.record_proctor_event"):
            res_pre = face_service.verify_student_face(db, "t1", "alice", mid_vec, context="pre_exam")
            res_cont = face_service.verify_student_face(db, "t1", "alice", mid_vec, context="continuous")
            res_far = face_service.verify_student_face(db, "t1", "alice", far_vec, context="continuous")

        self.assertFalse(res_pre["matched"])
        self.assertTrue(res_cont["matched"])
        self.assertFalse(res_far["matched"])

    def test_22_per_provider_circuit_breaker_and_retry(self) -> None:
        ai_client._reset_circuit_breakers()
        self.assertTrue(ai_client._is_retryable(RuntimeError("HTTP 502 Bad Gateway")))
        self.assertTrue(ai_client._is_retryable(RuntimeError("upstream 504 gateway timeout")))
        self.assertTrue(ai_client._is_retryable(httpx.ConnectError("connection reset")))
        self.assertTrue(ai_client._is_retryable(httpx.ReadTimeout("timed out")))

        calls = {"a": 0, "b": 0}

        async def bad_a() -> str:
            calls["a"] += 1
            raise RuntimeError("HTTP 401 unauthorized key")

        async def good_b() -> str:
            calls["b"] += 1
            return "ok_from_b"

        setattr(bad_a, "_breaker_key", "tenantA:gemini:bad12345")
        setattr(good_b, "_breaker_key", "tenantB:openrouter:good9999")

        async def _scenario() -> None:
            # Trip breaker on bad_a across 3 invocations
            for _ in range(ai_client._CIRCUIT_FAILURE_THRESHOLD):
                out = await ai_client._run_provider_chain([("bad_a", bad_a), ("good_b", good_b)])
                self.assertEqual(out, "ok_from_b")

            prev_a = calls["a"]
            # Subsequent call must skip open bad_a cleanly and STILL route to good_b
            out2 = await ai_client._run_provider_chain([("bad_a", bad_a), ("good_b", good_b)])
            self.assertEqual(out2, "ok_from_b")
            self.assertEqual(calls["a"], prev_a)
            self.assertEqual(calls["b"], ai_client._CIRCUIT_FAILURE_THRESHOLD + 1)

        try:
            asyncio.run(_scenario())
        finally:
            ai_client._reset_circuit_breakers()

    def test_23_eval_stale_lock_reclaim_and_partial_failure_grade(self) -> None:
        decision, grade = evaluation_service._derive_decision_and_grade(
            95, ai_scored_count=1, failed_count=3, pass_threshold=55, excellent_threshold=70
        )
        self.assertEqual((decision, grade), ("Needs Review", "Incomplete"))

        db = _FakeDb()
        db.submissions.insert_one({
            "tenant_id": "t1",
            "username": "bob",
            "session_id": "sess_stale",
            "question_id": 1,
            "question_text": "Explain HTTP.",
            "category": "Web",
            "answer_original": "Stateless request response protocol.",
        })
        from datetime import datetime, timedelta, timezone
        stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        fresh_ts = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        db.evaluations.insert_one({
            "tenant_id": "t1",
            "username": "bob",
            "session_id": "sess_stale",
            "status": "processing",
            "done": False,
            "started_at": stale_ts,
            "heartbeat_at": stale_ts,
        })

        fake_eval_out = {
            "tenant_id": "t1",
            "username": "bob",
            "student_name": "Bob",
            "session_id": "sess_stale",
            "evaluated_at": fresh_ts,
            "ai_powered": True,
            "questions": [{"id": 1, "ai_used": True, "average_score": 8.0}],
            "behavior_analysis": {"penalty_percentage": 0},
            "final_result": {"raw_score": 80, "adjusted_score": 80, "decision": "Selected", "grade": "Excellent", "summary": "Good"},
            "needs_human_review": False,
            "review_reasons": [],
            "failed_question_ids": [],
            "ai_scored_count": 1,
            "failed_count": 0,
            "evaluation_incomplete": False,
        }

        async def _fake_core(*args, **kwargs):
            return fake_eval_out

        # Fresh lock returns in-progress doc immediately
        db.evaluations.insert_one({
            "tenant_id": "t1",
            "username": "bob",
            "session_id": "sess_fresh",
            "status": "processing",
            "done": False,
            "started_at": stale_ts,
            "heartbeat_at": fresh_ts,
        })
        db.submissions.insert_one({
            "tenant_id": "t1",
            "username": "bob",
            "session_id": "sess_fresh",
            "question_id": 1,
            "question_text": "Q",
            "answer": "A",
        })

        async def _run() -> None:
            with patch("app.services.evaluation_service._evaluate_session_core", side_effect=_fake_core), \
                 patch("app.services.evaluation_service._sync_submissions_and_session"):
                res_fresh = await evaluation_service.run_session_ai_evaluation(db, "t1", "bob", "sess_fresh")
                self.assertEqual(res_fresh["status"], "processing")

                res_stale = await evaluation_service.run_session_ai_evaluation(db, "t1", "bob", "sess_stale")
                self.assertEqual(res_stale["status"], "done")
                self.assertTrue(res_stale["done"])

        asyncio.run(_run())

    def test_24a_uploads_auth_tenant_acl_range_and_media_token_scope(self) -> None:
        db = _FakeDb()
        for uname, tid, role, sid in (
            ("alice", "org1", "student", "sid_a"),
            ("bob", "org1", "student", "sid_b"),
            ("adm1", "org1", "admin", "sid_adm1"),
            ("adm2", "org2", "admin", "sid_adm2"),
        ):
            db.users.insert_one({"tenant_id": tid, "username": uname, "role": role, "is_active": True})
            db.sessions.insert_one({"session_id": sid, "tenant_id": tid, "username": uname, "is_revoked": False})

        mt_alice = create_media_token({"sub": "alice", "role": "student", "tenant_id": "org1", "sid": "sid_a"})
        mt_adm1 = create_media_token({"sub": "adm1", "role": "admin", "tenant_id": "org1", "sid": "sid_adm1"})
        mt_adm2 = create_media_token({"sub": "adm2", "role": "admin", "tenant_id": "org2", "sid": "sid_adm2"})

        # Scoped media tokens must NEVER validate as API Bearer tokens
        self.assertIsNone(decode_access_token(mt_alice))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for rel, content in (
                ("faces/org1/alice_face.jpg", b"ALICEJPEG"),
                ("faces/org1/bob_face.jpg", b"BOBJPEG"),
                ("evidence/org1/alert1.jpg", b"EVIDENCE"),
                ("recordings/org1/sess1.webm", b"WEBMBYTES123"),
                ("questions/org1/q1.png", b"QUESTIONPNG"),
                ("avatars/org1/head_1234.png", b"\x89PNG\r\n\x1a\nAVATAR"),
            ):
                p = tmp_path / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)

            orig_uploads_dir = app_main.settings.uploads_dir
            orig_static = app_main._uploads_static
            try:
                object.__setattr__(app_main.settings, "uploads_dir", tmp_path)
                app_main._uploads_static = StaticFiles(directory=str(tmp_path))

                with patch("app.auth.dependencies.get_db", return_value=db), \
                     patch("app.main.ensure_indexes"):
                    client = TestClient(app_main.app)

                    # Unauthenticated blocked
                    r_unauth = client.get("/uploads/questions/org1/q1.png")
                    self.assertEqual(r_unauth.status_code, 401)

                    # Media token rejected on protected API endpoints
                    r_api = client.get("/auth/me", headers={"Authorization": f"Bearer {mt_alice}"})
                    self.assertEqual(r_api.status_code, 401)

                    # Student ACL: own face & org questions allowed, other student face/evidence/recordings blocked
                    self.assertEqual(client.get(f"/uploads/faces/org1/alice_face.jpg?mt={mt_alice}").status_code, 200)
                    self.assertEqual(client.get(f"/uploads/questions/org1/q1.png?mt={mt_alice}").status_code, 200)
                    self.assertEqual(client.get(f"/uploads/faces/org1/bob_face.jpg?mt={mt_alice}").status_code, 403)
                    self.assertEqual(client.get(f"/uploads/evidence/org1/alert1.jpg?mt={mt_alice}").status_code, 403)
                    self.assertEqual(client.get(f"/uploads/recordings/org1/sess1.webm?mt={mt_alice}").status_code, 403)

                    # Cross-tenant admin blocked
                    self.assertEqual(client.get(f"/uploads/questions/org1/q1.png?mt={mt_adm2}").status_code, 403)
                    self.assertEqual(client.get(f"/uploads/avatars/org1/head_1234.png?mt={mt_adm2}").status_code, 403)

                    # Avatar ACL: student blocked, same-tenant admin & super_admin allowed
                    self.assertEqual(client.get(f"/uploads/avatars/org1/head_1234.png?mt={mt_alice}").status_code, 403)
                    self.assertEqual(client.get(f"/uploads/avatars/org1/head_1234.png?mt={mt_adm1}").status_code, 200)
                    db.users.insert_one({"tenant_id": "190307", "username": "sa", "role": "super_admin", "is_active": True})
                    db.sessions.insert_one({"session_id": "sid_sa", "tenant_id": "190307", "username": "sa", "is_revoked": False})
                    mt_sa = create_media_token({"sub": "sa", "role": "super_admin", "tenant_id": "190307", "sid": "sid_sa"})
                    self.assertEqual(client.get(f"/uploads/avatars/org1/head_1234.png?mt={mt_sa}").status_code, 200)

                    # Admin HTTP Range seeking works cleanly
                    r_range = client.get(
                        f"/uploads/recordings/org1/sess1.webm?mt={mt_adm1}",
                        headers={"Range": "bytes=0-3"},
                    )
                    self.assertEqual(r_range.status_code, 206)
                    self.assertEqual(r_range.content, b"WEBM")
            finally:
                object.__setattr__(app_main.settings, "uploads_dir", orig_uploads_dir)
                app_main._uploads_static = orig_static

    def test_24b_secret_masking_preserve_and_explicit_clear(self) -> None:
        fake_env = {
            "gemini_api_key": "AIza-SECRET-GEMINI",
            "openrouter_api_key": "sk-or-SECRET-OR",
            "openrouter_model": "meta-llama/llama-3.3-70b-instruct:free",
            "openrouter_model_fallback": "google/gemma-3-27b-it:free",
            "deepgram_api_key": "dg-SECRET",
            "smtp_host": "smtp.gmail.com",
            "smtp_port": "587",
            "from_email": "noreply@test.com",
            "smtp_user": "user@test.com",
            "smtp_password": "smtp-SECRET-PASS",
            "public_base_url": "",
            "ngrok_domain": "",
            "ngrok_authtoken": "ng-SECRET",
            "zoom_account_id": "acc1",
            "zoom_client_id": "cid1",
            "zoom_client_secret": "zsec-SECRET",
            "zoom_video_sdk_key": "vkey",
            "zoom_video_sdk_secret": "vsec-SECRET",
            "google_meet_client_id": "gm-cid",
            "google_meet_client_secret": "gm-SECRET",
            "google_meet_refresh_token": "gm-REFRESH-SECRET",
            "teams_tenant_id": "t-tenant",
            "teams_client_id": "t-cid",
            "teams_client_secret": "t-SECRET",
            "teams_organizer_user_id": "interviews@acme.com",
        }
        db = _FakeDb()
        db.platform_settings.insert_one({
            "_id": "global",
            "bot_name": "Original Bot",
            "custom_providers": [{
                "id": "groq",
                "display_name": "Groq",
                "api_key": "gsk_SECRET_GROQ",
                "model_name": "llama-3.3-70b",
                "fallback_model": "",
                "base_url": "https://api.groq.com/openai/v1",
            }],
        })
        written_env: Dict[str, str] = {}

        def _fake_write_env(upd: Dict[str, str]) -> None:
            fake_env.update(upd)
            written_env.update(upd)

        with patch("app.services.platform_settings.get_db", return_value=db), \
             patch("app.services.platform_settings._read_env_keys", side_effect=lambda: dict(fake_env)), \
             patch("app.services.platform_settings._write_env_keys", side_effect=_fake_write_env), \
             patch("app.services.platform_settings._write_raw_env"):
            eff = platform_settings.get_effective_settings()
            masked = platform_settings.mask_platform_settings(eff)
            sec_stat = platform_settings.build_secrets_status(eff)
            self.assertEqual(masked["gemini_api_key"], "")
            self.assertEqual(masked["smtp_password"], "")
            self.assertEqual(masked["zoom_client_secret"], "")
            self.assertEqual(masked["google_meet_client_secret"], "")
            self.assertEqual(masked["google_meet_refresh_token"], "")
            self.assertEqual(masked["teams_client_secret"], "")
            self.assertTrue(sec_stat["google_meet_configured"])
            self.assertTrue(sec_stat["teams_configured"])
            self.assertEqual(masked["custom_providers"][0]["api_key"], "")
            self.assertTrue(masked["custom_providers"][0]["has_api_key"])

            # Save unrelated change while submitting masked/blank secret fields -> preserve all secrets!
            payload = platform_settings.PlatformSettingsPayload(
                bot_name="Updated Bot",
                gemini_api_key="",
                openrouter_api_key="",
                smtp_password="",
                zoom_client_secret="",
                google_meet_client_id="gm-cid",
                google_meet_client_secret="",
                google_meet_refresh_token="",
                teams_tenant_id="t-tenant",
                teams_client_id="t-cid",
                teams_client_secret="",
                teams_organizer_user_id="interviews@acme.com",
                custom_providers=[platform_settings.CustomProviderItem(
                    id="groq",
                    display_name="Groq",
                    api_key="",
                    model_name="llama-3.3-70b",
                    base_url="https://api.groq.com/openai/v1",
                )],
            )
            saved = platform_settings.save_platform_settings(payload, updated_by="sa")
            self.assertEqual(saved["gemini_api_key"], "AIza-SECRET-GEMINI")
            self.assertEqual(saved["smtp_password"], "smtp-SECRET-PASS")
            self.assertEqual(saved["google_meet_client_secret"], "gm-SECRET")
            self.assertEqual(saved["google_meet_refresh_token"], "gm-REFRESH-SECRET")
            self.assertEqual(saved["teams_client_secret"], "t-SECRET")
            self.assertEqual(saved["custom_providers"][0]["api_key"], "gsk_SECRET_GROQ")

            # Explicit clear_secrets removes ONLY gemini_api_key & teams_client_secret
            payload_clear = platform_settings.PlatformSettingsPayload(
                gemini_api_key="",
                clear_secrets=["gemini_api_key", "teams_client_secret"],
            )
            saved2 = platform_settings.save_platform_settings(payload_clear, updated_by="sa")
            self.assertEqual(saved2["gemini_api_key"], "")
            self.assertEqual(saved2["teams_client_secret"], "")
            self.assertEqual(saved2["google_meet_refresh_token"], "gm-REFRESH-SECRET")
            self.assertEqual(saved2["openrouter_api_key"], "sk-or-SECRET-OR")

    def test_25_expiring_face_page_tokens(self) -> None:
        fresh = meeting_service.sign_face_page_token("org1", "alice", ttl_sec=120)
        self.assertIn(".", fresh)
        self.assertTrue(meeting_service.verify_face_page_token("org1", "alice", fresh))
        self.assertFalse(meeting_service.verify_face_page_token("org1", "bob", fresh))
        self.assertFalse(meeting_service.verify_face_page_token("org1", "alice", fresh + "x"))

        # Simulate expired timestamp directly
        exp_past = int(time.time()) - 10
        import hmac as _hmac, hashlib as _hashlib
        sig = _hmac.new(
            settings.jwt_secret_key.encode("utf-8"),
            f"face-reg:org1:alice:{exp_past}".encode("utf-8"),
            _hashlib.sha256,
        ).hexdigest()
        expired_tok = f"{exp_past}.{sig}"
        self.assertFalse(meeting_service.verify_face_page_token("org1", "alice", expired_tok))

        # Gate page rejects missing/expired token with HTTP 403
        db = _FakeDb()
        db.users.insert_one({
            "tenant_id": "org1",
            "username": "alice",
            "name": "Alice",
            "role": "student",
            "face_registered": False,
        })
        with patch("app.meetings.routes.get_db", return_value=db), \
             patch("app.main.ensure_indexes"):
            client = TestClient(app_main.app)
            resp = client.get(f"/meetings/face-register-page?tenant_id=org1&username=alice&token={expired_tok}")
            self.assertEqual(resp.status_code, 403)
            self.assertIn("Expired", resp.text)


if __name__ == "__main__":
    unittest.main()
