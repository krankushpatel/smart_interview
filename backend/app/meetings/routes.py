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
from app.services.email_service import (
    send_booking_confirmation_email_async,
    send_interview_recovery_email_async,
    send_late_slot_blocked_email_async,
)
from app.services.exam_session_service import (
    _count_session_submissions,
    commit_session_attempt_if_needed,
    end_exam_session,
    refund_failed_attempt_if_eligible,
    start_exam_session,
    submit_question_answer,
)
from app.services.face_service import register_student_face
from app.services.media_utils import finalize_recording_file, safe_uploads_subpath
from app.services.meeting_service import (
    ZOOM_BASIC_MEETING_DURATION_MINUTES,
    acquire_or_provision_zoom_host,
    bot_internal_secret,
    cancel_zoom_duration_guard,
    create_open_google_meet,
    create_teams_meeting,
    create_zoom_meeting,
    end_zoom_meeting,
    generate_meeting_sdk_signature,
    generate_video_sdk_token,
    get_fresh_zoom_start_url,
    get_room_pool_lock,
    get_zoom_user_zak,
    increment_zoom_host_daily_count,
    is_google_meet_api_configured,
    is_teams_api_configured,
    is_zoom_meeting_sdk_configured,
    is_zoom_oauth_configured,
    is_zoom_video_sdk_configured,
    launch_bot_worker_session,
    normalize_meeting_room_key,
    parse_zoom_meeting_credentials,
    release_zoom_host_lock,
    release_zoom_host_reservation,
    reserve_zoom_host_slot,
    schedule_zoom_duration_guard,
    sign_face_page_token,
    sign_session_room_token,
    sign_voice_page_token,
    sign_voice_pass_token,
    sign_zoom_sdk_bot_token,
    stop_bot_worker_session,
    verify_face_page_token,
    verify_session_room_token,
    verify_voice_page_token,
    verify_voice_pass_token,
    verify_zoom_sdk_bot_token,
)
from app.services.meeting_queue_service import (
    enqueue_or_refresh_candidate,
    get_queue_entry,
    get_queue_position,
    is_candidate_head_of_queue,
    mark_candidate_promoted,
    touch_queue_heartbeat,
)
from app.services.zoom_sdk_runner import build_zoom_sdk_bot_html, resolve_zoom_sdk_dist_dir
from app.services.platform_settings import (
    get_effective_settings,
    get_public_base_url,
    pick_google_meet_storage_state,
)
from app.services.proctoring_service import record_proctor_event
from app.services.question_service import select_interview_questions_for_student
from app.services.settings_resolver import (
    get_org_exam_settings,
    normalize_org_timetable,
    resolve_effective_student_settings,
)
from app.services.speaker_monitor_service import (
    acquire_bot_session_monitor,
    release_bot_session_monitor,
)
from app.services.timetable_service import (
    book_student_timetable_slot,
    check_and_reserve_late_join,
    get_available_slots_for_date,
    get_configured_student_modes,
    parse_meeting_links_input,
    resolve_student_timetable,
)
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


class PageBookSlotPayload(BaseModel):
    tenant_id: str
    username: str
    token: str
    conferencing_provider: str = Field(..., max_length=32)
    start_time: str = Field(..., max_length=64)
    end_time: str = Field(..., max_length=64)


_STUDENT_SAFE_SERVER_BUSY_MSG = (
    "Server is currently busy. Please try again in a moment, or kindly contact your company/institution."
)


def _sanitize_student_error(raw_detail: str, *, status_code: int = 500) -> str:
    """Hide internal bot/container/infrastructure errors from student-facing views."""
    txt = str(raw_detail or "").strip()
    low = txt.lower()
    if status_code >= 500 or any(
        tok in low
        for tok in (
            "bot",
            "docker",
            "container",
            "npipe",
            "playwright",
            "chromium",
            "localhost:",
            "127.0.0.1",
            "http 5",
            "503",
            "502",
            "traceback",
            "daemon",
            "pool is full",
        )
    ):
        return _STUDENT_SAFE_SERVER_BUSY_MSG
    return txt or _STUDENT_SAFE_SERVER_BUSY_MSG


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
    *,
    zoom_host_user_id: str = "me",
) -> tuple[str, str, str]:
    """Create a dedicated 1-on-1 Zoom or Google Meet room for a single candidate attempt."""
    if provider == "zoom":
        zoom_kwargs: Dict[str, Any] = {
            "topic": f"Interview ({tenant_id}): {disp_name} [@{username}]",
            "candidate_username": disp_name or username,
            "duration_minutes": ZOOM_BASIC_MEETING_DURATION_MINUTES,
        }
        if zoom_host_user_id and zoom_host_user_id != "me":
            zoom_kwargs["host_user_id"] = zoom_host_user_id
        created = await create_zoom_meeting(**zoom_kwargs)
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

    late_check = check_and_reserve_late_join(db, tenant_id, student_doc, sched_info)
    if not late_check.get("allowed", True):
        if late_check.get("notify_late_conflict") and (student_doc.get("email") or "").strip():
            tenant_doc = db.tenants.find_one(
                {"tenant_id": tenant_id},
                {"_id": 0, "org_name": 1, "name": 1, "admin_email": 1},
            ) or {}
            try:
                await send_late_slot_blocked_email_async(
                    to_email=str(student_doc["email"]),
                    candidate_name=(student_doc.get("name") or username).strip(),
                    org_name=tenant_doc.get("org_name") or tenant_doc.get("name") or tenant_id,
                    tenant_id=tenant_id,
                    username=username,
                    provider=provider,
                    next_slot_start=str(late_check.get("next_slot_start") or ""),
                    reply_to=str(tenant_doc.get("admin_email") or "").strip(),
                )
            except Exception as mail_exc:
                log.warning("Failed sending late slot blocked email to %s/%s: %s", tenant_id, username, mail_exc)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=late_check.get("message")
            or "Your scheduled slot window has passed and the next slot is full. Please contact your organization.",
        )
    if late_check.get("schedule"):
        schedule = late_check["schedule"]
        sched_info = {**sched_info, "schedule": schedule}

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
    allocated_host_id = str((active_live or {}).get("zoom_host_user_id") or "").strip()

    def _queued_dispatch_response(*, scope: str, reason: str) -> Dict[str, Any]:
        q_res = enqueue_or_refresh_candidate(
            db,
            tenant_id=tenant_id,
            username=username,
            provider=provider,
            scope=scope,
            reason=reason,
        )
        q_id = q_res["queue_id"]
        room_tok = sign_session_room_token(tenant_id, username, q_id)
        return {
            "queued": True,
            "queue_id": q_id,
            "queue_position": q_res["queue_position"],
            "queue_total": q_res["queue_total"],
            "provider": provider,
            "session_id": q_id,
            "redirect_url": (
                f"/meetings/session-room?tenant_id={quote(tenant_id)}"
                f"&username={quote(username)}"
                f"&session_id={quote(q_id)}&token={quote(room_tok)}"
            ),
            "bot_dispatched": False,
            "message": reason,
        }

    if active_live and active_live.get("session_id") and (active_live.get("meeting_url") or "").strip():
        cur_bot_st = str(active_live.get("bot_status") or "").strip().lower()
        reusable_live = cur_bot_st not in ("failed", "unavailable", "aborted", "no_show")
        if reusable_live and cur_bot_st in ("", "launching", "joining"):
            raw_ts = str(active_live.get("updated_at") or active_live.get("started_at") or "").strip()
            if raw_ts:
                try:
                    dt_ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if dt_ts.tzinfo is None:
                        dt_ts = dt_ts.replace(tzinfo=timezone.utc)
                    if (datetime.now(timezone.utc) - dt_ts.astimezone(timezone.utc)).total_seconds() >= 60:
                        reusable_live = False
                except Exception:
                    pass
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
        if active_live and active_live.get("session_id"):
            old_sid = str(active_live["session_id"])
            old_bot_st = str(active_live.get("bot_status") or "").strip().lower()
            if old_bot_st in ("", "launching", "joining"):
                await stop_bot_worker_session(tenant_id, username)
            end_exam_session(
                db,
                tenant_id,
                username,
                old_sid,
                completed=False,
                termination_reason="",
            )
            refund_failed_attempt_if_eligible(
                db,
                tenant_id,
                username,
                old_sid,
                reason="Replaced stalled or failed pre-join session.",
                failure_code=old_bot_st or "stalled_replaced",
            )
            active_live = None
        explicit_sched_link = (schedule.get("meeting_link") or "").strip()
        pool_links = parse_meeting_links_input(explicit_sched_link, schedule.get("meeting_links"))
        link_key = {"zoom": "zoom_meeting_link", "google_meet": "google_meet_link", "teams": "teams_meeting_link"}.get(provider, "")
        org_saved_link = (org_settings.get(link_key) or "").strip()
        can_auto = (
            (provider == "zoom" and is_zoom_oauth_configured())
            or (provider == "google_meet" and is_google_meet_api_configured())
            or (provider == "teams" and is_teams_api_configured())
        )
        should_auto_create = bool(schedule.get("auto_create_room")) or (
            not pool_links and not org_saved_link and can_auto
        )

        if should_auto_create:
            if not can_auto:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Platform API Auto-Create credentials are not configured for {provider.replace('_', ' ').title()}.",
                )
            reserved_host_id = ""
            allocated_host_email = ""
            alloc_lock_token = f"alloc_{secrets.token_hex(6)}"
            zoom_host_locked = False
            zoom_hosts_col = getattr(db, "zoom_hosts", None)
            has_auto_or_synced_pool = zoom_hosts_col is not None and (
                bool(str(eff_platform.get("zoom_host_email_domain") or "").strip())
                or zoom_hosts_col.find_one({}, {"_id": 1}) is not None
            )
            if provider == "zoom" and (
                has_auto_or_synced_pool or eff_platform.get("zoom_max_concurrent_per_host") is not None
            ):
                host_slot = await acquire_or_provision_zoom_host(
                    db,
                    session_id=alloc_lock_token,
                    effective_settings=eff_platform,
                )
                if host_slot is None:
                    return _queued_dispatch_response(
                        scope="zoom:oauth",
                        reason="All Zoom host rooms are currently occupied. You are waiting in the live queue.",
                    )
                allocated_host_id = str(host_slot.get("id") or host_slot.get("zoom_user_id") or "me").strip()
                allocated_host_email = str(host_slot.get("email") or "").strip().lower()
                reserved_host_id = allocated_host_id
                zoom_host_locked = True
            try:
                try:
                    join_url, host_url, meeting_id = await _provision_private_room(
                        provider,
                        tenant_id,
                        username,
                        disp_name,
                        zoom_host_user_id=allocated_host_id or "me",
                    )
                except Exception as exc:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=f"Could not create private {provider.replace('_', ' ').title()} room: {exc}",
                    )
                if not join_url:
                    raise HTTPException(status_code=502, detail="Auto-created meeting did not return a valid join URL.")
                if provider == "zoom":
                    increment_zoom_host_daily_count(
                        db,
                        host_user_id=allocated_host_id,
                        host_email=allocated_host_email,
                    )
                bot_meeting_url = await _resolve_zoom_bot_meeting_url(
                    provider,
                    join_url,
                    host_url=host_url,
                    meeting_id=meeting_id,
                    join_as_host=zoom_join_as_host,
                )
                room_key = normalize_meeting_room_key(provider, join_url)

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
                                "zoom_host_user_id": allocated_host_id,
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
                        zoom_host_user_id=allocated_host_id,
                        assigned_questions=questions,
                        defer_attempt_count=True,
                    )
                    session_id = started["session_id"]

                if provider == "zoom" and getattr(db, "zoom_hosts", None) is not None and session_id:
                    db.zoom_hosts.update_many(
                        {"locked_by_session": alloc_lock_token},
                        {"$set": {"locked_by_session": session_id}},
                    )
                zoom_host_locked = False
            except Exception:
                if zoom_host_locked:
                    release_zoom_host_lock(
                        db,
                        host_user_id=allocated_host_id,
                        host_email=allocated_host_email,
                        session_id=alloc_lock_token,
                    )
                raise
            finally:
                if reserved_host_id:
                    release_zoom_host_reservation(reserved_host_id)
        else:
            candidate_pool = pool_links if pool_links else ([org_saved_link] if org_saved_link else [])
            if not candidate_pool:
                raise HTTPException(status_code=400, detail=f"Meeting link not configured for {provider}.")
            async with get_room_pool_lock():
                chosen_link = ""
                for cand in candidate_pool:
                    if _find_active_room_conflict(db, tenant_id, username, provider, cand) is None:
                        chosen_link = cand
                        break
                if not chosen_link:
                    if len(candidate_pool) >= 2:
                        return _queued_dispatch_response(
                            scope=f"link_pool:{tenant_id}:{provider}",
                            reason="All configured meeting rooms are currently in session. Holding your spot in the queue.",
                        )
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "This meeting room is currently occupied by another candidate's active interview. "
                            "Please wait until their interview completes or ask your administrator for a separate link / enable Auto-Create Rooms."
                        ),
                    )
                join_url = chosen_link
                room_key = normalize_meeting_room_key(provider, join_url)
                meeting_id = str(schedule.get("meeting_id") or "").strip() if len(candidate_pool) == 1 else ""
                bot_meeting_url = await _resolve_zoom_bot_meeting_url(
                    provider,
                    join_url,
                    host_url=str(schedule.get("zoom_host_url") or "") if len(candidate_pool) == 1 else "",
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
                                "zoom_host_user_id": allocated_host_id,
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
                        zoom_host_user_id=allocated_host_id,
                        assigned_questions=questions,
                        defer_attempt_count=True,
                    )
                    session_id = started["session_id"]

    mark_candidate_promoted(db, tenant_id=tenant_id, username=username, promoted_session_id=session_id)

    reused_bot = bool(reusable_live)
    templates: List[List[float]] = []
    for t in (student_doc.get("face_descriptors") or []):
        if isinstance(t, list) and len(t) == 128:
            templates.append([float(v) for v in t])
    if not templates and len(student_doc.get("face_descriptor") or []) == 128:
        templates.append([float(v) for v in student_doc["face_descriptor"]])

    timer_sec = int(effective.get("question_timer_sec", 300))
    global_bot_limit = max(1, int(eff_platform.get("bot_max_concurrent", 5)))
    tenants_coll = getattr(db, "tenants", None)
    tenant_quota_doc = (
        tenants_coll.find_one({"tenant_id": tenant_id}, {"_id": 0, "max_concurrent_bots": 1})
        if tenants_coll is not None
        else None
    ) or {}
    raw_tenant_limit = tenant_quota_doc.get("max_concurrent_bots")
    try:
        parsed_tenant_limit = max(1, int(raw_tenant_limit)) if raw_tenant_limit is not None else global_bot_limit
    except (TypeError, ValueError):
        parsed_tenant_limit = global_bot_limit
    tenant_bot_limit = min(global_bot_limit, parsed_tenant_limit)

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
        "max_concurrent": global_bot_limit,
        "tenant_max_concurrent": tenant_bot_limit,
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
        "bot_control_ws_url": (
            f"ws://localhost:{settings.backend_port}/ws/bot-control/{quote(tenant_id)}/{quote(username)}"
        ),
        "secret": bot_internal_secret(),
        "proxy_enabled": bool(eff_platform.get("proxy_enabled", False)),
        "proxy_gateway_url": str(eff_platform.get("proxy_gateway_url") or ""),
        "proxy_username": str(eff_platform.get("proxy_username") or ""),
        "proxy_password": str(eff_platform.get("proxy_password") or ""),
        "proxy_session_ttl_minutes": int(eff_platform.get("proxy_session_ttl_minutes") or 45),
        "zoom_session_warn_minutes": int(eff_platform.get("zoom_session_warn_minutes") or 32),
        "zoom_session_hard_end_minutes": int(eff_platform.get("zoom_session_hard_end_minutes") or 35),
        "meet_session_warn_minutes": int(eff_platform.get("meet_session_warn_minutes") or 52),
        "meet_session_hard_end_minutes": int(eff_platform.get("meet_session_hard_end_minutes") or 55),
    }
    if provider == "google_meet":
        gm_storage_state = pick_google_meet_storage_state(db)
        if gm_storage_state:
            bot_payload["storage_state"] = gm_storage_state
    elif provider == "zoom" and is_zoom_meeting_sdk_configured():
        sdk_mn, _ = parse_zoom_meeting_credentials(join_url, meeting_id)
        if sdk_mn:
            sdk_token = sign_zoom_sdk_bot_token(tenant_id, username, session_id)
            bot_payload["sdk_bot_url"] = (
                f"http://localhost:{settings.backend_port}/meetings/zoom-sdk-bot"
                f"?tenant_id={quote(tenant_id)}&username={quote(username)}"
                f"&session_id={quote(session_id)}&token={quote(sdk_token)}"
            )
            bot_payload["zoom_meeting_number"] = sdk_mn

    dispatch_res = await launch_bot_worker_session(bot_payload)
    if not dispatch_res.get("dispatched"):
        dispatch_err = str(dispatch_res.get("error") or "Worker launch failed.")
        log.warning(
            "[MeetingDispatch] Unavailable for %s/%s (session=%s): %s",
            tenant_id,
            username,
            session_id,
            dispatch_err,
        )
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
            detail=_sanitize_student_error(dispatch_err, status_code=status.HTTP_503_SERVICE_UNAVAILABLE),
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

    if provider in ("zoom", "google_meet") and dispatch_res.get("dispatched") and not reused_bot:
        schedule_zoom_duration_guard(
            db=db,
            tenant_id=tenant_id,
            username=username,
            session_id=session_id,
            meeting_id=meeting_id,
            host_user_id=allocated_host_id,
            on_finalize_eval=run_session_ai_evaluation_task,
            provider=provider,
        )

    return {
        "provider": provider,
        "session_id": session_id,
        "redirect_url": candidate_url,
        "bot_dispatched": bool(dispatch_res.get("dispatched")),
        "bot_error": (
            _sanitize_student_error(str(dispatch_res.get("error") or ""), status_code=500)
            if dispatch_res.get("error")
            else None
        ),
    }


_PROVIDER_LABELS = {
    "zoom": "Zoom Meeting",
    "google_meet": "Google Meet",
    "teams": "Microsoft Teams",
    "microsoft_teams": "Microsoft Teams",
    "web_portal": "Web Portal",
}


def _safe_student_status_message(state: str, *, termination_reason: str = "", queue_position: int = 1) -> str:
    if state == "queued":
        return (
            f"All interview rooms are currently busy. You are #{queue_position} in the queue "
            "— your meeting will open automatically as soon as a slot frees up."
        )
    if state == "promoted":
        return "Interview room slot assigned! Opening your waiting lobby..."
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
    if not live and not sess and session_id.startswith("q_"):
        qdoc = get_queue_entry(db, tenant_id=tenant_id, username=username, queue_id=session_id)
        if qdoc:
            q_prov = str(qdoc.get("provider") or "zoom").strip().lower()
            q_lbl = _PROVIDER_LABELS.get(q_prov, "Meeting")
            if qdoc.get("status") == "promoted" and qdoc.get("promoted_redirect_url"):
                return {
                    "session_id": session_id,
                    "provider": q_prov,
                    "provider_label": q_lbl,
                    "state": "promoted",
                    "redirect_url": str(qdoc["promoted_redirect_url"]),
                    "stalled": False,
                    "join_url": "",
                    "message": _safe_student_status_message("promoted"),
                    "ended": False,
                }
            pos, total = get_queue_position(db, queue_id=session_id, scope=str(qdoc.get("scope") or ""))
            return {
                "session_id": session_id,
                "provider": q_prov,
                "provider_label": q_lbl,
                "state": "queued",
                "queue_position": pos,
                "queue_total": total,
                "stalled": False,
                "join_url": "",
                "message": _safe_student_status_message("queued", queue_position=pos),
                "ended": False,
            }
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
                if (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() >= 45:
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


@router.get("/zoom-sdk-bot", response_class=HTMLResponse)
async def zoom_sdk_bot_runner_page(
    tenant_id: str = Query(...),
    username: str = Query(...),
    session_id: str = Query(...),
    token: str = Query(...),
):
    """Serve internal self-hosted Zoom Meeting SDK Client View runner page for bot-worker."""
    if not verify_zoom_sdk_bot_token(tenant_id, username, session_id, token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired Zoom SDK bot token.")

    db = get_db()
    live = db.live_exams.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0, "meeting_url": 1, "meeting_id": 1, "zoom_host_user_id": 1},
    )
    if not live:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Live interview session not found.")

    mn, passcode = parse_zoom_meeting_credentials(
        str(live.get("meeting_url") or ""),
        str(live.get("meeting_id") or ""),
    )
    if not mn:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Zoom meeting number missing.")

    eff = get_effective_settings()
    join_as_host = bool(eff.get("zoom_bot_join_as_host", False))
    zak = ""
    role = 0
    if join_as_host:
        zak = await get_zoom_user_zak(str(live.get("zoom_host_user_id") or "me"))
        role = 1 if zak else 0

    sig_info = generate_meeting_sdk_signature(meeting_number=mn, role=role)
    return HTMLResponse(
        content=build_zoom_sdk_bot_html(
            meeting_number=sig_info["meeting_number"],
            passcode=passcode,
            signature=sig_info["signature"],
            sdk_key=sig_info["sdk_key"],
            bot_name=str(eff.get("bot_name") or "AI Interviewer"),
            role=role,
            zak=zak,
            use_local_lib=(resolve_zoom_sdk_dist_dir() is not None),
        ),
        headers={
            # Enable crossOriginIsolated / SharedArrayBuffer so Zoom Meeting SDK screen-share & Gallery encoders initialize.
            "Cross-Origin-Opener-Policy": "same-origin",
            "Cross-Origin-Embedder-Policy": "credentialless",
        },
    )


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
        if sched.get("slot_state") == "no_timetable" and sched.get("schedule_selection_mode") == "student":
            pub = get_public_base_url().rstrip("/")
            reg_tok = quote(sign_face_page_token(tid, uname))
            pick_url = f"{pub}/meetings/face-register-page?tenant_id={quote(tid)}&username={quote(uname)}&token={reg_tok}"
            return _render_gate_page(
                headline="Select Your Exam Mode & Time Slot",
                message=sched.get("message") or "No timetable is selected, please select the timetable.",
                candidate_name=disp,
                username=uname,
                tenant_id=tid,
                badge="Slot Selection Pending",
                badge_color="#f59e0b",
                action_url=pick_url,
                action_label=(
                    "Choose Exam Mode & Book Slot"
                    if user.get("face_registered")
                    else "Register Face ID & Book Slot"
                ),
            )
        is_missed = sched.get("slot_state") == "missed"
        return _render_gate_page(
            headline="Scheduled Slot Missed" if is_missed else "Outside Scheduled Window",
            message=sched.get("message") or "Please join during your scheduled interview window.",
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge="Slot Missed" if is_missed else "Schedule Gate",
            badge_color="#ef4444" if is_missed else "#3b82f6",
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
        raw_detail_str = str(exc.detail or "")
        low_detail = raw_detail_str.lower()
        is_late_missed = "10-minute" in low_detail or "missed" in low_detail or "another interview scheduled" in low_detail
        is_busy = exc.status_code == status.HTTP_409_CONFLICT and not is_late_missed
        is_server_busy = exc.status_code >= 500
        safe_msg = _sanitize_student_error(raw_detail_str, status_code=exc.status_code)
        return _render_gate_page(
            headline=(
                "Scheduled Slot Missed"
                if is_late_missed
                else (
                    "Interview Room Currently Busy"
                    if is_busy
                    else ("Server Busy" if is_server_busy else "Unable to Launch Interview")
                )
            ),
            message=safe_msg,
            candidate_name=disp,
            username=uname,
            tenant_id=tid,
            badge=(
                "Slot Missed"
                if is_late_missed
                else ("Room In Use" if is_busy else ("Server Busy" if is_server_busy else "Launch Notice"))
            ),
            badge_color="#ef4444" if is_late_missed else ("#f59e0b" if (is_busy or is_server_busy) else "#ef4444"),
            action_url=retry_url if (is_busy or is_server_busy) else "",
            action_label="Try Again" if is_server_busy else ("Retry Joining Now" if is_busy else ""),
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
      <a id="slowRetryLink" href="__RETRY_URL__" class="btn btn-ghost">Taking too long? Click here to try again</a>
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
      if (state === 'promoted' && data.redirect_url) {
        stopped = true;
        if (pollTimer) clearInterval(pollTimer);
        window.location.href = data.redirect_url;
        return;
      }

      if (state === 'queued') {
        const qPos = data.queue_position || 1;
        headlineEl.textContent = 'Waiting in Interview Queue';
        pRoom.className = 'pill active';
        pRoom.textContent = '2. Queue #' + qPos;
        statusMsg.className = 'status';
        statusMsg.textContent = data.message || ('Queue position #' + qPos + '. Please keep this tab open...');
        readyBox.style.display = 'none';
        retryBox.style.display = 'none';
        slowHint.style.display = 'none';
        return;
      }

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

    const lockRetry = (el) => {
      if (!el) return;
      el.addEventListener('click', (ev) => {
        if (el.dataset.clicked === '1') {
          ev.preventDefault();
          return;
        }
        el.dataset.clicked = '1';
        stopped = true;
        if (pollTimer) clearInterval(pollTimer);
        el.textContent = 'Restarting room...';
      });
    };
    lockRetry(document.getElementById('retryBtn'));
    lockRetry(document.getElementById('slowRetryLink'));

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
    retry_url = (
        f"/meetings/retry-room?tenant_id={quote(tid)}"
        f"&username={quote(uname)}"
        f"&session_id={quote(sid)}"
        f"&token={quote(token)}"
    )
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


@router.get("/retry-room")
async def retry_meeting_room(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    session_id: str = Query(...),
    token: str = Query(...),
):
    """Stop any hung/failed pre-join room session and relaunch cleanly without burning an attempt or repeating voice verification."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    sid = session_id.strip()
    launch_base = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}"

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
            message="This retry link has expired. Please relaunch from your invite link.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Session Expired",
            badge_color="#f59e0b",
            action_url=launch_base,
            action_label="Click here to resume",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    user = db.users.find_one(
        {"tenant_id": tid, "username": uname, "role": "student"},
        {"_id": 0, "password_hash": 0},
    )
    if not user:
        return _render_gate_page(
            headline="Candidate Not Found",
            message="No candidate record exists for this link.",
            candidate_name=uname,
            username=uname,
            tenant_id=tid,
            badge="Not Found",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    if user.get("is_terminated") or not user.get("face_registered"):
        return RedirectResponse(url=launch_base, status_code=status.HTTP_302_FOUND)

    can_bypass_voice = False
    if sid.startswith("q_"):
        q_col = getattr(db, "meeting_queue", None)
        if q_col is not None:
            q_col.update_many(
                {"tenant_id": tid, "username": uname, "queue_id": sid, "status": "queued"},
                {"$set": {"status": "cancelled", "updated_at": datetime.now(timezone.utc).isoformat()}},
            )
        can_bypass_voice = bool(user.get("voice_registered"))
    else:
        sub_count = _count_session_submissions(db, tid, uname, sid)
        retried_sess = db.exam_sessions.find_one_and_update(
            {
                "tenant_id": tid,
                "username": uname,
                "session_id": sid,
                "retry_consumed": {"$ne": True},
            },
            {"$set": {"retry_consumed": True}},
        )
        sess_st = str((retried_sess or {}).get("status") or "").strip().lower()
        if retried_sess and sess_st not in ("completed", "terminated") and sub_count == 0:
            await stop_bot_worker_session(tid, uname)
            release_zoom_host_lock(db, session_id=sid)
            end_exam_session(
                db,
                tid,
                uname,
                sid,
                completed=False,
                termination_reason="",
                log_detail="Candidate retried connecting to interview room.",
                ended_reason="candidate_retry",
            )
            refund_failed_attempt_if_eligible(
                db,
                tid,
                uname,
                sid,
                reason="Candidate requested room retry before live interview.",
                failure_code="candidate_retry",
            )
            can_bypass_voice = bool(user.get("voice_registered"))
        elif sub_count == 0:
            # Ensure no stale bot process stays attached even if session row was already closed.
            await stop_bot_worker_session(tid, uname)
            release_zoom_host_lock(db, session_id=sid)

    if can_bypass_voice:
        nonce = secrets.token_urlsafe(18)
        db.users.update_one(
            {"tenant_id": tid, "username": uname, "role": "student"},
            {"$set": {"voice_pass_nonce": nonce}},
        )
        vp = sign_voice_pass_token(tid, uname, nonce)
        return RedirectResponse(
            url=f"{launch_base}&voice_pass={quote(vp)}",
            status_code=status.HTTP_302_FOUND,
        )
    return RedirectResponse(url=launch_base, status_code=status.HTTP_302_FOUND)


@router.get("/session-status")
async def get_meeting_session_status(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    session_id: str = Query(...),
    token: str = Query(...),
):
    """Return candidate-safe room readiness, queue promotion & live interruption state for polling."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    sid = session_id.strip()
    if not is_tenant_active(db, tid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization inactive.")
    if not verify_session_room_token(tid, uname, sid, token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired session token.")

    if sid.startswith("q_"):
        qdoc = get_queue_entry(db, tenant_id=tid, username=uname, queue_id=sid)
        if qdoc and qdoc.get("status") == "queued":
            touch_queue_heartbeat(db, tenant_id=tid, username=uname, queue_id=sid)
            scope = str(qdoc.get("scope") or "")
            if is_candidate_head_of_queue(db, queue_id=sid, scope=scope):
                user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0})
                if user and not user.get("is_terminated") and user.get("face_registered"):
                    effective = resolve_effective_student_settings(
                        db, tid, group_id=user.get("group_id"), student_doc=user
                    )
                    sched = resolve_student_timetable(db, tid, user)
                    attempts_taken = int(user.get("attempts_taken", 0))
                    max_attempts = int(effective.get("max_attempts", user.get("max_attempts", 3)))
                    if sched.get("can_take_exam") and attempts_taken < max_attempts:
                        try:
                            res = await prepare_and_dispatch_meeting(
                                db=db,
                                tenant_id=tid,
                                username=uname,
                                student_doc=user,
                                effective=effective,
                                sched_info=sched,
                            )
                            if not res.get("queued"):
                                new_sid = str(res["session_id"])
                                new_tok = sign_session_room_token(tid, uname, new_sid)
                                redir = (
                                    f"/meetings/session-room?tenant_id={quote(tid)}"
                                    f"&username={quote(uname)}"
                                    f"&session_id={quote(new_sid)}&token={quote(new_tok)}"
                                )
                                mark_candidate_promoted(
                                    db,
                                    tenant_id=tid,
                                    username=uname,
                                    queue_id=sid,
                                    promoted_session_id=new_sid,
                                    promoted_redirect_url=redir,
                                )
                        except HTTPException:
                            pass

    return {"success": True, **build_meeting_session_state(db, tid, uname, sid)}


@router.get("/slot-options")
async def get_onboarding_slot_options(
    tenant_id: str = Query(default="default"),
    username: str = Query(...),
    token: str = Query(...),
    date: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
):
    """Fetch configured exam modes and available slots for the onboarding Face+Slot page."""
    tid = tenant_id.strip().lower()
    uname = username.strip()
    if not verify_face_page_token(tid, uname, token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired slot selection token.")
    db = get_db()
    if not is_tenant_active(db, tid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization is currently inactive.")
    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    sched = resolve_student_timetable(db, tid, user)
    org_settings = get_org_exam_settings(db, tid)
    tt = normalize_org_timetable(org_settings.get("org_timetable"))
    modes = get_configured_student_modes(db, tid)
    mode_ids = {m["id"] for m in modes}
    chosen_provider = (provider or (modes[0]["id"] if modes else "web_portal")).strip()
    if chosen_provider not in mode_ids:
        chosen_provider = modes[0]["id"] if modes else "web_portal"

    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(tt.get("timezone") or "Asia/Kolkata")
    except Exception:
        tz = timezone(timedelta(hours=5, minutes=30))
    target_date = (date or "").strip() or datetime.now(tz).date().isoformat()
    availability = get_available_slots_for_date(db, tid, chosen_provider, target_date)

    return {
        "success": True,
        "schedule_selection_mode": sched.get("schedule_selection_mode", "admin"),
        "slot_state": sched.get("slot_state", "no_timetable"),
        "schedule": sched.get("schedule"),
        "message": sched.get("message") or "",
        "modes": modes,
        "org_timetable": tt,
        "availability": availability,
    }


@router.post("/book-slot")
async def book_onboarding_slot(body: PageBookSlotPayload, background_tasks: BackgroundTasks):
    """Book a student's chosen exam mode & time slot directly after Face ID registration."""
    tid = body.tenant_id.strip().lower()
    uname = body.username.strip()
    if not verify_face_page_token(tid, uname, body.token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired slot selection token.")
    db = get_db()
    if not is_tenant_active(db, tid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization is currently inactive.")
    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    doc = book_student_timetable_slot(
        db,
        tid,
        user,
        conferencing_provider=body.conferencing_provider,
        start_time=body.start_time,
        end_time=body.end_time,
    )
    background_tasks.add_task(send_booking_confirmation_email_async, db, tid, user, doc)
    return {
        "success": True,
        "schedule": doc,
        "launch_url": f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}",
        "portal_url": "/login",
    }


@router.get("/face-register-page", response_class=HTMLResponse)
async def mobile_face_register_page(
    username: str = Query(...),
    tenant_id: str = Query(default="default"),
    token: Optional[str] = Query(default=None),
):
    """Guided 3-angle Face ID registration page served over Ngrok HTTPS (+ Step 2 Slot Booking when student mode)."""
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
    token_valid = verify_face_page_token(tid, uname, tok)
    if not already and not token_valid:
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

    sched = resolve_student_timetable(db, tid, user)
    needs_slot_pick = bool(
        sched.get("schedule_selection_mode") == "student"
        and sched.get("slot_state") == "no_timetable"
        and token_valid
    )
    is_missed_slot = sched.get("slot_state") == "missed"
    already_notice = (
        "Your scheduled slot was missed. Please contact your company/organization."
        if is_missed_slot
        else "Your Face ID is already registered!"
    )

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>Face ID &amp; Interview Setup</title>
  <script src="/face-lib/face-api.min.js"></script>
  <style>
    *{{box-sizing:border-box;}}
    body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:20px;min-height:100vh;display:flex;align-items:center;justify-content:center;}}
    .card{{width:100%;max-width:500px;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:24px;text-align:center;box-shadow:0 20px 40px rgba(0,0,0,0.4);}}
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
    .slot-box{{text-align:left;margin-top:16px;padding:16px;border-radius:12px;background:#0f172a;border:1px solid #334155;}}
    .slot-box label{{display:block;font-size:12px;font-weight:700;color:#cbd5e1;margin:10px 0 5px;}}
    .slot-box select,.slot-box input[type=date],.slot-box input[type=time]{{width:100%;padding:10px 12px;border-radius:8px;border:1px solid #475569;background:#1e293b;color:#f8fafc;font-size:14px;}}
    .slot-grid{{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:10px;max-height:240px;overflow-y:auto;}}
    .slot-chip{{padding:9px 8px;border-radius:8px;border:1px solid #3b82f6;background:rgba(37,99,235,0.16);color:#e2e8f0;font-size:12px;font-weight:700;cursor:pointer;text-align:center;}}
    .slot-chip.sel{{background:#2563eb;color:#fff;border-color:#93c5fd;}}
    .slot-chip.full{{background:rgba(239,68,68,0.14);color:#fca5a5;border-color:rgba(239,68,68,0.35);cursor:not-allowed;}}
    .slot-chip.past{{background:#1e293b;color:#64748b;border-color:#334155;cursor:not-allowed;}}
    .time-row{{display:grid;grid-template-columns:1fr 1fr;gap:10px;}}
  </style>
</head>
<body>
  <div class="card">
    <h1>One-Time Face Registration</h1>
    <p class="sub">{html.escape(disp)} (@{html.escape(uname)}) &middot; {html.escape(tid)}</p>
    <div id="alreadyBox" style="display:{'block' if already else 'none'};">
      <div class="status {'err' if is_missed_slot else 'ok'}">{html.escape(already_notice)}</div>
      {'' if (needs_slot_pick or is_missed_slot) else f'<a href="{html.escape(launch_url)}" class="btn btn-success">Join Interview Now</a>'}
    </div>
    <div id="regBox" style="display:{'none' if already else 'block'};">
      <div class="status" style="margin:0 0 12px;font-size:12px;">Tip: If you wear glasses during exams, keep them on while registering (avoid lens glare).</div>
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
      {'' if (needs_slot_pick or is_missed_slot) else f'<a href="{html.escape(launch_url)}" class="btn btn-success">Join Interview Now</a>'}
    </div>
    <div id="slotStepBox" class="slot-box" style="display:none;">
      <div style="font-size:15px;font-weight:700;color:#f8fafc;">Step 2: Choose Exam Mode &amp; Time Slot</div>
      <div id="ttInfo" class="status" style="margin:10px 0 6px;font-size:12px;">Loading company timetable...</div>
      <label for="modeSel">Interview Mode</label>
      <select id="modeSel"></select>
      <label for="dateSel">Interview Date (IST &mdash; max 15 days)</label>
      <input id="dateSel" type="date" />
      <div id="fixedSlotsWrap">
        <label id="slotsTitle">Select Available Slot (IST)</label>
        <div id="slotsGrid" class="slot-grid"></div>
      </div>
      <div id="slotErr" class="status err" style="display:none;"></div>
      <button id="bookBtn" class="btn btn-primary" style="margin-top:14px;">Confirm &amp; Book Interview Slot</button>
    </div>
    <div id="bookedBox" style="display:none;margin-top:14px;">
      <div id="bookedMsg" class="status ok">Interview slot confirmed!</div>
      <a href="/login" class="btn btn-primary" style="margin-top:8px;">Open Student Portal</a>
      <a href="{html.escape(launch_url)}" class="btn btn-success">Join / Launch Interview</a>
    </div>
  </div>
  <script>
    const TENANT_ID = {tid!r};
    const USERNAME = {uname!r};
    const TOKEN = {tok!r};
    const ALREADY = {'true' if already else 'false'};
    const NEEDS_SLOT_PICK = {'true' if needs_slot_pick else 'false'};
    const IS_MISSED_SLOT = {'true' if is_missed_slot else 'false'};
    const slotStepBox = document.getElementById('slotStepBox');
    const modeSel = document.getElementById('modeSel');
    const dateSel = document.getElementById('dateSel');
    const slotsGrid = document.getElementById('slotsGrid');
    const slotsTitle = document.getElementById('slotsTitle');
    const ttInfo = document.getElementById('ttInfo');
    const slotErr = document.getElementById('slotErr');
    const bookBtn = document.getElementById('bookBtn');
    let modesList = [];
    let selectedSlot = null;

    function showSlotErr(msg) {{
      if (!msg) {{ slotErr.style.display = 'none'; slotErr.textContent = ''; return; }}
      slotErr.textContent = msg; slotErr.style.display = 'block';
    }}
    async function loadSlotOptions(keepMode) {{
      showSlotErr('');
      selectedSlot = null;
      const prov = keepMode ? (modeSel.value || '') : '';
      const dStr = dateSel.value || '';
      const q = new URLSearchParams({{ tenant_id: TENANT_ID, username: USERNAME, token: TOKEN }});
      if (prov) q.set('provider', prov);
      if (dStr) q.set('date', dStr);
      const r = await fetch('/meetings/slot-options?' + q.toString());
      const res = await r.json();
      if (!r.ok) throw new Error(res.detail || 'Could not load slot options');
      if (!keepMode) {{
        modesList = res.modes || [];
        modeSel.innerHTML = modesList.map(m => `<option value="${{m.id}}">${{m.label}}</option>`).join('');
      }}
      const av = res.availability || {{}};
      if (av.min_date) dateSel.min = av.min_date;
      if (av.max_date) dateSel.max = av.max_date;
      if (!dateSel.value && av.date) dateSel.value = av.date;
      ttInfo.textContent = `Timetable: ${{av.window_start_label || av.window_start}} - ${{av.window_end_label || av.window_end}} (${{av.day_name || ''}})`;
      const durLbl = av.slot_minutes ? `${{av.slot_minutes}} min` : '60 min';
      slotsTitle.textContent = av.unlimited
        ? `Select Available 1-Hour Slot (${{durLbl}} \u00b7 Unlimited Seats)`
        : `Select Available Slot (${{durLbl}} \u00b7 1 Seat/Slot)`;
      const slots = av.slots || [];
      if (!slots.length) {{
        slotsGrid.innerHTML = '';
        showSlotErr(av.message || 'No available slots on this date.');
      }} else {{
        slotsGrid.innerHTML = slots.map((s, idx) => {{
          const cls = s.is_full ? 'full' : (s.is_past ? 'past' : '');
          const tag = s.is_full ? 'Full' : (s.is_past ? 'Past' : 'Available');
          const dis = (!s.available) ? 'disabled' : '';
          return `<button type="button" class="slot-chip ${{cls}}" data-idx="${{idx}}" ${{dis}}>${{s.start_label}} - ${{s.end_label}}<br/><small>${{tag}}</small></button>`;
        }}).join('');
        slotsGrid.querySelectorAll('.slot-chip[data-idx]').forEach(btn => {{
          btn.addEventListener('click', () => {{
            const idx = parseInt(btn.getAttribute('data-idx'), 10);
            const s = slots[idx];
            if (!s || !s.available) return;
            slotsGrid.querySelectorAll('.slot-chip').forEach(b => b.classList.remove('sel'));
            btn.classList.add('sel');
            selectedSlot = s;
            showSlotErr('');
          }});
        }});
      }}
    }}
    async function openSlotPicker() {{
      if (!NEEDS_SLOT_PICK || IS_MISSED_SLOT) return;
      slotStepBox.style.display = 'block';
      try {{ await loadSlotOptions(false); }} catch (e) {{ showSlotErr(e.message || String(e)); }}
    }}
    modeSel.addEventListener('change', () => loadSlotOptions(true).catch(e => showSlotErr(e.message || String(e))));
    dateSel.addEventListener('change', () => loadSlotOptions(true).catch(e => showSlotErr(e.message || String(e))));
    bookBtn.addEventListener('click', async () => {{
      showSlotErr('');
      const prov = modeSel.value || 'web_portal';
      if (!selectedSlot) {{ showSlotErr('Please click an available slot first.'); return; }}
      const startIso = selectedSlot.start_time;
      const endIso = selectedSlot.end_time;
      bookBtn.disabled = true;
      try {{
        const r = await fetch('/meetings/book-slot', {{
          method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ tenant_id: TENANT_ID, username: USERNAME, token: TOKEN, conferencing_provider: prov, start_time: startIso, end_time: endIso }})
        }});
        const res = await r.json();
        if (!r.ok) {{
          showSlotErr(res.detail || 'Could not book slot.');
          if (r.status === 409) await loadSlotOptions(true);
          return;
        }}
        slotStepBox.style.display = 'none';
        document.getElementById('bookedBox').style.display = 'block';
        const modeObj = modesList.find(m => m.id === prov);
        document.getElementById('bookedMsg').textContent = `Booked! Mode: ${{(modeObj && modeObj.label) || prov}} on ${{dateSel.value}} (${{selectedSlot.start_label}} - ${{selectedSlot.end_label}} IST). Confirmation email sent!`;
      }} catch (e) {{
        showSlotErr(e.message || String(e));
      }} finally {{
        bookBtn.disabled = false;
      }}
    }});
    if (ALREADY && NEEDS_SLOT_PICK) {{ openSlotPicker(); }}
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
      let baselineEar = 0, lastEar = 0, lastNose = 0.5, turnHold = 0, returnedCenter = false;
      const initEars = [];
      const fastOpts = new faceapi.TinyFaceDetectorOptions({{ inputSize: 192, scoreThreshold: 0.25 }});
      try {{
        const start = Date.now();
        while (stage !== 'done') {{
          if (Date.now() - start > 90000) {{
            throw new Error('Face scan timed out. Ensure bright lighting, keep your face inside the frame, and try again.');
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
            turnHold = 0;
            if (missStreak >= 3) setStatus('No face detected. Keep your face inside the frame and look at the camera.', 'err');
            await new Promise(r => setTimeout(r, 100));
            continue;
          }}
          missStreak = 0;
          if (dets.length > 1) {{
            turnHold = 0;
            setStatus('Multiple faces detected. Only 1 person is allowed in front of the camera.', 'err');
            await new Promise(r => setTimeout(r, 150));
            continue;
          }}
          const box = dets[0].detection.box;
          const fwRatio = box.width / Math.max(1, c.width);
          const cxRatio = (box.x + box.width / 2) / Math.max(1, c.width);
          const cyRatio = (box.y + box.height / 2) / Math.max(1, c.height);
          const forceThisStep = manualCaptureRequested;
          if (!forceThisStep) {{
            if (fwRatio < 0.24) {{
              turnHold = 0;
              setStatus('Come closer to the camera and keep your face inside the frame.', 'err');
              await new Promise(r => setTimeout(r, 120));
              continue;
            }}
            if (fwRatio > 0.68) {{
              turnHold = 0;
              setStatus('You are too close. Please move back slightly from the camera.', 'err');
              await new Promise(r => setTimeout(r, 120));
              continue;
            }}
            if (stage === 'blink' && (Math.abs(cxRatio - 0.5) > 0.26 || Math.abs(cyRatio - 0.5) > 0.28)) {{
              setStatus('Please center your face inside the camera frame.', '');
              await new Promise(r => setTimeout(r, 120));
              continue;
            }}
          }}
          const lm = dets[0].landmarks, pts = lm.positions;
          const ear = (calcEAR(lm.getLeftEye()) + calcEAR(lm.getRightEye())) / 2.0;
          const noseRatio = (pts[30].x - pts[0].x) / Math.max(1, pts[16].x - pts[0].x);
          lastEar = ear;
          lastNose = noseRatio;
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
                setStatus('Step 1/3: Look straight ahead and hold still for a moment...', '');
              }} else {{
                if (ear >= baselineEar * 0.96 && ear <= 0.42) {{
                  baselineEar = baselineEar * 0.85 + ear * 0.15;
                }}
                const closeTh = Math.min(baselineEar * 0.93, baselineEar - 0.015);
                const reopenTh = Math.max(closeTh + 0.008, baselineEar * 0.95);
                if (ear <= closeTh) {{
                  if (!closed) closedAt = Date.now();
                  closed = true;
                  setStatus('Blink detected! Now open your eyes...', 'ok');
                }} else if (closed && ear >= reopenTh) {{
                  blinkDone = true;
                  setStatus('Blink verified! Capturing front photo...', 'ok');
                }} else {{
                  if (closed && Date.now() - closedAt > 2000) closed = false;
                  setStatus('Step 1/3: Slowly blink your eyes once', '');
                }}
              }}
            }}
            if (blinkDone) {{
              const d = await extractDesc(fastOpts);
              if (d) {{
                collected.push(d); frontSnap = snap();
                p1.className = 'pill done'; p2.className = 'pill active';
                stage = 'left'; turnHold = 0; returnedCenter = false;
                stageStart = Date.now(); manualShown = false; manualBtn.style.display = 'none';
                setStatus('Step 2/3: Slowly turn your head slightly LEFT', '');
              }} else {{
                setStatus('Capturing front photo... Hold still and face the camera.', 'ok');
              }}
            }}
          }} else if (stage === 'left') {{
            if (forceThisStep) {{
              const d = await extractDesc(fastOpts);
              if (d) {{
                collected.push(d);
                p2.className = 'pill done'; p3.className = 'pill active';
                stage = 'right'; turnHold = 0; returnedCenter = false;
                stageStart = Date.now(); manualShown = false; manualBtn.style.display = 'none';
                setStatus('Step 3/3: Look back at center, then turn slightly RIGHT', '');
              }}
            }} else if (noseRatio >= 0.60) {{
              turnHold++;
              if (turnHold >= 2) {{
                const d = await extractDesc(fastOpts);
                if (d) {{
                  collected.push(d);
                  p2.className = 'pill done'; p3.className = 'pill active';
                  stage = 'right'; turnHold = 0; returnedCenter = false;
                  stageStart = Date.now(); manualShown = false; manualBtn.style.display = 'none';
                  setStatus('Great! Look back at the center, then turn slightly RIGHT', 'ok');
                }}
              }} else {{
                setStatus('Hold your head turned LEFT for a moment...', 'ok');
              }}
            }} else if (noseRatio <= 0.40) {{
              turnHold = 0;
              setStatus('Wrong side — please turn your head to your LEFT.', 'err');
            }} else {{
              turnHold = 0;
              setStatus('Step 2/3: Slowly turn your head slightly LEFT', '');
            }}
          }} else if (stage === 'right') {{
            if (forceThisStep) {{
              const d = await extractDesc(fastOpts);
              if (d) {{ collected.push(d); p3.className = 'pill done'; manualBtn.style.display = 'none'; stage = 'done'; }}
            }} else if (!returnedCenter) {{
              if (noseRatio >= 0.43 && noseRatio <= 0.57) {{
                returnedCenter = true;
                setStatus('Step 3/3: Now slowly turn your head slightly RIGHT', '');
              }} else {{
                setStatus('Great! Look back at the center first, then turn RIGHT.', '');
              }}
            }} else if (noseRatio <= 0.40) {{
              turnHold++;
              if (turnHold >= 2) {{
                const d = await extractDesc(fastOpts);
                if (d) {{ collected.push(d); p3.className = 'pill done'; manualBtn.style.display = 'none'; stage = 'done'; }}
              }} else {{
                setStatus('Hold your head turned RIGHT for a moment...', 'ok');
              }}
            }} else if (noseRatio >= 0.60) {{
              turnHold = 0;
              setStatus('Wrong side — please turn your head to your RIGHT.', 'err');
            }} else {{
              turnHold = 0;
              setStatus('Step 3/3: Now slowly turn your head slightly RIGHT', '');
            }}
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
        openSlotPicker();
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
      <div class="prompt-text">"My name is __CANDIDATE_DISP__ and I am ready to start my interview"</div>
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
      setStatus('Listening... Read: "My name is ' + CFG.candidateName + ' and I am ready to start my interview"', '');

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
        match_threshold=0.58,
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
        if bot_st in ("in_progress", "active") and sid:
            commit_session_attempt_if_needed(
                db,
                tid,
                uname,
                sid,
                reason=f"Candidate entered live interview (bot status: {bot_st}).",
            )
        if bot_st in ("failed", "aborted", "unavailable"):
            upd["is_live"] = False
            release_bot_session_monitor(tid, uname, sid)
            cancel_zoom_duration_guard(sid)
            release_zoom_host_lock(db, session_id=sid)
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
        if sid:
            commit_session_attempt_if_needed(
                db,
                tid,
                uname,
                sid,
                reason="Interview question progression began.",
            )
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
        if sid:
            commit_session_attempt_if_needed(
                db,
                tid,
                uname,
                sid,
                reason="Candidate question answer recorded.",
            )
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
                {
                    "_id": 0,
                    "status": 1,
                    "ended_reason": 1,
                    "meeting_id": 1,
                    "is_auto_created": 1,
                    "zoom_host_user_id": 1,
                },
            )
            if sid
            else None
        )
        was_terminated = bool(existing_sess and existing_sess.get("status") == "terminated")
        is_duration_cutoff = bool(
            payload.get("duration_limit_ended")
            or str((existing_sess or {}).get("ended_reason") or "").strip() == "time_limit_cutoff"
        )
        is_technical_exit = (
            bot_status_final in ("failed", "no_show", "aborted", "unavailable")
            and not was_terminated
            and not is_duration_cutoff
        )
        resolved_code = failure_code or (bot_status_final if is_technical_exit else "")
        resolved_reason = detail_msg or (f"Bot exited with status: {bot_status_final}" if is_technical_exit else "")
        if sid and (answers or is_duration_cutoff or was_terminated or bot_status_final in ("completed", "no_show")):
            commit_session_attempt_if_needed(
                db,
                tid,
                uname,
                sid,
                reason=f"Interview completed with status {bot_status_final}.",
            )
        end_exam_session(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            completed=(is_duration_cutoff or (not is_technical_exit and not was_terminated)),
            termination_reason="",
            ended_reason="time_limit_cutoff" if is_duration_cutoff else "",
        )
        if existing_sess and existing_sess.get("is_auto_created") and existing_sess.get("meeting_id"):
            background_tasks.add_task(end_zoom_meeting, str(existing_sess["meeting_id"]))
        if (
            sid
            and bot_status_final in ("failed", "aborted", "unavailable")
            and not answers
            and not was_terminated
            and not is_duration_cutoff
        ):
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
