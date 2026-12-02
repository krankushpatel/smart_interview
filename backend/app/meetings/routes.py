"""Multi-tenant Meeting Launcher, Mobile/Ngrok Face Registration page, and Bot-Worker callbacks."""
from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.auth.dependencies import get_current_user
from app.config import settings
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.services.evaluation_service import run_session_ai_evaluation_task
from app.services.exam_session_service import end_exam_session, start_exam_session, submit_question_answer
from app.services.face_service import register_student_face
from app.services.meeting_service import (
    bot_internal_secret,
    create_open_google_meet,
    create_zoom_meeting,
    generate_meeting_sdk_signature,
    generate_video_sdk_token,
    get_fresh_zoom_start_url,
    is_google_meet_api_configured,
    is_zoom_oauth_configured,
    is_zoom_video_sdk_configured,
    launch_bot_worker_session,
    normalize_meeting_room_key,
    sign_face_page_token,
    stop_bot_worker_session,
    verify_face_page_token,
)
from app.services.platform_settings import get_effective_settings, get_public_base_url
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
    for live in db.live_exams.find(
        {"is_live": True},
        {"_id": 0, "tenant_id": 1, "username": 1, "room_key": 1, "meeting_url": 1, "mode": 1},
    ):
        same_user = (
            str(live.get("tenant_id") or "").strip().lower() == tenant_id.strip().lower()
            and str(live.get("username") or "").strip() == username.strip()
        )
        if same_user:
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
    raise ValueError(f"Auto-create is not supported for provider '{provider}'.")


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

    join_url = ""
    bot_meeting_url = ""
    meeting_id = ""
    room_key = ""

    if active_live and active_live.get("session_id") and (active_live.get("meeting_url") or "").strip():
        session_id = str(active_live["session_id"])
        join_url = str(active_live["meeting_url"]).strip()
        meeting_id = str(active_live.get("meeting_id") or "").strip()
        room_key = str(active_live.get("room_key") or "").strip() or normalize_meeting_room_key(provider, join_url)
        bot_meeting_url = join_url
        if provider == "zoom" and meeting_id:
            fresh_start = await get_fresh_zoom_start_url(meeting_id)
            if fresh_start:
                bot_meeting_url = fresh_start
    else:
        explicit_sched_link = (schedule.get("meeting_link") or "").strip()
        link_key = {"zoom": "zoom_meeting_link", "google_meet": "google_meet_link", "teams": "teams_meeting_link"}.get(provider, "")
        org_saved_link = (org_settings.get(link_key) or "").strip()
        can_auto = (
            (provider == "zoom" and is_zoom_oauth_configured())
            or (provider == "google_meet" and is_google_meet_api_configured())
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
                join_url, bot_meeting_url, meeting_id = await _provision_private_room(
                    provider, tenant_id, username, disp_name
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Could not create private {provider.replace('_', ' ').title()} room: {exc}",
                )
            if not join_url:
                raise HTTPException(status_code=502, detail="Auto-created meeting did not return a valid join URL.")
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
            bot_meeting_url = join_url
            if provider == "zoom" and meeting_id:
                fresh_start = await get_fresh_zoom_start_url(meeting_id)
                if fresh_start:
                    bot_meeting_url = fresh_start
                elif schedule.get("zoom_host_url"):
                    bot_meeting_url = schedule["zoom_host_url"]

        if active_live and active_live.get("session_id"):
            session_id = str(active_live["session_id"])
            db.live_exams.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"$set": {"meeting_url": join_url, "meeting_id": meeting_id, "room_key": room_key}},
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
            )
            session_id = started["session_id"]

    eff_platform = get_effective_settings()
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
        "bot_name": eff_platform.get("bot_name", "AI Interviewer"),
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

    dispatch_res = await launch_bot_worker_session(bot_payload)
    db.live_exams.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"$set": {"bot_status": "launching" if dispatch_res.get("dispatched") else "unavailable", "mode": provider}},
    )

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
        reg_url = f"{pub}/meetings/face-register-page?tenant_id={quote(tid)}&username={quote(uname)}"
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
):
    """Guided 3-angle Face ID registration page served over Ngrok HTTPS."""
    db = get_db()
    tid = tenant_id.strip().lower()
    uname = username.strip()
    user = db.users.find_one({"tenant_id": tid, "username": uname, "role": "student"}, {"_id": 0})
    if not user:
        raise HTTPException(status_code=404, detail="Student not found.")

    disp = (user.get("name") or uname).strip()
    already = bool(user.get("face_registered") and len(user.get("face_descriptor") or []) == 128)
    tok = sign_face_page_token(tid, uname)
    launch_url = f"/meetings/launch?tenant_id={quote(tid)}&username={quote(uname)}"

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
    async function extractDesc() {{
      const d = await faceapi.detectSingleFace(video, new faceapi.TinyFaceDetectorOptions({{ inputSize: 224, scoreThreshold: 0.32 }})).withFaceLandmarks().withFaceDescriptor();
      return d && d.descriptor ? normDesc(d.descriptor) : null;
    }}
    async function scan() {{
      retryBtn.style.display = 'none'; p1.className = 'pill active'; p2.className = 'pill'; p3.className = 'pill';
      const collected = []; let frontSnap = ''; let stage = 'blink', closed = false, maxEar = 0.26;
      const fastOpts = new faceapi.TinyFaceDetectorOptions({{ inputSize: 160, scoreThreshold: 0.30 }});
      try {{
        const start = Date.now();
        while (stage !== 'done') {{
          if (Date.now() - start > 75000) throw new Error('Timed out. Ensure bright lighting and try again.');
          const dets = await faceapi.detectAllFaces(video, fastOpts).withFaceLandmarks();
          if (!dets || !dets.length) {{ setStatus('No face detected. Look directly at camera.', 'err'); await new Promise(r => setTimeout(r, 150)); continue; }}
          if (dets.length > 1) {{ setStatus('Multiple faces detected. Only 1 person allowed.', 'err'); await new Promise(r => setTimeout(r, 200)); continue; }}
          const lm = dets[0].landmarks, pts = lm.positions;
          const ear = (calcEAR(lm.getLeftEye()) + calcEAR(lm.getRightEye())) / 2.0;
          const noseRatio = (pts[30].x - pts[0].x) / Math.max(1, pts[16].x - pts[0].x);
          if (stage === 'blink') {{
            if (ear > maxEar) maxEar = Math.min(0.40, ear);
            const th = Math.max(0.22, maxEar * 0.83);
            if (ear < th) {{ closed = true; setStatus('Blink detected! Open eyes...', 'ok'); }}
            else if (closed && ear >= th + 0.015) {{
              const d = await extractDesc();
              if (d) {{ collected.push(d); frontSnap = snap(); p1.className = 'pill done'; p2.className = 'pill active'; stage = 'left'; }}
            }} else setStatus('Step 1/3: Look straight and BLINK once...', '');
          }} else if (stage === 'left') {{
            if (noseRatio > 0.56) {{
              const d = await extractDesc();
              if (d) {{ collected.push(d); p2.className = 'pill done'; p3.className = 'pill active'; stage = 'right'; }}
            }} else setStatus('Step 2/3: Gently turn your head slightly LEFT...', '');
          }} else if (stage === 'right') {{
            if (noseRatio < 0.44) {{
              const d = await extractDesc();
              if (d) {{ collected.push(d); p3.className = 'pill done'; stage = 'done'; }}
            }} else setStatus('Step 3/3: Gently turn your head slightly RIGHT...', '');
          }}
          await new Promise(r => setTimeout(r, 50));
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
        await faceapi.nets.tinyFaceDetector.loadFromUri('/face-models');
        await faceapi.nets.faceLandmark68Net.loadFromUri('/face-models');
        await faceapi.nets.faceRecognitionNet.loadFromUri('/face-models');
        scan();
      }} catch (e) {{
        setStatus('Camera/model error: ' + (e.message || e), 'err');
        retryBtn.style.display = 'inline-block';
      }}
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_doc)


@router.post("/register-face")
async def register_face_from_page(body: PageRegisterFacePayload):
    tid = body.tenant_id.strip().lower()
    uname = body.username.strip()
    if not verify_face_page_token(tid, uname, body.token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid face registration token.")
    db = get_db()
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

    if event == "status":
        bot_st = str(payload.get("status") or "active")
        db.live_exams.update_one(
            {"tenant_id": tid, "username": uname, "session_id": sid},
            {"$set": {"bot_status": bot_st, "status": "active" if bot_st == "in_progress" else bot_st, "updated_at": now}},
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

        if uname:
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
        if video_file:
            db.exam_recordings.update_one(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {
                    "$set": {
                        "tenant_id": tid,
                        "username": uname,
                        "session_id": sid,
                        "video_file": video_file,
                        "duration_sec": int(payload.get("duration_sec") or 0),
                        "size_mb": float(payload.get("size_mb") or 0.0),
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
            db.screen_recordings.update_one(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {
                    "$set": {
                        "tenant_id": tid,
                        "username": uname,
                        "session_id": sid,
                        "video_file": screen_file,
                        "duration_sec": int(payload.get("duration_sec") or 0),
                        "size_mb": float(payload.get("screen_size_mb") or 0.0),
                        "submitted_at": now,
                    }
                },
                upsert=True,
            )
            db.submissions.update_many(
                {"tenant_id": tid, "username": uname, "session_id": sid},
                {"$set": {"has_screen": True, "screen_file": screen_file}},
            )
        bot_status_final = str(payload.get("status") or "completed")
        is_no_show = bot_status_final in ("no_show", "aborted")
        end_exam_session(
            db=db,
            tenant_id=tid,
            username=uname,
            session_id=sid,
            completed=(bot_status_final not in ("failed", "no_show", "aborted")),
            termination_reason="" if is_no_show else str(payload.get("error") or ""),
        )
        if is_no_show and payload.get("reason"):
            db.session_logs.insert_one(
                {
                    "tenant_id": tid,
                    "username": uname,
                    "session_id": sid,
                    "action": f"bot_{bot_status_final}",
                    "details": str(payload.get("reason")),
                    "timestamp": now,
                }
            )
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
