"""Runtime-configured multi-provider LLM client (Gemini -> OpenRouter -> Custom Providers)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import random
import re
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from functools import partial
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

try:
    import httpx
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

from app.services.platform_settings import get_effective_settings

logger = logging.getLogger("interview_new.ai_client")

OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
GEMINI_BASE_URL = os.getenv("GEMINI_BASE_URL", "").strip()

REQUEST_TIMEOUT_S = float(os.getenv("LLM_REQUEST_TIMEOUT_S", "120"))
MAX_ATTEMPTS_PER_PROVIDER = max(1, int(os.getenv("LLM_MAX_ATTEMPTS_PER_PROVIDER", "3")))
BACKOFF_BASE_S = float(os.getenv("LLM_BACKOFF_BASE_S", "1.0"))
BACKOFF_CAP_S = float(os.getenv("LLM_BACKOFF_CAP_S", "20.0"))
BACKOFF_JITTER_S = float(os.getenv("LLM_BACKOFF_JITTER_S", "0.75"))
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})

_CIRCUIT_FAILURE_THRESHOLD = max(1, int(os.getenv("LLM_CIRCUIT_FAILURE_THRESHOLD", "3")))
_CIRCUIT_COOLDOWN_S = float(os.getenv("LLM_CIRCUIT_COOLDOWN_S", "60"))


class LLMError(Exception):
    """Base class for LLM transport errors."""


class LLMProviderError(LLMError):
    """All configured providers failed or circuit breaker is open."""


class LLMInvalidResponseError(LLMError):
    """Provider returned an unusable payload."""


class _ProviderUnavailable(LLMError):
    """Internal: provider missing key or SDK."""


_circuit_lock = threading.Lock()
_provider_circuits: Dict[str, Dict[str, Any]] = {}


def _reset_circuit_breakers() -> None:
    """Clear all per-provider circuit states (used in tests and key rotations)."""
    with _circuit_lock:
        _provider_circuits.clear()


def _spec_breaker_key(spec: Dict[str, str]) -> str:
    raw_key = (spec.get("api_key") or "").strip()
    key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:8] if raw_key else "nokey"
    return f"{spec.get('label', 'provider')}:{spec.get('model', 'model')}:{key_hash}"


def _circuit_is_open(breaker_key: str) -> bool:
    with _circuit_lock:
        entry = _provider_circuits.get(breaker_key)
        if not entry:
            return False
        opened_at = entry.get("opened_at")
        if opened_at is None:
            return False
        if (time.monotonic() - opened_at) < _CIRCUIT_COOLDOWN_S:
            return True
        # Cooldown elapsed: allow half-open probe cleanly
        entry["opened_at"] = None
        entry["failures"] = max(0, _CIRCUIT_FAILURE_THRESHOLD - 1)
        return False


def _note_provider_success(breaker_key: str) -> None:
    with _circuit_lock:
        _provider_circuits.pop(breaker_key, None)


def _note_provider_failure(breaker_key: str) -> None:
    with _circuit_lock:
        entry = _provider_circuits.setdefault(breaker_key, {"failures": 0, "opened_at": None})
        entry["failures"] = int(entry.get("failures", 0)) + 1
        if entry["failures"] >= _CIRCUIT_FAILURE_THRESHOLD:
            entry["opened_at"] = time.monotonic()
            logger.error(
                "LLM provider circuit OPEN for %s after %d consecutive failures (cooldown %.0fs)",
                breaker_key,
                entry["failures"],
                _CIRCUIT_COOLDOWN_S,
            )


def _status_code(exc: BaseException) -> Optional[int]:
    for attr in ("status_code", "code"):
        v = getattr(exc, attr, None)
        if isinstance(v, int) and 100 <= v <= 599:
            return v
    resp = getattr(exc, "response", None)
    v = getattr(resp, "status_code", None)
    if isinstance(v, int):
        return v
    m = re.search(r"\b([45]\d\d)\b", str(exc))
    return int(m.group(1)) if m else None


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError, LLMInvalidResponseError)):
        return True
    if httpx is not None and isinstance(
        exc, (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)
    ):
        return True
    return _status_code(exc) in RETRYABLE_STATUS_CODES


async def _jittered_backoff(attempt: int) -> None:
    delay = min(BACKOFF_BASE_S * (2 ** attempt), BACKOFF_CAP_S) + random.uniform(0.0, BACKOFF_JITTER_S)
    await asyncio.sleep(delay)


_gemini_clients: Dict[Tuple[str, str, str, str], Any] = {}
_openai_clients: Dict[Tuple[str, str], Any] = {}


def _get_gemini_client(api_key: str) -> Any:
    key = (api_key or "").strip()
    if not key:
        raise _ProviderUnavailable("GEMINI_API_KEY not set")
    try:
        from google import genai
    except ImportError as exc:
        raise _ProviderUnavailable(f"google-genai SDK not installed: {exc}")

    project_id = os.getenv("GOOGLE_CLOUD_PROJECT_ID", "").strip()
    location = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1").strip()
    cache_key = (key, GEMINI_BASE_URL, project_id, location)
    if cache_key not in _gemini_clients:
        if project_id:
            _gemini_clients[cache_key] = genai.Client(
                vertexai=True,
                project=project_id,
                location=location,
                api_key=key,
            )
        else:
            http_opts: Dict[str, Any] = {"headers": {"x-goog-api-key": key}}
            if GEMINI_BASE_URL:
                http_opts["base_url"] = GEMINI_BASE_URL
            _gemini_clients[cache_key] = genai.Client(api_key="dummy", http_options=http_opts)
    return _gemini_clients[cache_key]


def _get_openai_client(api_key: str, base_url: str, title: str = "interview-evaluation") -> Any:
    key = (api_key or "").strip()
    url = (base_url or OPENROUTER_BASE_URL).strip()
    if not key:
        raise _ProviderUnavailable("OpenAI-compatible API key not set")
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:
        raise _ProviderUnavailable(f"openai SDK not installed: {exc}")

    cache_key = (key, url)
    if cache_key not in _openai_clients:
        _openai_clients[cache_key] = AsyncOpenAI(
            api_key=key,
            base_url=url,
            timeout=REQUEST_TIMEOUT_S,
            max_retries=0,
            default_headers={"X-Title": title},
        )
    return _openai_clients[cache_key]


_GEMINI_TYPE_MAP = {
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
}


def _to_gemini_schema(schema: dict) -> Any:
    from google.genai import types as genai_types

    stype = _GEMINI_TYPE_MAP.get(str(schema.get("type", "string")).lower(), "STRING")
    kwargs: Dict[str, Any] = {"type": stype}
    if schema.get("description"):
        kwargs["description"] = str(schema["description"])
    if schema.get("enum"):
        kwargs["enum"] = list(schema["enum"])
    if schema.get("items"):
        kwargs["items"] = _to_gemini_schema(schema["items"])
    properties = schema.get("properties")
    if properties:
        kwargs["properties"] = {k: _to_gemini_schema(v) for k, v in properties.items()}
    if schema.get("required"):
        kwargs["required"] = list(schema["required"])
    return genai_types.Schema(**kwargs)


def _extract_gemini_function_args(resp: Any, tool_name: str) -> Optional[dict]:
    calls = getattr(resp, "function_calls", None)
    if calls:
        for fc in calls:
            if getattr(fc, "name", None) == tool_name:
                args = getattr(fc, "args", None)
                if isinstance(args, dict) and args:
                    return args
    try:
        for cand in (resp.candidates or []):
            content = getattr(cand, "content", None)
            for part in (getattr(content, "parts", None) or []):
                fc = getattr(part, "function_call", None)
                if fc is not None and getattr(fc, "name", None) == tool_name:
                    args = getattr(fc, "args", None)
                    if isinstance(args, dict) and args:
                        return args
    except Exception:
        pass
    return None


USD_TO_INR = float(os.getenv("EVAL_USD_TO_INR", "86.5"))
_FLASH_RATES = (0.075, 0.30)
_PRO_RATES = (1.25, 5.00)
_PRO_MODEL_RE = re.compile(r"(^|[-:/._])pro($|[-:/._])")
_MAX_TRACKED_SESSIONS = 200

_usage_session: ContextVar = ContextVar("llm_usage_session", default=None)
_usage_user: ContextVar = ContextVar("llm_usage_user", default=None)
_call_label: ContextVar = ContextVar("llm_call_label", default=None)
_SESSION_USAGE: "OrderedDict[str, dict]" = OrderedDict()


def set_usage_session(session_id: Any, username: Optional[str] = None) -> None:
    _usage_session.set(str(session_id) if session_id else None)
    _usage_user.set(str(username) if username else None)


def _new_usage() -> dict:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "by_label": {},
        "username": None,
    }


def _rates_for(provider: str) -> Tuple[float, float]:
    return _PRO_RATES if _PRO_MODEL_RE.search(provider.lower()) else _FLASH_RATES


def _extract_usage(resp: Any) -> Tuple[int, int, int]:
    try:
        um = getattr(resp, "usage_metadata", None) or getattr(resp, "usage", None)
        if not um:
            return 0, 0, 0
        prompt = getattr(um, "prompt_token_count", None) or getattr(um, "prompt_tokens", 0) or 0
        cand = getattr(um, "candidates_token_count", None) or getattr(um, "completion_tokens", 0) or 0
        thoughts = getattr(um, "thoughts_token_count", None) or 0
        total = getattr(um, "total_token_count", None) or getattr(um, "total_tokens", 0) or 0
        completion = int(cand) + int(thoughts)
        total = int(total) or (int(prompt) + completion)
        return int(prompt), completion, total
    except Exception:
        return 0, 0, 0


def _log_usage(provider: str, resp: Any) -> dict:
    prompt, completion, total = _extract_usage(resp)
    in_rate, out_rate = _rates_for(provider)
    cost = prompt / 1_000_000 * in_rate + completion / 1_000_000 * out_rate
    sid = _usage_session.get() or "unassigned"
    label = _call_label.get() or "llm_call"

    stats = _SESSION_USAGE.get(sid)
    if stats is None:
        stats = _new_usage()
        _SESSION_USAGE[sid] = stats
        while len(_SESSION_USAGE) > _MAX_TRACKED_SESSIONS:
            _SESSION_USAGE.popitem(last=False)
    else:
        _SESSION_USAGE.move_to_end(sid)

    stats["username"] = _usage_user.get() or stats.get("username")
    stats["calls"] += 1
    stats["prompt_tokens"] += prompt
    stats["completion_tokens"] += completion
    stats["total_tokens"] += total
    stats["cost_usd"] += cost
    b = stats["by_label"].setdefault(label, {"calls": 0, "tokens": 0, "cost_usd": 0.0})
    b["calls"] += 1
    b["tokens"] += total
    b["cost_usd"] += cost

    logger.info(
        "[%s] tokens in=%s out=%s total=%s cost=$%.5f",
        provider,
        prompt,
        completion,
        total,
        cost,
    )
    return {
        "session": sid,
        "label": label,
        "provider": provider,
        "call_no": stats["calls"],
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cost_usd": cost,
    }


def get_usage_snapshot(session_id: Any) -> Optional[dict]:
    stats = _SESSION_USAGE.get(str(session_id)) if session_id else None
    return json.loads(json.dumps(stats)) if stats else None


def log_interview_usage(session_id: Any = None, note: str = "") -> Optional[dict]:
    sid = str(session_id) if session_id else (_usage_session.get() or "unassigned")
    stats = _SESSION_USAGE.get(sid)
    if stats and stats["calls"]:
        logger.info(
            "Evaluation usage session=%s calls=%d total_tokens=%d est_cost=$%.4f note=%s",
            sid,
            stats["calls"],
            stats["total_tokens"],
            stats["cost_usd"],
            note,
        )
    return get_usage_snapshot(sid)


async def _gemini_call_with_tool(
    api_key: str,
    model: str,
    system: str,
    user_prompt: str,
    tool: dict,
    max_tokens: int,
    image_b64_list: Optional[List[str]] = None,
) -> dict:
    client = _get_gemini_client(api_key)
    from google.genai import types as genai_types

    declaration = genai_types.FunctionDeclaration(
        name=tool["name"],
        description=tool["description"],
        parameters=_to_gemini_schema(tool["input_schema"]),
    )
    config = genai_types.GenerateContentConfig(
        system_instruction=system,
        temperature=0,
        max_output_tokens=max_tokens,
        tools=[genai_types.Tool(function_declarations=[declaration])],
        tool_config=genai_types.ToolConfig(
            function_calling_config=genai_types.FunctionCallingConfig(
                mode="ANY",
                allowed_function_names=[tool["name"]],
            )
        ),
    )

    contents: list = [user_prompt]
    for img_b64 in (image_b64_list or []):
        if not img_b64:
            continue
        try:
            raw_b64 = img_b64.split(",", 1)[1] if "," in img_b64[:120] else img_b64
            head = img_b64[:80]
            mime = "image/png" if "data:image/png" in head else "image/jpeg"
            contents.append(genai_types.Part.from_bytes(data=base64.b64decode(raw_b64), mime_type=mime))
        except Exception as exc:
            logger.warning("[gemini] Failed to attach image, continuing text-only: %s", exc)

    resp = await asyncio.wait_for(
        client.aio.models.generate_content(model=model, contents=contents, config=config),
        timeout=REQUEST_TIMEOUT_S,
    )
    _log_usage(f"gemini:{model}", resp)
    args = _extract_gemini_function_args(resp, tool["name"])
    if args is None:
        raise LLMInvalidResponseError(f"Gemini returned no usable '{tool['name']}' function call")
    return args


async def _openai_call_with_tool(
    provider_label: str,
    api_key: str,
    base_url: str,
    model: str,
    system: str,
    user_prompt: str,
    tool: dict,
    max_tokens: int,
) -> dict:
    client = _get_openai_client(api_key, base_url)
    openai_tool = {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": tool["input_schema"],
        },
    }
    resp = await asyncio.wait_for(
        client.chat.completions.create(
            model=model,
            temperature=0,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
            tools=[openai_tool],
            tool_choice={"type": "function", "function": {"name": tool["name"]}},
        ),
        timeout=REQUEST_TIMEOUT_S + 5.0,
    )
    _log_usage(f"{provider_label}:{model}", resp)
    err = getattr(resp, "error", None)
    if err:
        raise LLMInvalidResponseError(f"{provider_label} error payload: {str(err)[:200]}")
    choices = getattr(resp, "choices", None) or []
    if not choices:
        raise LLMInvalidResponseError(f"{provider_label} returned no choices")
    message = choices[0].message
    for tc in (getattr(message, "tool_calls", None) or []):
        fn = getattr(tc, "function", None)
        if fn is not None and getattr(fn, "name", None) == tool["name"]:
            try:
                args = json.loads(getattr(fn, "arguments", None) or "")
            except json.JSONDecodeError as exc:
                raise LLMInvalidResponseError(f"{provider_label} tool arguments invalid JSON: {exc}")
            if isinstance(args, dict) and args:
                return args
    raise LLMInvalidResponseError(f"{provider_label} returned no '{tool['name']}' tool call")


async def _gemini_call_plain(api_key: str, model: str, system: str, user_prompt: str, max_tokens: int) -> str:
    client = _get_gemini_client(api_key)
    from google.genai import types as genai_types

    config = genai_types.GenerateContentConfig(
        system_instruction=system,
        temperature=0,
        max_output_tokens=max_tokens,
    )
    resp = await asyncio.wait_for(
        client.aio.models.generate_content(model=model, contents=user_prompt, config=config),
        timeout=REQUEST_TIMEOUT_S,
    )
    _log_usage(f"gemini:{model}", resp)
    text = (getattr(resp, "text", None) or "").strip()
    if not text:
        raise LLMInvalidResponseError("Gemini returned empty text")
    return text


async def _openai_call_plain(
    provider_label: str,
    api_key: str,
    base_url: str,
    model: str,
    system: str,
    user_prompt: str,
    max_tokens: int,
) -> str:
    client = _get_openai_client(api_key, base_url)
    resp = await asyncio.wait_for(
        client.chat.completions.create(
            model=model,
            temperature=0,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
        ),
        timeout=REQUEST_TIMEOUT_S + 5.0,
    )
    _log_usage(f"{provider_label}:{model}", resp)
    err = getattr(resp, "error", None)
    if err:
        raise LLMInvalidResponseError(f"{provider_label} error payload: {str(err)[:200]}")
    choices = getattr(resp, "choices", None) or []
    content = (getattr(choices[0].message, "content", "") or "").strip() if choices else ""
    if not content:
        raise LLMInvalidResponseError(f"{provider_label} returned empty content")
    return content


async def _run_provider_chain(entries: List[Tuple[str, Callable[[], Awaitable[Any]]]]) -> Any:
    if not entries:
        raise LLMProviderError("No AI evaluation providers are configured.")

    errors: List[str] = []
    for name, fn in entries:
        breaker_key = getattr(fn, "_breaker_key", None) or name
        if _circuit_is_open(breaker_key):
            errors.append(f"{name}: circuit open (cooldown)")
            continue
        provider_failed = False
        for attempt in range(MAX_ATTEMPTS_PER_PROVIDER):
            try:
                result = await fn()
                _note_provider_success(breaker_key)
                return result
            except _ProviderUnavailable as exc:
                errors.append(f"{name}: {exc}")
                provider_failed = False
                break
            except Exception as exc:
                provider_failed = True
                err_msg = f"{type(exc).__name__}: {str(exc)}"
                errors.append(f"{name} attempt {attempt + 1}: {err_msg[:200]}")
                logger.warning("[ai_client] %s attempt %d failed: %s", name, attempt + 1, err_msg[:200])
                if _is_retryable(exc) and attempt < MAX_ATTEMPTS_PER_PROVIDER - 1:
                    await _jittered_backoff(attempt)
                    continue
                break
        if provider_failed:
            _note_provider_failure(breaker_key)

    raise LLMProviderError("All LLM providers failed: " + " | ".join(errors))


def _runtime_provider_specs() -> List[Dict[str, str]]:
    """Build ordered provider hops from Super Admin live settings + .env keys."""
    eff = get_effective_settings()
    specs: List[Dict[str, str]] = []

    gemini_key = (eff.get("gemini_api_key") or "").strip()
    if gemini_key:
        for m in (eff.get("gemini_model"), eff.get("gemini_model_fallback")):
            model_name = (m or "").strip()
            if model_name:
                specs.append({"kind": "gemini", "label": "gemini", "api_key": gemini_key, "model": model_name, "base_url": GEMINI_BASE_URL})

    or_key = (eff.get("openrouter_api_key") or "").strip()
    if or_key:
        for m in (eff.get("openrouter_model"), eff.get("openrouter_model_fallback")):
            model_name = (m or "").strip()
            if model_name:
                specs.append({"kind": "openai", "label": "openrouter", "api_key": or_key, "model": model_name, "base_url": OPENROUTER_BASE_URL})

    for cp in (eff.get("custom_providers") or []):
        if not isinstance(cp, dict):
            continue
        cp_key = (cp.get("api_key") or "").strip()
        cp_url = (cp.get("base_url") or "").strip()
        cp_id = (cp.get("id") or cp.get("display_name") or "custom").strip()
        if not cp_key or not cp_url:
            continue
        for m in (cp.get("model_name"), cp.get("fallback_model")):
            model_name = (m or "").strip()
            if model_name:
                specs.append({"kind": "openai", "label": f"custom:{cp_id}", "api_key": cp_key, "model": model_name, "base_url": cp_url})

    return specs


async def call_with_tool(
    system: str,
    user_prompt: str,
    tool: dict,
    max_tokens: int = 4000,
    image_b64_list: Optional[List[str]] = None,
) -> dict:
    _call_label.set(tool.get("name") or "tool_call")
    entries: List[Tuple[str, Callable[[], Awaitable[Any]]]] = []
    for spec in _runtime_provider_specs():
        if spec["kind"] == "gemini":
            fn = partial(
                _gemini_call_with_tool,
                api_key=spec["api_key"],
                model=spec["model"],
                system=system,
                user_prompt=user_prompt,
                tool=tool,
                max_tokens=max_tokens,
                image_b64_list=image_b64_list,
            )
            label = f"gemini:{spec['model']}"
        else:
            fn = partial(
                _openai_call_with_tool,
                provider_label=spec["label"],
                api_key=spec["api_key"],
                base_url=spec["base_url"],
                model=spec["model"],
                system=system,
                user_prompt=user_prompt,
                tool=tool,
                max_tokens=max_tokens,
            )
            label = f"{spec['label']}:{spec['model']}"
        setattr(fn, "_breaker_key", _spec_breaker_key(spec))
        entries.append((label, fn))
    return await _run_provider_chain(entries)


async def call_plain_text(system: str, user_prompt: str, max_tokens: int = 1000) -> str:
    _call_label.set("plain_text (intro)")
    entries: List[Tuple[str, Callable[[], Awaitable[Any]]]] = []
    for spec in _runtime_provider_specs():
        if spec["kind"] == "gemini":
            fn = partial(
                _gemini_call_plain,
                api_key=spec["api_key"],
                model=spec["model"],
                system=system,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
            )
            label = f"gemini:{spec['model']}"
        else:
            fn = partial(
                _openai_call_plain,
                provider_label=spec["label"],
                api_key=spec["api_key"],
                base_url=spec["base_url"],
                model=spec["model"],
                system=system,
                user_prompt=user_prompt,
                max_tokens=max_tokens,
            )
            label = f"{spec['label']}:{spec['model']}"
        setattr(fn, "_breaker_key", _spec_breaker_key(spec))
        entries.append((label, fn))
    return await _run_provider_chain(entries)


def extract_json(text: str) -> Optional[dict]:
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else text
    match = re.search(r"\{.*\}", candidate, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None
