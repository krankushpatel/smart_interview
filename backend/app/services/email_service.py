"""Centralized async-safe SMTP email service supporting per-tenant Reply-To and ngrok launcher links."""
from __future__ import annotations

import asyncio
import html
import logging
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from app.services.platform_settings import get_effective_settings, get_public_base_url

log = logging.getLogger("interview_new.email")


def _get_smtp_config() -> Dict[str, Any]:
    eff = get_effective_settings()
    host = (eff.get("smtp_host") or "smtp.gmail.com").strip()
    try:
        port = int(eff.get("smtp_port") or 587)
    except ValueError:
        port = 587
    user = (eff.get("smtp_user") or "").strip()
    password = (eff.get("smtp_password") or "").strip()
    from_addr = (eff.get("from_email") or user).strip()
    app_name = (eff.get("app_name") or "AI Interview Platform").strip()
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "from_addr": from_addr,
        "app_name": app_name,
        "configured": bool(user and password),
    }


def is_smtp_configured() -> bool:
    return bool(_get_smtp_config()["configured"])


def _send_sync(
    to_email: str,
    subject: str,
    plain_body: str,
    html_body: Optional[str] = None,
    *,
    sender_display: str = "",
    reply_to: str = "",
    smtp_override: Optional[Dict[str, Any]] = None,
) -> bool:
    cfg = smtp_override or _get_smtp_config()
    if not cfg.get("user") or not cfg.get("password"):
        log.warning("Centralized SMTP not configured; skipping email to %s", to_email)
        return False
    try:
        msg = MIMEMultipart("alternative" if html_body else "mixed")
        display_name = (sender_display or cfg.get("app_name") or "AI Interview Platform").strip()
        msg["From"] = formataddr((display_name, cfg["from_addr"] or cfg["user"]))
        msg["To"] = to_email
        msg["Subject"] = subject
        if reply_to and "@" in reply_to:
            msg["Reply-To"] = reply_to

        msg.attach(MIMEText(plain_body, "plain", "utf-8"))
        if html_body:
            msg.attach(MIMEText(html_body, "html", "utf-8"))

        with smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
        log.info("Email sent to %s (%s)", to_email, subject)
        return True
    except Exception as exc:
        log.error("SMTP send failed for %s: %s", to_email, exc)
        return False


async def send_email_async(
    to_email: str,
    subject: str,
    body: str,
    *,
    html_body: Optional[str] = None,
    sender_display: str = "",
    reply_to: str = "",
) -> bool:
    """Send email asynchronously in a thread pool without blocking the FastAPI event loop."""
    return await asyncio.to_thread(
        _send_sync,
        to_email,
        subject,
        body,
        html_body,
        sender_display=sender_display,
        reply_to=reply_to,
    )


async def test_smtp_connection(
    *,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    from_email: str = "",
    to_email: str = "",
) -> Dict[str, Any]:
    """Verify SMTP credentials and optionally send a verification test email."""
    def _verify() -> None:
        with smtplib.SMTP(smtp_host.strip(), int(smtp_port), timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(smtp_user.strip(), smtp_password.strip())
            if to_email and "@" in to_email:
                msg = MIMEText(
                    "SMTP configuration is working properly for InterviewNew platform notifications.",
                    "plain",
                    "utf-8",
                )
                msg["From"] = formataddr(("Interview Platform SMTP Test", (from_email or smtp_user).strip()))
                msg["To"] = to_email.strip()
                msg["Subject"] = "SMTP Verification Successful - Interview Platform"
                server.send_message(msg)

    await asyncio.to_thread(_verify)
    return {
        "success": True,
        "message": (
            f"SMTP authenticated and test mail delivered to {to_email.strip()}"
            if to_email and "@" in to_email
            else f"SMTP login verified for {smtp_user.strip()}"
        ),
    }


def _format_ist_12h(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ist_dt = dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
        return ist_dt.strftime("%d %b %Y, %I:%M %p IST")
    except Exception:
        return iso_str


async def send_schedule_email_async(
    to_email: str,
    candidate_name: str,
    org_name: str,
    start_time: str,
    end_time: str,
    provider: str = "web_portal",
    meeting_link: str = "",
    topics: Optional[List[str]] = None,
    *,
    tenant_id: str = "",
    username: str = "",
    face_registered: bool = False,
    meeting_id: str = "",
    passcode: str = "",
    reply_to: str = "",
) -> bool:
    """Send rich HTML + plain-text 12-hour schedule email with Ngrok Launcher & Face ID gate."""
    cfg = _get_smtp_config()
    if not cfg["configured"]:
        return False

    provider_labels = {
        "web_portal": "Chrome (Web Portal) Exam",
        "zoom": "Zoom Video Meeting",
        "google_meet": "Google Meet",
        "teams": "Microsoft Teams",
    }
    provider_colors = {
        "web_portal": "#2563eb",
        "zoom": "#2563eb",
        "google_meet": "#059669",
        "teams": "#4f46e5",
    }
    mode_label = provider_labels.get(provider, "Chrome (Web Portal) Exam")
    accent = provider_colors.get(provider, "#2563eb")
    start_disp = _format_ist_12h(start_time)
    end_disp = _format_ist_12h(end_time)
    topics_str = ", ".join(topics) if topics else "Comprehensive Technical Assessment"
    base_url = get_public_base_url().rstrip("/")

    t_q = quote(tenant_id or "")
    u_q = quote(username or "")
    if tenant_id and username:
        from app.services.meeting_service import sign_face_page_token

        tok_q = quote(sign_face_page_token(tenant_id.strip().lower(), username.strip()))
        face_url = f"{base_url}/meetings/face-register-page?tenant_id={t_q}&username={u_q}&token={tok_q}"
    else:
        face_url = f"{base_url}/student"
    launcher_url = (
        f"{base_url}/student"
        if provider == "web_portal"
        else (
            f"{base_url}/meetings/launch?tenant_id={t_q}&username={u_q}"
            if (tenant_id and username)
            else meeting_link or f"{base_url}/student"
        )
    )

    face_html = (
        """
        <div style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:8px;padding:12px 14px;margin:16px 0;font-size:13px;color:#065f46;text-align:center;">
          ✅ <strong>Face ID Registered</strong> - Live identity verification is active for your session.
        </div>
        """
        if face_registered
        else f"""
        <div style="background:#fffbeb;border:1px solid #fcd34d;border-radius:10px;padding:15px 16px;margin:16px 0;text-align:center;">
          <div style="font-size:14px;font-weight:700;color:#92400e;margin-bottom:6px;">
            📸 Step 1 (Required Once): Register Your Face ID Before Joining
          </div>
          <div style="font-size:13px;color:#78350f;margin-bottom:12px;">
            Your interview access will unlock once your one-time Face ID verification scan is complete.
          </div>
          <a href="{html.escape(face_url)}" style="display:inline-block;background:#f59e0b;color:#ffffff !important;padding:10px 22px;border-radius:8px;font-weight:700;text-decoration:none;font-size:14px;">
            Register Your Face ID
          </a>
        </div>
        """
    )

    creds_html = ""
    creds_plain = ""
    if provider == "zoom" and (meeting_id or passcode):
        creds_html = f"""
        <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:14px;margin:14px 0;font-family:monospace;font-size:13px;">
          <div style="font-weight:700;margin-bottom:6px;font-family:sans-serif;color:#0f172a;">Zoom Meeting Credentials</div>
          <div><strong>Username:</strong> {html.escape(username)}</div>
          {f'<div><strong>Meeting ID:</strong> {html.escape(meeting_id)}</div>' if meeting_id else ''}
          {f'<div><strong>Passcode:</strong> {html.escape(passcode)}</div>' if passcode else ''}
        </div>
        """
        creds_plain = (
            f"Meeting ID: {meeting_id}\nPasscode: {passcode}\n"
            if meeting_id or passcode
            else ""
        )

    backup_html = (
        f"""
        <div style="margin-top:10px;">
          <a href="{html.escape(meeting_link)}" style="display:inline-block;background:#f1f5f9;color:#334155 !important;padding:9px 16px;border-radius:6px;font-weight:600;text-decoration:none;font-size:13px;">
            Direct {html.escape(mode_label)} Link (Backup)
          </a>
        </div>
        """
        if provider != "web_portal" and meeting_link
        else ""
    )

    cta_label = "Open Student Exam Portal" if provider == "web_portal" else f"Join {mode_label}"
    how_it_works = (
        "<li>Click the button above during your scheduled window to pass Face &amp; Mic verification and begin on Chrome (Web Portal).</li>"
        if provider == "web_portal"
        else (
            "<li>Click the Join button above during your scheduled window (verifies Face ID, attempts &amp; timetable"
            + ("" if meeting_link else ", then opens your private 1-on-1 room automatically")
            + ").</li>"
            "<li>Once in the meeting, our AI Interviewer displays questions on screen and in chat; type <code>/submit</code> or <code>/skip</code> after speaking.</li>"
        )
    )

    subject = f"Interview Scheduled: {org_name} ({mode_label}) - {start_disp}"
    html_body = f"""<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;background:#f8fafc;margin:0;padding:20px;color:#1e293b;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 4px 16px rgba(0,0,0,0.06);">
    <div style="background:{accent};color:#ffffff;padding:22px 24px;text-align:center;">
      <h1 style="margin:0;font-size:20px;font-weight:700;">{html.escape(mode_label)} Scheduled</h1>
      <p style="margin:6px 0 0;opacity:0.92;font-size:14px;">{html.escape(org_name)}</p>
    </div>
    <div style="padding:24px;">
      <p style="font-size:15px;margin-top:0;">Hello <strong>{html.escape(candidate_name)}</strong>,</p>
      <p style="font-size:14px;line-height:1.55;color:#475569;">
        Your assessment has been scheduled by <strong>{html.escape(org_name)}</strong> via <strong>{html.escape(mode_label)}</strong>.
      </p>
      <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:15px;margin:16px 0;font-size:14px;">
        <div style="margin-bottom:6px;"><strong>Start:</strong> {html.escape(start_disp)}</div>
        <div style="margin-bottom:6px;"><strong>End:</strong> {html.escape(end_disp)}</div>
        <div><strong>Topics:</strong> {html.escape(topics_str)}</div>
      </div>
      {creds_html}
      {face_html}
      <div style="margin:22px 0;text-align:center;">
        <a href="{html.escape(launcher_url)}" style="display:inline-block;background:{accent};color:#ffffff !important;padding:13px 26px;border-radius:8px;font-weight:700;text-decoration:none;font-size:15px;">
          {html.escape(cta_label)}
        </a>
        {backup_html}
      </div>
      <div style="background:#fef2f2;border:1px solid #fecaca;border-radius:8px;padding:12px 14px;font-size:13px;color:#991b1b;">
        <strong>Important Instructions:</strong>
        <ul style="margin:6px 0 0;padding-left:18px;line-height:1.5;">
          {how_it_works}
          <li>Access is restricted strictly to your scheduled time window. Keep your webcam &amp; microphone enabled.</li>
        </ul>
      </div>
    </div>
    <div style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:14px;text-align:center;font-size:12px;color:#64748b;">
      Sent for {html.escape(org_name)} via {html.escape(cfg['app_name'])}
    </div>
  </div>
</body>
</html>"""

    plain_body = (
        f"Hello {candidate_name},\n\n"
        f"Your interview has been scheduled by {org_name}.\n\n"
        f"Mode: {mode_label}\n"
        f"Start: {start_disp}\n"
        f"End: {end_disp}\n"
        f"Topics: {topics_str}\n"
        f"{creds_plain}"
        f"\nFace ID Registration Link: {face_url}\n"
        f"Join / Launcher Link: {launcher_url}\n"
        + (f"Direct Backup Meeting Link: {meeting_link}\n" if provider != "web_portal" and meeting_link else "")
        + f"\nPlease join only within your scheduled window.\n\nBest regards,\n{org_name}"
    )

    sender_display = f"{org_name} ({cfg['app_name']})"
    return await send_email_async(
        to_email,
        subject,
        plain_body,
        html_body=html_body,
        sender_display=sender_display,
        reply_to=reply_to,
    )


async def send_interview_recovery_email_async(
    *,
    to_email: str,
    candidate_name: str,
    tenant_id: str,
    username: str,
    org_name: str = "",
    provider: str = "zoom",
    reply_to: str = "",
) -> bool:
    """Send a simple recovery email when an interview session stops due to a technical issue."""
    cfg = _get_smtp_config()
    if not cfg["configured"] or not (to_email or "").strip():
        return False

    base_url = get_public_base_url().rstrip("/")
    t_q = quote((tenant_id or "default").strip().lower())
    u_q = quote((username or "").strip())
    resume_url = (
        f"{base_url}/student"
        if (provider or "").strip().lower() == "web_portal"
        else f"{base_url}/meetings/launch?tenant_id={t_q}&username={u_q}"
    )
    disp_org = (org_name or "").strip() or cfg.get("app_name") or "Interview Portal"
    subject = f"Technical issue detected — please try again ({disp_org})"
    html_body = f"""<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;background:#f8fafc;margin:0;padding:20px;color:#1e293b;">
  <div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 4px 16px rgba(0,0,0,0.06);">
    <div style="background:#dc2626;color:#ffffff;padding:20px 24px;text-align:center;">
      <h1 style="margin:0;font-size:19px;font-weight:700;">Technical Issue Detected</h1>
      <p style="margin:6px 0 0;opacity:0.92;font-size:13px;">{html.escape(disp_org)}</p>
    </div>
    <div style="padding:24px;">
      <p style="font-size:15px;margin-top:0;">Hello <strong>{html.escape(candidate_name or username)}</strong>,</p>
      <p style="font-size:14px;line-height:1.6;color:#334155;">
        Technical issue detected &mdash; please try again. Your interview was interrupted before it could finish properly.
      </p>
      <div style="margin:22px 0;text-align:center;">
        <a href="{html.escape(resume_url)}" style="display:inline-block;background:#2563eb;color:#ffffff !important;padding:13px 26px;border-radius:8px;font-weight:700;text-decoration:none;font-size:15px;">
          Click here to resume
        </a>
      </div>
      <p style="font-size:12px;color:#64748b;margin:0;line-height:1.5;">
        If the button does not work, copy and open this link in your browser:<br />
        <a href="{html.escape(resume_url)}" style="color:#2563eb;word-break:break-all;">{html.escape(resume_url)}</a>
      </p>
    </div>
  </div>
</body>
</html>"""
    plain_body = (
        f"Hello {candidate_name or username},\n\n"
        "Technical issue detected - please try again.\n"
        "Your interview was interrupted before finishing.\n\n"
        f"Click here to resume: {resume_url}\n"
    )
    return await send_email_async(
        to_email=to_email,
        subject=subject,
        body=plain_body,
        html_body=html_body,
        sender_display=disp_org,
        reply_to=reply_to,
    )


async def send_late_slot_blocked_email_async(
    *,
    to_email: str,
    candidate_name: str,
    org_name: str,
    tenant_id: str,
    username: str,
    provider: str = "zoom",
    next_slot_start: str = "",
    reply_to: str = "",
) -> bool:
    """Notify a student when >10m late entry collides with another booked exclusive slot."""
    cfg = _get_smtp_config()
    if not cfg["configured"] or not (to_email or "").strip():
        return False

    base_url = get_public_base_url().rstrip("/")
    portal_url = f"{base_url}/login"
    mode_label = {
        "zoom": "Zoom Video Meeting",
        "google_meet": "Google Meet",
        "teams": "Microsoft Teams",
        "web_portal": "Chrome (Web Portal)",
    }.get(provider, provider.replace("_", " ").title())
    next_disp = _format_ist_12h(next_slot_start) if next_slot_start else "shortly"
    contact_note = f" ({reply_to})" if reply_to and "@" in reply_to else ""

    subject = f"Interview Slot Missed — Contact Organization ({org_name or tenant_id})"
    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;">
  <div style="max-width:600px;margin:24px auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e2e8f0;">
    <div style="background:#dc2626;color:#ffffff;padding:22px 26px;">
      <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;opacity:0.9;">{html.escape(cfg['app_name'])}</div>
      <h1 style="margin:6px 0 0;font-size:20px;font-weight:700;">Another Meeting Scheduled Next — Slot Missed</h1>
    </div>
    <div style="padding:26px;font-size:14px;color:#334155;line-height:1.6;">
      <p style="margin:0 0 14px;">Hello <strong>{html.escape(candidate_name or username)}</strong>,</p>
      <p style="margin:0 0 14px;">
        Your scheduled <strong>{html.escape(mode_label)}</strong> interview could not start because the 10-minute grace window passed
        and another candidate has already booked the upcoming slot starting at <strong>{html.escape(next_disp)}</strong>.
      </p>
      <div style="background:#fef2f2;border:1px solid #fecaca;border-radius:8px;padding:14px;margin:16px 0;color:#991b1b;">
        <strong>Action Required:</strong> Please contact <strong>{html.escape(org_name or tenant_id)}</strong>{html.escape(contact_note)}
        so your administrator can assign a fresh time slot or re-open slot booking for you.
      </div>
      <div style="margin-top:20px;text-align:center;">
        <a href="{html.escape(portal_url)}" style="display:inline-block;background:#2563eb;color:#ffffff !important;padding:11px 22px;border-radius:8px;font-weight:600;text-decoration:none;">
          Open Student Portal
        </a>
      </div>
    </div>
  </div>
</body>
</html>"""

    plain_body = (
        f"Hello {candidate_name or username},\n\n"
        f"Your scheduled {mode_label} interview could not start because your 10-minute start window passed "
        f"and another candidate has booked the upcoming slot at {next_disp}.\n\n"
        f"Please contact {org_name or tenant_id}{contact_note} to request a new time slot.\n\n"
        f"Student Portal: {portal_url}\n"
    )
    sender_display = f"{org_name or cfg['app_name']} ({cfg['app_name']})"
    return await send_email_async(
        to_email,
        subject,
        plain_body,
        html_body=html_body,
        sender_display=sender_display,
        reply_to=reply_to,
    )


async def send_student_credentials_email_async(
    to_email: str,
    candidate_name: str,
    org_name: str,
    *,
    tenant_id: str,
    username: str,
    raw_password: str,
    group_name: str = "Individual",
    reply_to: str = "",
    schedule_selection_mode: str = "admin",
    org_timetable_summary: str = "",
) -> bool:
    """Send onboarding credentials email with a one-time Face ID registration link."""
    cfg = _get_smtp_config()
    if not cfg["configured"]:
        return False

    base_url = get_public_base_url().rstrip("/")
    t_q = quote(tenant_id or "")
    u_q = quote(username or "")
    if tenant_id and username:
        from app.services.meeting_service import sign_face_page_token

        tok_q = quote(sign_face_page_token(tenant_id.strip().lower(), username.strip()))
        face_url = f"{base_url}/meetings/face-register-page?tenant_id={t_q}&username={u_q}&token={tok_q}"
    else:
        face_url = f"{base_url}/student"
    portal_url = f"{base_url}/login"

    is_student_self = (schedule_selection_mode or "admin").strip().lower() == "student"
    tt_note = f" ({org_timetable_summary})" if org_timetable_summary else ""
    step_title = (
        "📸 Step 1 &amp; 2: Register Face ID &amp; Choose Your Exam Slot"
        if is_student_self
        else "📸 Step 1 (Required Once): Register Your Face ID"
    )
    step_desc = (
        f"Complete your one-time Face ID scan first, then immediately select your preferred Exam Mode and available interview slot{html.escape(tt_note)}."
        if is_student_self
        else "Please complete your one-time Face ID scan now so you can join your scheduled interview without delay."
    )
    step_cta = "Register Face ID &amp; Choose Slot" if is_student_self else "Register Your Face ID"

    subject = (
        f"Your Interview Portal Credentials, Face ID & Slot Booking ({org_name})"
        if is_student_self
        else f"Your Interview Portal Credentials & Face ID Setup ({org_name})"
    )
    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;">
  <div style="max-width:600px;margin:24px auto;background:#ffffff;border-radius:12px;overflow:hidden;border:1px solid #e2e8f0;box-shadow:0 4px 12px rgba(15,23,42,0.06);">
    <div style="background:#2563eb;color:#ffffff;padding:22px 26px;">
      <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;opacity:0.9;">{html.escape(cfg['app_name'])}</div>
      <h1 style="margin:6px 0 0;font-size:21px;font-weight:700;">Account Created &amp; Face ID Setup</h1>
    </div>
    <div style="padding:26px;">
      <p style="margin:0 0 14px;font-size:15px;">Hello <strong>{html.escape(candidate_name)}</strong>,</p>
      <p style="margin:0 0 16px;font-size:14px;color:#334155;line-height:1.55;">
        Your student account has been created by <strong>{html.escape(org_name)}</strong>. Use the credentials below to access the portal.
      </p>
      <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:15px;margin:16px 0;font-size:14px;">
        <div style="margin-bottom:6px;"><strong>Organization ID:</strong> {html.escape(tenant_id)}</div>
        <div style="margin-bottom:6px;"><strong>Username:</strong> <code>{html.escape(username)}</code></div>
        <div style="margin-bottom:6px;"><strong>Password:</strong> <code>{html.escape(raw_password)}</code></div>
        <div><strong>Group:</strong> {html.escape(group_name or 'Individual')}</div>
      </div>
      <div style="background:#fffbeb;border:1px solid #fcd34d;border-radius:10px;padding:16px;margin:18px 0;text-align:center;">
        <div style="font-size:14px;font-weight:700;color:#92400e;margin-bottom:6px;">
          {step_title}
        </div>
        <div style="font-size:13px;color:#78350f;margin-bottom:14px;line-height:1.5;">
          {step_desc}
        </div>
        <a href="{html.escape(face_url)}" style="display:inline-block;background:#f59e0b;color:#ffffff !important;padding:11px 24px;border-radius:8px;font-weight:700;text-decoration:none;font-size:14px;">
          {step_cta}
        </a>
      </div>
      <div style="margin:18px 0 6px;text-align:center;">
        <a href="{html.escape(portal_url)}" style="display:inline-block;background:#2563eb;color:#ffffff !important;padding:11px 22px;border-radius:8px;font-weight:600;text-decoration:none;font-size:14px;">
          Open Student Portal
        </a>
      </div>
    </div>
    <div style="background:#f8fafc;border-top:1px solid #e2e8f0;padding:14px;text-align:center;font-size:12px;color:#64748b;">
      Sent for {html.escape(org_name)} via {html.escape(cfg['app_name'])}
    </div>
  </div>
</body>
</html>"""

    plain_step = (
        f"Step 1 & 2: Register Your Face ID and select your Exam Mode & Time Slot{tt_note}:\n{face_url}\n\n"
        if is_student_self
        else f"Step 1 (Required Once): Register Your Face ID before your exam:\n{face_url}\n\n"
    )
    plain_body = (
        f"Hello {candidate_name},\n\n"
        f"Your student account has been created by {org_name}.\n\n"
        f"Organization ID: {tenant_id}\n"
        f"Username: {username}\n"
        f"Password: {raw_password}\n"
        f"Group: {group_name or 'Individual'}\n\n"
        f"{plain_step}"
        f"Student Portal Login: {portal_url}\n\n"
        f"Please keep these credentials safe.\n\nBest regards,\n{org_name}"
    )

    sender_display = f"{org_name} ({cfg['app_name']})"
    return await send_email_async(
        to_email,
        subject,
        plain_body,
        html_body=html_body,
        sender_display=sender_display,
        reply_to=reply_to,
    )


async def send_report_email_async(
    to_email: str,
    name: str,
    pdf_bytes: bytes,
    filename: str,
    *,
    org_name: str = "",
) -> bool:
    """Send the generated PDF evaluation report to the student's email as an attachment."""
    cfg = _get_smtp_config()
    if not cfg["configured"] or not to_email or "@" not in to_email:
        return False

    display_org = org_name or cfg["app_name"]
    subject = f"Your AI Interview Evaluation Report - {name}"
    body = (
        f"Dear {name},\n\n"
        f"Congratulations on completing your interview!\n\n"
        f"Attached to this email, you will find your detailed AI-generated performance evaluation report, "
        f"breakdown metrics, and proctoring log summary.\n\n"
        f"Best regards,\n{display_org}"
    )

    def _send_sync() -> None:
        msg = MIMEMultipart()
        msg["From"] = formataddr((f"{display_org}", cfg["from_addr"]))
        msg["To"] = to_email.strip()
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain", "utf-8"))

        attachment = MIMEApplication(pdf_bytes, _subtype="pdf")
        attachment.add_header("Content-Disposition", "attachment", filename=filename or "Interview_Report.pdf")
        msg.attach(attachment)

        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)

    try:
        await asyncio.to_thread(_send_sync)
        log.info("Report PDF emailed to %s", to_email)
        return True
    except Exception as exc:
        log.error("Failed to email report PDF to %s: %s", to_email, exc)
        return False
