"""Book a Demo request endpoint (/demo/request)."""
import re
from datetime import datetime, timezone
from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.db import get_db
from app.services.email_service import send_email_async

router = APIRouter()

EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


class DemoRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=160)
    description: str = Field(..., min_length=10, max_length=2000)

    @field_validator("name", "description")
    @classmethod
    def clean_text(cls, v: str) -> str:
        return v.strip()

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not EMAIL_RE.match(cleaned):
            raise ValueError("Please provide a valid email address")
        return cleaned


@router.post("/request")
async def submit_demo_request(body: DemoRequest):
    """Store demo request and notify platform owner + requester via SMTP."""
    db = get_db()
    now = datetime.now(timezone.utc)

    db.demo_requests.insert_one({
        "name": body.name,
        "email": body.email,
        "description": body.description,
        "status": "pending",
        "created_at": now,
    })

    admin_sent = False
    if settings.demo_notify_email:
        admin_subject = f"[Book a Demo] New request from {body.name}"
        admin_body = (
            f"New Demo Request on {settings.app_name}\n"
            f"----------------------------------------\n"
            f"Name:  {body.name}\n"
            f"Email: {body.email}\n"
            f"Time:  {now.isoformat()}\n\n"
            f"Description:\n{body.description}\n"
        )
        admin_sent = await send_email_async(settings.demo_notify_email, admin_subject, admin_body)

    user_subject = f"{settings.app_name} - Demo Request Received"
    user_body = (
        f"Hi {body.name},\n\n"
        f"Thank you for requesting a demo of {settings.app_name}.\n"
        f"Our team has received your message and will contact you within 48 hours.\n\n"
        f"Best regards,\n{settings.app_name} Team\n"
    )
    await send_email_async(body.email, user_subject, user_body)

    return {
        "success": True,
        "message": "Thank you! Your demo request has been submitted. We will contact you within 48 hours.",
        "email_sent": admin_sent,
    }
