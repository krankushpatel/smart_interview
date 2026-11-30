"""Interactive / CLI tool to create or update the Platform Super Admin account."""
import argparse
import getpass
import sys
from datetime import datetime, timezone
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.auth.password import hash_password
from app.db import ensure_indexes, get_db


def create_super_admin(username: str, name: str, email: str, password: str) -> None:
    ensure_indexes()
    db = get_db()
    now = datetime.now(timezone.utc).isoformat()

    db.users.update_one(
        {"tenant_id": "default", "username": username.strip()},
        {
            "$set": {
                "name": name.strip(),
                "email": email.strip().lower(),
                "role": "super_admin",
                "password_hash": hash_password(password),
                "is_active": True,
                "updated_at": now,
            },
            "$setOnInsert": {
                "tenant_id": "default",
                "username": username.strip(),
                "created_at": now,
            },
        },
        upsert=True,
    )
    print(f"[SuperAdmin] Ready: username='{username.strip()}' (tenant='default', role='super_admin')")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create or update the Platform Super Admin account.")
    parser.add_argument("--username", help="Super Admin username")
    parser.add_argument("--name", help="Display name")
    parser.add_argument("--email", help="Email address")
    parser.add_argument("--password", help="Password (min 6 chars)")
    args = parser.parse_args()

    u = args.username or input("Super Admin Username [superadmin]: ").strip() or "superadmin"
    n = args.name or input("Display Name [Platform Owner]: ").strip() or "Platform Owner"
    e = args.email or input("Email [owner@interview.local]: ").strip() or "owner@interview.local"
    p = args.password or getpass.getpass("Password (min 6 chars): ")
    if len(p) < 6:
        raise SystemExit("Error: Password must be at least 6 characters.")

    create_super_admin(u, n, e, p)
