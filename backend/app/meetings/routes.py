"""Multi-tenant Meeting Launcher, Mobile/Ngrok Face Registration page, and Bot-Worker callbacks."""
from __future__ import annotations

import asyncio
import base64
import html
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.auth.dependencies import get_current_user, is_tenant_active
from app.config import settings
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.services.evaluation_service import run_session_ai_evaluation_task
from app.services.email_service import send_interview_recovery_email_async
from app.services.exam_session_service import (
    end_exam_session,
    refund_failed_attempt_if_eligible,
    start_exam_session,
    submit_question_answer,
)
from app.services.face_service import register_student_face
from app.services.media_utils import finalize_recording_file, safe_uploads_subpath
from app.services.meeting_service import (
    bot_internal_secret,
    create_open_google_meet,
    create_teams_meeting,
    create_zoom_meeting,
    generate_meeting_sdk_signature,
    generate_video_sdk_token,
    get_fresh_zoom_start_url,
    is_google_meet_api_configured,
    is_teams_api_configured,
    is_zoom_oauth_configured,
    is_zoom_video_sdk_configured,
    launch_bot_worker_session,
    normalize_meeting_room_key,
    sign_face_page_token,
    sign_session_room_token,
    sign_voice_page_token,
    sign_voice_pass_token,
    stop_bot_worker_session,
    verify_face_page_token,
    verify_session_room_token,
    verify_voice_page_token,
    verify_voice_pass_token,
)
from app.services.platform_settings import (
    get_effective_settings,
    get_public_base_url,
    pick_google_meet_storage_state,
)
from app.services.proctoring_service import record_proctor_event
from app.services.question_service import select_interview_questions_for_student
from app.services.settings_resolver import get_org_exam_settings, resolve_effective_student_settings
from app.services.speaker_monitor_service import (
    acquire_bot_session_monitor,
    release_bot_session_monitor,
)
from app.services.timetable_service import resolve_student_timetable
from app.services.voice_check_service import verify_and_enroll_voice_sample

log = logging.getLogger("interview_new.meetings")
router = APIRouter()


class PageRegisterFacePayload(BaseModel):
    tenant_id: str
    username: str
    token: str
    face_descriptor: Optional[List[float]] = None
    face_descriptors: Optional[List[List[float]]] = None
    face_photo_b64: Optional[str] = None


def _verify_bot_secret(x_bot_secret: Optional[str]) -> None:
    if not x_bot_secret or x_bot_secret.strip() != bot_internal_secret():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bot worker secret.")


def _render_gate_page(
    *,
    headline: str,
    message: str,
    candidate_name: str,
    username: str,
    tenant_id: str,
    badge: str,
    badge_color: str = "#ef4444",
    action_url: str = "",
    action_label: str = "",
    status_code: int = 403,
) -> HTMLResponse:
    action_html = (
        f'<div style="margin:20px 0;"><a href="{html.escape(action_url)}" '
        f'style="display:inline-block;background:#f59e0b;color:#0f172a;font-weight:700;'
        f'text-decoration:none;padding:12px 24px;border-radius:8px;font-size:14px;">'
        f"{html.escape(action_label)}</a></div>"
        if action_url and action_label
        else ""
    )
    body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>{html.escape(headline)}</title>
  <style>
    body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:24px;min-height:100vh;display:flex;align-items:center;justify-content:center;}}
    .card{{max-width:520px;width:100%;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:32px 26px;text-align:center;box-shadow:0 20px 40px rgba(0,0,0,0.4);}}
    .badge{{display:inline-block;padding:4px 12px;border-radius:999px;font-size:11px;font-weight:700;text-transform:uppercase;color:{badge_color};border:1px solid {badge_color};margin-bottom:14px;}}
    h1{{margin:0 0 10px;font-size:21px;}}
    p{{font-size:14px;line-height:1.6;color:#94a3b8;margin:0 0 20px;}}
    .box{{background:#0f172a;border:1px solid #334155;border-radius:10px;padding:12px 16px;text-align:left;font-size:13px;margin-bottom:16px;}}
    .row{{display:flex;justify-content:space-between;margin-bottom:5px;}}
    .row:last-child{{margin-bottom:0;}}
    .lbl{{color:#64748b;}}
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">{html.escape(badge)}</div>
    <h1>{html.escape(headline)}</h1>
    <p>{html.escape(message)}</p>
    <div class="box">
      <div class="row"><span class="lbl">Candidate</span><strong>{html.escape(candidate_name)}</strong></div>
      <div class="row"><span class="lbl">Username</span><strong>{html.escape(username)}</strong></div>
      <div class="row"><span class="lbl">Organization</span><strong>{html.escape(tenant_id)}</strong></div>
    </div>
    {action_html}
    <p style="font-size:12px;margin:0;">Contact your administrator if you need assistance.</p>
  </div>
</body>
</html>"""
    return HTMLResponse(content=body, status_code=status_code)


def _is_stale_live_entry(live: Dict[str, Any], *, now_utc: datetime, max_age_hours: int = 3) -> bool:
    if str(live.get("bot_status") or "").strip() in ("failed", "aborted", "no_show", "unavailable"):
        return True
    raw_ts = str(live.get("updated_at") or live.get("started_at") or "").strip()
    if not raw_ts:
        return False
    try:
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (now_utc - dt.astimezone(timezone.utc)) > timedelta(hours=max_age_hours)
    except Exception:
        return False


def _find_active_room_conflict(
    db: Any,
    tenant_id: str,
    username: str,
    provider: str,
    join_url: str,
) -> Optional[Dict[str, Any]]:
    """Return another live candidate's exam doc if it occupies the same normalized meeting room."""
    target_key = normalize_meeting_room_key(provider, join_url)
    clean_url = (join_url or "").strip()
    if not target_key and not clean_url:
        return None
    now_utc = datetime.now(timezone.utc)
    for live in db.live_exams.find(
        {"is_live": True},
        {
            "_id": 0,
            "tenant_id": 1,
            "username": 1,
            "room_key": 1,
            "meeting_url": 1,
            "mode": 1,
            "bot_status": 1,
            "updated_at": 1,
            "started_at": 1,
        },
    ):
        same_user = (
            str(live.get("tenant_id") or "").strip().lower() == tenant_id.strip().lower()
            and str(live.get("username") or "").strip() == username.strip()
        )
        if same_user or _is_stale_live_entry(live, now_utc=now_utc):
            continue
        other_url = str(live.get("meeting_url") or "").strip()
        other_key = str(live.get("room_key") or "").strip() or normalize_meeting_room_key(
            str(live.get("mode") or ""), other_url
        )
        if (target_key and other_key and target_key == other_key) or (clean_url and other_url and clean_url == other_url):
            return live
    return None


async def _provision_private_room(
    provider: str,
    tenant_id: str,
    username: str,
    disp_name: str,
) -> tuple[str, str, str]:
    """Create a dedicated 1-on-1 Zoom or Google Meet room for a single candidate attempt."""
    if provider == "zoom":
        created = await create_zoom_meeting(
            topic=f"Interview ({tenant_id}): {disp_name} [@{username}]",
            candidate_username=disp_name or username,
            duration_minutes=60,
        )
        j_url = (created.get("join_url") or "").strip()
        h_url = (created.get("host_url") or "").strip() or j_url
        m_id = str(created.get("meeting_id") or "").strip()
        return j_url, h_url, m_id
    if provider == "google_meet":
        created = await create_open_google_meet(
            topic=f"Interview ({tenant_id}): {disp_name} [@{username}]",
        )
        j_url = (created.get("join_url") or "").strip()
        m_id = str(created.get("meeting_id") or "").strip()
        return j_url, j_url, m_id
    if provider == "teams":
        created = await create_teams_meeting(
            topic=f"Interview ({tenant_id}): {disp_name} [@{username}]",
            duration_minutes=60,
        )
        j_url = (created.get("join_url") or "").strip()
        m_id = str(created.get("meeting_id") or "").strip()
        return j_url, j_url, m_id
    raise ValueError(f"Auto-create is not supported for provider '{provider}'.")


async def _resolve_zoom_bot_meeting_url(
    provider: str,
    join_url: str,
    *,
    host_url: str = "",
    meeting_id: str = "",
    join_as_host: bool = False,
) -> str:
    """Default Zoom bots to guest join_url so concurrent rooms never collide on the single host ZAK."""
    if provider != "zoom" or not join_as_host:
        return join_url
    if meeting_id:
        fresh_start = await get_fresh_zoom_start_url(meeting_id)
        if fresh_start:
            return fresh_start
    return (host_url or "").strip() or join_url


async def prepare_and_dispatch_meeting(
    *,
    db: Any,
    tenant_id: str,
    username: str,
    student_doc: Dict[str, Any],
    effective: Dict[str, Any],
    sched_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Start tracked session + provision isolated 1-on-1 room + dispatch bot and return candidate join URL."""
    if not is_tenant_active(db, tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This organization is currently inactive. Interviews are disabled.",
        )
    schedule = sched_info.get("schedule") or {}
    org_settings = get_org_exam_settings(db, tenant_id)
    provider = schedule.get("conferencing_provider") or org_settings.get("conferencing_provider") or "web_portal"

    if provider == "web_portal":
        return {"provider": "web_portal", "redirect_url": f"{get_public_base_url()}/student"}

    selected = select_interview_questions_for_student(db, tenant_id, student_doc, effective)
    questions = selected.get("questions") or []
    if not questions:
        raise HTTPException(status_code=400, detail="No questions found for this organization/group.")

    disp_name = (student_doc.get("name") or username).strip()
    active_live = db.live_exams.find_one(
        {"tenant_id": tenant_id, "username": username, "is_live": True},
        {"_id": 0},
    )

    eff_platform = get_effective_settings()
    zoom_join_as_host = bool(
        schedule.get("zoom_bot_join_as_host")
        if schedule.get("zoom_bot_join_as_host") is not None
        else eff_platform.get("zoom_bot_join_as_host", False)
    )

    join_url = ""
    bot_meeting_url = ""
    meeting_id = ""
    room_key = ""

    if active_live and active_live.get("session_id") and (active_live.get("meeting_url") or "").strip():
        reusable_live = active_live.get("bot_status") not in ("failed", "unavailable", "aborted", "no_show")
    else:
        reusable_live = False

    if reusable_live and active_live:
        session_id = str(active_live["session_id"])
        join_url = str(active_live["meeting_url"]).strip()
        meeting_id = str(active_live.get("meeting_id") or "").strip()
        room_key = str(active_live.get("room_key") or "").strip() or normalize_meeting_room_key(provider, join_url)
        bot_meeting_url = await _resolve_zoom_bot_meeting_url(
            provider,
            join_url,
            host_url=str(active_live.get("zoom_host_url") or ""),
            meeting_id=meeting_id,
            join_as_host=zoom_join_as_host,
        )
    else:
        if active_live and active_live.get("session_id") and active_live.get("bot_status") in ("failed", "unavailable", "aborted", "no_show"):
            end_exam_session(
                db,
                tenant_id,
                username,
                str(active_live["session_id"]),
                completed=False,
                termination_reason="",
            )
            active_live = None
        explicit_sched_link = (schedule.get("meeting_link") or "").strip()
        link_key = {"zoom": "zoom_meeting_link", "google_meet": "google_meet_link", "teams": "teams_meeting_link"}.get(provider, "")
        org_saved_link = (org_settings.get(link_key) or "").strip()
        can_auto = (
            (provider == "zoom" and is_zoom_oauth_configured())
            or (provider == "google_meet" and is_google_meet_api_configured())
            or (provider == "teams" and is_teams_api_configured())
        )
        should_auto_create = bool(schedule.get("auto_create_room")) or (
            not explicit_sched_link and not org_saved_link and can_auto
        )

        if should_auto_create:
            if not can_auto:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Platform API Auto-Create credentials are not configured for {provider.replace('_', ' ').title()}.",
                )
            try:
                join_url, host_url, meeting_id = await _provision_private_room(
                    provider, tenant_id, username, disp_name
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Could not create private {provider.replace('_', ' ').title()} room: {exc}",
                )
            if not join_url:
                raise HTTPException(status_code=502, detail="Auto-created meeting did not return a valid join URL.")
            bot_meeting_url = await _resolve_zoom_bot_meeting_url(
                provider,
                join_url,
                host_url=host_url,
                meeting_id=meeting_id,
                join_as_host=zoom_join_as_host,
            )
            room_key = normalize_meeting_room_key(provider, join_url)
        else:
            join_url = explicit_sched_link or org_saved_link
            if not join_url:
                raise HTTPException(status_code=400, detail=f"Meeting link not configured for {provider}.")
            room_key = normalize_meeting_room_key(provider, join_url)
            conflict = _find_active_room_conflict(db, tenant_id, username, provider, join_url)
            if conflict:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "This meeting room is currently occupied by another candidate's active interview. "
                        "Please wait until their interview completes or ask your administrator for a separate link / enable Auto-Create Rooms."
                    ),
                )
            meeting_id = str(schedule.get("meeting_id") or "").strip()
            bot_meeting_url = await _resolve_zoom_bot_meeting_url(
                provider,
                join_url,
                host_url=str(schedule.get("zoom_host_url") or ""),
                meeting_id=meeting_id,
                join_as_host=zoom_join_as_host,
            )

        if active_live and active_live.get("session_id"):
            session_id = str(active_live["session_id"])
            db.live_exams.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {
                    "$set": {
                        "meeting_url": join_url,
                        "meeting_id": meeting_id,
                        "room_key": room_key,
                        "is_auto_created": should_auto_create,
                    }
                },
            )
        else:
            started = start_exam_session(
                db,
                tenant_id,
                username,
                len(questions),
                meeting_url=join_url,
                meeting_id=meeting_id,
                room_key=room_key,
                is_auto_created=should_auto_create,
            )
            session_id = started["session_id"]

    reused_bot = bool(reusable_live)
    templates: List[List[float]] = []
    for t in (student_doc.get("face_descriptors") or []):
        if isinstance(t, list) and len(t) == 128:
            templates.append([float(v) for v in t])
    if not templates and len(student_doc.get("face_descriptor") or []) == 128:
        templates.append([float(v) for v in student_doc["face_descriptor"]])

    timer_sec = int(effective.get("question_timer_sec", 300))
    bot_payload = {
        "tenant_id": tenant_id,
        "username": username,
        "session_id": session_id,
        "candidate_name": (student_doc.get("name") or username).strip(),
        "provider": provider,
        "meeting_url": bot_meeting_url,
        "questions": [
            {
                "question_id": q.get("question_id"),
                "question": q.get("question") or "[Image Question]",
                "category": q.get("category") or "Technical",
                "time_limit_sec": timer_sec,
            }
            for q in questions
        ],
        "default_time_limit_sec": timer_sec,
        "expected_descriptors": templates,
        "face_match_threshold_arrival": settings.face_match_threshold_pre_exam,
        "face_match_threshold_continuous": settings.face_match_threshold_continuous,
        "bot_name": eff_platform.get("bot_name", "AI Interviewer"),
        "max_concurrent": int(eff_platform.get("bot_max_concurrent", 5)),
        "headless": bool(eff_platform.get("bot_headless", True)),
        "silence_timeout_sec": int(eff_platform.get("bot_silence_timeout_sec", 25)),
        "warn_before_sec": int(eff_platform.get("bot_warn_before_sec", 60)),
        "candidate_wait_timeout_sec": int(eff_platform.get("bot_candidate_wait_timeout_sec", 300)),
        "record_camera": bool(effective.get("record_camera", False)),
        "record_screen": bool(effective.get("record_screen", False)),
        "stt_provider": eff_platform.get("stt_provider", "deepgram"),
        "deepgram_api_key": eff_platform.get("deepgram_api_key", ""),
        "deepgram_model": eff_platform.get("deepgram_model", "nova-3"),
        "deepgram_language": eff_platform.get("deepgram_language", "en"),
        "callback_url": f"{settings.frontend_url if False else f'http://localhost:{settings.backend_port}'}/meetings/bot-callback",
        "frame_url": f"http://localhost:{settings.backend_port}/meetings/bot-frame",
        "audio_chunk_url": f"http://localhost:{settings.backend_port}/meetings/bot-audio-chunk",
        "secret": bot_internal_secret(),
    }
    if provider == "google_meet":
        gm_storage_state = pick_google_meet_storage_state(db)
        if gm_storage_state:
            bot_payload["storage_state"] = gm_storage_state

    dispatch_res = await launch_bot_worker_session(bot_payload)
    if not dispatch_res.get("dispatched"):
        dispatch_err = str(dispatch_res.get("error") or "Interview host is temporarily unavailable. Please retry in a few seconds.")
        end_exam_session(db, tenant_id, username, session_id, completed=False, termination_reason="")
        if not reused_bot and not active_live:
            refund_failed_attempt_if_eligible(
                db,
                tenant_id,
                username,
                session_id,
                reason=dispatch_err,
                failure_code="bot_unavailable",
            )
        db.live_exams.update_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {
                "$set": {
                    "bot_status": "unavailable",
                    "is_live": False,
                    "mode": provider,
                    "bot_error": dispatch_err,
                    "failure_code": "bot_unavailable",
                }
            },
        )
        admin_ws_manager.schedule_broadcast(db, tenant_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=dispatch_err,
        )

    is_same_running = bool(
        dispatch_res.get("already_running")
        and dispatch_res.get("session_id") == session_id
    )
    if not is_same_running or not (active_live or {}).get("bot_status"):
        next_bot_status = str(dispatch_res.get("status") or "launching") if is_same_running else "launching"
        db.live_exams.update_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"$set": {"bot_status": next_bot_status, "mode": provider}},
        )
        admin_ws_manager.schedule_broadcast(db, tenant_id)

    candidate_url = join_url
    if provider == "zoom":
        sep = "&" if "?" in join_url else "?"
        disp_name = quote((student_doc.get("name") or username).strip())
        if "uname=" not in join_url:
            candidate_url = f"{join_url}{sep}uname={disp_name}"

    db.live_exams.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"$set": {"candidate_join_url": candidate_url, "mode": provider}},
    )

    return {
        "provider": provider,
        "session_id": session_id,
        "redirect_url": candidate_url,
        "bot_dispatched": bool(dispatch_res.get("dispatched")),
        "bot_error": dispatch_res.get("error"),
    }


_PROVIDER_LABELS = {
    "zoom": "Zoom Meeting",
    "google_meet": "Google Meet",
    "microsoft_teams": "Microsoft Teams",
    "web_portal": "Web Portal",
}


def _safe_student_status_message(state: str, *, termination_reason: str = "") -> str:
    if state == "completed":
        return "Your interview has been completed. You may close this page."
    if state == "terminated":
        return termination_reason.strip() or "Your interview session has ended."
    if state == "failed":
        return "Technical issue detected — please try again."
    if state in ("ready", "in_progress"):
        return "Your interview room is ready. Click below to open your meeting."
    return "Preparing your interview room. Please wait a few seconds..."


def build_meeting_session_state(db: Any, tenant_id: str, username: str, session_id: str) -> Dict[str, Any]:
    """Build candidate-safe waiting-room & companion status state without exposing internal bot/attempt terms."""
    sess = db.exam_sessions.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0, "status": 1, "termination_reason": 1, "started_at": 1},
    )
    live = db.live_exams.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0, "bot_status": 1, "mode": 1, "candidate_join_url": 1, "is_live": 1, "started_at": 1},
    )
    provider = str((live or {}).get("mode") or "zoom").strip().lower()
    provider_label = _PROVIDER_LABELS.get(provider, "Meeting")
    sess_st = str((sess or {}).get("status") or "").strip().lower()
    bot_st = str((live or {}).get("bot_status") or "launching").strip().lower()
    term_reason = str((sess or {}).get("termination_reason") or "").strip()

    if sess_st == "terminated":
        state = "terminated"
    elif sess_st == "completed" or bot_st == "completed":
        state = "completed"
    elif bot_st in ("failed", "aborted", "unavailable", "no_show") or (sess_st == "abandoned" and not (live or {}).get("is_live")):
        state = "failed"
    elif bot_st in ("in_progress", "active"):
        state = "in_progress"
    elif bot_st == "waiting_for_candidate":
        state = "ready"
    else:
        state = "preparing"

    stalled = False
    if state == "preparing":
        raw_started = str((live or {}).get("started_at") or (sess or {}).get("started_at") or "").strip()
        if raw_started:
            try:
                dt = datetime.fromisoformat(raw_started.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() >= 75:
                    stalled = True
            except Exception:
                pass

    join_url = str((live or {}).get("candidate_join_url") or "").strip() if state in ("ready", "in_progress") else ""
    return {
        "session_id": session_id,
        "provider": provider,
        "provider_label": provider_label,
        "state": state,
        "stalled": stalled,
        "join_url": join_url,
        "message": _safe_student_status_message(state, termination_reason=term_reason),
        "ended": state in ("completed", "terminated", "failed"),
    }


def _trigger_technical_recovery_email_if_needed(
    db: Any,
    background_tasks: BackgroundTasks,
    *,
    tenant_id: str,
    username: str,
    session_id: str,
    status_val: str,
) -> bool:
    """Queue at most one candidate-friendly recovery email when a session stops due to a technical failure."""
    if (status_val or "").strip().lower() not in ("failed", "aborted", "unavailable"):
        return False
    sid = (session_id or "").strip()
    if not sid:
        return False
    claimed = db.exam_sessions.find_one_and_update(
        {
            "tenant_id": tenant_id,
            "username": username,
            "session_id": sid,
            "status": {"$ne": "terminated"},
            "recovery_email_sent": {"$ne": True},
        },
        {"$set": {"recovery_email_sent": True}},
    )
    if not claimed:
        return False
    user = db.users.find_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"_id": 0, "email": 1, "name": 1, "is_terminated": 1},
    )
    if not user or user.get("is_terminated"):
        return False
    to_email = (user.get("email") or "").strip()
    if not to_email or "@" not in to_email:
        return False
    tenants_col = getattr(db, "tenants", None)
    tenant_doc = (
        tenants_col.find_one({"tenant_id": tenant_id}, {"_id": 0, "org_name": 1, "name": 1, "admin_email": 1})
        if tenants_col is not None
        else {}
    ) or {}
    org_name = (tenant_doc.get("org_name") or tenant_doc.get("name") or "").strip()
    live = db.live_exams.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": sid},
        {"_id": 0, "mode": 1},
    ) or {}
    background_tasks.add_task(
        send_interview_recovery_email_async,
        to_email=to_email,
        candidate_name=(user.get("name") or username).strip(),
        tenant_id=tenant_id,
        username=username,
        org_name=org_name,
        provider=str(live.get("mode") or "zoom"),
        reply_to=str(tenant_doc.get("admin_email") or ""),
    )
    return True


def _resolve_meeting_provider(db: Any, tenant_id: str, sched_info: Dict[str, Any]) -> str:
    schedule = (sched_info or {}).get("schedule") or {}
    org_settings = get_org_exam_settings(db, tenant_id) or {}
    return str(schedule.get("conferencing_provider") or org_settings.get("conferencing_provider") or "web_portal").strip().lower()


@router.get("/launch")
async def launch_meeting_from_email(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    voice_pass: Optional[str] = Query(default=None),
):
    """1-click verified launcher from schedule email (Checks 1-4 + Every-Attempt Voice Gate + Bot Dispatch + Redirect)."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()

    if not is_tenant_active(db, tid):
        return _render_gate_page(
            headline="Organization Inactive",
            message="This organization has been deactivated by the platform administrator. Interviews are currently unavailable.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Organization Inactive",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0, "password_hash": 0})
    if not user:
        return _render_gate_page(
            headline="Candidate Not Found",
            message="No candidate record exists for this link.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Not Found",
            status_code=404,
        )

    disp = (user.get("name") or uname).strip()
    if user.get("is_terminated"):
        return _render_gate_page(
            headline="Exam Access Terminated",
            message=user.get("termination_reason") or "Your access has been terminated by your administrator.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Terminated",
        )

    effective = resolve_effective_student_settings(db, tid, group_id=user.get("group_id"), student_doc=user)
    attempts_taken = int(user.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", user.get("max_attempts", 3)))
    if attempts_taken >= max_attempts:
        return _render_gate_page(
            headline="All Attempts Used",
            message=f"You have used {attempts_taken} of {max_attempts} allowed attempts.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Attempts Limit",
            badge_color="#f59e0b",
        )

    sched = resolve_student_timetable(db, tid, user)
    if not sched.get("can_take_exam"):
        return _render_gate_page(
            headline="Outside Scheduled Window",
            message=sched.get("message") or "Please join during your scheduled interview window.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Schedule Gate",
            badge_color="#3b82f6",
        )

    if not user.get("face_registered"):
        pub = get_public_base_url().rstrip("/")
        reg_tok = quote(sign_face_page_token(tid, uname))
        reg_url = f"{pub}/meetings/face-register-page?tenant_id={quote(tid)}&username={quote(uname)}&token={reg_tok}"
        return _render_gate_page(
            headline="One-Time Face Registration Required",
            message="Complete your one-time Face ID scan before launching your interview.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Face ID Pending",
            badge_color="#f59e0b",
            action_url=reg_url,
            action_label="Register Face ID Now",
        )

    provider = _resolve_meeting_provider(db, tid, sched)
    if provider != "web_portal":
        has_valid_voice_pass = verify_voice_pass_token(
            tid,
            uname,
            voice_pass or "",
            expected_nonce=user.get("voice_pass_nonce"),
        )
        if not has_valid_voice_pass:
            v_tok = quote(sign_voice_page_token(tid, uname))
            v_url = f"/meetings/voice-register-page?tenant_id={quote(tid)}&username={quote(uname)}&token={v_tok}"
            return RedirectResponse(url=v_url, status_code=status.HTTP_302_FOUND)

    try:
        result = await prepare_and_dispatch_meeting(
            db=db,
            tenant_id=tid,
            username=uname,
            student_doc=user,
            effective=effective,
            sched_info=sched,
        )
    except HTTPException as exc:
        vp_q = f"&voice_pass={quote(voice_pass)}" if voice_pass else ""
        retry_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}{vp_q}"
        is_busy = exc.status_code == status.HTTP_409_CONFLICT
        return _render_gate_page(
            headline="Interview Room Currently Busy" if is_busy else "Unable to Launch Interview",
            message=str(exc.detail or "Please retry shortly or contact your administrator."),
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Room In Use" if is_busy else "Launch Error",
            badge_color="#f59e0b" if is_busy else "#ef4444",
            action_url=retry_url if is_busy else "",
            action_label="Retry Joining Now" if is_busy else "",
            status_code=exc.status_code,
        )
    if provider != "web_portal":
        db.users.update_one(
            {"tenant_id": tid, "username": uname, "role": "student"},
            {"$unset": {"voice_pass_nonce": ""}},
        )
        room_tok = sign_session_room_token(tid, uname, result["session_id"])
        room_url = (
            f"/meetings/session-room?tenant_id={quote(tid)}"
            f"&username={quote(uname)}"
            f"&session_id={quote(result['session_id'])}"
            f"&token={quote(room_tok)}"
        )
        return RedirectResponse(url=room_url, status_code=status.HTTP_302_FOUND)
    return RedirectResponse(url=result["redirect_url"])


_SESSION_ROOM_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>Preparing Your Interview</title>
  <style>
    *{box-sizing:border-box;}
    body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:20px;min-height:100vh;display:flex;align-items:center;justify-content:center;}
    .card{width:100%;max-width:500px;background:#1e293b;border:1px solid #334155;border-radius:18px;padding:28px 22px;text-align:center;box-shadow:0 24px 48px rgba(0,0,0,0.45);}
    .top-badge{display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:999px;font-size:11px;font-weight:700;text-transform:uppercase;background:rgba(59,130,246,0.16);color:#93c5fd;border:1px solid rgba(59,130,246,0.4);margin-bottom:10px;}
    h1{font-size:21px;margin:0 0 6px;}
    .sub{font-size:13px;color:#94a3b8;margin:0 0 18px;}
    .pills{display:flex;gap:8px;justify-content:center;margin-bottom:16px;flex-wrap:wrap;}
    .pill{font-size:12px;padding:6px 12px;border-radius:999px;background:#0f172a;color:#94a3b8;border:1px solid #334155;font-weight:700;}
    .pill.active{background:rgba(37,99,235,0.22);color:#93c5fd;border-color:#3b82f6;}
    .pill.done{background:rgba(16,185,129,0.22);color:#6ee7b7;border-color:#10b981;}
    .pill.err{background:rgba(239,68,68,0.2);color:#fca5a5;border-color:#ef4444;}
    .status{margin:14px 0;padding:13px 14px;border-radius:12px;font-size:14px;line-height:1.5;background:rgba(59,130,246,0.14);color:#93c5fd;border:1px solid rgba(59,130,246,0.35);}
    .status.ok{background:rgba(16,185,129,0.15);color:#6ee7b7;border-color:rgba(16,185,129,0.4);}
    .status.err{background:rgba(239,68,68,0.15);color:#fca5a5;border-color:rgba(239,68,68,0.4);}
    .btn{width:100%;padding:14px 18px;border:none;border-radius:10px;font-size:15px;font-weight:700;cursor:pointer;display:inline-block;text-decoration:none;margin-top:10px;}
    .btn-success{background:#10b981;color:#fff;}
    .btn-retry{background:#f59e0b;color:#0f172a;}
    .btn-ghost{background:transparent;color:#94a3b8;border:1px solid #334155;font-size:13px;padding:10px 14px;}
    .spinner{display:inline-block;width:14px;height:14px;border:2px solid rgba(147,197,253,0.35);border-top-color:#93c5fd;border-radius:50%;animation:spin .8s linear infinite;vertical-align:-2px;margin-right:8px;}
    @keyframes spin{to{transform:rotate(360deg);}}
    .foot{margin-top:14px;font-size:12px;color:#64748b;line-height:1.5;}
  </style>
</head>
<body>
  <div class="card">
    <div class="top-badge">__PROVIDER_LABEL__ &middot; Interview Status</div>
    <h1 id="headline">Preparing Your Interview Room...</h1>
    <p class="sub">__CANDIDATE_DISP__ (@__USERNAME__) &middot; __TENANT_ID__</p>
    <div class="pills">
      <span class="pill done">1. Identity &amp; Voice ✓</span>
      <span id="pRoom" class="pill active">2. Interview Room (Connecting...)</span>
    </div>
    <div id="statusMsg" class="status"><span class="spinner"></span>Connecting your interview room. Please stay on this page...</div>
    <div id="readyBox" style="display:none;">
      <a id="openCallBtn" href="#" target="_blank" rel="noopener noreferrer" class="btn btn-success">Open __PROVIDER_LABEL__ &rarr;</a>
    </div>
    <div id="retryBox" style="display:none;">
      <a id="retryBtn" href="__RETRY_URL__" class="btn btn-retry">Click here to resume &rarr;</a>
    </div>
    <div id="slowHint" style="display:none;">
      <a href="__RETRY_URL__" class="btn btn-ghost">Taking too long? Click here to try again</a>
    </div>
    <p id="footMsg" class="foot">Keep this tab open so we can alert you immediately if any interruption happens during your interview.</p>
  </div>
  <script>
  (() => {
    const CFG = __CONFIG_JSON__;
    const headlineEl = document.getElementById('headline');
    const pRoom = document.getElementById('pRoom');
    const statusMsg = document.getElementById('statusMsg');
    const readyBox = document.getElementById('readyBox');
    const openCallBtn = document.getElementById('openCallBtn');
    const retryBox = document.getElementById('retryBox');
    const slowHint = document.getElementById('slowHint');
    const footMsg = document.getElementById('footMsg');

    let pollTimer = null;
    let openedCall = false;
    let currentJoinUrl = '';
    let stopped = false;

    function playAlertChime(isError) {
      try {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return;
        const ctx = new AC();
        const now = ctx.currentTime;
        const freqs = isError ? [440, 330] : [587, 784];
        freqs.forEach((f, idx) => {
          const osc = ctx.createOscillator();
          const g = ctx.createGain();
          osc.type = 'sine';
          osc.frequency.value = f;
          g.gain.setValueAtTime(0.08, now + idx * 0.16);
          g.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.16 + 0.22);
          osc.connect(g);
          g.connect(ctx.destination);
          osc.start(now + idx * 0.16);
          osc.stop(now + idx * 0.16 + 0.24);
        });
      } catch (_) {}
    }

    function applyState(data) {
      const state = String((data && data.state) || 'preparing');
      if (state === 'ready' || state === 'in_progress') {
        if (data.join_url) currentJoinUrl = data.join_url;
        slowHint.style.display = 'none';
        retryBox.style.display = 'none';
        if (!openedCall) {
          if (pRoom.textContent.indexOf('Ready') === -1) playAlertChime(false);
          headlineEl.textContent = 'Your Interview Room Is Ready';
          pRoom.className = 'pill done';
          pRoom.textContent = '2. Interview Room ✓ Ready';
          statusMsg.className = 'status ok';
          statusMsg.textContent = 'Click below to open ' + CFG.providerLabel + '. Keep this tab open while in the meeting.';
          readyBox.style.display = 'block';
          openCallBtn.href = currentJoinUrl || '#';
        } else {
          headlineEl.textContent = 'Interview In Progress';
          pRoom.className = 'pill done';
          pRoom.textContent = '2. Interview Active';
          statusMsg.className = 'status ok';
          statusMsg.textContent = 'Meeting open in ' + CFG.providerLabel + '. Keep this tab open until your interview finishes.';
        }
        return;
      }

      if (state === 'failed') {
        stopped = true;
        if (pollTimer) clearInterval(pollTimer);
        playAlertChime(true);
        headlineEl.textContent = 'Technical Issue Detected';
        pRoom.className = 'pill err';
        pRoom.textContent = '2. Interrupted';
        statusMsg.className = 'status err';
        statusMsg.textContent = data.message || 'Technical issue detected — please try again.';
        readyBox.style.display = 'none';
        slowHint.style.display = 'none';
        retryBox.style.display = 'block';
        footMsg.textContent = 'Click above to restart your check and resume your interview.';
        return;
      }

      if (state === 'terminated') {
        stopped = true;
        if (pollTimer) clearInterval(pollTimer);
        headlineEl.textContent = 'Interview Session Ended';
        pRoom.className = 'pill err';
        pRoom.textContent = '2. Session Ended';
        statusMsg.className = 'status err';
        statusMsg.textContent = data.message || 'Your interview session has ended.';
        readyBox.style.display = 'none';
        retryBox.style.display = 'none';
        slowHint.style.display = 'none';
        return;
      }

      if (state === 'completed') {
        stopped = true;
        if (pollTimer) clearInterval(pollTimer);
        headlineEl.textContent = 'Interview Completed';
        pRoom.className = 'pill done';
        pRoom.textContent = '2. Completed ✓';
        statusMsg.className = 'status ok';
        statusMsg.textContent = data.message || 'Your interview has been completed.';
        readyBox.style.display = 'none';
        retryBox.style.display = 'none';
        slowHint.style.display = 'none';
        return;
      }

      if (data && data.stalled) {
        slowHint.style.display = 'block';
      }
    }

    async function pollStatus() {
      if (stopped) return;
      try {
        const url = '/meetings/session-status?tenant_id=' + encodeURIComponent(CFG.tenantId)
          + '&username=' + encodeURIComponent(CFG.username)
          + '&session_id=' + encodeURIComponent(CFG.sessionId)
          + '&token=' + encodeURIComponent(CFG.token);
        const resp = await fetch(url, { cache: 'no-store' });
        if (!resp.ok) return;
        const data = await resp.json();
        applyState(data);
      } catch (_) {}
    }

    openCallBtn.addEventListener('click', (ev) => {
      if (!currentJoinUrl) {
        ev.preventDefault();
        return;
      }
      openCallBtn.href = currentJoinUrl;
      openedCall = true;
      headlineEl.textContent = 'Interview In Progress';
      statusMsg.className = 'status ok';
      statusMsg.textContent = 'Opening ' + CFG.providerLabel + '... Keep this tab open so we can alert you if any technical issue happens.';
    });

    document.addEventListener('visibilitychange', () => { if (!document.hidden) void pollStatus(); });
    window.addEventListener('focus', () => { void pollStatus(); });
    void pollStatus();
    pollTimer = setInterval(() => { void pollStatus(); }, 1800);
  })();
  </script>
</body>
</html>"""


@router.get("/session-room", response_class=HTMLResponse)
async def meeting_session_room_page(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    session_id: str = Query(...),
    token: str = Query(...),
):
    """Pre-join waiting lobby & live status companion page that prevents opening broken rooms."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    sid = session_id.strip()
    if not is_tenant_active(db, tid):
        return _render_gate_page(
            headline="Organization Inactive",
            message="This organization is currently inactive.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Organization Inactive",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if not verify_session_room_token(tid, uname, sid, token):
        return _render_gate_page(
            headline="Session Link Expired",
            message="This interview link has expired. Please launch again.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Session Expired",
            badge_color="#f59e0b",
            action_url=f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}",
            action_label="Click here to resume",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0, "name": 1})
    if not user:
        raise HTTPException(status_code=404, detail="Student not found.")

    disp = (user.get("name") or uname).strip()
    state_info = build_meeting_session_state(db, tid, uname, sid)
    retry_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}"
    import json as _json

    cfg_json = _json.dumps(
        {
            "tenantId": tid,
            "username": uname,
            "sessionId": sid,
            "token": token,
            "provider": state_info["provider"],
            "providerLabel": state_info["provider_label"],
        }
    )
    html_doc = (
        _SESSION_ROOM_TEMPLATE
        .replace("__PROVIDER_LABEL__", html.escape(state_info["provider_label"]))
        .replace("__CANDIDATE_DISP__", html.escape(disp))
        .replace("__USERNAME__", html.escape(uname))
        .replace("__TENANT_ID__", html.escape(tid))
        .replace("__RETRY_URL__", html.escape(retry_url))
        .replace("__CONFIG_JSON__", cfg_json)
    )
    return HTMLResponse(
        content=html_doc,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@router.get("/session-status")
async def get_meeting_session_status(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    session_id: str = Query(...),
    token: str = Query(...),
):
    """Return candidate-safe room readiness & live technical interruption state for polling."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    sid = session_id.strip()
    if not is_tenant_active(db, tid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization inactive.")
    if not verify_session_room_token(tid, uname, sid, token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired session token.")
    return {"success": True, **build_meeting_session_state(db, tid, uname, sid)}


@router.get("/face-register-page", response_class=HTMLResponse)
async def mobile_face_register_page(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    token: Optional[str] = Query(default=None),
):
    """Guided 3-angle Face ID registration page served over Ngrok HTTPS."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    if not is_tenant_active(db, tid):
        return _render_gate_page(
            headline="Organization Inactive",
            message="This organization has been deactivated by the platform administrator. Face registration and interviews are disabled.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Organization Inactive",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=404, detail="Student not found.")

    disp = (user.get("name") or uname).strip()
    already = bool(user.get("face_registered") and len(user.get("face_descriptor") or []) == 128)
    launch_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}"
    tok = (token or "").strip()
    if not already and not verify_face_page_token(tid, uname, tok):
        return _render_gate_page(
            headline="Face Registration Link Expired",
            message="This one-time Face Registration link is invalid or has expired. Launch your interview below to generate a fresh registration link.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Link Expired",
            badge_color="#f59e0b",
            action_url=launch_url,
            action_label="Refresh Registration Link",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>Face ID Registration</title>
  <script src="/face-lib/face-api.min.js"></script>
  <style>
    *{{box-sizing:border-box;}}
    body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:20px;min-height:100vh;display:flex;align-items:center;justify-content:center;}}
    .card{{width:100%;max-width:460px;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:24px;text-align:center;box-shadow:0 20px 40px rgba(0,0,0,0.4);}}
    h1{{font-size:20px;margin:0 0 6px;}}
    .sub{{font-size:13px;color:#94a3b8;margin:0 0 16px;}}
    video{{width:100%;border-radius:12px;background:#020617;border:2px solid #334155;transform:scaleX(-1);max-height:300px;object-fit:cover;}}
    .status{{margin:14px 0;padding:10px 12px;border-radius:10px;font-size:13px;background:rgba(59,130,246,0.14);color:#93c5fd;border:1px solid rgba(59,130,246,0.35);}}
    .status.ok{{background:rgba(16,185,129,0.15);color:#6ee7b7;border-color:rgba(16,185,129,0.4);}}
    .status.err{{background:rgba(239,68,68,0.15);color:#fca5a5;border-color:rgba(239,68,68,0.4);}}
    .pills{{display:flex;gap:6px;justify-content:center;margin-bottom:12px;flex-wrap:wrap;}}
    .pill{{font-size:11px;padding:4px 10px;border-radius:999px;background:#0f172a;color:#64748b;border:1px solid #334155;font-weight:600;}}
    .pill.active{{background:rgba(37,99,235,0.2);color:#93c5fd;border-color:#3b82f6;}}
    .pill.done{{background:rgba(16,185,129,0.2);color:#6ee7b7;border-color:#10b981;}}
    .btn{{width:100%;padding:13px 18px;border:none;border-radius:10px;font-size:15px;font-weight:700;cursor:pointer;text-decoration:none;display:inline-block;}}
    .btn-primary{{background:#2563eb;color:#fff;}}
    .btn-success{{background:#10b981;color:#fff;margin-top:10px;}}
  </style>
</head>
<body>
  <div class="card">
    <h1>One-Time Face Registration</h1>
    <p class="sub">{html.escape(disp)} (@{html.escape(uname)}) &middot; {html.escape(tid)}</p>
    <div id="alreadyBox" style="display:{'block' if already else 'none'};">
      <div class="status ok">Your Face ID is already registered!</div>
      <a href="{html.escape(launch_url)}" class="btn btn-success">Join Interview Now</a>
    </div>
    <div id="regBox" style="display:{'none' if already else 'block'};">
      <div class="pills">
        <span id="p1" class="pill active">1. Blink Eyes</span>
        <span id="p2" class="pill">2. Turn Left</span>
        <span id="p3" class="pill">3. Turn Right</span>
      </div>
      <video id="cam" autoplay muted playsinline></video>
      <div id="statusMsg" class="status">Starting camera &amp; face models...</div>
      <button id="manualBtn" class="btn btn-secondary" style="display:none;margin-bottom:8px;background:#334155;color:#f8fafc;">Capture Current Step Now</button>
      <button id="retryBtn" class="btn btn-primary" style="display:none;">Restart Face Scan</button>
    </div>
    <div id="doneBox" style="display:none;">
      <div class="status ok">Face Registered &amp; Liveness Verified!</div>
      <a href="{html.escape(launch_url)}" class="btn btn-success">Join Interview Now</a>
    </div>
  </div>
  <script>
    const TENANT_ID = {tid!r};
    const USERNAME = {uname!r};
    const TOKEN = {tok!r};
    const ALREADY = {'true' if already else 'false'};
    const video = document.getElementById('cam');
    const statusEl = document.getElementById('statusMsg');
    const manualBtn = document.getElementById('manualBtn');
    const retryBtn = document.getElementById('retryBtn');
    const p1 = document.getElementById('p1'), p2 = document.getElementById('p2'), p3 = document.getElementById('p3');
    const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    const calcEAR = (eye) => (dist(eye[1], eye[5]) + dist(eye[2], eye[4])) / (2.0 * dist(eye[0], eye[3]) + 1e-6);
    const setStatus = (msg, cls) => {{ statusEl.textContent = msg; statusEl.className = 'status' + (cls ? ' ' + cls : ''); }};
    function normDesc(raw) {{
      let n = 0; for (let i = 0; i < raw.length; i++) n += raw[i] * raw[i]; n = Math.sqrt(n);
      const a = []; for (let i = 0; i < 128; i++) a.push(n > 0 ? raw[i] / n : raw[i]); return a;
    }}
    function snap() {{
      const c = document.createElement('canvas');
      c.width = 320; c.height = Math.round((video.videoHeight / (video.videoWidth || 1)) * 320) || 240;
      c.getContext('2d').drawImage(video, 0, 0, c.width, c.height);
      return c.toDataURL('image/jpeg', 0.8);
    }}
    function isValidDesc(arr) {{
      if (!arr || arr.length !== 128) return false;
      let mn = Infinity, mx = -Infinity, s2 = 0;
      for (let i = 0; i < 128; i++) {{
        const v = arr[i];
        if (!Number.isFinite(v)) return false;
        if (v < mn) mn = v;
        if (v > mx) mx = v;
        s2 += v * v;
      }}
      return s2 > 1e-6 && (mx - mn) >= 0.05;
    }}
    let cpuSwitched = false;
    let lastExtractDiag = '';
    const MODEL_URI = '/face-models/v2';
    const sharedCanvas = document.createElement('canvas');
    function frameCanvas() {{
      if (!video || !video.videoWidth || !video.videoHeight || video.readyState < 2) return null;
      if (sharedCanvas.width !== video.videoWidth || sharedCanvas.height !== video.videoHeight) {{
        sharedCanvas.width = video.videoWidth;
        sharedCanvas.height = video.videoHeight;
      }}
      sharedCanvas.getContext('2d', {{ willReadFrequently: true }}).drawImage(video, 0, 0, sharedCanvas.width, sharedCanvas.height);
      return sharedCanvas;
    }}
    async function extractDesc(opts) {{
      const c = frameCanvas();
      if (!c) {{ lastExtractDiag = 'video_not_ready'; return null; }}
      const oPrimary = opts || new faceapi.TinyFaceDetectorOptions({{ inputSize: 192, scoreThreshold: 0.25 }});
      const oFallback = new faceapi.TinyFaceDetectorOptions({{ inputSize: 224, scoreThreshold: 0.22 }});
      try {{
        let dets = await faceapi.detectAllFaces(c, oPrimary).withFaceLandmarks().withFaceDescriptors();
        if (!dets || !dets.length) {{
          dets = await faceapi.detectAllFaces(c, oFallback).withFaceLandmarks().withFaceDescriptors();
        }}
        let d = dets && dets.length ? dets[0] : null;
        let desc = d && d.descriptor ? normDesc(d.descriptor) : null;
        if (!d) {{
          lastExtractDiag = `no_face_det(${{faceapi.tf?.getBackend?.() || '?'}})`;
          return null;
        }}
        if (!isValidDesc(desc)) {{
          const arr = Array.isArray(desc) ? desc : [];
          const sp = arr.length === 128 ? (Math.max(...arr) - Math.min(...arr)).toFixed(3) : 'len=' + arr.length;
          lastExtractDiag = `collapsed_${{sp}}_${{faceapi.tf?.getBackend?.() || '?'}}`;
          if (!cpuSwitched) {{
            cpuSwitched = true;
            if (faceapi.tf && faceapi.tf.getBackend && faceapi.tf.getBackend() !== 'cpu') {{
              await faceapi.tf.setBackend('cpu');
              if (faceapi.tf.ready) await faceapi.tf.ready();
            }}
            await faceapi.nets.tinyFaceDetector.loadFromUri(MODEL_URI);
            await faceapi.nets.faceLandmark68Net.loadFromUri(MODEL_URI);
            await faceapi.nets.faceRecognitionNet.loadFromUri(MODEL_URI);
            let cpuDets = await faceapi.detectAllFaces(c, oPrimary).withFaceLandmarks().withFaceDescriptors();
            if (!cpuDets || !cpuDets.length) {{
              cpuDets = await faceapi.detectAllFaces(c, oFallback).withFaceLandmarks().withFaceDescriptors();
            }}
            d = cpuDets && cpuDets.length ? cpuDets[0] : null;
            desc = d && d.descriptor ? normDesc(d.descriptor) : null;
          }}
        }}
        if (isValidDesc(desc)) {{
          lastExtractDiag = 'ok';
          return desc;
        }}
        if (desc) {{
          const sp2 = (Math.max(...desc) - Math.min(...desc)).toFixed(3);
          lastExtractDiag = `invalid_spread=${{sp2}}_${{faceapi.tf?.getBackend?.() || '?'}}`;
        }} else {{
          lastExtractDiag = `empty_desc_${{faceapi.tf?.getBackend?.() || '?'}}`;
        }}
        return null;
      }} catch (err) {{
        lastExtractDiag = 'err:' + (err?.message || String(err));
        return null;
      }}
    }}
    let manualCaptureRequested = false;
    manualBtn.addEventListener('click', () => {{ manualCaptureRequested = true; }});
    async function scan() {{
      retryBtn.style.display = 'none'; manualBtn.style.display = 'none';
      p1.className = 'pill active'; p2.className = 'pill'; p3.className = 'pill';
      const collected = []; let frontSnap = ''; let stage = 'blink';
      let stageStart = Date.now(), manualShown = false;
      let closed = false, closedAt = 0, blinkDone = false, missStreak = 0;
      let baselineEar = 0, lastEar = 0, lastNose = 0.5, firstTurnDir = '';
      const initEars = [];
      const fastOpts = new faceapi.TinyFaceDetectorOptions({{ inputSize: 192, scoreThreshold: 0.25 }});
      try {{
        const start = Date.now();
        while (stage !== 'done') {{
          if (Date.now() - start > 90000) {{
            const stepName = (stage === 'blink' && blinkDone) ? 'front_capture' : stage;
            throw new Error(`Timed out at ${{stepName}} (EAR ${{lastEar.toFixed(2)}}/${{baselineEar.toFixed(2)}}, turn ${{lastNose.toFixed(2)}}${{lastExtractDiag ? ', ' + lastExtractDiag : ''}}). Ensure bright lighting and try again.`);
          }}
          if (!manualShown && Date.now() - stageStart >= 6000) {{
            manualShown = true;
            manualBtn.style.display = 'inline-block';
          }}
          const c = frameCanvas();
          if (!c) {{ await new Promise(r => setTimeout(r, 80)); continue; }}
          const dets = await faceapi.detectAllFaces(c, fastOpts).withFaceLandmarks();
          if (!dets || !dets.length) {{
            missStreak++;
            if (missStreak >= 3) setStatus('No face detected. Look directly at camera.', 'err');
            await new Promise(r => setTimeout(r, 100));
            continue;
          }}
          missStreak = 0;
          if (dets.length > 1) {{ setStatus('Multiple faces detected. Only 1 person allowed.', 'err'); await new Promise(r => setTimeout(r, 150)); continue; }}
          const lm = dets[0].landmarks, pts = lm.positions;
          const ear = (calcEAR(lm.getLeftEye()) + calcEAR(lm.getRightEye())) / 2.0;
          const noseRatio = (pts[30].x - pts[0].x) / Math.max(1, pts[16].x - pts[0].x);
          lastEar = ear;
          lastNose = noseRatio;
          const forceThisStep = manualCaptureRequested;
          manualCaptureRequested = false;

          if (stage === 'blink') {{
            if (forceThisStep) {{
              blinkDone = true;
            }} else if (!blinkDone) {{
              if (initEars.length < 4) {{
                initEars.push(ear);
                if (initEars.length === 4) {{
                  const s = initEars.slice().sort((a, b) => a - b);
                  baselineEar = s[2];
                }}
                setStatus('Step 1/3: Calibrating eyes... look straight ahead', '');
              }} else {{
                if (ear >= baselineEar * 0.96 && ear <= 0.42) {{
                  baselineEar = baselineEar * 0.85 + ear * 0.15;
                }}
                const closeTh = Math.min(baselineEar * 0.93, baselineEar - 0.015);
                const reopenTh = Math.max(closeTh + 0.008, baselineEar * 0.95);
                if (ear <= closeTh) {{
                  if (!closed) closedAt = Date.now();
                  closed = true;
                  setStatus(`Blink detected (EAR ${{ear.toFixed(2)}})! Open eyes...`, 'ok');
                }} else if (closed && ear >= reopenTh) {{
                  blinkDone = true;
                  setStatus('Blink verified! Capturing front face...', 'ok');
                }} else {{
                  if (closed && Date.now() - closedAt > 2000) closed = false;
                  setStatus(`Step 1/3: BLINK slowly once (EAR ${{ear.toFixed(2)}} / target <= ${{closeTh.toFixed(2)}})`, '');
                }}
              }}
            }}
            if (blinkDone) {{
              const d = await extractDesc(fastOpts);
              if (d) {{
                collected.push(d); frontSnap = snap();
                p1.className = 'pill done'; p2.className = 'pill active';
                stage = 'left'; stageStart = Date.now(); manualShown = false; manualBtn.style.display = 'none';
              }} else {{
                setStatus(`Capturing front face... Hold still (${{lastExtractDiag || 'retrying'}})`, 'ok');
              }}
            }}
          }} else if (stage === 'left') {{
            if (forceThisStep || noseRatio > 0.54 || noseRatio < 0.46) {{
              const d = await extractDesc(fastOpts);
              if (d) {{
                firstTurnDir = noseRatio > 0.54 ? 'gt' : (noseRatio < 0.46 ? 'lt' : 'gt');
                collected.push(d);
                p2.className = 'pill done'; p3.className = 'pill active';
                stage = 'right'; stageStart = Date.now(); manualShown = false; manualBtn.style.display = 'none';
              }}
            }} else setStatus(`Step 2/3: Gently turn head slightly LEFT (turn ${{noseRatio.toFixed(2)}})`, '');
          }} else if (stage === 'right') {{
            const turnedOpposite = firstTurnDir === 'gt' ? (noseRatio < 0.46) : (noseRatio > 0.54);
            if (forceThisStep || turnedOpposite) {{
              const d = await extractDesc(fastOpts);
              if (d) {{ collected.push(d); p3.className = 'pill done'; manualBtn.style.display = 'none'; stage = 'done'; }}
            }} else setStatus(`Step 3/3: Gently turn head to OPPOSITE side (turn ${{noseRatio.toFixed(2)}})`, '');
          }}
          await new Promise(r => setTimeout(r, stage === 'blink' ? 10 : 35));
        }}
        setStatus('Saving your Face ID...', '');
        const avg = new Array(128).fill(0);
        for (let k = 0; k < 128; k++) avg[k] = collected.reduce((s, d) => s + d[k], 0) / collected.length;
        const r = await fetch('/meetings/register-face', {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ tenant_id: TENANT_ID, username: USERNAME, token: TOKEN, face_descriptor: normDesc(avg), face_descriptors: collected, face_photo_b64: frontSnap }})
        }});
        const res = await r.json();
        if (!r.ok) throw new Error(res.detail || 'Save failed');
        if (video.srcObject) video.srcObject.getTracks().forEach(t => t.stop());
        document.getElementById('regBox').style.display = 'none';
        document.getElementById('doneBox').style.display = 'block';
      }} catch (err) {{
        setStatus(err.message || String(err), 'err');
        retryBtn.style.display = 'inline-block';
      }}
    }}
    retryBtn.addEventListener('click', scan);
    (async () => {{
      if (ALREADY) return;
      try {{
        video.srcObject = await navigator.mediaDevices.getUserMedia({{ video: {{ facingMode: 'user', width: 640, height: 480 }} }});
        await video.play();
        setStatus('Loading face models...', '');
        try {{ if (faceapi.tf && faceapi.tf.ENV && faceapi.tf.ENV.set) faceapi.tf.ENV.set('WEBGL_FORCE_F16_TEXTURES', false); }} catch (_) {{}}
        await faceapi.nets.tinyFaceDetector.loadFromUri(MODEL_URI);
        await faceapi.nets.faceLandmark68Net.loadFromUri(MODEL_URI);
        await faceapi.nets.faceRecognitionNet.loadFromUri(MODEL_URI);
        scan();
      }} catch (e) {{
        setStatus('Camera/model error: ' + (e.message || e), 'err');
        retryBtn.style.display = 'inline-block';
      }}
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(
        content=html_doc,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@router.post("/register-face")
async def register_face_from_page(body: PageRegisterFacePayload):
    tid = body.tenant_id.strip().lower()
    uname = body.username.strip()
    if not verify_face_page_token(tid, uname, body.token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid face registration token.")
    db = get_db()
    if not is_tenant_active(db, tid):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is currently inactive.",
        )
    existing = db.users.find_one(
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"_id": 0, "username": 1, "face_registered": 1, "face_descriptor": 1},
    )
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")
    if existing.get("face_registered") and len(existing.get("face_descriptor") or []) == 128:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Face ID is already registered. Ask your administrator to reset Face ID before re-enrolling.",
        )
    res = register_student_face(
        db,
        tid,
        uname,
        face_descriptor=body.face_descriptor,
        face_descriptors=body.face_descriptors,
        face_photo_b64=body.face_photo_b64,
    )
    return {"success": True, **res}


_VOICE_PAGE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>Pre-Join Voice Verification</title>
  <style>
    *{box-sizing:border-box;}
    body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:20px;min-height:100vh;display:flex;align-items:center;justify-content:center;}
    .card{width:100%;max-width:500px;background:#1e293b;border:1px solid #334155;border-radius:18px;padding:26px 22px;text-align:center;box-shadow:0 24px 48px rgba(0,0,0,0.45);}
    .top-badge{display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:999px;font-size:11px;font-weight:700;text-transform:uppercase;background:rgba(59,130,246,0.16);color:#93c5fd;border:1px solid rgba(59,130,246,0.4);margin-bottom:10px;}
    h1{font-size:21px;margin:0 0 6px;}
    .sub{font-size:13px;color:#94a3b8;margin:0 0 16px;}
    .pills{display:flex;gap:8px;justify-content:center;margin-bottom:16px;flex-wrap:wrap;}
    .pill{font-size:12px;padding:6px 12px;border-radius:999px;background:#0f172a;color:#94a3b8;border:1px solid #334155;font-weight:700;}
    .pill.active{background:rgba(37,99,235,0.22);color:#93c5fd;border-color:#3b82f6;}
    .pill.done{background:rgba(16,185,129,0.22);color:#6ee7b7;border-color:#10b981;}
    .prompt-box{background:#0f172a;border:1px solid #334155;border-radius:12px;padding:16px;margin-bottom:14px;text-align:left;}
    .prompt-lbl{font-size:11px;font-weight:700;text-transform:uppercase;color:#64748b;letter-spacing:0.05em;margin-bottom:6px;}
    .prompt-text{font-size:16px;font-weight:600;color:#f8fafc;line-height:1.5;}
    .meter-wrap{height:10px;background:#0f172a;border:1px solid #334155;border-radius:999px;overflow:hidden;margin-bottom:12px;}
    .meter-fill{height:100%;width:0%;background:linear-gradient(90deg,#3b82f6,#10b981);transition:width 0.08s linear;}
    .transcript-box{background:#020617;border:1px dashed #334155;border-radius:10px;padding:10px 12px;min-height:44px;font-size:13px;color:#cbd5e1;margin-bottom:14px;text-align:left;}
    .transcript-lbl{font-size:11px;color:#64748b;margin-bottom:3px;display:block;}
    .status{margin:12px 0;padding:11px 13px;border-radius:10px;font-size:13px;line-height:1.45;background:rgba(59,130,246,0.14);color:#93c5fd;border:1px solid rgba(59,130,246,0.35);}
    .status.ok{background:rgba(16,185,129,0.15);color:#6ee7b7;border-color:rgba(16,185,129,0.4);}
    .status.err{background:rgba(239,68,68,0.15);color:#fca5a5;border-color:rgba(239,68,68,0.4);}
    .btn{width:100%;padding:13px 18px;border:none;border-radius:10px;font-size:15px;font-weight:700;cursor:pointer;display:block;transition:opacity 0.15s,background 0.15s;}
    .btn:disabled{opacity:0.55;cursor:not-allowed;}
    .btn-primary{background:#2563eb;color:#fff;}
    .btn-warn{background:#f59e0b;color:#0f172a;margin-top:8px;}
    .btn-success{background:#10b981;color:#fff;margin-top:10px;font-size:16px;}
    .btn-ghost{background:transparent;color:#94a3b8;border:1px solid #334155;margin-top:10px;font-size:13px;padding:10px 14px;}
    .foot{margin-top:14px;font-size:11px;color:#64748b;line-height:1.5;}
  </style>
</head>
<body>
  <div class="card">
    <div class="top-badge">__PROVIDER_LABEL__ &middot; Pre-Join Voice Check</div>
    <h1>Voice Enrollment &amp; Verification</h1>
    <p class="sub">__CANDIDATE_DISP__ (@__USERNAME__) &middot; __TENANT_ID__ &middot; Attempt __ATTEMPT_NUM__ of __MAX_ATTEMPTS__</p>
    <div class="pills">
      <span id="pSpeak" class="pill active">1. Enroll Voice</span>
      <span id="pVerify" class="pill">2. Verify</span>
    </div>
    <div class="prompt-box">
      <div class="prompt-lbl">Please read this sentence aloud clearly:</div>
      <div class="prompt-text">"My name is __CANDIDATE_DISP__ and I am ready for the test"</div>
    </div>
    <div class="meter-wrap"><div id="meterFill" class="meter-fill"></div></div>
    <div class="transcript-box">
      <span class="transcript-lbl">Live Speech Heard:</span>
      <span id="transcriptText">Tap the button below and speak the sentence above.</span>
    </div>
    <div id="statusMsg" class="status">Required before opening __PROVIDER_LABEL__ for this attempt.</div>
    <button id="startBtn" type="button" class="btn btn-primary">Tap &amp; Speak to Verify Voice</button>
    <button id="stopBtn" type="button" class="btn btn-warn" style="display:none;">Done Speaking &mdash; Verify Now</button>
    <div id="doneBox" style="display:none;">
      <button id="joinMeetingBtn" type="button" class="btn btn-success">Start Interview &rarr;</button>
      <button id="reRecordBtn" type="button" class="btn btn-ghost">Re-record Voice Sample</button>
    </div>
    <p class="foot">Your voice sample is verified before joining so only you can speak during the live interview.</p>
  </div>
  <script>
  (() => {
    const CFG = __CONFIG_JSON__;
    const pSpeak = document.getElementById('pSpeak');
    const pVerify = document.getElementById('pVerify');
    const meterFill = document.getElementById('meterFill');
    const transcriptEl = document.getElementById('transcriptText');
    const statusMsg = document.getElementById('statusMsg');
    const startBtn = document.getElementById('startBtn');
    const stopBtn = document.getElementById('stopBtn');
    const doneBox = document.getElementById('doneBox');
    const joinBtn = document.getElementById('joinMeetingBtn');
    const reRecordBtn = document.getElementById('reRecordBtn');

    const isMobile = /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini/i.test(navigator.userAgent || '')
      || ((navigator.maxTouchPoints || 0) > 1 && window.innerWidth < 900);

    let audioCtx = null;
    let micStream = null;
    let procNode = null;
    let sttWs = null;
    let speechRec = null;
    let sttSource = 'deepgram';
    let pcmChunks = [];
    let totalSamples = 0;
    let finalizedText = '';
    let interimText = '';
    let isRecording = false;
    let isSubmitting = false;
    let autoSubmitTimer = null;
    let maxCapTimer = null;
    let verifiedJoinUrl = '';

    function setStatus(text, kind) {
      statusMsg.textContent = text;
      statusMsg.className = 'status' + (kind ? ' ' + kind : '');
    }

    function normalizeWords(text) {
      return String(text || '')
        .toLowerCase()
        .replace(/\\bi['’]m\\b/g, 'i am')
        .replace(/\\bname['’]s\\b/g, 'name is')
        .replace(/\\biam\\b/g, 'i am')
        .replace(/\\b4\\b/g, 'for')
        .replace(/[^a-z0-9\\s]/g, ' ')
        .trim()
        .split(/\\s+/)
        .filter(Boolean);
    }

    function clientPhraseMatches(transcript) {
      const words = normalizeWords(transcript);
      if (words.length < 3) return false;
      const wset = new Set(words);
      const hasReady = wset.has('ready');
      const hasTest = wset.has('test') || wset.has('tests') || wset.has('testing');
      if (!hasReady || !hasTest) return false;
      if (isMobile) return words.length >= 4;
      const nameWords = normalizeWords(CFG.candidateName).filter(w => w.length >= 2);
      const hasAnchor = wset.has('my') || wset.has('name') || wset.has('am');
      if (!hasAnchor) return false;
      if (!nameWords.length) return words.length >= 6;
      return nameWords.some(nw => words.some(sw => sw === nw || (nw.length >= 3 && sw.startsWith(nw.slice(0, 3)))));
    }

    function downsampleTo16k(float32, inputSr) {
      if (inputSr === 16000) {
        const out = new Int16Array(float32.length);
        for (let i = 0; i < float32.length; i++) {
          const s = Math.max(-1, Math.min(1, float32[i]));
          out[i] = s < 0 ? s * 32768 : s * 32767;
        }
        return out;
      }
      const ratio = inputSr / 16000;
      const newLen = Math.max(1, Math.round(float32.length / ratio));
      const out = new Int16Array(newLen);
      for (let i = 0; i < newLen; i++) {
        const pos = i * ratio;
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const s0 = float32[idx] || 0;
        const s1 = float32[Math.min(float32.length - 1, idx + 1)] || s0;
        const v = Math.max(-1, Math.min(1, s0 + (s1 - s0) * frac));
        out[i] = v < 0 ? v * 32768 : v * 32767;
      }
      return out;
    }

    function encodeWav16k(chunks, sampleCount) {
      const buf = new ArrayBuffer(44 + sampleCount * 2);
      const view = new DataView(buf);
      const writeStr = (off, str) => {
        for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
      };
      writeStr(0, 'RIFF');
      view.setUint32(4, 36 + sampleCount * 2, true);
      writeStr(8, 'WAVE');
      writeStr(12, 'fmt ');
      view.setUint32(16, 16, true);
      view.setUint16(20, 1, true);
      view.setUint16(22, 1, true);
      view.setUint32(24, 16000, true);
      view.setUint32(28, 32000, true);
      view.setUint16(32, 2, true);
      view.setUint16(34, 16, true);
      writeStr(36, 'data');
      view.setUint32(40, sampleCount * 2, true);
      const pcmOut = new Int16Array(buf, 44);
      let off = 0;
      for (const ch of chunks) {
        pcmOut.set(ch, off);
        off += ch.length;
      }
      return new Blob([buf], { type: 'audio/wav' });
    }

    function cleanupCapture() {
      if (autoSubmitTimer) { clearTimeout(autoSubmitTimer); autoSubmitTimer = null; }
      if (maxCapTimer) { clearTimeout(maxCapTimer); maxCapTimer = null; }
      try { if (speechRec) speechRec.stop(); } catch (_) {}
      speechRec = null;
      try { if (sttWs && sttWs.readyState <= 1) sttWs.close(); } catch (_) {}
      sttWs = null;
      try { if (procNode) procNode.disconnect(); } catch (_) {}
      procNode = null;
      try { if (audioCtx) audioCtx.close(); } catch (_) {}
      audioCtx = null;
      if (micStream) {
        micStream.getTracks().forEach(t => { try { t.stop(); } catch (_) {} });
        micStream = null;
      }
      isRecording = false;
      meterFill.style.width = '0%';
    }

    function maybeScheduleAutoVerify() {
      if (!isRecording || isSubmitting || autoSubmitTimer) return;
      const combined = (finalizedText + ' ' + interimText).trim();
      transcriptEl.textContent = combined || 'Listening...';
      if (clientPhraseMatches(combined) && totalSamples >= 25600) {
        setStatus('Sentence matched! Saving your voiceprint and passing Verify step...', '');
        pSpeak.className = 'pill done';
        pSpeak.textContent = '1. Voice Enrolled ✓';
        autoSubmitTimer = setTimeout(() => { void finishAndEnroll(); }, 500);
      }
    }

    function startWebSpeechFallback() {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) return;
      try {
        sttSource = 'web_speech';
        speechRec = new SR();
        speechRec.lang = 'en-US';
        speechRec.interimResults = true;
        speechRec.continuous = true;
        speechRec.onresult = (ev) => {
          let fin = '';
          let inter = '';
          for (let i = 0; i < ev.results.length; i++) {
            const txt = (ev.results[i][0] && ev.results[i][0].transcript) || '';
            if (ev.results[i].isFinal) fin += ' ' + txt;
            else inter += ' ' + txt;
          }
          finalizedText = fin.trim();
          interimText = inter.trim();
          maybeScheduleAutoVerify();
        };
        speechRec.onerror = () => {};
        speechRec.start();
      } catch (_) {}
    }

    async function startRecording() {
      if (isRecording || isSubmitting) return;
      verifiedJoinUrl = '';
      doneBox.style.display = 'none';
      pSpeak.className = 'pill active';
      pSpeak.textContent = '1. Enroll Voice';
      pVerify.className = 'pill';
      pVerify.textContent = '2. Verify';
      pcmChunks = [];
      totalSamples = 0;
      finalizedText = '';
      interimText = '';
      transcriptEl.textContent = 'Listening... speak clearly now.';
      setStatus('Listening... Read: "My name is ' + CFG.candidateName + ' and I am ready for the test"', '');

      try {
        micStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
        });
      } catch (err) {
        setStatus('Microphone permission is required. Please allow mic access and tap again.', 'err');
        return;
      }

      const AC = window.AudioContext || window.webkitAudioContext;
      audioCtx = new AC();
      if (audioCtx.state === 'suspended') {
        try { await audioCtx.resume(); } catch (_) {}
      }
      const srcNode = audioCtx.createMediaStreamSource(micStream);
      procNode = audioCtx.createScriptProcessor(4096, 1, 1);
      isRecording = true;
      startBtn.style.display = 'none';
      stopBtn.style.display = 'block';
      stopBtn.disabled = false;

      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = proto + '//' + window.location.host + '/ws/voice-check-stt?tenant_id='
        + encodeURIComponent(CFG.tenantId) + '&username=' + encodeURIComponent(CFG.username)
        + '&token=' + encodeURIComponent(CFG.token) + '&sample_rate=16000';
      let wsReady = false;
      try {
        sttWs = new WebSocket(wsUrl);
        sttWs.binaryType = 'arraybuffer';
        sttWs.onmessage = (ev) => {
          try {
            const msg = JSON.parse(ev.data || '{}');
            if (msg.type === 'connected') {
              wsReady = true;
              sttSource = 'deepgram';
            } else if (msg.type === 'fallback') {
              wsReady = false;
              startWebSpeechFallback();
            } else if (msg.type === 'transcript') {
              const t = String(msg.transcript || '').trim();
              if (msg.is_final) {
                if (t) finalizedText = (finalizedText + ' ' + t).trim();
                interimText = '';
              } else {
                interimText = t;
              }
              maybeScheduleAutoVerify();
            }
          } catch (_) {}
        };
        sttWs.onerror = () => { if (!wsReady && isRecording) startWebSpeechFallback(); };
      } catch (_) {
        startWebSpeechFallback();
      }

      procNode.onaudioprocess = (ev) => {
        if (!isRecording) return;
        const input = ev.inputBuffer.getChannelData(0);
        let sum = 0;
        for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
        const rms = Math.sqrt(sum / Math.max(1, input.length));
        meterFill.style.width = Math.min(100, Math.round(rms * 420)) + '%';

        const int16 = downsampleTo16k(input, audioCtx.sampleRate || 16000);
        pcmChunks.push(int16);
        totalSamples += int16.length;
        if (wsReady && sttWs && sttWs.readyState === WebSocket.OPEN) {
          try { sttWs.send(int16.buffer); } catch (_) {}
        }
      };

      srcNode.connect(procNode);
      procNode.connect(audioCtx.destination);
      maxCapTimer = setTimeout(() => { if (isRecording) void finishAndEnroll(); }, 12000);
    }

    async function finishAndEnroll() {
      if (isSubmitting) return;
      if (totalSamples < 19200) {
        cleanupCapture();
        stopBtn.style.display = 'none';
        startBtn.style.display = 'block';
        startBtn.textContent = 'Try Speaking Again';
        setStatus('Recording was too short. Please hold the mic on and read the full sentence clearly.', 'err');
        return;
      }

      const chunksCopy = pcmChunks.slice();
      const samplesCopy = totalSamples;
      const transcriptVal = (finalizedText + ' ' + interimText).trim();
      cleanupCapture();
      isSubmitting = true;
      stopBtn.disabled = true;
      stopBtn.style.display = 'none';
      pSpeak.className = 'pill done';
      pSpeak.textContent = '1. Enroll Voice ✓';
      pVerify.className = 'pill active';
      pVerify.textContent = '2. Verify (Checking...)';
      setStatus('Verifying your spoken sentence and enrolling voiceprint...', '');

      try {
        const wavBlob = encodeWav16k(chunksCopy, samplesCopy);
        const fd = new FormData();
        fd.append('tenant_id', CFG.tenantId);
        fd.append('username', CFG.username);
        fd.append('token', CFG.token);
        fd.append('spoken_transcript', transcriptVal);
        fd.append('is_mobile', isMobile ? 'true' : 'false');
        fd.append('stt_source', sttSource);
        fd.append('audio', wavBlob, 'voice_check.wav');

        const resp = await fetch('/meetings/enroll-voice', { method: 'POST', body: fd });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data.verified || !data.enrolled || !data.join_url) {
          const msg = data.detail || 'Voice verification failed. Please speak the full sentence clearly and try again.';
          pVerify.className = 'pill';
          pVerify.textContent = '2. Verify';
          pSpeak.className = 'pill active';
          pSpeak.textContent = '1. Enroll Voice';
          setStatus(msg, 'err');
          startBtn.style.display = 'block';
          startBtn.textContent = 'Try Speaking Again';
          return;
        }

        verifiedJoinUrl = data.join_url;
        if (data.transcript) transcriptEl.textContent = data.transcript;
        pSpeak.className = 'pill done';
        pSpeak.textContent = '1. Enroll Voice ✓';
        pVerify.className = 'pill done';
        pVerify.textContent = '2. Verify ✓ Passed';
        setStatus('Verify Passed! Click "Start Interview" below to open ' + CFG.providerLabel + '.', 'ok');
        startBtn.style.display = 'none';
        doneBox.style.display = 'block';
        joinBtn.disabled = false;
        joinBtn.textContent = 'Start Interview (' + CFG.providerLabel + ') →';
      } catch (err) {
        pVerify.className = 'pill';
        pVerify.textContent = '2. Verify';
        setStatus('Network error while verifying voice. Please try again.', 'err');
        startBtn.style.display = 'block';
        startBtn.textContent = 'Try Speaking Again';
      } finally {
        isSubmitting = false;
      }
    }

    startBtn.addEventListener('click', () => { void startRecording(); });
    stopBtn.addEventListener('click', () => { void finishAndEnroll(); });
    reRecordBtn.addEventListener('click', () => { void startRecording(); });
    joinBtn.addEventListener('click', () => {
      if (!verifiedJoinUrl) return;
      joinBtn.disabled = true;
      joinBtn.textContent = 'Starting Interview & Opening ' + CFG.providerLabel + '...';
      window.location.assign(verifiedJoinUrl);
    });
  })();
  </script>
</body>
</html>"""


@router.get("/voice-register-page", response_class=HTMLResponse)
async def meeting_voice_register_page(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    token: Optional[str] = Query(default=None),
):
    """Standalone per-attempt Voice Enrollment & Verification page prior to opening Zoom/Meet/Teams."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    if not is_tenant_active(db, tid):
        return _render_gate_page(
            headline="Organization Inactive",
            message="This organization has been deactivated by the platform administrator. Interviews are currently unavailable.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Organization Inactive",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=404, detail="Student not found.")

    disp = (user.get("name") or uname).strip()
    launch_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}"
    tok = (token or "").strip()
    if not verify_voice_page_token(tid, uname, tok):
        return _render_gate_page(
            headline="Voice Check Link Expired",
            message="This pre-join voice verification link has expired or is invalid. Launch again to generate a fresh link.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Link Expired",
            badge_color="#f59e0b",
            action_url=launch_url,
            action_label="Refresh Voice Check Link",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    effective = resolve_effective_student_settings(db, tid, group_id=user.get("group_id"), student_doc=user)
    attempts_taken = int(user.get("attempts_taken", 0))
    max_attempts = int(effective.get("max_attempts", user.get("max_attempts", 3)))
    sched = resolve_student_timetable(db, tid, user)
    provider = _resolve_meeting_provider(db, tid, sched)
    provider_label = _PROVIDER_LABELS.get(provider, "Meeting")

    if user.get("is_terminated") or attempts_taken >= max_attempts or not sched.get("can_take_exam") or not user.get("face_registered"):
        return RedirectResponse(url=launch_url, status_code=status.HTTP_302_FOUND)

    import json as _json

    cfg_json = _json.dumps(
        {
            "tenantId": tid,
            "username": uname,
            "token": tok,
            "candidateName": disp,
            "provider": provider,
            "providerLabel": provider_label,
        }
    )
    html_doc = (
        _VOICE_PAGE_TEMPLATE
        .replace("__PROVIDER_LABEL__", html.escape(provider_label))
        .replace("__CANDIDATE_DISP__", html.escape(disp))
        .replace("__USERNAME__", html.escape(uname))
        .replace("__TENANT_ID__", html.escape(tid))
        .replace("__ATTEMPT_NUM__", str(min(attempts_taken + 1, max(1, max_attempts))))
        .replace("__MAX_ATTEMPTS__", str(max(1, max_attempts)))
        .replace("__CONFIG_JSON__", cfg_json)
    )
    return HTMLResponse(
        content=html_doc,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@router.post("/enroll-voice")
async def enroll_voice_from_page(
    tenant_id: str = Form(...),
    username: str = Form(...),
    token: str = Form(...),
    spoken_transcript: str = Form(""),
    is_mobile: bool = Form(False),
    stt_source: str = Form(""),
    audio: UploadFile = File(...),
):
    """Verify spoken phrase and enroll voiceprint on every pre-join attempt, issuing a one-attempt voice_pass."""
    tid = tenant_id.strip().lower()
    uname = username.strip()
    if not verify_voice_page_token(tid, uname, token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired voice verification token.")
    db = get_db()
    if not is_tenant_active(db, tid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization is currently inactive.")

    user = db.users.find_one(
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"_id": 0, "username": 1, "name": 1, "is_terminated": 1, "termination_reason": 1},
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")
    if user.get("is_terminated"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=user.get("termination_reason") or "Access has been terminated.",
        )

    disp = (user.get("name") or uname).strip()
    raw = await audio.read()
    res = await verify_and_enroll_voice_sample(
        db=db,
        tenant_id=tid,
        username=uname,
        audio_bytes=raw,
        student_name=disp,
        spoken_transcript=spoken_transcript,
        is_mobile=bool(is_mobile),
        stt_source=stt_source,
        require_enrolled=True,
    )

    nonce = secrets.token_urlsafe(18)
    await asyncio.to_thread(
        db.users.update_one,
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"$set": {"voice_pass_nonce": nonce, "voice_registered": True}},
    )
    voice_pass = sign_voice_pass_token(tid, uname, nonce)
    join_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}&voice_pass={quote(voice_pass)}"
    return {
        **res,
        "voice_pass": voice_pass,
        "join_url": join_url,
    }


@router.post("/bot-audio-chunk")
async def ingest_bot_audio_chunk(
    background_tasks: BackgroundTasks,
    payload: dict = Body(...),
    x_bot_secret: Optional[str] = Header(default=None),
):
    """Analyze live candidate PCM audio chunks forwarded from Zoom/Meet/Teams bot-worker."""
    _verify_bot_secret(x_bot_secret)
    db = get_db()
    tid = str(payload.get("tenant_id") or "default").strip().lower()
    uname = str(payload.get("username") or "").strip()
    sid = str(payload.get("session_id") or "").strip()
    pcm_b64 = str(payload.get("pcm_b64") or "").strip()
    if not uname or not sid or not pcm_b64:
        return {"ok": True, "alerts": [], "should_terminate": False}

    try:
        sr = max(8000, min(48000, int(payload.get("sample_rate") or 16000)))
    except Exception:
        sr = 16000
    snapshot_b64 = payload.get("snapshot_b64")
    if not isinstance(snapshot_b64, str) or not snapshot_b64.strip():
        snapshot_b64 = None

    sess = await asyncio.to_thread(
        db.exam_sessions.find_one,
        {"tenant_id": tid, "username": uname, "session_id": sid},
        {"_id": 0, "status": 1},
    )
    if not sess or sess.get("status") in ("completed", "terminated", "abandoned"):
        release_bot_session_monitor(tid, uname, sid)
        return {"ok": True, "alerts": [], "should_terminate": False, "ended": True}

    try:
        pcm_bytes = base64.b64decode(pcm_b64, validate=False)
    except Exception:
        return {"ok": True, "alerts": [], "should_terminate": False}
    if not pcm_bytes:
        return {"ok": True, "alerts": [], "should_terminate": False}

    org = await asyncio.to_thread(get_org_exam_settings, db, tid)
    max_w = int((org or {}).get("max_warnings", 5))
    monitor = await asyncio.to_thread(
        acquire_bot_session_monitor,
        db,
        tid,
        uname,
        sid,
        max_warnings=max_w,
    )
    alerts = await monitor.process_pcm_chunk(
        db,
        pcm_bytes,
        source_sr=sr,
        snapshot_b64=snapshot_b64,
        match_threshold=0.67,
    )
    if alerts:
        log.info(
            "[BotAudio] Alerts triggered for %s/%s (sid=%s): %s",
            tid,
            uname,
            sid,
            [a.get("event") for a in alerts],
        )
        admin_ws_manager.schedule_broadcast(db, tid)

    should_terminate = any(bool(a.get("should_terminate")) for a in alerts)
    if should_terminate:
        term_ev = next((a for a in alerts if a.get("should_terminate")), {})
        ev_label = "Voice Identity Mismatch" if term_ev.get("event") == "voice_mismatch" else "Multiple Speakers Detected"
        end_exam_session(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            completed=False,
            termination_reason=f"Exceeded maximum proctoring warnings ({max_w}) - {ev_label}",
        )
        release_bot_session_monitor(tid, uname, sid)
        await stop_bot_worker_session(tid, uname)
        if db.submissions.count_documents({"tenant_id": tid, "username": uname, "session_id": sid}) > 0:
            background_tasks.add_task(run_session_ai_evaluation_task, tid, uname, sid)

    return {"ok": True, "alerts": alerts, "should_terminate": should_terminate}


@router.post("/bot-frame")
async def ingest_bot_frame(
    payload: dict = Body(...),
    x_bot_secret: Optional[str] = Header(default=None),
):
    """Receive live camera/screen JPEG frames from bot-worker and relay to WebSocket viewers."""
    _verify_bot_secret(x_bot_secret)
    tid = str(payload.get("tenant_id") or "default").strip()
    uname = str(payload.get("username") or "").strip()
    cam = payload.get("camera_frame")
    scr = payload.get("screen_frame")
    if uname and cam:
        await screen_manager.broadcast_camera_frame(tid, uname, cam)
    if uname and scr:
        await screen_manager.broadcast_screen_frame(tid, uname, scr)
    return {"ok": True}


@router.post("/bot-webrtc-signal")
async def handle_bot_webrtc_signal(
    payload: dict = Body(...),
    x_bot_secret: Optional[str] = Header(default=None),
):
    """Relay WebRTC intercom offers, ICE candidates, and bot online state to Admin viewers."""
    from app.realtime.webrtc_signaling import signaling_manager

    _verify_bot_secret(x_bot_secret)
    tid = str(payload.get("tenant_id") or "default").strip()
    uname = str(payload.get("username") or "").strip()
    signal = payload.get("signal")
    if uname and isinstance(signal, dict):
        await signaling_manager.relay_from_bot(tid, uname, signal)
    return {"ok": True}


@router.post("/bot-callback")
async def handle_bot_callback(
    background_tasks: BackgroundTasks,
    payload: dict = Body(...),
    x_bot_secret: Optional[str] = Header(default=None),
):
    """Receive bot lifecycle, progress, proctoring, and completion payloads from bot-worker."""
    _verify_bot_secret(x_bot_secret)
    db = get_db()
    event = str(payload.get("event") or "")
    tid = str(payload.get("tenant_id") or "default").strip()
    uname = str(payload.get("username") or "").strip()
    sid = str(payload.get("session_id") or "").strip()
    now = datetime.now(timezone.utc).isoformat()

    detail_msg = str(payload.get("reason") or payload.get("error") or "").strip()
    failure_code = str(payload.get("failure_code") or "").strip()

    if event == "status":
        bot_st = str(payload.get("status") or "active")
        upd: Dict[str, Any] = {
            "bot_status": bot_st,
            "status": "active" if bot_st == "in_progress" else bot_st,
            "updated_at": now,
        }
        if detail_msg:
            upd["bot_error"] = detail_msg
            upd["failure_reason"] = detail_msg
        if failure_code:
            upd["failure_code"] = failure_code
        if bot_st in ("failed", "aborted", "unavailable"):
            upd["is_live"] = False
            release_bot_session_monitor(tid, uname, sid)
            if sid:
                refund_failed_attempt_if_eligible(
                    db,
                    tid,
                    uname,
                    sid,
                    reason=detail_msg or f"Bot status reported {bot_st}.",
                    failure_code=failure_code or bot_st,
                )
                _trigger_technical_recovery_email_if_needed(
                    db,
                    background_tasks,
                    tenant_id=tid,
                    username=uname,
                    session_id=sid,
                    status_val=bot_st,
                )
        db.live_exams.update_one(
            {"tenant_id": tid, "username": uname, "session_id": sid},
            {"$set": upd},
        )
        admin_ws_manager.schedule_broadcast(db, tid)
    elif event == "progress":
        q_idx = int(payload.get("question_index") or 0)
        db.live_exams.update_one(
            {"tenant_id": tid, "username": uname, "session_id": sid},
            {
                "$set": {
                    "question_index": q_idx + 1,
                    "answered_count": q_idx,
                    "current_question_text": payload.get("question_text") or "",
                    "bot_status": "in_progress",
                    "updated_at": now,
                }
            },
        )
        admin_ws_manager.schedule_broadcast(db, tid)
    elif event == "question_answer":
        qid = int(payload.get("question_id") or payload.get("question_order") or 1)
        q_order = int(payload.get("question_order") or 1)
        total_q = int(payload.get("total_questions") or q_order)
        ans_cnt = int(payload.get("answered_count") or q_order)
        submit_question_answer(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            question_id=qid,
            question_text=str(payload.get("question_text") or payload.get("question") or ""),
            question_category=str(payload.get("category") or "Technical"),
            answer=str(payload.get("answer") or ""),
            answered_count=ans_cnt,
            next_question_index=min(total_q, ans_cnt + 1),
            question_order=q_order,
            allow_finalized_flush=True,
        )
    elif event == "proctor":
        org = get_org_exam_settings(db, tid)
        max_w = int(org.get("max_warnings", 5))
        res = record_proctor_event(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            event_type=str(payload.get("proctor_event") or "alert"),
            detail=str(payload.get("detail") or ""),
            snapshot_b64=payload.get("snapshot_b64"),
            max_warnings=max_w,
        )
        if res.get("should_terminate") and sid:
            end_exam_session(
                db=db,
                tenant_id=tid,
                username=uname,
                session_id=sid,
                completed=False,
                termination_reason=f"Exceeded maximum proctoring warnings ({max_w})",
            )
            await stop_bot_worker_session(tid, uname)
            if db.submissions.count_documents({"tenant_id": tid, "username": uname, "session_id": sid}) > 0:
                background_tasks.add_task(run_session_ai_evaluation_task, tid, uname, sid)
    elif event == "completed":
        from app.realtime.webrtc_signaling import signaling_manager

        owns_live = bool(
            db.live_exams.find_one({"tenant_id": tid, "username": uname, "session_id": sid}, {"_id": 1})
        )
        if uname and owns_live:
            await signaling_manager.unregister_bot(tid, uname)
        answers = payload.get("answers") or []
        for idx, ans in enumerate(answers):
            qid = int(ans.get("question_id") or (idx + 1))
            q_order = int(ans.get("question_order") or (idx + 1))
            submit_question_answer(
                db=db,
                tenant_id=tid,
                username=uname,
                session_id=sid,
                question_id=qid,
                question_text=str(ans.get("question_text") or ans.get("question") or ""),
                question_category=str(ans.get("category") or "Technical"),
                answer=str(ans.get("answer") or ""),
                answered_count=idx + 1,
                next_question_index=idx + 1,
                question_order=q_order,
                allow_finalized_flush=True,
            )
        video_file = payload.get("video_file")
        audio_file = payload.get("audio_file")
        reported_dur = int(payload.get("duration_sec") or 0)
        if video_file:
            v_meta = await asyncio.to_thread(
                finalize_recording_file,
                settings.uploads_dir,
                str(video_file),
                reported_duration_sec=reported_dur,
                audio_source_rel=str(audio_file) if audio_file else None,
            )
            db.exam_recordings.update_one(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {
                    "$set": {
                        "tenant_id": tid,
                        "username": uname,
                        "session_id": sid,
                        "video_file": video_file,
                        "duration_sec": v_meta["duration_sec"],
                        "size_mb": v_meta["size_mb"] or float(payload.get("size_mb") or 0.0),
                        "has_audio": v_meta["has_audio"],
                        "seekable_fixed": v_meta["seekable_fixed"],
                        "corrupted": v_meta["corrupted"],
                        "submitted_at": now,
                    }
                },
                upsert=True,
            )
            db.submissions.update_many(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {"$set": {"has_video": True, "video_file": video_file}},
            )
        screen_file = payload.get("screen_file")
        if screen_file:
            audio_src = str(audio_file or video_file or "") or None
            s_meta = await asyncio.to_thread(
                finalize_recording_file,
                settings.uploads_dir,
                str(screen_file),
                reported_duration_sec=reported_dur,
                audio_source_rel=audio_src,
            )
            db.screen_recordings.update_one(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {
                    "$set": {
                        "tenant_id": tid,
                        "username": uname,
                        "session_id": sid,
                        "video_file": screen_file,
                        "duration_sec": s_meta["duration_sec"],
                        "size_mb": s_meta["size_mb"] or float(payload.get("screen_size_mb") or 0.0),
                        "has_audio": s_meta["has_audio"],
                        "seekable_fixed": s_meta["seekable_fixed"],
                        "corrupted": s_meta["corrupted"],
                        "submitted_at": now,
                    }
                },
                upsert=True,
            )
            db.submissions.update_many(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {"$set": {"has_screen": True, "screen_file": screen_file}},
            )
        if audio_file:
            temp_aud = safe_uploads_subpath(settings.uploads_dir, str(audio_file))
            if temp_aud is not None and temp_aud.exists():
                temp_aud.unlink(missing_ok=True)
        bot_status_final = str(payload.get("status") or "completed")
        existing_sess = (
            db.exam_sessions.find_one(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {"_id": 0, "status": 1},
            )
            if sid
            else None
        )
        was_terminated = bool(existing_sess and existing_sess.get("status") == "terminated")
        is_technical_exit = bot_status_final in ("failed", "no_show", "aborted", "unavailable") and not was_terminated
        resolved_code = failure_code or (bot_status_final if is_technical_exit else "")
        resolved_reason = detail_msg or (f"Bot exited with status: {bot_status_final}" if is_technical_exit else "")
        end_exam_session(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            completed=(not is_technical_exit and not was_terminated),
            termination_reason="",
        )
        if sid and bot_status_final in ("failed", "aborted", "unavailable") and not answers and not was_terminated:
            refund_failed_attempt_if_eligible(
                db,
                tid,
                uname,
                sid,
                reason=resolved_reason,
                failure_code=resolved_code,
            )
        if sid and is_technical_exit:
            db.exam_sessions.update_one(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {"$set": {"failure_reason": resolved_reason, "failure_code": resolved_code, "updated_at": now}},
            )
        effective_bot_status = "terminated" if was_terminated and bot_status_final == "aborted" else bot_status_final
        live_final_upd: Dict[str, Any] = {"bot_status": effective_bot_status, "updated_at": now}
        if is_technical_exit:
            live_final_upd["bot_error"] = resolved_reason
            live_final_upd["failure_reason"] = resolved_reason
            live_final_upd["failure_code"] = resolved_code
        db.live_exams.update_one(
            {"tenant_id": tid, "username": uname, "session_id": sid},
            {"$set": live_final_upd},
        )
        if is_technical_exit and resolved_reason:
            db.session_logs.insert_one(
                {
                    "tenant_id": tid,
                    "username": uname,
                    "session_id": sid,
                    "action": f"bot_{bot_status_final}",
                    "details": resolved_reason,
                    "timestamp": now,
                }
            )
        admin_ws_manager.schedule_broadcast(db, tid)
        release_bot_session_monitor(tid, uname, sid)
        if bot_status_final in ("failed", "aborted", "unavailable") and not was_terminated:
            _trigger_technical_recovery_email_if_needed(
                db,
                background_tasks,
                tenant_id=tid,
                username=uname,
                session_id=sid,
                status_val=bot_status_final,
            )
        if answers or (sid and db.submissions.count_documents({"tenant_id": tid, "username": uname, "session_id": sid}) > 0):
            background_tasks.add_task(run_session_ai_evaluation_task, tid, uname, sid)

    return {"ok": True}


class ZoomSessionTokenRequest(BaseModel):
    user_identity: str = Field(..., min_length=1, max_length=120)
    session_name: Optional[str] = Field(default=None, max_length=120)
    role: int = Field(default=0, ge=0, le=1)
    session_key: str = Field(default="", max_length=64)


class ZoomSignatureRequest(BaseModel):
    meeting_number: str = Field(..., min_length=4, max_length=40)
    role: int = Field(default=0, ge=0, le=1)


@router.get("/zoom/config")
async def get_zoom_sdk_config():
    """Return non-secret Zoom Video SDK / OAuth capability flags."""
    eff = get_effective_settings()
    return {
        "has_video_sdk": is_zoom_video_sdk_configured(),
        "has_oauth": is_zoom_oauth_configured(),
        "has_jwt": bool((eff.get("zoom_video_sdk_secret") or eff.get("zoom_client_secret") or "").strip()),
    }


@router.post("/zoom/session-token")
async def create_zoom_session_token(
    body: ZoomSessionTokenRequest,
    user: dict = Depends(get_current_user),
):
    """Mint a HS256 Zoom Video SDK session token (students locked to role=0 and tenant-prefixed session)."""
    uid = body.user_identity.strip()
    if user.get("role") == "student":
        uid = user["username"]
        safe_role = 0
    else:
        safe_role = 1 if body.role == 1 else 0

    tid = str(user.get("tenant_id") or "default").strip().lower()
    raw_session = (body.session_name or f"{tid}_exam_{uid.lower()}").strip()
    if user.get("role") == "student" and not raw_session.startswith(f"{tid}_"):
        raw_session = f"{tid}_{raw_session}"

    data = generate_video_sdk_token(
        session_name=raw_session,
        user_identity=uid,
        role=safe_role,
        session_key=body.session_key.strip(),
    )
    return {"success": True, **data}


@router.post("/zoom/signature")
async def create_zoom_meeting_signature(
    body: ZoomSignatureRequest,
    user: dict = Depends(get_current_user),
):
    """Mint a Zoom Web Meeting SDK signature (students locked to participant role=0)."""
    safe_role = 0 if user.get("role") == "student" else (1 if body.role == 1 else 0)
    data = generate_meeting_sdk_signature(meeting_number=body.meeting_number.strip(), role=safe_role)
    return {"success": True, **data}
