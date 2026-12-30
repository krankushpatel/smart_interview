"""One-time Google Account login helper to export a Playwright storage_state JSON for Google Meet bots."""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT_DIR / "bot-worker" / "profiles" / "google_meet_session.json"
DEFAULT_PROFILE_DIR = ROOT_DIR / "bot-worker" / "profiles" / "gmeet_bot_1"
LOGIN_URL = "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fmeet.google.com%2Flanding"
GOOGLE_AUTH_COOKIE_NAMES = frozenset({
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "SAPISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
})


def _launch_clean_chrome(pw):
    args = ["--disable-blink-features=AutomationControlled", "--no-sandbox"]
    last_exc = None
    for ch in ("chrome", "msedge", None):
        try:
            kw = {
                "headless": False,
                "args": args,
                "ignore_default_args": ["--enable-automation"],
            }
            if ch:
                kw["channel"] = ch
            return pw.chromium.launch(**kw)
        except Exception as exc:
            last_exc = exc
    raise RuntimeError(f"Could not launch Chrome/Edge browser: {last_exc}")


def _extract_auth_summary(state: dict) -> tuple[int, bool, list[str]]:
    cookies = state.get("cookies") if isinstance(state, dict) else None
    if not isinstance(cookies, list):
        return 0, False, []
    google_cookies = [
        c for c in cookies
        if isinstance(c, dict) and any(d in str(c.get("domain") or "").lower() for d in ("google.com", "meet.google.com"))
    ]
    auth_names = sorted({
        str(c.get("name") or "")
        for c in google_cookies
        if str(c.get("name") or "") in GOOGLE_AUTH_COOKIE_NAMES and str(c.get("value") or "")
    })
    return len(google_cookies), bool(auth_names), auth_names


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign into Google once and save Google Meet bot session JSON.")
    parser.add_argument(
        "--out",
        default=str(DEFAULT_OUT),
        help=f"Output JSON file path (default: {DEFAULT_OUT})",
    )
    parser.add_argument(
        "--user-data-dir",
        default="",
        help="Optional persistent Chrome profile directory (e.g. bot-worker/profiles/gmeet_bot_1) so cookies auto-refresh on disk.",
    )
    parser.add_argument(
        "--persistent",
        action="store_true",
        help=f"Use default persistent Chrome profile directory ({DEFAULT_PROFILE_DIR}).",
    )
    parser.add_argument(
        "--timeout-sec",
        type=int,
        default=300,
        help="Max seconds to wait for Google sign-in completion (default: 300)",
    )
    args = parser.parse_args()

    out_path = Path(args.out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    profile_dir_raw = (args.user_data_dir or "").strip() or (str(DEFAULT_PROFILE_DIR) if args.persistent else "")
    profile_dir = Path(profile_dir_raw).expanduser().resolve() if profile_dir_raw else None
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)

    enter_event = threading.Event()

    def _wait_enter() -> None:
        try:
            input()
        except Exception:
            pass
        enter_event.set()

    threading.Thread(target=_wait_enter, daemon=True).start()

    print("============================================================")
    print("  Google Meet Bot Session Generator (One-Time Sign-In)")
    print("============================================================")
    print(f"Output file: {out_path}")
    if profile_dir is not None:
        print(f"Profile dir: {profile_dir} (persistent user_data_dir)")
    print("\nSteps:")
    print("  1. Sign in with your dedicated Google Bot email in the Chrome window.")
    print("  2. Complete password / 2FA until https://meet.google.com opens.")
    print("  3. Script auto-saves once Meet is ready (or press ENTER here anytime).\n")

    with sync_playwright() as pw:
        if profile_dir is not None:
            browser = None
            last_exc = None
            ctx = None
            for ch in ("chrome", "msedge", None):
                try:
                    pkw = {
                        "user_data_dir": str(profile_dir),
                        "headless": False,
                        "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                        "ignore_default_args": ["--enable-automation"],
                        "viewport": {"width": 1280, "height": 820},
                    }
                    if ch:
                        pkw["channel"] = ch
                    ctx = pw.chromium.launch_persistent_context(**pkw)
                    break
                except Exception as exc:
                    last_exc = exc
            if ctx is None:
                raise RuntimeError(f"Could not launch persistent Chrome/Edge profile: {last_exc}")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
        else:
            browser = _launch_clean_chrome(pw)
            ctx = browser.new_context(viewport={"width": 1280, "height": 820})
            page = ctx.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45000)

        deadline = time.monotonic() + max(30, args.timeout_sec)
        meet_ready_since = 0.0
        saved_state = None

        while time.monotonic() < deadline:
            try:
                cur_url = (page.url or "").lower()
                state = ctx.storage_state()
            except Exception:
                break
            g_count, has_auth, _ = _extract_auth_summary(state)
            on_meet = "meet.google.com" in cur_url and "accounts.google.com" not in cur_url

            if on_meet and has_auth:
                if meet_ready_since == 0.0:
                    meet_ready_since = time.monotonic()
                    print("[Wait] Google login detected on meet.google.com, finalizing session cookies...")
                if time.monotonic() - meet_ready_since >= 2.5 or enter_event.is_set():
                    saved_state = state
                    break
            else:
                meet_ready_since = 0.0
                if enter_event.is_set():
                    if has_auth:
                        saved_state = state
                        break
                    print("[Warn] Google auth cookies not found yet; please finish sign-in first (or close window to abort).")
                    enter_event.clear()
                    threading.Thread(target=_wait_enter, daemon=True).start()

            time.sleep(0.8)

        if saved_state is None:
            try:
                state = ctx.storage_state()
                _, has_auth, _ = _extract_auth_summary(state)
                if has_auth:
                    saved_state = state
            except Exception:
                pass

        try:
            ctx.close()
        except Exception:
            pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass

    if not saved_state:
        print("\n[ERROR] Timed out or closed before Google sign-in completed. No file saved.")
        return 1

    g_count, has_auth, auth_names = _extract_auth_summary(saved_state)
    out_path.write_text(json.dumps(saved_state, indent=2), encoding="utf-8")
    print("\n[SUCCESS] Google Meet Bot Session saved!")
    print(f"  File       : {out_path}")
    if profile_dir is not None:
        print(f"  Profile Dir: {profile_dir}")
        print(f"\nSet in .env to keep cookies auto-refreshed on disk:")
        print(f"  BOT_USER_DATA_DIR={profile_dir}")
    print(f"  Cookies    : {g_count} Google/Meet cookies (auth={'yes' if has_auth else 'no'}, keys={len(auth_names)})")
    print("\nNext: Upload this .json file in Super Admin -> Platform Settings -> Google Meet Bot Browser Sessions.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
