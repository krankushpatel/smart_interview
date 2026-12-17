"""Clean FastAPI entrypoint for InterviewNew backend."""
import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.auth.dependencies import resolve_media_user
from app.config import settings
from app.db import ensure_indexes, get_db
from app.services.email_service import dispatch_due_interview_reminders
from app.services.exam_session_service import cleanup_stale_live_exams
from app.services.meeting_service import release_stale_zoom_host_locks
from app.services.media_utils import safe_uploads_subpath
from app.auth.routes import router as auth_router
from app.demo.routes import router as demo_router
from app.student.routes import router as student_router
from app.admin.routes import router as admin_router
from app.admin.batches import router as admin_batches_router
from app.super_admin.routes import router as super_admin_router
from app.meetings.routes import router as meetings_router
from app.realtime.routes import router as realtime_router
from app.services.zoom_sdk_runner import resolve_zoom_sdk_dist_dir


async def _stale_live_sweeper() -> None:
    """Periodically auto-close abandoned web_portal/meeting sessions whose clients disappeared."""
    await asyncio.sleep(2.0)
    while True:
        try:
            db = get_db()
            await asyncio.to_thread(cleanup_stale_live_exams, db)
            await asyncio.to_thread(release_stale_zoom_host_locks, db)
            await dispatch_due_interview_reminders(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(45.0)


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_indexes()
    try:
        release_stale_zoom_host_locks(get_db())
    except Exception:
        pass
    sweeper = asyncio.create_task(_stale_live_sweeper())
    try:
        yield
    finally:
        sweeper.cancel()
        try:
            await sweeper
        except BaseException:
            pass


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)

origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path.startswith(
        ("/face-models", "/face-lib", "/zoom-sdk-lib", "/meetings/face-register-page", "/meetings/voice-register-page", "/meetings/session-room", "/meetings/zoom-sdk-bot")
    ):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


_ALLOWED_UPLOAD_CATEGORIES = frozenset({"faces", "evidence", "recordings", "questions", "avatars"})
_ADMIN_ONLY_UPLOAD_CATEGORIES = frozenset({"evidence", "recordings", "avatars"})
_uploads_static = StaticFiles(directory=str(settings.uploads_dir))


@app.get("/uploads/{file_path:path}")
async def serve_protected_upload(file_path: str, request: Request):
    """Serve user/org media strictly after verifying auth, tenant scope, and category ACL."""
    user = resolve_media_user(request)
    raw = (file_path or "").replace("\\", "/").lstrip("/")
    if not raw or ".." in raw.split("/"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    target = safe_uploads_subpath(settings.uploads_dir, raw)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    try:
        rel_parts = target.relative_to(settings.uploads_dir.resolve()).parts
    except ValueError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    if len(rel_parts) < 3 or any(p.startswith(".") for p in rel_parts):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    category = rel_parts[0].lower()
    path_tenant = rel_parts[1].lower()
    if category not in _ALLOWED_UPLOAD_CATEGORIES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    role = str(user.get("role") or "").lower()
    user_tenant = str(user.get("tenant_id") or "").lower()
    if role != "super_admin" and path_tenant != user_tenant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-organization media access forbidden")

    if category in _ADMIN_ONLY_UPLOAD_CATEGORIES and role not in ("admin", "super_admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required for proctoring media")

    if category == "faces" and role == "student":
        uname = str(user.get("username") or "")
        safe_uname = "".join(c for c in uname if c.isalnum() or c in ("_", "-", "."))
        fname = rel_parts[-1]
        allowed_prefixes = {f"{uname}_face", f"{safe_uname}_face"}
        if not any(fname.startswith(pfx) for pfx in allowed_prefixes if pfx != "_face"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to another candidate's face photo")

    rel_norm = "/".join(rel_parts)
    resp = await _uploads_static.get_response(rel_norm, request.scope)
    if resp.status_code < 400:
        resp.headers["Cache-Control"] = "private, max-age=300"
    return resp

face_lib_dir = settings.uploads_dir.parents[1] / "frontend" / "src" / "assets" / "face-lib"
face_models_dir = settings.uploads_dir.parents[1] / "frontend" / "src" / "assets" / "face-models"
if face_lib_dir.exists():
    app.mount("/face-lib", StaticFiles(directory=str(face_lib_dir)), name="face-lib")
if face_models_dir.exists():
    app.mount("/face-models/v2", StaticFiles(directory=str(face_models_dir)), name="face-models-v2")
    app.mount("/face-models", StaticFiles(directory=str(face_models_dir)), name="face-models")
zoom_sdk_dir = resolve_zoom_sdk_dist_dir()
if zoom_sdk_dir is not None:
    app.mount("/zoom-sdk-lib", StaticFiles(directory=str(zoom_sdk_dir)), name="zoom-sdk-lib")

# Public & Auth routes
app.include_router(auth_router, prefix="/auth", tags=["Auth"])
app.include_router(demo_router, prefix="/demo", tags=["Demo"])
app.include_router(meetings_router, prefix="/meetings", tags=["Meetings"])
app.include_router(realtime_router, tags=["Realtime"])

# Strictly JWT + Role protected routers
app.include_router(student_router, prefix="/student", tags=["Student"])
app.include_router(admin_router, prefix="/api/admin", tags=["Admin"])
app.include_router(admin_batches_router, prefix="/api/admin", tags=["Admin Groups"])
app.include_router(super_admin_router, prefix="/api/super-admin", tags=["Super Admin"])


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "app_name": settings.app_name,
        "gemini_configured": bool(settings.gemini_api_key),
        "deepgram_configured": bool(settings.deepgram_api_key),
        "bot_worker_url": settings.bot_worker_url,
    }


@app.get("/config/public")
async def public_config():
    """Expose non-secret branding and exam defaults (live MongoDB overrides + .env fallback)."""
    from app.services.platform_settings import get_effective_settings
    eff = get_effective_settings()
    return {
        "app_name": eff["app_name"],
        "logo_path": eff["app_logo_path"],
        "favicon_path": settings.app_favicon_path,
        "default_question_timer_sec": settings.default_question_timer_sec,
        "default_max_warnings": settings.default_max_warnings,
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.backend_port, reload=True)
