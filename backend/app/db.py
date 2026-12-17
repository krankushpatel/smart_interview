"""MongoDB database client and multi-tenant, high-concurrency index setup."""
from __future__ import annotations

import logging
from typing import Optional
from pymongo import MongoClient, ASCENDING
from pymongo.errors import PyMongoError

from app.config import settings

log = logging.getLogger("interview_new.db")

_client: Optional[MongoClient] = None


def get_db():
    """Return the configured MongoDB database instance (connection-pooled for concurrency)."""
    global _client
    if _client is None:
        _client = MongoClient(
            settings.mongo_uri,
            serverSelectionTimeoutMS=3000,
            maxPoolSize=100,
        )
    return _client[settings.mongo_db_name]


def ensure_indexes() -> None:
    """Create multi-tenant and session indexes on startup."""
    try:
        db = get_db()
        # Drop legacy single-field username_1 index if present from pre-tenant schema
        existing_indexes = db.users.index_information()
        if "username_1" in existing_indexes:
            db.users.drop_index("username_1")
        db.users.update_many({"tenant_id": {"$exists": False}}, {"$set": {"tenant_id": "default"}})

        # Multi-tenant user isolation: (tenant_id, username) is unique per organization
        db.users.create_index([("tenant_id", ASCENDING), ("username", ASCENDING)], unique=True)
        db.users.create_index([("tenant_id", ASCENDING), ("group_id", ASCENDING)])
        # Enforce 1 email per group (or Individual scope) within each organization
        db.users.create_index(
            [("tenant_id", ASCENDING), ("group_id", ASCENDING), ("email", ASCENDING)],
            unique=True,
            partialFilterExpression={"role": "student"},
        )

        # Server-side session tracking with automatic TTL cleanup
        db.sessions.create_index([("session_id", ASCENDING)], unique=True)
        db.sessions.create_index([("tenant_id", ASCENDING), ("username", ASCENDING)])
        db.sessions.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)

        # Brute-force login attempt tracking with TTL cleanup
        db.login_attempts.create_index([("tenant_id", ASCENDING), ("username", ASCENDING)])
        db.login_attempts.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)

        # Demo requests & Tenants
        db.demo_requests.create_index([("created_at", ASCENDING)])
        db.tenants.create_index([("tenant_id", ASCENDING)], unique=True)

        # Tenant-scoped collections (strict company/college isolation)
        db.questions.create_index([("tenant_id", ASCENDING), ("question_id", ASCENDING)], unique=True)
        # Backfill normalized question text on legacy records and enforce org-wide uniqueness
        for q in db.questions.find({"question_norm": {"$exists": False}}, {"_id": 1, "question": 1}):
            norm = " ".join((q.get("question") or "").strip().lower().split())
            if norm:
                db.questions.update_one({"_id": q["_id"]}, {"$set": {"question_norm": norm}})
        try:
            db.questions.create_index(
                [("tenant_id", ASCENDING), ("question_norm", ASCENDING)],
                unique=True,
                partialFilterExpression={"question_norm": {"$type": "string"}},
            )
        except PyMongoError as idx_exc:
            log.warning("Unique question_norm index creation skipped (legacy duplicates present): %s", idx_exc)
        db.categories.create_index([("tenant_id", ASCENDING), ("name", ASCENDING)], unique=True)
        db.classes.create_index([("tenant_id", ASCENDING), ("name", ASCENDING)], unique=True)
        db.timetables.create_index([("tenant_id", ASCENDING), ("target_id", ASCENDING)], unique=True)
        db.timetable_slot_locks.create_index(
            [("tenant_id", ASCENDING), ("provider", ASCENDING), ("slot_start", ASCENDING)],
            unique=True,
        )
        db.timetable_slot_locks.create_index([("tenant_id", ASCENDING), ("username", ASCENDING)])
        db.tenant_settings.create_index([("tenant_id", ASCENDING)], unique=True)
        db.batches.create_index([("tenant_id", ASCENDING), ("group_id", ASCENDING)], unique=True)
        db.batches.create_index([("tenant_id", ASCENDING), ("name", ASCENDING)], unique=True)

        # Concurrency & session isolation indexes
        db.live_exams.create_index([("tenant_id", ASCENDING), ("username", ASCENDING)])
        db.live_exams.create_index([("tenant_id", ASCENDING), ("is_live", ASCENDING)])
        db.exam_sessions.create_index(
            [("tenant_id", ASCENDING), ("username", ASCENDING), ("session_id", ASCENDING)],
            unique=True,
        )
        db.submissions.create_index(
            [("tenant_id", ASCENDING), ("username", ASCENDING), ("session_id", ASCENDING), ("question_id", ASCENDING)]
        )
        db.proctoring_logs.create_index([("tenant_id", ASCENDING), ("session_id", ASCENDING)])
        db.proctoring_logs.create_index([("tenant_id", ASCENDING), ("event_id", ASCENDING)])

        # On-demand Zoom Basic host pool & atomic sequence counters
        db.zoom_hosts.create_index([("email", ASCENDING)], unique=True)
        db.zoom_hosts.create_index(
            [("zoom_user_id", ASCENDING)],
            unique=True,
            partialFilterExpression={"zoom_user_id": {"$type": "string"}},
        )
        db.zoom_hosts.create_index(
            [("is_active", ASCENDING), ("is_in_use", ASCENDING), ("daily_meetings_created", ASCENDING)]
        )
        db.zoom_hosts.create_index([("locked_at", ASCENDING)])
    except PyMongoError as exc:
        log.warning("MongoDB index setup skipped (is MongoDB running?): %s", exc)
