"""Seed initial multi-tenant admin and student accounts if missing."""
import sys
from datetime import datetime, timezone
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.auth.password import hash_password
from app.db import ensure_indexes, get_db


def seed_default_users() -> None:
    ensure_indexes()
    db = get_db()
    now = datetime.now(timezone.utc).isoformat()

    defaults = [
        {
            "tenant_id": "default",
            "username": "superadmin",
            "name": "Ankush",
            "email": "krankushpatel@gmail.com",
            "role": "super_admin",
            "password_hash": hash_password("superadmin123"),
            "is_active": True,
            "created_at": now,
        },
        {
            "tenant_id": "default",
            "username": "admin",
            "name": "Company / College Admin",
            "email": "admin@interview.local",
            "role": "admin",
            "password_hash": hash_password("admin123"),
            "is_active": True,
            "created_at": now,
        },
        {
            "tenant_id": "default",
            "username": "student1",
            "name": "Demo Student",
            "email": "student1@interview.local",
            "role": "student",
            "password_hash": hash_password("student123"),
            "is_active": True,
            "created_at": now,
        },
    ]

    for user in defaults:
        db.users.update_one(
            {"tenant_id": user["tenant_id"], "username": user["username"]},
            {"$setOnInsert": user},
            upsert=True,
        )
    print("[seed] Default users ensured: superadmin/superadmin123, admin/admin123, student1/student123")


if __name__ == "__main__":
    seed_default_users()
