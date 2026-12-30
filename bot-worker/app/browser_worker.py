"""Playwright Browser Worker for Isolated Bot Worker Pool."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlparse, urlunparse

import httpx
from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from .config import BotWorkerSettings, ROOT_DIR, bot_settings

log = logging.getLogger("bot_worker.browser_worker")

_INJECTED_DIR = Path(__file__).resolve().parent / "injected"
_FACE_API_BUNDLE = ROOT_DIR / "frontend" / "src" / "assets" / "face-lib" / "face-api.min.js"
_FACE_MODELS_DIR = ROOT_DIR / "frontend" / "src" / "assets" / "face-models"

_LAUNCH_SEM_LOCK = threading.Lock()
_LAUNCH_SEMS: Dict[int, threading.Semaphore] = {}
_UA_CACHE_LOCK = threading.Lock()
_UA_CACHE: Dict[Tuple[str, bool], str] = {}


def _fallback_native_user_agent(browser_version: str = "") -> str:
    major = (browser_version or "").split(".", 1)[0].strip()
    if not major.isdigit():
        major = "136"
    if sys.platform.startswith("win"):
        platform_tok = "Windows NT 10.0; Win64; x64"
    elif sys.platform == "darwin":
        platform_tok = "Macintosh; Intel Mac OS X 10_15_7"
    else:
        platform_tok = "X11; Linux x86_64"
    return (
        f"Mozilla/5.0 ({platform_tok}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


async def resolve_runtime_user_agent(browser: Browser, *, headless: bool) -> str:
    """Resolve the launched Chrome binary's native UA and strip any HeadlessChrome marker."""
    ver = str(getattr(browser, "version", "") or "")
    cache_key = (ver, bool(headless))
    with _UA_CACHE_LOCK:
        cached = _UA_CACHE.get(cache_key)
    if cached:
        return cached

    resolved = ""
    probe_ctx: Optional[BrowserContext] = None
    try:
        probe_ctx = await browser.new_context()
        probe_pg = await probe_ctx.new_page()
        raw_ua = str(await probe_pg.evaluate("() => navigator.userAgent") or "").strip()
        if raw_ua:
            resolved = raw_ua.replace("HeadlessChrome/", "Chrome/").replace("HeadlessChrome", "Chrome")
    except Exception:
        resolved = ""
    finally:
        if probe_ctx is not None:
            try:
                await probe_ctx.close()
            except Exception:
                pass

    if not resolved:
        resolved = _fallback_native_user_agent(ver)
    with _UA_CACHE_LOCK:
        _UA_CACHE[cache_key] = resolved
    return resolved


def _candidate_browser_channels_for(preferred: str = "") -> list[Optional[str]]:
    channels: list[Optional[str]] = []
    if preferred and preferred != "chromium":
        channels.append(preferred)
    for fb in ("chrome", "msedge", None):
        if fb not in channels:
            channels.append(fb)
    return channels


def build_sticky_proxy_config(
    config: BotWorkerSettings,
    interview_id: str,
    *,
    short_uuid: Optional[str] = None,
) -> Optional[Dict[str, str]]:
    """Build per-bot sticky residential proxy config or return None for direct connections."""
    if not getattr(config, "proxy_enabled", False):
        return None
    server = str(getattr(config, "proxy_gateway_url", "") or "").strip()
    if not server:
        return None
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(interview_id or "exam").strip())[:32] or "exam"
    uid_part = re.sub(r"[^a-zA-Z0-9]", "", str(short_uuid or uuid.uuid4().hex[:8]))[:12] or uuid.uuid4().hex[:8]
    base_user = str(getattr(config, "proxy_username", "") or "").strip()
    sticky_username = (
        f"{base_user}-session-exam_{safe_id}_{uid_part}"
        if base_user
        else f"session-exam_{safe_id}_{uid_part}"
    )
    proxy_cfg: Dict[str, str] = {
        "server": server,
        "username": sticky_username,
        "bypass": "localhost,127.0.0.1,host.docker.internal,backend,::1",
    }
    raw_pass = str(getattr(config, "proxy_password", "") or "")
    if raw_pass:
        proxy_cfg["password"] = raw_pass
    return proxy_cfg


def _format_httpx_proxy_url(proxy_cfg: Dict[str, str]) -> str:
    server = str(proxy_cfg.get("server") or "").strip()
    parsed = urlparse(server if "://" in server else f"http://{server}")
    host_port = parsed.hostname or ""
    if parsed.port:
        host_port = f"{host_port}:{parsed.port}"
    user = quote(str(proxy_cfg.get("username") or ""), safe="")
    pwd = quote(str(proxy_cfg.get("password") or ""), safe="")
    creds = f"{user}:{pwd}@" if user and pwd else (f"{user}@" if user else "")
    return urlunparse((parsed.scheme or "http", f"{creds}{host_port}", parsed.path or "", "", "", ""))


async def resolve_and_log_outbound_ip(
    interview_id: str,
    proxy_cfg: Optional[Dict[str, str]] = None,
    *,
    ttl_minutes: int = 45,
    probe_url: str = "https://api.ipify.org?format=json",
) -> Optional[str]:
    """Resolve the effective outbound public IP before joining Zoom and log it tagged with interviewId."""
    ip_val: Optional[str] = None
    client_kw: Dict[str, Any] = {"timeout": 4.0}
    mode_label = "direct"
    sess_user = "-"
    if proxy_cfg and proxy_cfg.get("server"):
        mode_label = f"sticky_proxy(ttl={ttl_minutes}m)"
        sess_user = str(proxy_cfg.get("username") or "-")
        client_kw["proxy"] = _format_httpx_proxy_url(proxy_cfg)
    try:
        async with httpx.AsyncClient(**client_kw) as client:
            resp = await client.get(probe_url)
        if resp.status_code == 200:
            data = resp.json() if resp.content else {}
            ip_val = str(data.get("ip") or "").strip() or None
    except Exception as exc:
        log.info(
            "[Bot:%s] Outbound IP check unavailable (%s, session=%s): %s",
            interview_id,
            mode_label,
            sess_user,
            exc,
        )
        return None
    log.info(
        "[Bot:%s] Outbound IP resolved: %s (%s, proxy_user=%s)",
        interview_id,
        ip_val or "unknown",
        mode_label,
        sess_user,
    )
    return ip_val


async def test_google_meet_storage_state(storage_state: Dict[str, Any], config: BotWorkerSettings) -> Dict[str, Any]:
    """Open meet.google.com/landing inside Playwright using storage_state and check auth status."""
    pw = await async_playwright().start()
    browser: Optional[Browser] = None
    ctx: Optional[BrowserContext] = None
    try:
        channels = _candidate_browser_channels_for(config.browser_channel)
        launch_args = [
            "--mute-audio",
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
        ]
        last_exc: Optional[Exception] = None
        for ch in channels:
            try:
                kw: Dict[str, Any] = {
                    "headless": True,
                    "args": launch_args,
                    "ignore_default_args": ["--enable-automation"],
                }
                if ch:
                    kw["channel"] = ch
                browser = await pw.chromium.launch(**kw)
                break
            except Exception as exc:
                last_exc = exc
        if browser is None:
            raise RuntimeError(f"Could not launch Chrome browser: {last_exc}")

        ua = await resolve_runtime_user_agent(browser, headless=True)
        ctx = await browser.new_context(
            viewport={"width": 1280, "height": 720},
            user_agent=ua,
            storage_state=storage_state,
        )
        await ctx.add_init_script("try { Object.defineProperty(navigator, 'webdriver', { get: () => undefined }); } catch {}")
        page = await ctx.new_page()
        await page.goto("https://meet.google.com/landing", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2.5)
        cur_url = (page.url or "").lower()
        if any(tok in cur_url for tok in ("accounts.google.com", "/v3/signin", "/signin")):
            return {
                "signed_in": False,
                "message": "Session expired or invalid: Google redirected to Sign-In.",
            }
        probe = await page.evaluate(
            """() => {
                const txt = (document.body ? document.body.innerText : '') || '';
                const acctBtn = document.querySelector('[aria-label*="Google Account" i], a[href*="SignOutOptions"]');
                const signInBtn = Array.from(document.querySelectorAll('a, button')).find(
                    (el) => (el.offsetWidth || el.offsetHeight) && /^(sign in|sign in to meet)$/i.test((el.innerText || '').trim())
                );
                return {
                    acctLabel: acctBtn ? (acctBtn.getAttribute('aria-label') || '').trim() : '',
                    hasSignInBtn: Boolean(signInBtn),
                    hasNewMeeting: /new meeting/i.test(txt),
                };
            }"""
        )
        if probe.get("hasSignInBtn") and not probe.get("acctLabel") and not probe.get("hasNewMeeting"):
            return {
                "signed_in": False,
                "message": "Session not signed in: Google Meet still shows a Sign In button.",
            }
        acct_hint = str(probe.get("acctLabel") or "").replace("Google Account:", "").strip()
        m_email = re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", acct_hint)
        account_display = m_email.group(0) if m_email else acct_hint
        msg = f"Signed in! Active Google Meet session ({account_display})." if account_display else "Signed in! Google Meet session is active."
        return {"signed_in": True, "account": account_display, "message": msg}
    finally:
        if ctx is not None:
            try:
                await ctx.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        try:
            await pw.stop()
        except Exception:
            pass


def _get_launch_semaphore(concurrency: int) -> threading.Semaphore:
    """Serialize cold Chromium launches across concurrent worker threads to avoid CPU spikes."""
    slots = max(1, min(10, int(concurrency or 2)))
    with _LAUNCH_SEM_LOCK:
        sem = _LAUNCH_SEMS.get(slots)
        if sem is None:
            sem = threading.Semaphore(slots)
            _LAUNCH_SEMS[slots] = sem
        return sem


def _crop_and_encode_jpeg(b64_data: str, bbox: tuple[int, int, int, int], scale: float = 1.0) -> Optional[str]:
    """Decode, crop, upscale if needed, and re-encode JPEG off the asyncio event loop."""
    from PIL import Image

    im = Image.open(io.BytesIO(base64.b64decode(b64_data)))
    bx1, by1, bx2, by2 = bbox
    sx1, sy1 = max(0, int(bx1 * scale)), max(0, int(by1 * scale))
    sx2, sy2 = min(im.width, int(bx2 * scale)), min(im.height, int(by2 * scale))
    if sx2 - sx1 <= 40 or sy2 - sy1 <= 40:
        return None
    cropped = im.crop((sx1, sy1, sx2, sy2))
    if cropped.width < 240:
        target_w = 320
        target_h = max(48, int(round(cropped.height * (target_w / cropped.width))))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
        cropped = cropped.resize((target_w, target_h), resample)
    buf = io.BytesIO()
    cropped.save(buf, format="JPEG", quality=80)
    return f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"


def _read_model_asset(filename: str) -> Optional[tuple[bytes, str]]:
    """Load a local face-api model manifest or weight shard safely."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    target = _FACE_MODELS_DIR / filename
    if not target.exists() or not target.is_file():
        return None
    ct = "application/json" if filename.endswith(".json") else "application/octet-stream"
    return (target.read_bytes(), ct)


class BrowserWorker:
    def __init__(
        self,
        config: Optional[BotWorkerSettings] = None,
        *,
        tenant_id: str = "default",
        username: Optional[str] = None,
        session_id: str = "",
        expected_descriptors: Optional[List[List[float]]] = None,
        on_frame_cb: Optional[Callable[[str, str], Awaitable[None]]] = None,
        on_webrtc_signal_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_audio_pcm_cb: Optional[Callable[[str, int], Awaitable[None]]] = None,
        on_intercom_pcm_cb: Optional[Callable[[str, int], Awaitable[None]]] = None,
    ) -> None:
        self.config = config or bot_settings
        self.tenant_id = tenant_id
        self.username = username
        self.session_id = (session_id or "").strip() or uuid.uuid4().hex[:10]
        self._expected_descriptor = expected_descriptors
        self._on_frame_cb = on_frame_cb
        self._on_webrtc_signal_cb = on_webrtc_signal_cb
        self._on_audio_pcm_cb = on_audio_pcm_cb
        self._on_intercom_pcm_cb = on_intercom_pcm_cb

        self._pw: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self._temp_profile_dir: Optional[Path] = None
        self._uses_persistent_user_data = False
        self._persistent_profile_dir: Optional[Path] = None
        self._proxy_cfg: Optional[Dict[str, str]] = None
        self._aux_browser: Optional[Browser] = None
        self._aux_context: Optional[BrowserContext] = None
        self._aux_lock: Optional[asyncio.Lock] = None

        self._camera_callback_registered = False
        self._video_chunk_callback_registered = False
        self._identity_callback_registered = False
        self._last_identity_result: Optional[Dict[str, Any]] = None
        self._identity_events: deque[Dict[str, Any]] = deque(maxlen=32)
        self._identity_event_seq = 0
        self._verify_page: Optional[Page] = None
        self._verify_page_ready = False
        self._last_verify_ts = 0.0
        self._verifying_identity = False
        self._identity_monitoring_enabled = True
        self._verify_task: Optional[asyncio.Task] = None
        self._active_video_target: Optional[Path] = None
        self._active_video_token: str = ""
        self._active_video_frame = None
        self._active_audio_frame = None
        self._screen_rec_page: Optional[Page] = None
        self._screen_rec_active = False
        self._active_screen_target: Optional[Path] = None
        self._cdp_session = None
        self._screencast_active = False
        self._screencast_task: Optional[asyncio.Task] = None
        self._last_frame_face_status: Optional[Dict[str, Any]] = None
        self._last_snapshot_b64: str = ""
        self._last_direct_frame_ts: float = 0.0
        self._intercom_frame = None
        self._talk_mic_frame = None

    def _build_launch_args(self) -> list[str]:
        args = [
            "--mute-audio",
            "--use-fake-ui-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--window-size=1280,720",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ]
        # Only restrict WebRTC non-proxied UDP when an outbound proxy is active (prevents proxy IP leak)
        # so direct Docker -> Admin P2P WebRTC video streaming can negotiate ICE normally when proxy is OFF.
        has_proxy = bool(self._proxy_cfg or build_sticky_proxy_config(self.config, self.session_id))
        if has_proxy:
            args.insert(2, "--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
        insecure_origins: list[str] = []
        raw_be = (getattr(self.config, "backend_url", "") or "").strip()
        if raw_be.startswith("http://"):
            parsed_be = urlparse(raw_be)
            if parsed_be.hostname and parsed_be.hostname not in ("localhost", "127.0.0.1"):
                origin = f"{parsed_be.scheme}://{parsed_be.netloc}"
                if origin not in insecure_origins:
                    insecure_origins.append(origin)
        raw_extra = (getattr(self.config, "insecure_secure_origins", "") or "").strip()
        for item in raw_extra.split(","):
            val = item.strip().rstrip("/")
            if val.startswith("http://") and val not in insecure_origins:
                insecure_origins.append(val)
        if insecure_origins:
            args.append(f"--unsafely-treat-insecure-origin-as-secure={','.join(insecure_origins)}")
        return args

    def _candidate_browser_channels(self) -> list[Optional[str]]:
        return _candidate_browser_channels_for(self.config.browser_channel)

    async def _resolve_persistent_headless_ua(self, channel: Optional[str]) -> str:
        """Resolve real Chromium UA (without HeadlessChrome) once per channel when persistent mode runs headless."""
        cache_key = (f"persistent:{channel or 'default'}", True)
        with _UA_CACHE_LOCK:
            cached = _UA_CACHE.get(cache_key)
        if cached:
            return cached
        if self._pw is not None and hasattr(self._pw.chromium, "launch"):
            probe_browser: Optional[Browser] = None
            try:
                kw: Dict[str, Any] = {"headless": True, "args": ["--no-sandbox", "--disable-dev-shm-usage"]}
                if channel:
                    kw["channel"] = channel
                probe_browser = await self._pw.chromium.launch(**kw)
                ua = await resolve_runtime_user_agent(probe_browser, headless=True)
                if ua:
                    with _UA_CACHE_LOCK:
                        _UA_CACHE[cache_key] = ua
                    return ua
            except Exception:
                pass
            finally:
                if probe_browser is not None:
                    try:
                        await probe_browser.close()
                    except Exception:
                        pass
        return _fallback_native_user_agent()

    async def _ensure_aux_context(self) -> Optional[BrowserContext]:
        """Lazily launch a headless helper context for internal canvas/face-api work so no about:blank tabs appear in the visible window."""
        if self._aux_context is not None:
            return self._aux_context
        if self._pw is None:
            return None
        if self._aux_lock is None:
            self._aux_lock = asyncio.Lock()
        async with self._aux_lock:
            if self._aux_context is not None:
                return self._aux_context
            aux_args = ["--no-sandbox", "--disable-dev-shm-usage", "--mute-audio"]
            for ch in self._candidate_browser_channels():
                try:
                    kw: Dict[str, Any] = {"headless": True, "args": aux_args}
                    if ch:
                        kw["channel"] = ch
                    self._aux_browser = await self._pw.chromium.launch(**kw)
                    self._aux_context = await self._aux_browser.new_context(viewport={"width": 1280, "height": 720})
                    return self._aux_context
                except Exception as exc:
                    log.debug("[BrowserWorker] Headless aux launch failed for channel=%s: %s", ch, exc)
                    continue
            return None

    async def start(self) -> Page:
        if self.page:
            return self.page
        self._pw = await async_playwright().start()
        args = self._build_launch_args()

        canvas_js = (_INJECTED_DIR / "canvas_renderer.js").read_text(encoding="utf-8")
        audio_js = (_INJECTED_DIR / "audio_tap.js").read_text(encoding="utf-8")
        vtap_path = _INJECTED_DIR / "candidate_video_tap.js"
        video_js = vtap_path.read_text(encoding="utf-8") if vtap_path.exists() else ""
        intercom_path = _INJECTED_DIR / "intercom_bridge.js"
        intercom_js = intercom_path.read_text(encoding="utf-8") if intercom_path.exists() else ""

        channels = self._candidate_browser_channels()
        configured_udd = (getattr(self.config, "user_data_dir", "") or "").strip()
        if configured_udd:
            self._persistent_profile_dir = Path(configured_udd).expanduser().resolve()
            self._persistent_profile_dir.mkdir(parents=True, exist_ok=True)
            self._uses_persistent_user_data = True
            self._temp_profile_dir = None
        else:
            safe_sid = re.sub(r"[^a-zA-Z0-9_-]", "", self.session_id)[:20] or "bot"
            self._temp_profile_dir = Path(tempfile.mkdtemp(prefix=f"smartbot_profile_{safe_sid}_"))
            self._uses_persistent_user_data = False
            self._persistent_profile_dir = None
        self._proxy_cfg = build_sticky_proxy_config(self.config, self.session_id)
        if not self._proxy_cfg:
            log.info("[Bot:%s] Proxy disabled or unconfigured; using direct connection fallback.", self.session_id)

        storage_obj: Optional[Dict[str, Any]] = None
        inline_state = getattr(self.config, "storage_state", None)
        if isinstance(inline_state, dict) and isinstance(inline_state.get("cookies"), list):
            storage_obj = inline_state
        else:
            state_raw = (self.config.storage_state_path or "").strip()
            if state_raw:
                state_path = Path(state_raw)
                if state_path.is_file():
                    try:
                        parsed_state = json.loads(state_path.read_text(encoding="utf-8"))
                        if isinstance(parsed_state, dict):
                            storage_obj = parsed_state
                    except Exception:
                        storage_obj = None

        last_err: Optional[Exception] = None
        launch_sem = _get_launch_semaphore(self.config.browser_launch_concurrency)
        await asyncio.to_thread(launch_sem.acquire)
        initial_blank_pages: list[Page] = []
        try:
            ctx_kwargs: Dict[str, Any] = {
                "viewport": {"width": 1280, "height": 720},
                "permissions": ["camera", "microphone"],
            }
            if storage_obj is not None:
                ctx_kwargs["storage_state"] = storage_obj

            # Prefer a configured persistent user_data_dir so Google cookies auto-refresh on disk across runs.
            # Otherwise use new_context(storage_state=...) when a static JSON session is supplied.
            use_persistent = hasattr(self._pw.chromium, "launch_persistent_context") and (
                self._uses_persistent_user_data
                or storage_obj is None
                or not hasattr(self._pw.chromium, "launch")
            )
            profile_dir = self._persistent_profile_dir if self._uses_persistent_user_data else self._temp_profile_dir
            for ch in channels:
                try:
                    if use_persistent:
                        persist_kw: Dict[str, Any] = {
                            "user_data_dir": str(profile_dir),
                            "headless": self.config.headless,
                            "args": args,
                            "ignore_default_args": ["--enable-automation"],
                            "viewport": {"width": 1280, "height": 720},
                            "permissions": ["camera", "microphone"],
                        }
                        if self.config.headless:
                            persist_kw["user_agent"] = await self._resolve_persistent_headless_ua(ch)
                        if self._proxy_cfg:
                            persist_kw["proxy"] = self._proxy_cfg
                        if ch:
                            persist_kw["channel"] = ch
                        self._context = await self._pw.chromium.launch_persistent_context(**persist_kw)
                        initial_blank_pages = list(getattr(self._context, "pages", []) or [])
                        if (
                            not self._uses_persistent_user_data
                            and isinstance(storage_obj, dict)
                            and isinstance(storage_obj.get("cookies"), list)
                            and storage_obj["cookies"]
                        ):
                            try:
                                await self._context.add_cookies(storage_obj["cookies"])
                            except Exception as ck_exc:
                                log.warning("[BrowserWorker] Failed applying cookies to persistent profile: %s", ck_exc)
                    else:
                        kw: Dict[str, Any] = {
                            "headless": self.config.headless,
                            "args": args,
                            "ignore_default_args": ["--enable-automation"],
                        }
                        if self._proxy_cfg:
                            kw["proxy"] = self._proxy_cfg
                        if ch:
                            kw["channel"] = ch
                        self._browser = await self._pw.chromium.launch(**kw)
                        run_ctx_kwargs = dict(ctx_kwargs)
                        if self.config.headless:
                            run_ctx_kwargs["user_agent"] = await resolve_runtime_user_agent(
                                self._browser,
                                headless=True,
                            )
                        self._context = await self._browser.new_context(**run_ctx_kwargs)
                    break
                except Exception as exc:
                    last_err = exc
        finally:
            launch_sem.release()

        if not self._context:
            await self.stop()
            raise RuntimeError(f"Could not launch browser: {last_err}")

        await self._context.add_init_script(
            "try { Object.defineProperty(navigator, 'webdriver', { get: () => undefined }); } catch {}"
        )

        cascade_path = _INJECTED_DIR / "facefinder.bin"
        if cascade_path.exists():
            b64_cas = base64.b64encode(cascade_path.read_bytes()).decode("ascii")
            await self._context.add_init_script(f"window.__PICO_CASCADE_B64__ = '{b64_cas}';")
        pico_path = _INJECTED_DIR / "pico.js"
        if pico_path.exists():
            await self._context.add_init_script(pico_path.read_text(encoding="utf-8"))

        thresholds_js = json.dumps({
            "arrival": float(getattr(self.config, "face_match_threshold_arrival", 0.42) or 0.42),
            "continuous": float(getattr(self.config, "face_match_threshold_continuous", 0.44) or 0.44),
        })
        await self._context.add_init_script(f"window.__FACE_MATCH_THRESHOLDS__ = {thresholds_js};")

        if self._expected_descriptor:
            await self._context.add_init_script(
                f"window.__EXPECTED_FACE_DESCRIPTOR__ = {json.dumps(self._expected_descriptor)};"
            )
        if _FACE_API_BUNDLE.exists():
            await self._context.add_init_script("""
            (() => {
              if (window.__AI_BOT_FETCH_PATCHED__) return;
              window.__AI_BOT_FETCH_PATCHED__ = true;
              const origFetch = window.fetch.bind(window);
              window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                const prefix = '/__ai_bot_models__/';
                const idx = url.indexOf(prefix);
                if (idx !== -1 && typeof window.__fetchBotModelFile === 'function') {
                  const fname = url.slice(idx + prefix.length).split('?')[0];
                  const b64 = await window.__fetchBotModelFile(fname);
                  if (!b64) return new Response(null, { status: 404 });
                  const bin = atob(b64);
                  const bytes = new Uint8Array(bin.length);
                  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
                  const ct = fname.endsWith('.json') ? 'application/json' : 'application/octet-stream';
                  return new Response(bytes, { status: 200, headers: { 'Content-Type': ct } });
                }
                return origFetch(input, init);
              };
            })();
            """)
            await self._context.add_init_script(_FACE_API_BUNDLE.read_text(encoding="utf-8"))

        await self._context.add_init_script(
            f"window.__AI_BOT_IDENTITY_ACTIVE__ = {'true' if self._identity_monitoring_enabled else 'false'};"
        )
        if _FACE_API_BUNDLE.exists() and _FACE_MODELS_DIR.exists():
            await self._context.add_init_script("window.__AI_BOT_OFFLOAD_IDENTITY__ = true;")
        await self._context.add_init_script(canvas_js)
        await self._context.add_init_script(audio_js)
        if video_js:
            await self._context.add_init_script(video_js)
        if intercom_js:
            raw_ice = os.getenv("WEBRTC_ICE_SERVERS_JSON", "").strip()
            turn_url = os.getenv("WEBRTC_TURN_URL", "").strip()
            rtc_ice_servers: Optional[List[Dict[str, Any]]] = None
            if raw_ice:
                try:
                    parsed_ice = json.loads(raw_ice)
                    if isinstance(parsed_ice, list) and parsed_ice:
                        rtc_ice_servers = parsed_ice
                except Exception:
                    rtc_ice_servers = None
            elif turn_url:
                turn_entry: Dict[str, Any] = {"urls": turn_url}
                turn_user = os.getenv("WEBRTC_TURN_USERNAME", "").strip()
                turn_cred = os.getenv("WEBRTC_TURN_CREDENTIAL", "").strip()
                if turn_user:
                    turn_entry["username"] = turn_user
                if turn_cred:
                    turn_entry["credential"] = turn_cred
                rtc_ice_servers = [
                    {"urls": "stun:stun.l.google.com:19302"},
                    {"urls": "stun:stun1.l.google.com:19302"},
                    turn_entry,
                ]
            if rtc_ice_servers:
                await self._context.add_init_script(
                    f"window.__AI_BOT_RTC_CONFIG__ = {json.dumps({'iceServers': rtc_ice_servers})};"
                )
            await self._context.add_init_script(intercom_js)

        self.page = await self._context.new_page()
        for stale_pg in initial_blank_pages:
            if stale_pg is not self.page:
                try:
                    await stale_pg.close()
                except Exception:
                    pass
        await self._register_callbacks()
        return self.page

    async def _register_callbacks(self) -> None:
        if not self._context or not self.page:
            return

        async def _fetch_model(filename: str) -> str:
            asset = _read_model_asset(filename)
            return base64.b64encode(asset[0]).decode("ascii") if asset else ""

        async def _on_id_result(payload: Dict[str, Any]) -> None:
            if isinstance(payload, dict):
                self._push_identity_event(payload)

        async def _on_video_chunk(chunk_b64: str, rec_token: str = "") -> None:
            if chunk_b64 and self._active_video_target:
                if self._active_video_token and rec_token != self._active_video_token:
                    return
                try:
                    data = base64.b64decode(chunk_b64)
                    if data:
                        with open(self._active_video_target, "ab") as f:
                            f.write(data)
                except Exception:
                    pass

        async def _on_cam_frame(frame_data: str) -> None:
            now_m = time.monotonic()
            if frame_data:
                self._last_snapshot_b64 = frame_data
                self._last_direct_frame_ts = now_m
                if self._on_frame_cb:
                    asyncio.create_task(self._on_frame_cb(frame_data, ""))
            if (
                frame_data
                and self._identity_monitoring_enabled
                and not self._verifying_identity
                and (now_m - self._last_verify_ts) >= self.config.identity_verify_interval_sec
            ):
                self._last_verify_ts = now_m
                self._verify_task = asyncio.create_task(self._verify_camera_frame_identity(frame_data))

        async def _fulfill_model_route(route) -> None:
            fname = route.request.url.split("/")[-1].split("?")[0]
            asset = _read_model_asset(fname)
            if not asset:
                await route.fulfill(status=404)
                return
            await route.fulfill(status=200, body=asset[0], content_type=asset[1])

        try:
            await self._context.route("**/__ai_bot_models__/**", _fulfill_model_route)
        except Exception:
            pass

        async def _on_webrtc_signal(payload: Dict[str, Any]) -> None:
            if isinstance(payload, dict) and self._on_webrtc_signal_cb:
                asyncio.create_task(self._on_webrtc_signal_cb(payload))

        async def _on_audio_pcm(pcm_b64: str, sample_rate: int = 16000) -> None:
            if isinstance(pcm_b64, str) and pcm_b64 and self._on_audio_pcm_cb:
                asyncio.create_task(self._on_audio_pcm_cb(pcm_b64, int(sample_rate or 16000)))

        async def _on_intercom_pcm(pcm_b64: str, sample_rate: int = 16000) -> None:
            if isinstance(pcm_b64, str) and pcm_b64 and self._on_intercom_pcm_cb:
                asyncio.create_task(self._on_intercom_pcm_cb(pcm_b64, int(sample_rate or 16000)))

        for name, fn in (
            ("__fetchBotModelFile", _fetch_model),
            ("__onIdentityCheckResult", _on_id_result),
            ("__onCandidateVideoChunk", _on_video_chunk),
            ("__onCandidateCameraFrame", _on_cam_frame),
            ("__onBotWebRtcSignal", _on_webrtc_signal),
            ("__onCandidateAudioPcm", _on_audio_pcm),
            ("__onLiveIntercomPcm", _on_intercom_pcm),
        ):
            try:
                await self._context.expose_function(name, fn)
            except Exception:
                pass

    def _push_identity_event(self, payload: Dict[str, Any]) -> None:
        ev = dict(payload)
        self._identity_event_seq += 1
        ev["seq"] = self._identity_event_seq
        self._last_identity_result = ev
        self._identity_events.append(ev)
        if "faceCount" in ev:
            self._last_frame_face_status = {
                "face_count": int(ev.get("faceCount") or 0),
                "has_face": bool(ev.get("hasFace", True)),
                "updated_at": time.monotonic(),
            }

    def pop_identity_events(self) -> List[Dict[str, Any]]:
        out = list(self._identity_events)
        self._identity_events.clear()
        return out

    async def open_url(self, url: str, wait_until: str = "domcontentloaded", timeout_ms: int = 45000) -> None:
        if not self.page:
            await self.start()
        assert self.page is not None
        await self.page.goto(url, wait_until=wait_until, timeout=timeout_ms)
        try:
            await self.page.bring_to_front()
        except Exception:
            pass

    async def update_display(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.page:
            return {"ok": False}
        last: Dict[str, Any] = {"ok": False}
        for frame in self.page.frames:
            try:
                res = await frame.evaluate(
                    "(p) => window.__AI_INTERVIEWER_DISPLAY__ ? window.__AI_INTERVIEWER_DISPLAY__.update(p) : {ok: false}",
                    payload,
                )
                if isinstance(res, dict) and res.get("ok"):
                    last = res
            except Exception:
                continue
        return last

    async def is_screen_share_active(self) -> bool:
        """Return True iff getDisplayMedia created a live Question Card screen-share track."""
        if not self.page:
            return False
        for frame in self.page.frames:
            try:
                st = await asyncio.wait_for(
                    frame.evaluate(
                        "() => window.__AI_INTERVIEWER_DISPLAY__ ? window.__AI_INTERVIEWER_DISPLAY__.getState() : null"
                    ),
                    timeout=2.0,
                )
                if isinstance(st, dict) and st.get("displayShareActive"):
                    return True
            except Exception:
                continue
        return False

    async def stop_screen_share(self) -> int:
        """Immediately stop active getDisplayMedia display tracks so calls drop screen share right away."""
        if not self.page:
            return 0
        stopped_total = 0
        for frame in self.page.frames:
            try:
                res = await asyncio.wait_for(
                    frame.evaluate(
                        "() => window.__AI_INTERVIEWER_DISPLAY__?.stopDisplayShare ? window.__AI_INTERVIEWER_DISPLAY__.stopDisplayShare() : {ok: false, stopped: 0}"
                    ),
                    timeout=2.0,
                )
                if isinstance(res, dict):
                    stopped_total += int(res.get("stopped") or 0)
            except Exception:
                continue
        return stopped_total

    async def wait_for_screen_share(self, timeout_sec: float = 3.5) -> bool:
        """Poll briefly for Chromium getDisplayMedia capture activation after UI Share clicks."""
        deadline = time.monotonic() + max(0.3, timeout_sec)
        while time.monotonic() < deadline:
            if await self.is_screen_share_active():
                return True
            await asyncio.sleep(0.25)
        return await self.is_screen_share_active()

    async def show_welcome(self, candidate_name: str, total_questions: int, topic: str = "Technical Interview") -> Dict[str, Any]:
        return await self.update_display({
            "mode": "welcome",
            "brandTitle": self.config.brand_title,
            "candidateName": candidate_name,
            "totalQuestions": total_questions,
            "topic": topic,
            "statusText": "Waiting for interview to start...",
        })

    async def show_question(
        self,
        *,
        candidate_name: str,
        q_index: int,
        total_questions: int,
        question_text: str,
        time_limit_sec: int = 300,
        topic: str = "Technical Assessment",
    ) -> Dict[str, Any]:
        clean_q = (question_text or "").replace("\r\n", "\n").strip()
        return await self.update_display({
            "mode": "question",
            "brandTitle": self.config.brand_title,
            "candidateName": candidate_name,
            "questionIndex": q_index,
            "totalQuestions": total_questions,
            "questionText": clean_q,
            "timeLimitSec": time_limit_sec,
            "resetTimer": True,
            "topic": topic,
            "statusText": "Listening... Type /submit when finished.",
        })

    async def show_transition(self, title: str, subtitle: str = "", icon: str = "✅", color: str = "#10b981") -> Dict[str, Any]:
        return await self.update_display({
            "mode": "transition",
            "questionText": title,
            "subtitle": subtitle,
            "transitionIcon": icon,
            "transitionColor": color,
            "statusText": title,
        })

    async def show_completed(self, candidate_name: str) -> Dict[str, Any]:
        return await self.update_display({
            "mode": "completed",
            "candidateName": candidate_name,
            "statusText": "Interview completed. Evaluating responses...",
        })

    async def start_audio_segment(self, q_index: int) -> Dict[str, Any]:
        if not self.page:
            return {"ok": False}
        best: Dict[str, Any] = {"ok": False}
        for frame in self.page.frames:
            try:
                res = await frame.evaluate(
                    "(idx) => window.__AI_INTERVIEWER_AUDIO__ ? window.__AI_INTERVIEWER_AUDIO__.startSegment(idx) : {ok: false}",
                    q_index,
                )
                if isinstance(res, dict) and res.get("ok"):
                    best = res
            except Exception:
                continue
        return best

    async def stop_audio_segment(self, save_path: Optional[Path] = None) -> Dict[str, Any]:
        if not self.page:
            return {"ok": False, "saved_path": None}
        cands: List[Dict[str, Any]] = []
        for frame in self.page.frames:
            try:
                res = await frame.evaluate(
                    "async () => window.__AI_INTERVIEWER_AUDIO__ ? await window.__AI_INTERVIEWER_AUDIO__.stopSegment() : {ok: false}"
                )
                if isinstance(res, dict) and res.get("ok"):
                    cands.append(res)
            except Exception:
                continue
        if not cands:
            return {"ok": False, "saved_path": None}
        best = max(
            cands,
            key=lambda x: (1 if x.get("base64") else 0, float(x.get("maxRms") or 0), int(x.get("sizeBytes") or 0)),
        )
        b64 = best.pop("base64", "")
        saved_file: Optional[str] = None
        if save_path and b64:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_bytes(base64.b64decode(b64))
            saved_file = str(save_path)
        best["saved_path"] = saved_file
        return best

    async def start_live_pcm_stream(self) -> Dict[str, Any]:
        """Enable 16 kHz Int16 mono PCM emission from the incoming meeting audio tap."""
        if not self.page:
            return {"ok": False}
        best: Dict[str, Any] = {"ok": False}
        for frame in self.page.frames:
            try:
                res = await frame.evaluate(
                    "() => (window.__AI_INTERVIEWER_AUDIO__ && window.__AI_INTERVIEWER_AUDIO__.startPcmStream) ? window.__AI_INTERVIEWER_AUDIO__.startPcmStream() : {ok: false}"
                )
                if isinstance(res, dict) and res.get("ok"):
                    best = res
            except Exception:
                continue
        return best

    async def stop_live_pcm_stream(self) -> None:
        """Disable live PCM emission when leaving or finishing the interview."""
        if not self.page:
            return
        for frame in self.page.frames:
            try:
                await frame.evaluate(
                    "() => { if (window.__AI_INTERVIEWER_AUDIO__ && window.__AI_INTERVIEWER_AUDIO__.stopPcmStream) window.__AI_INTERVIEWER_AUDIO__.stopPcmStream(); }"
                )
            except Exception:
                continue

    async def set_intercom_pcm_enabled(self, enabled: bool) -> None:
        """Enable or disable low-latency 16 kHz PCM forwarding for Admin live listening."""
        if not self.page:
            return
        flag = bool(enabled)
        for frame in self.page.frames:
            try:
                await frame.evaluate(
                    "(on) => { if (window.__AI_INTERVIEWER_AUDIO__ && window.__AI_INTERVIEWER_AUDIO__.setIntercomEnabled) window.__AI_INTERVIEWER_AUDIO__.setIntercomEnabled(on); }",
                    flag,
                )
            except Exception:
                continue

    async def push_admin_talk_pcm(self, pcm_b64: str, sample_rate: int = 16000) -> bool:
        """Inject incoming Admin Talk microphone PCM into the bot's virtual meeting mic."""
        if not self.page or not pcm_b64:
            return False
        target = self._talk_mic_frame
        if target is None:
            for frame in self.page.frames:
                try:
                    st = await frame.evaluate(
                        "() => window.__AI_INTERVIEWER_DISPLAY__ ? window.__AI_INTERVIEWER_DISPLAY__.getState() : null"
                    )
                    if isinstance(st, dict) and st.get("hasMic"):
                        target = frame
                        self._talk_mic_frame = frame
                        break
                except Exception:
                    continue
        if target is None:
            target = self._intercom_frame or self.page.main_frame
        try:
            res = await asyncio.wait_for(
                target.evaluate(
                    "([b64, sr]) => window.__AI_INTERVIEWER_DISPLAY__?.pushTalkPcm ? window.__AI_INTERVIEWER_DISPLAY__.pushTalkPcm(b64, sr) : {ok: false}",
                    [pcm_b64, int(sample_rate or 16000)],
                ),
                timeout=2.0,
            )
            if isinstance(res, dict) and res.get("ok"):
                return True
        except Exception:
            self._talk_mic_frame = None
        return False

    async def get_audio_status(self) -> Dict[str, Any]:
        if not self.page:
            return {"tappedTracks": 0, "recording": False}
        agg_tracks = 0
        latest_speech = 0
        for frame in self.page.frames:
            try:
                st = await frame.evaluate("() => window.__AI_INTERVIEWER_AUDIO__ ? window.__AI_INTERVIEWER_AUDIO__.getStatus() : null")
                if isinstance(st, dict):
                    agg_tracks += int(st.get("tappedTracks") or 0)
                    latest_speech = max(latest_speech, int(st.get("lastSpeechAt") or 0))
            except Exception:
                continue
        ms_since = int(time.time() * 1000) - latest_speech if latest_speech else None
        return {"tappedTracks": agg_tracks, "msSinceSpeech": ms_since}

    async def start_candidate_video_recording(self, candidate_name: str, save_path: Path) -> None:
        if not self.page:
            return
        self._active_video_target = save_path
        self._active_video_token = uuid.uuid4().hex
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_bytes(b"")

        # Record from ONE single active meeting frame so concurrent frames never interleave corrupted WebM chunks.
        picked = await self._pick_intercom_frame()
        frames_to_try = [picked] if picked else []
        for fr in ([self.page.main_frame] + list(self.page.frames)):
            if fr not in frames_to_try:
                frames_to_try.append(fr)

        for frame in frames_to_try:
            try:
                res = await frame.evaluate(
                    "([name, token]) => window.__AI_CANDIDATE_VIDEO__ ? window.__AI_CANDIDATE_VIDEO__.startRecording(name, token) : {ok: false}",
                    [candidate_name, self._active_video_token],
                )
                if isinstance(res, dict) and res.get("ok"):
                    self._active_video_frame = frame
                    log.info(
                        "[BrowserWorker] Candidate recording started in frame=%s (audio=%s)",
                        frame.url[:80] if frame.url else "main",
                        res.get("hasAudioTrack"),
                    )
                    return
            except Exception:
                continue

    async def stop_candidate_video_recording(self, save_path: Optional[Path] = None) -> Dict[str, Any]:
        target = save_path or self._active_video_target
        if self.page:
            frames = [self._active_video_frame] if self._active_video_frame else list(self.page.frames)
            cands: List[Dict[str, Any]] = []
            for frame in frames:
                if not frame:
                    continue
                try:
                    res = await frame.evaluate("async () => window.__AI_CANDIDATE_VIDEO__ ? await window.__AI_CANDIDATE_VIDEO__.stopRecording() : {ok: false}")
                    if isinstance(res, dict) and res.get("ok"):
                        cands.append(res)
                except Exception:
                    continue
            self._active_video_frame = None
            if target and target.exists() and target.stat().st_size > 0:
                return {"ok": True, "saved_path": str(target), "sizeBytes": target.stat().st_size}
            if cands:
                best = max(cands, key=lambda x: int(x.get("sizeBytes") or 0))
                b64 = best.pop("base64", "")
                if target and b64:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(base64.b64decode(b64))
                    return {"ok": True, "saved_path": str(target), "sizeBytes": target.stat().st_size}
        self._active_video_frame = None
        if target and target.exists() and target.stat().st_size > 0:
            return {"ok": True, "saved_path": str(target), "sizeBytes": target.stat().st_size}
        return {"ok": False, "saved_path": None, "sizeBytes": 0}

    async def start_session_audio_recording(self) -> None:
        if not self.page:
            return
        picked = await self._pick_intercom_frame()
        frames = [picked] if picked else []
        for fr in ([self.page.main_frame] + list(self.page.frames)):
            if fr not in frames:
                frames.append(fr)
        for frame in frames:
            try:
                res = await frame.evaluate(
                    "() => window.__AI_INTERVIEWER_AUDIO__ && window.__AI_INTERVIEWER_AUDIO__.startSessionAudio ? window.__AI_INTERVIEWER_AUDIO__.startSessionAudio() : {ok: false}"
                )
                if isinstance(res, dict) and res.get("ok"):
                    self._active_audio_frame = frame
                    return
            except Exception:
                continue

    async def stop_session_audio_recording(self, save_path: Path) -> Optional[str]:
        if not self.page:
            return None
        frames = [self._active_audio_frame] if self._active_audio_frame else list(self.page.frames)
        self._active_audio_frame = None
        for frame in frames:
            if not frame:
                continue
            try:
                res = await frame.evaluate(
                    "async () => window.__AI_INTERVIEWER_AUDIO__ && window.__AI_INTERVIEWER_AUDIO__.stopSessionAudio ? await window.__AI_INTERVIEWER_AUDIO__.stopSessionAudio() : {ok: false}"
                )
                if isinstance(res, dict) and res.get("ok") and res.get("base64"):
                    save_path.parent.mkdir(parents=True, exist_ok=True)
                    save_path.write_bytes(base64.b64decode(res["base64"]))
                    return str(save_path)
            except Exception:
                continue
        return None

    async def start_screen_recording(self, save_path: Path) -> None:
        if not self._context or self._screen_rec_active:
            return
        aux_ctx = await self._ensure_aux_context()
        if not aux_ctx:
            return
        try:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_bytes(b"")
            self._active_screen_target = save_path
            rec_page = await aux_ctx.new_page()
            self._screen_rec_page = rec_page

            async def _on_screen_chunk(chunk_b64: str) -> None:
                if chunk_b64 and self._active_screen_target:
                    try:
                        data = base64.b64decode(chunk_b64)
                        if data:
                            with open(self._active_screen_target, "ab") as f:
                                f.write(data)
                    except Exception:
                        pass

            await rec_page.expose_function("__onScreenVideoChunk", _on_screen_chunk)
            await rec_page.set_content(
                "<!doctype html><html><body style='margin:0;background:#000;'>"
                "<canvas id='c' width='1280' height='720'></canvas></body></html>"
            )
            await rec_page.evaluate("""() => {
                const canvas = document.getElementById('c');
                const ctx = canvas.getContext('2d', { alpha: false });
                ctx.fillStyle = '#0f172a';
                ctx.fillRect(0, 0, 1280, 720);
                let lastImg = null;
                let loading = false;
                window.__pushScreenFrame = (dataUrl) => {
                    if (!dataUrl || loading) return;
                    loading = true;
                    const img = new Image();
                    img.onload = () => {
                        loading = false;
                        lastImg = img;
                        ctx.drawImage(img, 0, 0, 1280, 720);
                    };
                    img.onerror = () => { loading = false; };
                    img.src = dataUrl;
                };
                const keepAlive = setInterval(() => {
                    if (lastImg) ctx.drawImage(lastImg, 0, 0, 1280, 720);
                }, 400);
                const stream = canvas.captureStream(5);
                const mimes = ['video/webm;codecs=vp8', 'video/webm;codecs=vp9', 'video/webm'];
                const mime = mimes.find((m) => MediaRecorder.isTypeSupported(m)) || '';
                const rec = mime ? new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: 1200000 }) : new MediaRecorder(stream);
                const pendingWrites = [];
                rec.ondataavailable = (ev) => {
                    if (ev.data && ev.data.size > 0) {
                        const p = new Promise((res) => {
                            const r = new FileReader();
                            r.onloadend = async () => {
                                const s = String(r.result || '');
                                const idx = s.indexOf(',');
                                const b64 = idx >= 0 ? s.slice(idx + 1) : '';
                                if (b64 && window.__onScreenVideoChunk) {
                                    try { await window.__onScreenVideoChunk(b64); } catch {}
                                }
                                res();
                            };
                            r.onerror = () => res();
                            r.readAsDataURL(ev.data);
                        });
                        pendingWrites.push(p);
                    }
                };
                rec.start(1000);
                window.__stopScreenRecording = () => new Promise((resolve) => {
                    clearInterval(keepAlive);
                    if (rec.state === 'inactive') {
                        Promise.all(pendingWrites).then(() => resolve({ ok: true }));
                        return;
                    }
                    rec.onstop = () => {
                        Promise.all(pendingWrites).then(() => resolve({ ok: true }));
                    };
                    try { rec.stop(); } catch { resolve({ ok: true }); }
                });
            }""")
            self._screen_rec_active = True
        except Exception as exc:
            log.debug("Bot screen recording init failed: %s", exc)
            self._screen_rec_active = False

    async def stop_screen_recording(self, save_path: Optional[Path] = None) -> Dict[str, Any]:
        target = save_path or self._active_screen_target
        self._screen_rec_active = False
        if self._screen_rec_page:
            try:
                await asyncio.wait_for(
                    self._screen_rec_page.evaluate(
                        "async () => window.__stopScreenRecording ? await window.__stopScreenRecording() : {ok: false}"
                    ),
                    timeout=8.0,
                )
            except Exception:
                pass
            try:
                await self._screen_rec_page.close()
            except Exception:
                pass
            self._screen_rec_page = None
        if target and target.exists() and target.stat().st_size > 0:
            return {"ok": True, "saved_path": str(target), "sizeBytes": target.stat().st_size}
        return {"ok": False, "saved_path": None, "sizeBytes": 0}

    @staticmethod
    def merge_video_statuses(
        frame_statuses: List[Dict[str, Any]],
        cdp_face_status: Optional[Dict[str, Any]],
        now_monotonic: float,
    ) -> Dict[str, Any]:
        """Select the active participant frame across main/iframes and fuse recent CDP face-api checks."""
        if frame_statuses:
            best = max(
                frame_statuses,
                key=lambda st: (
                    1 if (st.get("hasActiveCandidateStream") and st.get("canvasPixelsValid", True)) else 0,
                    1 if int(st.get("faceCount") or 0) > 0 else 0,
                    1 if st.get("hasFace") else 0,
                    int(st.get("frameCount") or 0),
                ),
            )
            merged = dict(best)
        else:
            merged = {"hasActiveCandidateStream": False, "hasFace": True, "faceCount": 0}

        fresh_cdp = (
            cdp_face_status is not None
            and (now_monotonic - float(cdp_face_status.get("updated_at") or 0.0)) <= 8.0
        )
        if fresh_cdp and cdp_face_status is not None:
            cdp_fc = int(cdp_face_status.get("face_count") or 0)
            if cdp_fc > 0:
                merged["hasActiveCandidateStream"] = True
                merged["hasFace"] = True
                merged["faceCount"] = max(int(merged.get("faceCount") or 0), cdp_fc)
                merged["multipleFaces"] = bool(merged["faceCount"] > 1)
                merged["faceSource"] = "cdp-faceapi"
            elif not merged.get("hasActiveCandidateStream") or not merged.get("hasFace"):
                merged["hasFace"] = False
                merged["faceCount"] = 0
                merged["multipleFaces"] = False
                merged["faceSource"] = "cdp-verified-0"
        elif not merged.get("hasActiveCandidateStream"):
            merged["hasFace"] = False
            merged["faceCount"] = 0
            merged["multipleFaces"] = False
        else:
            merged["multipleFaces"] = bool(merged.get("multipleFaces") or int(merged.get("faceCount") or 0) > 1)

        if frame_statuses and any(bool(s.get("streamFrozen")) for s in frame_statuses):
            merged["streamFrozen"] = True

        return merged

    async def get_candidate_video_status(self) -> Dict[str, Any]:
        if not self.page:
            return {"hasActiveCandidateStream": False, "hasFace": True, "faceCount": 0}
        statuses: List[Dict[str, Any]] = []
        for frame in self.page.frames:
            try:
                st = await frame.evaluate("() => window.__AI_CANDIDATE_VIDEO__ ? window.__AI_CANDIDATE_VIDEO__.getStatus() : null")
                if isinstance(st, dict):
                    statuses.append(st)
            except Exception:
                continue
        return self.merge_video_statuses(statuses, self._last_frame_face_status, time.monotonic())

    async def get_latest_snapshot(self) -> Optional[str]:
        if self._last_snapshot_b64:
            return self._last_snapshot_b64
        if not self.page:
            return None
        for frame in self.page.frames:
            try:
                snap = await frame.evaluate(
                    "() => window.__AI_CANDIDATE_VIDEO__ && window.__AI_CANDIDATE_VIDEO__.getSnapshotDataUrl ? window.__AI_CANDIDATE_VIDEO__.getSnapshotDataUrl() : null"
                )
                if isinstance(snap, str) and snap.startswith("data:image"):
                    return snap
            except Exception:
                continue
        return None

    async def set_identity_monitoring_enabled(self, enabled: bool) -> None:
        """Gate face-api identity checks off during pre-call/joining to avoid starving software WebGL in containers."""
        self._identity_monitoring_enabled = bool(enabled)
        if not self.page:
            return
        flag = self._identity_monitoring_enabled
        for frame in self.page.frames:
            try:
                await asyncio.wait_for(
                    frame.evaluate("(v) => { window.__AI_BOT_IDENTITY_ACTIVE__ = v; }", flag),
                    timeout=2.0,
                )
            except Exception:
                continue

    async def start_screencast_stream(self) -> None:
        if not self.page or self._screencast_active or not self._context:
            return
        try:
            self._cdp_session = await self._context.new_cdp_session(self.page)
            self._screencast_active = True
            self._screencast_task = asyncio.create_task(self._screencast_loop())
        except Exception as exc:
            log.debug("CDP screencast unavailable: %s", exc)

    async def _get_candidate_tile_bbox(self) -> Optional[tuple[int, int, int, int]]:
        """Locate the candidate video tile across main frame and child iframes (excluding bot/sharing/chat)."""
        if not self.page:
            return None
        js_query = """
        () => {
            const isBadContainer = (el) => {
                if (el.closest(
                    '[data-ai-bot-display="true"], #ai-interviewer-display-canvas, ' +
                    '[data-self-name], [data-is-self="true"], [aria-label*="Your presentation"], .self-view, ' +
                    '[class*="self-view"], [class*="self-video"], [class*="local-video"], [data-is-presentation="true"], [data-tid*="presentation"], ' +
                    '[data-tid*="screenshare"], [class*="presentation"], [class*="screenshare"], ' +
                    '[class*="sharing-canvas"], [class*="share-screen"], [class*="screen-share"], ' +
                    '[class*="chat-container"], [data-testid*="chat"]'
                )) return true;
                const labeled = el.closest('[aria-label]');
                if (labeled) {
                    const lbl = (labeled.getAttribute('aria-label') || '').trim();
                    if (/\\byou\\b/i.test(lbl) || /your\\s+(camera|video)/i.test(lbl) || /self\\s*view/i.test(lbl) || /ai\\s*interviewer/i.test(lbl)) return true;
                }
                return false;
            };
            const best = [];
            for (const v of Array.from(document.querySelectorAll('video'))) {
                if (v.__isAiInterviewerBot || v.hasAttribute('data-ai-tapped-remote') || v.hasAttribute('data-ai-bot-virtual-preview')) continue;
                if (v.readyState < 2 || v.videoWidth < 50 || isBadContainer(v)) continue;
                const r = v.getBoundingClientRect();
                if (r.width >= 64 && r.height >= 48) {
                    best.push({ x: r.x, y: r.y, w: r.width, h: r.height, area: r.width * r.height, prio: 2 });
                }
            }
            for (const c of Array.from(document.querySelectorAll('canvas'))) {
                const idL = (c.id || '').toLowerCase();
                const clsL = (typeof c.className === 'string' ? c.className : '').toLowerCase();
                if (c.__isAiInterviewerBot || idL.includes('ai-interviewer') || idL.includes('sharing') || clsL.includes('sharing-canvas') || clsL.includes('share-screen') || isBadContainer(c)) continue;
                const isVideo = idL.includes('video') || idL.includes('speaker') || clsL.includes('video') || clsL.includes('speaker') || clsL.includes('gallery')
                    || Boolean(c.closest('[class*="video-avatar"], [class*="video-cell"], [class*="participant-video"], [class*="speaker-bar"], [class*="video-item"], [class*="gallery-video"], [class*="speaker-active"], [data-testid="video-player"]'));
                if (!isVideo) continue;
                const r = c.getBoundingClientRect();
                if (r.width >= 64 && r.height >= 48) {
                    best.push({ x: r.x, y: r.y, w: r.width, h: r.height, area: r.width * r.height, prio: 1 });
                }
            }
            if (!best.length) return null;
            best.sort((a, b) => (b.prio - a.prio) || (b.area - a.area));
            return best[0];
        }
        """
        best_global: Optional[tuple[int, int, int, int, int]] = None
        for frame in self.page.frames:
            try:
                bbox = await frame.evaluate(js_query)
                if not bbox or bbox.get("w", 0) < 90 or bbox.get("h", 0) < 70:
                    continue
                ox, oy = 0.0, 0.0
                if frame != self.page.main_frame:
                    try:
                        fel = await frame.frame_element()
                        fb = await fel.bounding_box()
                        if fb:
                            ox, oy = float(fb.get("x") or 0.0), float(fb.get("y") or 0.0)
                    except Exception:
                        pass
                x1 = max(0, int(ox + float(bbox["x"])))
                y1 = max(0, int(oy + float(bbox["y"])))
                x2 = min(1280, x1 + int(bbox["w"]))
                y2 = min(720, y1 + int(bbox["h"]))
                if x2 - x1 >= 90 and y2 - y1 >= 70:
                    cand = (int(bbox.get("prio") or 1), (x2 - x1) * (y2 - y1), x1, y1, x2, y2)
                    if best_global is None or (cand[0], cand[1]) > (best_global[0], best_global[1]):
                        best_global = (cand[0], cand[1], x1, y1, x2, y2)
            except Exception:
                continue
        if best_global:
            return (best_global[2], best_global[3], best_global[4], best_global[5])
        return None

    async def _screencast_loop(self) -> None:
        scale = 1.0
        last_bbox_ts = 0.0
        cached_bbox: Optional[tuple[int, int, int, int]] = None
        while self._screencast_active and self._cdp_session and self.page:
            try:
                now_m = time.monotonic()
                if now_m - last_bbox_ts >= 2.0:
                    last_bbox_ts = now_m
                    try:
                        detected = await self._get_candidate_tile_bbox()
                        cached_bbox = detected
                    except Exception:
                        pass

                res = await self._cdp_session.send(
                    "Page.captureScreenshot",
                    {"format": "jpeg", "quality": 60, "clip": {"x": 0, "y": 0, "width": 1280, "height": 720, "scale": scale}},
                )
                b64 = res.get("data")
                if b64:
                    full_url = f"data:image/jpeg;base64,{b64}"
                    cam_url = full_url
                    if cached_bbox:
                        try:
                            cropped_url = await asyncio.to_thread(_crop_and_encode_jpeg, b64, cached_bbox, scale)
                            if cropped_url:
                                cam_url = cropped_url
                        except Exception:
                            pass

                    direct_fresh = (now_m - self._last_direct_frame_ts) < 5.0
                    if not direct_fresh:
                        self._last_snapshot_b64 = cam_url

                    if self._screen_rec_active and self._screen_rec_page:
                        try:
                            await self._screen_rec_page.evaluate(
                                "(u) => window.__pushScreenFrame && window.__pushScreenFrame(u)",
                                full_url,
                            )
                        except Exception:
                            pass

                    if self._on_frame_cb:
                        await self._on_frame_cb("" if direct_fresh else cam_url, full_url)

                    if (
                        not direct_fresh
                        and self._identity_monitoring_enabled
                        and not self._verifying_identity
                        and (now_m - self._last_verify_ts) >= self.config.identity_verify_interval_sec
                    ):
                        self._last_verify_ts = now_m
                        self._verify_task = asyncio.create_task(self._verify_camera_frame_identity(cam_url))
            except Exception as exc:
                if "closed" in str(exc).lower() or "destroyed" in str(exc).lower():
                    break
            await asyncio.sleep(self.config.screencast_interval_sec)

    async def stop_screencast_stream(self) -> None:
        self._screencast_active = False
        if self._verify_task and not self._verify_task.done():
            self._verify_task.cancel()
            try:
                await self._verify_task
            except (asyncio.CancelledError, Exception):
                pass
            self._verify_task = None
        if self._screencast_task and not self._screencast_task.done():
            self._screencast_task.cancel()
            try:
                await self._screencast_task
            except (asyncio.CancelledError, Exception):
                pass
            self._screencast_task = None
        if self._cdp_session:
            try:
                await self._cdp_session.detach()
            except Exception:
                pass
            self._cdp_session = None

    async def _ensure_verify_page(self) -> bool:
        if self._verify_page_ready and self._verify_page:
            return True
        if not self._context or not _FACE_API_BUNDLE.exists() or not _FACE_MODELS_DIR.exists():
            return False
        aux_ctx = await self._ensure_aux_context()
        if not aux_ctx:
            return False
        try:
            self._verify_page = await aux_ctx.new_page()

            async def _fulfill(route):
                fname = route.request.url.split("/")[-1].split("?")[0]
                asset = _read_model_asset(fname)
                if not asset:
                    await route.fulfill(status=404)
                    return
                await route.fulfill(status=200, body=asset[0], content_type=asset[1])

            await self._verify_page.route("https://ai-bot-models.local/**", _fulfill)
            await self._verify_page.set_content("<!doctype html><html><body></body></html>")
            await self._verify_page.add_script_tag(content=_FACE_API_BUNDLE.read_text(encoding="utf-8"))
            await self._verify_page.evaluate("""async () => {
                await window.faceapi.nets.tinyFaceDetector.loadFromUri('https://ai-bot-models.local');
                await window.faceapi.nets.faceLandmark68Net.loadFromUri('https://ai-bot-models.local');
                await window.faceapi.nets.faceRecognitionNet.loadFromUri('https://ai-bot-models.local');
            }""")
            self._verify_page_ready = True
            return True
        except Exception:
            return False

    async def _verify_camera_frame_identity(self, frame_data: str) -> None:
        if self._verifying_identity:
            return
        self._verifying_identity = True
        try:
            if not await self._ensure_verify_page() or not self._verify_page:
                return
            threshold = float(getattr(self.config, "face_match_threshold_continuous", 0.44) or 0.44)
            try:
                res = await asyncio.wait_for(
                    self._verify_page.evaluate(
                        """async ({ imgUrl, expected, threshold }) => {
                    return new Promise((resolve) => {
                        const img = new Image();
                        img.onload = async () => {
                            try {
                                const runDetect = async (target, minBox, opts, minScore) => {
                                    const rawDets = await window.faceapi
                                        .detectAllFaces(target, opts)
                                        .withFaceLandmarks()
                                        .withFaceDescriptors();
                                    return (rawDets || []).filter(
                                        (d) => d && d.detection && d.detection.score >= minScore && d.detection.box.width >= minBox && d.detection.box.height >= minBox
                                    );
                                };
                                const detectFullOrZoomed = async (opts, minScore) => {
                                    let found = await runDetect(img, 14, opts, minScore);
                                    if (found.length === 0 && img.width >= 320) {
                                        const regions = [
                                            [0.20, 0.05, 0.60, 0.90],
                                            [0.65, 0.00, 0.35, 0.45],
                                        ];
                                        const c = document.createElement('canvas');
                                        const ctx = c.getContext('2d');
                                        for (const [rx, ry, rw, rh] of regions) {
                                            const sx = Math.floor(img.width * rx);
                                            const sy = Math.floor(img.height * ry);
                                            const sw = Math.max(60, Math.floor(img.width * rw));
                                            const sh = Math.max(60, Math.floor(img.height * rh));
                                            c.width = sw * 2;
                                            c.height = sh * 2;
                                            ctx.clearRect(0, 0, c.width, c.height);
                                            ctx.drawImage(img, sx, sy, sw, sh, 0, 0, c.width, c.height);
                                            const subDets = await runDetect(c, 20, opts, minScore);
                                            if (subDets.length > 0) {
                                                found = subDets;
                                                break;
                                            }
                                        }
                                    }
                                    return found;
                                };

                                // Stage 1: Fast TinyFaceDetector (320px keeps CPU headroom in 2-vCPU Docker containers)
                                const tinyOpts = new window.faceapi.TinyFaceDetectorOptions({ inputSize: 320, scoreThreshold: 0.30 });
                                let dets = await detectFullOrZoomed(tinyOpts, 0.30);
                                let detectorUsed = dets.length > 0 ? 'tiny_face_detector' : 'none';

                                // Stage 2: Re-verify same frame with SSD MobileNet v1 before declaring no face
                                if (dets.length === 0 && window.faceapi.nets.ssdMobilenetv1 && window.faceapi.nets.ssdMobilenetv1.isLoaded) {
                                    const ssdOpts = new window.faceapi.SsdMobilenetv1Options({ minConfidence: 0.32 });
                                    dets = await detectFullOrZoomed(ssdOpts, 0.32);
                                    if (dets.length > 0) {
                                        detectorUsed = 'ssd_mobilenetv1';
                                    }
                                }

                                if (dets.length === 0) {
                                    return resolve({ faceCount: 0, hasFace: false, multipleFaces: false, detector: detectorUsed });
                                }
                                dets.sort((a, b) => (b.detection.box.width * b.detection.box.height) - (a.detection.box.width * a.detection.box.height));
                                const primaryDet = dets[0];
                                const primaryArea = Math.max(1, primaryDet.detection.box.width * primaryDet.detection.box.height);
                                const fgDets = dets.filter((d, idx) => {
                                    if (idx === 0) return true;
                                    const b = d.detection.box;
                                    return b.width >= 30 && b.height >= 30 && (b.width * b.height) >= (primaryArea * 0.25);
                                });
                                const hasExpected = Array.isArray(expected) && expected.length > 0;
                                let minDist = 999;
                                let matched = true;
                                if (hasExpected && primaryDet.descriptor) {
                                    const raw = primaryDet.descriptor;
                                    let norm = 0; for (let i = 0; i < raw.length; i++) norm += raw[i]*raw[i]; norm = Math.sqrt(norm);
                                    const live = new Array(128); for (let i = 0; i < 128; i++) live[i] = norm > 0 ? raw[i]/norm : raw[i];
                                    const templates = Array.isArray(expected[0]) ? expected : [expected];
                                    for (const t of templates) {
                                        if (!Array.isArray(t) || t.length !== 128) continue;
                                        let s = 0; for (let i = 0; i < 128; i++) { const d = live[i] - t[i]; s += d*d; }
                                        const dist = Math.sqrt(s); if (dist < minDist) minDist = dist;
                                    }
                                    matched = minDist < Number(threshold || 0.44);
                                }
                                if (hasExpected && primaryDet.descriptor && !matched) {
                                    return resolve({
                                        faceCount: fgDets.length,
                                        hasFace: true,
                                        multipleFaces: fgDets.length > 1,
                                        distance: Number(minDist.toFixed(4)),
                                        match: false,
                                        detector: detectorUsed,
                                    });
                                }
                                if (fgDets.length > 1) {
                                    return resolve({
                                        faceCount: fgDets.length,
                                        hasFace: true,
                                        multipleFaces: true,
                                        distance: hasExpected && primaryDet.descriptor ? Number(minDist.toFixed(4)) : null,
                                        match: true,
                                        detector: detectorUsed,
                                    });
                                }
                                if (!hasExpected || !primaryDet.descriptor) {
                                    return resolve({ faceCount: 1, hasFace: true, multipleFaces: false, detector: detectorUsed });
                                }
                                resolve({ faceCount: 1, hasFace: true, multipleFaces: false, distance: Number(minDist.toFixed(4)), match: matched });
                            } catch { resolve(null); }
                        };
                        img.onerror = () => resolve(null);
                        img.src = imgUrl;
                    });
                }""",
                    {"imgUrl": frame_data, "expected": self._expected_descriptor or [], "threshold": threshold},
                    ),
                    timeout=20.0,
                )
            except Exception as exc:
                log.debug("Frame identity evaluate skipped/interrupted: %s", exc)
                res = None
            if isinstance(res, dict):
                fc = int(res.get("faceCount") or 0)
                has_face = bool(res.get("hasFace"))
                self._last_frame_face_status = {
                    "face_count": fc,
                    "has_face": has_face,
                    "updated_at": time.monotonic(),
                }
                if res.get("match") is False:
                    self._push_identity_event({
                        "match": False,
                        "multipleFaces": bool(res.get("multipleFaces")),
                        "faceCount": max(1, fc),
                        "hasFace": True,
                        "distance": res.get("distance", 0.0),
                        "context": "continuous",
                        "snapshotB64": frame_data,
                    })
                elif res.get("multipleFaces"):
                    self._push_identity_event({
                        "match": True,
                        "multipleFaces": True,
                        "faceCount": fc,
                        "hasFace": True,
                        "context": "multi_face",
                        "snapshotB64": frame_data,
                    })
                elif "match" in res:
                    matched = bool(res.get("match"))
                    self._push_identity_event({
                        "match": matched,
                        "multipleFaces": False,
                        "faceCount": 1,
                        "hasFace": True,
                        "distance": res.get("distance", 0.0),
                        "context": "continuous",
                        "snapshotB64": "" if matched else frame_data,
                    })
        finally:
            self._verifying_identity = False

    async def _pick_intercom_frame(self):
        """Return the active meeting frame owning virtual mic, incoming candidate audio, or candidate video."""
        if not self.page:
            return None
        best_frame = self.page.main_frame
        best_score = -1
        for frame in self.page.frames:
            try:
                info = await frame.evaluate("""() => {
                    const disp = window.__AI_INTERVIEWER_DISPLAY__?.getState?.() || {};
                    const aud = window.__AI_INTERVIEWER_AUDIO__?.getStatus?.() || {};
                    const vid = window.__AI_CANDIDATE_VIDEO__?.getDiagnostics?.() || {};
                    return {
                        hasIntercom: Boolean(window.__AI_BOT_INTERCOM__),
                        hasMic: Boolean(disp.hasMic),
                        hasAudio: Boolean((aud.tappedTracks || 0) > 0 || (aud.wasmTapCount || 0) > 0),
                        hasCandidateVideo: Boolean(vid.hasActiveCandidateStream || vid.target),
                        isWebclient: location.href.includes('/wc/') || (window.name || '').toLowerCase().includes('webclient'),
                    };
                }""")
                if not info or not info.get("hasIntercom"):
                    continue
                score = (
                    (4 if info.get("hasMic") else 0)
                    + (3 if info.get("hasAudio") else 0)
                    + (2 if info.get("hasCandidateVideo") else 0)
                    + (1 if info.get("isWebclient") else 0)
                )
                if score > best_score:
                    best_score = score
                    best_frame = frame
            except Exception:
                continue
        return best_frame

    async def handle_webrtc_signal(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatch an Admin WebRTC intercom signal into the active meeting frame."""
        if not self.page or not isinstance(signal, dict):
            return {"ok": False}
        sig_type = str(signal.get("type") or "")

        if sig_type in ("talk-state", "admin-left"):
            for frame in self.page.frames:
                try:
                    await frame.evaluate(
                        "(sig) => window.__AI_BOT_INTERCOM__ ? window.__AI_BOT_INTERCOM__.handleSignal(sig) : {ok: false}",
                        signal,
                    )
                except Exception:
                    continue
            if sig_type == "admin-left":
                self._intercom_frame = None
            return {"ok": True}

        if sig_type in ("admin-joined", "request-offer") or self._intercom_frame is None:
            picked = await self._pick_intercom_frame()
            if self._intercom_frame is not None and picked is not None and picked != self._intercom_frame:
                try:
                    await self._intercom_frame.evaluate("() => window.__AI_BOT_INTERCOM__?.close?.()")
                except Exception:
                    pass
            self._intercom_frame = picked

        target = self._intercom_frame or self.page.main_frame
        try:
            return await target.evaluate(
                "(sig) => window.__AI_BOT_INTERCOM__ ? window.__AI_BOT_INTERCOM__.handleSignal(sig) : {ok: false}",
                signal,
            )
        except Exception:
            picked = await self._pick_intercom_frame()
            self._intercom_frame = picked
            if picked:
                try:
                    return await picked.evaluate(
                        "(sig) => window.__AI_BOT_INTERCOM__ ? window.__AI_BOT_INTERCOM__.handleSignal(sig) : {ok: false}",
                        signal,
                    )
                except Exception:
                    pass
            return {"ok": False}

    async def stop(self) -> None:
        screen_rec_page = self._screen_rec_page
        verify_page = self._verify_page
        aux_ctx = self._aux_context
        aux_browser = self._aux_browser
        page = self.page
        ctx = self._context
        browser = self._browser
        pw = self._pw
        temp_profile = self._temp_profile_dir
        persist_dir = self._persistent_profile_dir
        uses_persist = self._uses_persistent_user_data
        state_out_raw = (self.config.storage_state_path or "").strip()

        self._screen_rec_active = False
        self._verify_page_ready = False
        self._intercom_frame = None
        self._talk_mic_frame = None
        self._screen_rec_page = None
        self._verify_page = None
        self._aux_context = None
        self._aux_browser = None
        self.page = None
        self._context = None
        self._browser = None
        self._pw = None
        self._temp_profile_dir = None
        self._persistent_profile_dir = None
        self._uses_persistent_user_data = False

        try:
            if page is not None:
                try:
                    for frame in page.frames:
                        try:
                            await frame.evaluate("() => window.__AI_BOT_INTERCOM__?.close?.()")
                        except Exception:
                            pass
                except Exception:
                    pass
            await self.stop_screencast_stream()
            if uses_persist and ctx is not None and state_out_raw:
                try:
                    out_p = Path(state_out_raw).expanduser().resolve()
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    await ctx.storage_state(path=str(out_p))
                except Exception:
                    pass
            try:
                for obj_stop in (self.stop_screen_share(),):
                    await obj_stop
            except Exception:
                pass
            for obj, method in (
                (screen_rec_page, "close"),
                (verify_page, "close"),
                (aux_ctx, "close"),
                (aux_browser, "close"),
                (page, "close"),
                (ctx, "close"),
                (browser, "close"),
                (pw, "stop"),
            ):
                if obj is not None:
                    try:
                        await getattr(obj, method)()
                    except Exception:
                        pass
        finally:
            if temp_profile is not None and not uses_persist:
                try:
                    shutil.rmtree(temp_profile, ignore_errors=True)
                except Exception:
                    pass
            elif persist_dir is not None and uses_persist:
                log.info("[Bot:%s] Preserved persistent profile at %s", self.session_id, persist_dir)
