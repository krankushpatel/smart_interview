"""Clean FastAPI entrypoint for InterviewNew backend."""
import sys
from contextlib import asynccontextmanager
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.db import ensure_indexes
from app.auth.routes import router as auth_router
from app.demo.routes import router as demo_router
from app.student.routes import router as student_router
from app.admin.routes import router as admin_router
from app.admin.batches import router as admin_batches_router
from app.super_admin.routes import router as super_admin_router
from app.meetings.routes import router as meetings_router
from app.realtime.routes import router as realtime_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_indexes()
    yield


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
    if request.url.path.startswith(("/face-models", "/face-lib", "/meetings/face-register-page")):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


app.mount("/uploads", StaticFiles(directory=str(settings.uploads_dir)), name="uploads")

face_lib_dir = settings.uploads_dir.parents[1] / "frontend" / "src" / "assets" / "face-lib"
face_models_dir = settings.uploads_dir.parents[1] / "frontend" / "src" / "assets" / "face-models"
if face_lib_dir.exists():
    app.mount("/face-lib", StaticFiles(directory=str(face_lib_dir)), name="face-lib")
if face_models_dir.exists():
    app.mount("/face-models/v2", StaticFiles(directory=str(face_models_dir)), name="face-models-v2")
    app.mount("/face-models", StaticFiles(directory=str(face_models_dir)), name="face-models")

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
