"""Multi-tenant Meeting Launcher, Mobile/Ngrok Face Registration page, and Bot-Worker callbacks."""
from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.auth.dependencies import get_current_user, is_tenant_active
from app.config import settings
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.services.evaluation_service import run_session_ai_evaluation_task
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
    stop_bot_worker_session,
    verify_face_page_token,
)
from app.services.platform_settings import (
    get_effective_settings,
    get_public_base_url,
    pick_google_meet_storage_state,
)
from app.services.proctoring_service import record_proctor_event
from app.services.question_service import select_interview_questions_for_student
from app.services.settings_resolver import get_org_exam_settings, resolve_effective_student_settings
from app.services.timetable_service import resolve_student_timetable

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
        "secret": bot_internal_secret(),
    }
    if provider == "google_meet":
        gm_storage_state = pick_google_meet_storage_state(db)
        if gm_storage_state:
            bot_payload["storage_state"] = gm_storage_state

    dispatch_res = await launch_bot_worker_session(bot_payload)
    if not dispatch_res.get("dispatched"):
        dispatch_err = str(dispatch_res.get("error") or "Interview bot worker is temporarily unavailable. Please retry in a few seconds.")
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

    return {
        "provider": provider,
        "session_id": session_id,
        "redirect_url": candidate_url,
        "bot_dispatched": bool(dispatch_res.get("dispatched")),
        "bot_error": dispatch_res.get("error"),
    }


@router.get("/launch")
async def launch_meeting_from_email(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
):
    """1-click verified launcher from schedule email (Checks 1-4 + Bot Dispatch + Redirect)."""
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
        retry_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}"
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
    return RedirectResponse(url=result["redirect_url"])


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
            if sid:
                refund_failed_attempt_if_eligible(
                    db,
                    tid,
                    uname,
                    sid,
                    reason=detail_msg or f"Bot status reported {bot_st}.",
                    failure_code=failure_code or bot_st,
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
        is_technical_exit = bot_status_final in ("failed", "no_show", "aborted", "unavailable")
        resolved_code = failure_code or (bot_status_final if is_technical_exit else "")
        resolved_reason = detail_msg or (f"Bot exited with status: {bot_status_final}" if is_technical_exit else "")
        end_exam_session(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            completed=(not is_technical_exit),
            termination_reason="",
        )
        if sid and bot_status_final in ("failed", "aborted", "unavailable") and not answers:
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
        live_final_upd: Dict[str, Any] = {"bot_status": bot_status_final, "updated_at": now}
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
        if answers:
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
