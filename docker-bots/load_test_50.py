"""50-Student Concurrent Bot & Zoom Multi-Host Load Test Harness.

Modes:
  --mode dry-run : Runs completely self-contained in-process (validates 50 concurrent
                   Zoom rooms distributed across multi-host seats + 50 ephemeral
                   Docker container dispatches, URL rewriting, callbacks, & cleanup).
  --mode live    : Sends real concurrent launch requests to a running bot-pool URL.

Examples:
  python docker-bots/load_test_50.py --mode dry-run --count 50
  python docker-bots/load_test_50.py --mode live --count 10 --bot-pool-url http://localhost:7501
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

_ROOT_DIR = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _ROOT_DIR / "backend"
_WORKER_DIR = _ROOT_DIR / "bot-worker"
_DOCKER_BOTS_DIR = _ROOT_DIR / "docker-bots"
if str(_DOCKER_BOTS_DIR) not in sys.path:
    sys.path.insert(0, str(_DOCKER_BOTS_DIR))


class _SimpleCol:
    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []

    def _matches(self, doc: Dict[str, Any], filt: Dict[str, Any]) -> bool:
        for k, cond in (filt or {}).items():
            val = doc.get(k)
            if isinstance(cond, dict):
                if "$ne" in cond and val == cond["$ne"]:
                    return False
                if "$in" in cond and val not in cond["$in"]:
                    return False
                if "$lt" in cond and not (val is not None and val < cond["$lt"]):
                    return False
            elif val != cond:
                return False
        return True

    def find_one(self, filt: Dict[str, Any], proj: Any = None):
        for d in self.rows:
            if self._matches(d, filt):
                return copy.deepcopy(d)
        return None

    def find(self, filt: Any = None, proj: Any = None):
        return [copy.deepcopy(d) for d in self.rows if self._matches(d, filt or {})]

    def insert_one(self, doc: Dict[str, Any]) -> None:
        self.rows.append(copy.deepcopy(doc))

    def update_one(self, filt: Dict[str, Any], upd: Dict[str, Any], upsert: bool = False) -> None:
        for d in self.rows:
            if self._matches(d, filt):
                for k, v in (upd.get("$set") or {}).items():
                    d[k] = copy.deepcopy(v)
                for k in (upd.get("$unset") or {}).keys():
                    d.pop(k, None)
                return
        if upsert:
            base = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            for k, v in (upd.get("$set") or {}).items():
                base[k] = copy.deepcopy(v)
            self.rows.append(base)

    def update_many(self, filt: Dict[str, Any], upd: Dict[str, Any]) -> None:
        for d in self.rows:
            if self._matches(d, filt):
                for k, v in (upd.get("$set") or {}).items():
                    d[k] = copy.deepcopy(v)

    def find_one_and_update(self, filt: Dict[str, Any], upd: Dict[str, Any], return_document=None, projection=None):
        for d in self.rows:
            if self._matches(d, filt):
                before = copy.deepcopy(d)
                for k, v in (upd.get("$set") or {}).items():
                    d[k] = copy.deepcopy(v)
                for k, v in (upd.get("$inc") or {}).items():
                    d[k] = (d.get(k) or 0) + v
                return before
        return None


class _FakeDB:
    def __init__(self) -> None:
        self._cols: Dict[str, _SimpleCol] = {}

    def __getattr__(self, name: str) -> _SimpleCol:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._cols.setdefault(name, _SimpleCol())


async def run_dry_load_test(count: int = 50) -> Dict[str, Any]:
    # Load bot-worker container dispatcher cleanly first, then swap `app` package cleanly to backend/app.
    if str(_WORKER_DIR) not in sys.path:
        sys.path.insert(0, str(_WORKER_DIR))
    from app.config import BotWorkerSettings
    from container_dispatcher import EphemeralDockerBotPool

    for k in list(sys.modules.keys()):
        if k == "app" or k.startswith("app."):
            sys.modules.pop(k, None)
    sys.path[:] = [p for p in sys.path if Path(p).resolve() != _WORKER_DIR.resolve()]
    if str(_BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(_BACKEND_DIR))

    from app.meetings import routes as meeting_routes
    from app.services import exam_session_service, meeting_service

    t0 = time.perf_counter()
    db = _FakeDB()
    db.tenants.insert_one({"tenant_id": "acme", "org_name": "Acme Corp", "is_active": True})
    for idx in range(1, count + 1):
        db.users.insert_one(
            {
                "tenant_id": "acme",
                "username": f"stu{idx:03d}",
                "name": f"Candidate {idx}",
                "role": "student",
                "face_registered": True,
                "attempts_taken": 0,
                "max_attempts": 3,
            }
        )

    spawned_cmds: List[List[str]] = []
    running_containers: set[str] = set()

    def _mock_docker(args: List[str], timeout_sec: float = 20.0):
        if len(args) >= 2 and args[0] == "docker" and args[1] == "run":
            cname = args[args.index("--name") + 1]
            running_containers.add(cname)
            spawned_cmds.append(args)
            return 0, f"cid_{cname}", ""
        if len(args) >= 4 and args[0] == "docker" and args[1] == "inspect":
            cname = args[-1]
            return (0, "true", "") if cname in running_containers else (1, "", "no such container")
        if len(args) >= 3 and args[0] == "docker" and args[1] in ("stop", "rm"):
            cname = args[-1]
            running_containers.discard(cname)
            return 0, cname, ""
        return 0, "", ""

    pool = EphemeralDockerBotPool(
        BotWorkerSettings(
            max_concurrent=max(count, 60),
            container_image="smart-interview-bot-worker:latest",
            container_backend_host="host.docker.internal",
        ),
        cmd_runner=_mock_docker,
    )

    # 3 licensed hosts x 20 concurrent = 60 Zoom seats -> handles 50 simultaneous candidates
    hosts = [
        {"id": "zoom_host_1@acme.com", "email": "zoom_host_1@acme.com", "type": 2},
        {"id": "zoom_host_2@acme.com", "email": "zoom_host_2@acme.com", "type": 2},
        {"id": "zoom_host_3@acme.com", "email": "zoom_host_3@acme.com", "type": 2},
    ]
    host_assignments: List[str] = []
    created_seq = {"n": 0}

    async def _fake_hosts():
        return hosts

    async def _fake_create_zoom(**kwargs):
        created_seq["n"] += 1
        n = created_seq["n"]
        hid = kwargs.get("host_user_id", "me")
        host_assignments.append(hid)
        return {
            "provider": "zoom",
            "host_user_id": hid,
            "meeting_id": f"88000{n:05d}",
            "join_url": f"https://zoom.us/j/88000{n:05d}?pwd=pw{n}",
            "host_url": f"https://zoom.us/s/88000{n:05d}?zak=z{n}",
        }

    async def _fake_launch(payload: Dict[str, Any]) -> Dict[str, Any]:
        res = pool.launch(payload)
        return {"dispatched": True, **res}

    now = datetime.now(timezone.utc)
    sched = {
        "can_take_exam": True,
        "schedule": {
            "conferencing_provider": "zoom",
            "auto_create_room": True,
            "start_time": (now - timedelta(minutes=5)).isoformat(),
            "end_time": (now + timedelta(minutes=55)).isoformat(),
        },
    }
    eff = {
        "zoom_bot_join_as_host": False,
        "zoom_max_concurrent_per_host": 20,
        "zoom_meeting_sdk_client_id": "msdk_id",
        "zoom_meeting_sdk_client_secret": "msdk_secret",
        "bot_max_concurrent": max(count, 60),
    }

    with (
        patch.object(meeting_routes, "get_org_exam_settings", return_value={"conferencing_provider": "zoom"}),
        patch.object(meeting_routes, "get_effective_settings", return_value=eff),
        patch.object(meeting_service, "get_effective_settings", return_value=eff),
        patch.object(meeting_routes, "is_zoom_meeting_sdk_configured", return_value=True),
        patch.object(meeting_routes, "select_interview_questions_for_student", return_value={"questions": [{"question_id": 1, "question": "Explain microservices"}]}),
        patch.object(meeting_routes, "is_zoom_oauth_configured", return_value=True),
        patch.object(meeting_service, "list_zoom_hosts", side_effect=_fake_hosts),
        patch.object(meeting_routes, "create_zoom_meeting", side_effect=_fake_create_zoom),
        patch.object(meeting_routes, "launch_bot_worker_session", side_effect=_fake_launch),
        patch.object(exam_session_service, "resolve_effective_student_settings", return_value={"max_attempts": 3, "question_timer_sec": 300}),
        patch.object(exam_session_service, "resolve_student_timetable", return_value=sched),
        patch.object(exam_session_service.admin_ws_manager, "schedule_broadcast", return_value=None),
        patch.object(meeting_routes.admin_ws_manager, "schedule_broadcast", return_value=None),
    ):
        results = await asyncio.gather(
            *[
                meeting_routes.prepare_and_dispatch_meeting(
                    db=db,
                    tenant_id="acme",
                    username=f"stu{idx:03d}",
                    student_doc=db.users.find_one({"tenant_id": "acme", "username": f"stu{idx:03d}"}),
                    effective={"max_attempts": 3, "question_timer_sec": 300},
                    sched_info=sched,
                )
                for idx in range(1, count + 1)
            ]
        )

    assert len(results) == count
    assert all(r.get("bot_dispatched") for r in results), "Every student should dispatch into an ephemeral container"
    assert pool.active_count() == count, f"Expected {count} active containers, got {pool.active_count()}"
    assert len({r["session_id"] for r in results}) == count, "All session IDs must be unique"
    host_counts = {h["id"]: host_assignments.count(h["id"]) for h in hosts}
    assert all(c <= 20 for c in host_counts.values()), f"Host capacity exceeded: {host_counts}"

    for idx in range(1, count + 1):
        pool.stop("acme", f"stu{idx:03d}")
    assert pool.active_count() == 0, "All containers must clean up cleanly on stop"

    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "mode": "dry-run",
        "count": count,
        "active_peak": count,
        "host_distribution": host_counts,
        "elapsed_sec": elapsed,
        "ok": True,
    }


async def run_live_load_test(count: int, bot_pool_url: str, secret: str) -> Dict[str, Any]:
    import httpx

    t0 = time.perf_counter()
    headers = {"X-Bot-Secret": secret}

    async with httpx.AsyncClient(timeout=30.0) as client:
        async def _launch_one(i: int):
            uname = f"load_stu_{i:03d}"
            payload = {
                "tenant_id": "loadtest",
                "username": uname,
                "session_id": f"load_s_{i:03d}_{int(time.time())}",
                "candidate_name": f"Load Student {i}",
                "provider": "zoom",
                "meeting_url": f"https://zoom.us/j/999000{i:04d}?pwd=test",
                "questions": [{"question_id": 1, "question": "Self introduction", "time_limit_sec": 60}],
                "max_concurrent": max(count, 50),
                "headless": True,
            }
            resp = await client.post(f"{bot_pool_url.rstrip('/')}/sessions/launch", json=payload, headers=headers)
            return i, resp.status_code, resp.text[:200]

        launch_res = await asyncio.gather(*[_launch_one(i) for i in range(1, count + 1)])
        await asyncio.sleep(1.0)
        st = await client.get(f"{bot_pool_url.rstrip('/')}/pool/status")
        status_json = st.json() if st.status_code == 200 else {}

        for i in range(1, count + 1):
            await client.post(f"{bot_pool_url.rstrip('/')}/sessions/loadtest/load_stu_{i:03d}/stop", headers=headers)

    ok_launches = sum(1 for _, code, _ in launch_res if code == 200)
    return {
        "mode": "live",
        "count": count,
        "launched_ok": ok_launches,
        "pool_status_after_launch": status_json,
        "elapsed_sec": round(time.perf_counter() - t0, 3),
        "ok": ok_launches == count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Concurrent ephemeral bot load test harness")
    parser.add_argument("--mode", choices=["dry-run", "live"], default="dry-run")
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--bot-pool-url", default="http://localhost:7501")
    args = parser.parse_args()

    if args.mode == "dry-run":
        summary = asyncio.run(run_dry_load_test(args.count))
    else:
        if str(_WORKER_DIR) not in sys.path:
            sys.path.insert(0, str(_WORKER_DIR))
        from app.session_builder import expected_bot_secret

        summary = asyncio.run(run_live_load_test(args.count, args.bot_pool_url, expected_bot_secret()))
    print(summary)
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
