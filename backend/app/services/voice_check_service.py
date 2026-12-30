"""Strict voice-check phrase matching and Deepgram WAV verification helpers."""
from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Dict, List, Optional
from fastapi import HTTPException, status
import httpx


class VoiceCheckNetworkError(RuntimeError):
    """Raised when Deepgram STT fails or times out due to slow/unreachable internet."""


_CONTRACTIONS = (
    (re.compile(r"\bi['’]m\b", re.IGNORECASE), "i am"),
    (re.compile(r"\bname['’]s\b", re.IGNORECASE), "name is"),
    (re.compile(r"\biam\b", re.IGNORECASE), "i am"),
    (re.compile(r"\b4\b"), "for"),
)


def normalize_voice_words(text: str) -> List[str]:
    """Normalize speech transcript or target text into lowercase word tokens."""
    s = (text or "").lower().strip()
    for pat, repl in _CONTRACTIONS:
        s = pat.sub(repl, s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return [tok for tok in s.split() if tok]


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def _consonant_skeleton(word: str) -> str:
    return re.sub(r"[aeiouyh]", "", word.lower())


def _phonetic_norm(word: str) -> str:
    """Normalize common STT phonetic swaps for regional/Indian names (e.g. Ningamma -> rangamma/rinlama)."""
    w = re.sub(r"[^a-z0-9]", "", (word or "").lower())
    w = w.replace("ph", "f").replace("sh", "s").replace("zh", "j").replace("ck", "k").replace("w", "v")
    w = re.sub(r"[rl]", "n", w)  # liquid/nasal confusion (n/r/l) in STT for Indian names
    w = re.sub(r"(.)\1+", r"\1", w)  # collapse repeated letters (mm->m, tt->t)
    return w


def _longest_common_suffix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    count = 0
    for i in range(1, n + 1):
        if a[-i] == b[-i]:
            count += 1
        else:
            break
    return count


def token_matches_name(spoken: str, expected: str) -> bool:
    """Match a spoken token against an expected name token with accent/STT tolerance."""
    a = re.sub(r"[^a-z0-9]", "", (spoken or "").lower())
    b = re.sub(r"[^a-z0-9]", "", (expected or "").lower())
    if not a or not b:
        return False
    if a == b:
        return True
    max_len = max(len(a), len(b))
    if max_len <= 2:
        return False
    dist = _levenshtein(a, b)
    sim = 1.0 - (dist / max_len)
    if max_len == 3:
        return sim >= 0.66
    if sim >= 0.65:
        return True
    # Phonetic normalization for regional/Indian name STT swaps (e.g. Ningamma -> rangamma / Rinlama)
    pa = _phonetic_norm(a)
    pb = _phonetic_norm(b)
    if pa and pb:
        pmax = max(len(pa), len(pb))
        psim = 1.0 - (_levenshtein(pa, pb) / pmax)
        if pmax >= 4 and psim >= 0.68:
            return True
    # Long shared suffix for multi-syllable names (e.g. ningamma / rangamma share "ngamma")
    if min(len(a), len(b)) >= 6 and _longest_common_suffix(a, b) >= 4 and sim >= 0.5:
        return True
    if a[0] == b[0] and sim >= 0.5:
        ca = _consonant_skeleton(a)
        cb = _consonant_skeleton(b)
        if ca and ca == cb:
            return True
    return False


def _find_subseq_anchors(words: List[str], target: List[str], start: int, max_gap: int = 2) -> List[List[int]]:
    """Return lists of matched indices where target appears in order with bounded token gaps."""
    if not target:
        return []
    matches: List[List[int]] = []
    n = len(words)
    first = target[0]
    for i in range(start, n):
        if words[i] != first:
            continue
        idxs = [i]
        cur = i
        ok = True
        for t in target[1:]:
            found = -1
            limit = min(n, cur + 1 + max_gap + 1)
            for j in range(cur + 1, limit):
                if words[j] == t:
                    found = j
                    break
            if found == -1:
                ok = False
                break
            idxs.append(found)
            cur = found
        if ok:
            matches.append(idxs)
    return matches


def _verify_strict_desktop(spoken: List[str], name_tokens: List[str]) -> Dict[str, Any]:
    if len(spoken) < 8:
        return {
            "verified": False,
            "mode": "strict_web",
            "reason": "incomplete_sentence",
            "detail": "Please read the complete sentence clearly from start to finish.",
            "matched_words": len(spoken),
        }

    # Allow generic placeholder 'student' only when student profile has no real name.
    check_name_tokens = [t for t in name_tokens if t and t != "student"]
    intro_hits = _find_subseq_anchors(spoken, ["my", "name", "is"], 0, max_gap=2)
    if not intro_hits:
        return {
            "verified": False,
            "mode": "strict_web",
            "reason": "missing_intro",
            "detail": 'Sentence must start clearly with "My name is <your name>".',
            "matched_words": 0,
        }

    saw_closing_without_name = False
    for intro in intro_hits:
        i_is = intro[-1]
        closing_hits = _find_subseq_anchors(spoken, ["i", "am", "ready", "for", "the", "test"], i_is + 1, max_gap=2)
        if not closing_hits:
            # Also allow omitted optional 'for'/'the' only if 'i am ready ... test' is intact and still strict?
            # No — strict desktop requires full "i am ready for the test" in order!
            continue

        for closing in closing_hits:
            i_iam_start = closing[0]
            i_test = closing[-1]
            # Name segment sits between "is" and "i am" (strip trailing "and" connector if present)
            raw_between = spoken[i_is + 1 : i_iam_start]
            if raw_between and raw_between[-1] == "and":
                name_slice = raw_between[:-1]
            elif len(raw_between) > 1 and "and" in raw_between:
                and_pos = raw_between.index("and")
                name_slice = raw_between[:and_pos]
            else:
                name_slice = raw_between

            if not name_slice:
                saw_closing_without_name = True
                continue

            if len(name_slice) > max(4, len(check_name_tokens) + 2):
                continue

            if check_name_tokens:
                matched_expected = sum(
                    1 for exp in check_name_tokens if any(token_matches_name(sp, exp) for sp in name_slice)
                )
                min_required = 1 if len(check_name_tokens) <= 2 else max(1, (len(check_name_tokens) + 1) // 2)
                if matched_expected < min_required:
                    saw_closing_without_name = True
                    continue
                unmatched_spoken = sum(
                    1 for sp in name_slice if not any(token_matches_name(sp, exp) for exp in check_name_tokens)
                )
                if unmatched_spoken > 1:
                    continue

            # Reject large unrelated trailing speech after the matched sentence
            trailing = spoken[i_test + 1 :]
            if len(trailing) > 3:
                continue

            return {
                "verified": True,
                "mode": "strict_web",
                "reason": "ok",
                "detail": "Complete sentence verified.",
                "matched_words": len(intro) + len(name_slice) + len(closing),
            }

    if saw_closing_without_name:
        return {
            "verified": False,
            "mode": "strict_web",
            "reason": "name_mismatch",
            "detail": "Your spoken name did not match your registered name. Please read the exact sentence clearly.",
            "matched_words": 0,
        }

    return {
        "verified": False,
        "mode": "strict_web",
        "reason": "phrase_mismatch",
        "detail": 'Sentence did not match. Please read: "My name is <your name> and I am ready for the test".',
        "matched_words": 0,
    }


def _verify_mobile_words(spoken: List[str], name_tokens: List[str]) -> Dict[str, Any]:
    """Phone mode: require 3-4 genuine prompt words anchored on 'ready'/'test' or '<name>'."""
    if len(spoken) < 3:
        return {
            "verified": False,
            "mode": "mobile",
            "reason": "too_few_words",
            "detail": "Please speak at least 3-4 words from the prompt sentence clearly.",
            "matched_words": len(spoken),
        }

    prompt_vocab = {"my", "name", "is", "and", "i", "am", "ready", "for", "the", "test"}
    spoken_set = set(spoken)
    matched_vocab = [w for w in prompt_vocab if w in spoken_set]
    check_name_tokens = [t for t in name_tokens if t and t != "student"]
    name_hit = any(
        token_matches_name(sp, exp)
        for sp in spoken
        for exp in check_name_tokens
    )
    total_matched = len(matched_vocab) + (1 if name_hit else 0)

    has_ready = "ready" in spoken_set
    has_test = "test" in spoken_set
    has_name_anchor = name_hit or ("name" in spoken_set and "my" in spoken_set)

    # Require at least 4 prompt hits OR (3 hits including ready+test+anchor) AND always block unrelated chatter like "i study"
    valid_anchor = (has_ready and has_test) or ((has_ready or has_test) and has_name_anchor)
    if total_matched >= 4 and valid_anchor:
        return {
            "verified": True,
            "mode": "mobile",
            "reason": "ok",
            "detail": "Mobile voice check words verified.",
            "matched_words": total_matched,
        }
    if total_matched >= 3 and has_ready and has_test and (has_name_anchor or "for" in spoken_set or "am" in spoken_set):
        return {
            "verified": True,
            "mode": "mobile",
            "reason": "ok",
            "detail": "Mobile voice check words verified.",
            "matched_words": total_matched,
        }

    return {
        "verified": False,
        "mode": "mobile",
        "reason": "phrase_mismatch",
        "detail": 'Please speak at least 3-4 key words from the prompt including "ready" and "test".',
        "matched_words": total_matched,
    }


def verify_voice_check_transcript(
    transcript: str,
    student_name: str,
    *,
    is_mobile: bool = False,
) -> Dict[str, Any]:
    """Verify whether spoken transcript matches the prompt sentence (strict web vs 3-4 word phone)."""
    spoken = normalize_voice_words(transcript)
    name_tokens = normalize_voice_words(student_name)
    if is_mobile:
        return _verify_mobile_words(spoken, name_tokens)
    return _verify_strict_desktop(spoken, name_tokens)


async def transcribe_voice_check_with_deepgram(
    audio_bytes: bytes,
    *,
    dg_key: str,
    dg_model: str = "nova-3",
    dg_lang: str = "en",
    timeout_sec: float = 8.0,
) -> str:
    """Transcribe pre-exam WAV audio via Deepgram REST API; raise VoiceCheckNetworkError if slow/down."""
    params = {
        "model": (dg_model or "nova-3").strip() or "nova-3",
        "language": (dg_lang or "en").strip() or "en",
        "smart_format": "true",
        "punctuate": "true",
    }
    headers = {
        "Authorization": f"Token {dg_key}",
        "Content-Type": "audio/wav",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                "https://api.deepgram.com/v1/listen",
                params=params,
                headers=headers,
                content=audio_bytes,
            )
    except (httpx.TimeoutException, httpx.NetworkError, httpx.TransportError, OSError) as exc:
        raise VoiceCheckNetworkError(f"Deepgram request timed out or failed: {type(exc).__name__}") from exc

    if resp.status_code >= 500 or resp.status_code == 429:
        raise VoiceCheckNetworkError(f"Deepgram upstream error status {resp.status_code}")
    if resp.status_code >= 400:
        raise VoiceCheckNetworkError(f"Deepgram rejected request status {resp.status_code}")

    data = resp.json() or {}
    channels = (data.get("results") or {}).get("channels") or []
    if not channels:
        return ""
    alts = (channels[0] or {}).get("alternatives") or []
    if not alts:
        return ""
    return str((alts[0] or {}).get("transcript") or "").strip()


async def verify_and_enroll_voice_sample(
    *,
    db: Any,
    tenant_id: str,
    username: str,
    audio_bytes: bytes,
    student_name: str,
    session_id: str = "",
    spoken_transcript: str = "",
    is_mobile: bool = False,
    stt_source: str = "",
    require_enrolled: bool = False,
    get_settings_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    transcribe_fn: Optional[Callable[..., Any]] = None,
    enroll_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Validate audio payload, verify required spoken phrase (Deepgram or live transcript), and enroll voiceprint."""
    if not audio_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Audio sample is empty.")
    if len(audio_bytes) > 10 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Audio sample exceeds 10 MB limit.",
        )

    if get_settings_fn is None:
        from app.services.platform_settings import get_effective_settings as get_settings_fn
    if transcribe_fn is None:
        transcribe_fn = transcribe_voice_check_with_deepgram
    if enroll_fn is None:
        from app.services.speaker_monitor_service import enroll_student_voice as enroll_fn

    eff = await asyncio.to_thread(get_settings_fn)
    stt_provider = str(eff.get("stt_provider") or "deepgram").strip().lower()
    dg_key = str(eff.get("deepgram_api_key") or "").strip()

    verified_transcript = (spoken_transcript or "").strip()
    if stt_provider == "deepgram" and dg_key:
        dg_model = str(eff.get("deepgram_model") or "nova-3").strip()
        dg_lang = str(eff.get("deepgram_language") or "en").strip() or "en"
        try:
            dg_transcript = await transcribe_fn(
                audio_bytes,
                dg_key=dg_key,
                dg_model=dg_model,
                dg_lang=dg_lang,
                timeout_sec=8.0,
            )
        except VoiceCheckNetworkError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Internet connection is too slow or unavailable for speech verification. Please check your connection and try again.",
            ) from exc

        if not dg_transcript:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="No clear speech detected in your microphone recording. Please read the sentence clearly and try again.",
            )
        verified_transcript = dg_transcript
        check = verify_voice_check_transcript(dg_transcript, student_name, is_mobile=bool(is_mobile))
        if not check.get("verified"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{check['detail']} (Heard: \"{dg_transcript}\")",
            )
    else:
        if not verified_transcript:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Speech verification transcript is missing. Please check your microphone and internet connection.",
            )
        check = verify_voice_check_transcript(verified_transcript, student_name, is_mobile=bool(is_mobile))
        if not check.get("verified"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{check['detail']} (Heard: \"{verified_transcript}\")",
            )

    res = await asyncio.to_thread(
        enroll_fn,
        db,
        tenant_id,
        username,
        audio_bytes,
        session_id=session_id.strip() or None,
    )
    if require_enrolled and not res.get("enrolled"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=res.get("reason")
            or "Voice sample was too short or unclear to build a voiceprint. Please read the sentence clearly and try again.",
        )

    return {
        "success": True,
        "verified": True,
        "transcript": verified_transcript,
        "verification_mode": check.get("mode", "strict_web"),
        "stt_source": stt_source or ("deepgram" if dg_key else "web_speech"),
        **res,
    }
