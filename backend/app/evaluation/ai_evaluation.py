"""Orchestration layer for single, batch-chunked, and summary AI evaluation plus proctoring analysis."""
from __future__ import annotations

import asyncio
import logging
import os
import weakref
from typing import Any, Dict, List, Optional, Tuple

from app.evaluation import ai_client
from app.evaluation.ai_client import LLMProviderError
from app.evaluation.gibberish_detector import get_gibberish_reason, is_gibberish
from app.evaluation.prompts import (
    build_intro_prompt,
    build_summary_prompt,
    build_technical_batch_prompt,
    build_technical_single_prompt,
)
from app.evaluation.scoring_engine import (
    BATCH_TOOL_WITH_SUMMARY,
    SCORING_ENGINE_VERSION,
    SUMMARY_TOOL,
    TECHNICAL_BATCH_TOOL,
    TECHNICAL_SINGLE_TOOL,
    build_fallback_summary,
    check_evaluation_consistency,
    clamp_score,
    compute_average_score,
    derive_reference_answer,
    derive_technical_performance_grade,
    render_overall_summary,
    rubric_drift_warning,
    validate_math,
)

logger = logging.getLogger("interview_new.ai_evaluation")

CHUNK_SIZE = 9
MAX_CONCURRENT_LLM_CALLS = max(1, int(os.getenv("EVAL_MAX_CONCURRENT_LLM_CALLS", "3")))
CHUNK_MAX_TOKENS = int(os.getenv("EVAL_CHUNK_MAX_TOKENS", "12000"))
SINGLE_MAX_TOKENS = int(os.getenv("EVAL_SINGLE_MAX_TOKENS", "3500"))
SUMMARY_MAX_TOKENS = int(os.getenv("EVAL_SUMMARY_MAX_TOKENS", "800"))
FEEDBACK_MAX_CHARS = 600

CORRECTION_MAX_DRIFT = 0.25
CORRECTION_MIN_ABS_CHARS = 15
CORRECTION_MIN_ABS_WORDS = 3

_LOOP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _get_llm_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _LOOP_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_LLM_CALLS)
        _LOOP_SEMAPHORES[loop] = sem
    return sem


_INTRO_SYSTEM = "You are an expert interview coach evaluating a candidate's self-introduction."
_TECH_SYSTEM = (
    "You are an expert technical interviewer grading a candidate's answers "
    "objectively and consistently against a fixed rubric."
)
_SUMMARY_SYSTEM = (
    "You are an expert technical interviewer writing a holistic summary of a "
    "candidate's TECHNICAL performance only."
)

_SUMMARY_UNAVAILABLE = "Technical summary unavailable for this session."
_SUMMARY_INCOMPLETE = (
    "Technical summary unavailable: too many answers failed automatic evaluation "
    "this session. Manual review required."
)


class _ChunkEvaluationError(Exception):
    """Chunk call failed and triggers per-question fallback."""


INTRO_CATEGORY_MARKERS = {"introduction", "intro", "self-introduction", "self introduction"}
INTRO_TEXT_MARKERS = (
    "introduce yourself",
    "tell me about yourself",
    "describe yourself",
    "walk me through your background",
)


def is_intro_question(question_text: str, category: str = "") -> bool:
    if category and category.strip().lower() in INTRO_CATEGORY_MARKERS:
        return True
    text = (question_text or "").strip().lower()
    return any(marker in text for marker in INTRO_TEXT_MARKERS)


def _correction_is_safe(original: str, corrected: Any) -> bool:
    if not isinstance(corrected, str):
        return False
    original = (original or "").strip()
    corrected = corrected.strip()
    if not corrected or not original:
        return False
    if corrected == original:
        return True

    char_diff = abs(len(corrected) - len(original))
    if char_diff > CORRECTION_MIN_ABS_CHARS and char_diff / len(original) > CORRECTION_MAX_DRIFT:
        return False

    o_words, c_words = len(original.split()), len(corrected.split())
    word_diff = abs(c_words - o_words)
    if word_diff > CORRECTION_MIN_ABS_WORDS and word_diff / max(o_words, 1) > CORRECTION_MAX_DRIFT:
        return False
    return True


def _safe_fallback(
    answer: str,
    error_msg: str,
    extra_reasons: Optional[List[str]] = None,
) -> dict:
    reasons = list(extra_reasons or [])
    reasons.append(f"Automatic evaluation failed: {str(error_msg)[:120]}")
    return {
        "score": 0.0,
        "correctness": 0,
        "completeness": 0,
        "clarity": 0,
        "feedback": "Automatic evaluation failed for this answer. Please have it reviewed manually.",
        "topic": None,
        "answer_original": answer,
        "answer_corrected": None,
        "terms_corrected": False,
        "evidence": {"expected_key_points": [], "key_point_coverage": [], "contradictions": []},
        "expected_key_points": [],
        "ai_used": False,
        "needs_human_review": True,
        "review_reasons": reasons,
        "scoring_engine_version": SCORING_ENGINE_VERSION,
    }


def _gibberish_kill_switch(answer: str) -> Optional[dict]:
    if not is_gibberish(answer):
        return None
    _, reason = get_gibberish_reason(answer)
    return {
        "score": 0.0,
        "correctness": 0,
        "completeness": 0,
        "clarity": 0,
        "feedback": f"This answer does not appear to be a valid response ({reason}). No marks awarded.",
        "topic": None,
        "answer_original": answer,
        "answer_corrected": None,
        "terms_corrected": False,
        "evidence": {"expected_key_points": [], "key_point_coverage": [], "contradictions": []},
        "expected_key_points": [],
        "ai_used": True,
        "needs_human_review": False,
        "review_reasons": [],
        "scoring_engine_version": SCORING_ENGINE_VERSION,
    }


def _split_gibberish(items: List[dict]) -> Tuple[List[dict], Dict[str, dict]]:
    clean, gibberish = [], {}
    for item in items:
        kill = _gibberish_kill_switch(item["answer"])
        if kill:
            gibberish[str(item["id"])] = kill
        else:
            clean.append(item)
    return clean, gibberish


def _missing_points_from_coverage(raw: dict) -> List[str]:
    pts = []
    for c in (raw.get("key_point_coverage") or []):
        if isinstance(c, dict) and c.get("status") in ("missing", "partial"):
            p = str(c.get("point") or "").strip()
            if p:
                pts.append(p)
    return pts


def _ensure_missing_points_in_feedback(feedback: str, raw: dict) -> str:
    fb = feedback.lower()
    if any(
        k in fb
        for k in ("missing", "not mention", "did not cover", "left out", "could add", "should add", "could include")
    ):
        return feedback
    missing = _missing_points_from_coverage(raw)[:2]
    if not missing:
        return feedback
    return f"{feedback} Missing points: {', '.join(missing)}."


def _finalize_evaluation(
    raw: dict,
    existing_key_points: Optional[List[str]],
    original_answer: Optional[str] = None,
) -> dict:
    missing_fields = [k for k in ("correctness", "completeness", "clarity") if raw.get(k) is None]
    correctness = clamp_score(raw.get("correctness"))
    completeness = clamp_score(raw.get("completeness"))
    clarity = clamp_score(raw.get("clarity"))

    coverage = raw.get("key_point_coverage") or []
    verified_points = sum(
        1
        for c in coverage
        if isinstance(c, dict) and c.get("status") == "covered" and len(str(c.get("evidence_quote", "")).strip()) > 5
    )
    if len([c for c in coverage if isinstance(c, dict) and c.get("status") == "covered"]) > verified_points:
        completeness = max(0, completeness - 1)

    feedback = str(raw.get("feedback") or "").strip()[:FEEDBACK_MAX_CHARS] or "Evaluation completed."
    feedback = _ensure_missing_points_in_feedback(feedback, raw)

    review_reasons: List[str] = []
    if missing_fields:
        review_reasons.append(f"Model response missing score fields {missing_fields}; scores defaulted to 0.")
    math_reason = validate_math(raw)
    if math_reason:
        review_reasons.append(math_reason)
    review_reasons.extend(check_evaluation_consistency(raw))
    drift = rubric_drift_warning(raw.get("expected_key_points"), existing_key_points)
    if drift:
        review_reasons.append(drift)

    answer_corrected: Optional[str] = None
    if original_answer is not None:
        candidate = raw.get("corrected_answer")
        if isinstance(candidate, str) and candidate.strip():
            if _correction_is_safe(original_answer, candidate):
                answer_corrected = candidate.strip()
            else:
                review_reasons.append(
                    "corrected_answer rejected (looks rewritten rather than term-corrected); original shown."
                )

    result = {
        "score": compute_average_score(correctness, completeness, clarity),
        "correctness": correctness,
        "completeness": completeness,
        "clarity": clarity,
        "feedback": feedback,
        "topic": (str(raw.get("topic")).strip() if raw.get("topic") else None),
        "evidence": {
            "expected_key_points": raw.get("expected_key_points") or [],
            "key_point_coverage": coverage,
            "contradictions": raw.get("contradictions") or [],
        },
        "expected_key_points": raw.get("expected_key_points") or [],
        "ai_used": True,
        "needs_human_review": bool(review_reasons),
        "review_reasons": review_reasons,
        "scoring_engine_version": SCORING_ENGINE_VERSION,
    }
    if original_answer is not None:
        result["answer_original"] = original_answer
        result["answer_corrected"] = answer_corrected
        result["terms_corrected"] = bool(answer_corrected and answer_corrected != original_answer.strip())
    return result


async def _evaluate_intro(question_text: str, answer: str) -> dict:
    prompt = build_intro_prompt(question_text, answer)
    try:
        raw_text = await ai_client.call_plain_text(
            system=_INTRO_SYSTEM,
            user_prompt=prompt,
            max_tokens=2000,
        )
    except LLMProviderError as exc:
        logger.error("[intro] all providers failed: %s", exc)
        return _safe_fallback(answer, str(exc))

    parsed = ai_client.extract_json(raw_text)
    if not parsed or not all(parsed.get(k) is not None for k in ("correctness", "completeness", "clarity")):
        return _safe_fallback(answer, "intro response missing required score fields")

    correctness = clamp_score(parsed.get("correctness"))
    completeness = clamp_score(parsed.get("completeness"))
    clarity = clamp_score(parsed.get("clarity"))
    return {
        "score": compute_average_score(correctness, completeness, clarity),
        "correctness": correctness,
        "completeness": completeness,
        "clarity": clarity,
        "feedback": str(parsed.get("feedback") or "").strip()[:FEEDBACK_MAX_CHARS] or "Introduction evaluated.",
        "topic": "Self-Introduction",
        "answer_original": answer,
        "answer_corrected": None,
        "terms_corrected": False,
        "evidence": {"expected_key_points": [], "key_point_coverage": [], "contradictions": []},
        "expected_key_points": [],
        "ai_used": True,
        "needs_human_review": False,
        "review_reasons": [],
        "scoring_engine_version": SCORING_ENGINE_VERSION,
    }


async def _evaluate_technical_single(
    question_text: str,
    answer: str,
    category: str,
    reference_answer: Optional[str],
    question_data: Optional[dict],
    existing_key_points: Optional[List[str]],
    image_b64: Optional[str] = None,
) -> dict:
    resolved_reference = derive_reference_answer(reference_answer, question_data)
    prompt = build_technical_single_prompt(
        question_text,
        answer,
        category,
        resolved_reference,
        existing_key_points,
        has_image=bool(image_b64),
    )
    image_b64_list = [image_b64] if image_b64 else None
    try:
        raw = await ai_client.call_with_tool(
            system=_TECH_SYSTEM,
            user_prompt=prompt,
            tool=TECHNICAL_SINGLE_TOOL,
            max_tokens=SINGLE_MAX_TOKENS,
            image_b64_list=image_b64_list,
        )
        return _finalize_evaluation(raw, existing_key_points, answer)
    except LLMProviderError as exc:
        logger.error("[single] all providers failed: %s", exc)
        return _safe_fallback(answer, str(exc))


async def evaluate_single_answer(
    question_text: str,
    answer: str,
    category: str = "General",
    reference_answer: Optional[str] = None,
    question_data: Optional[dict] = None,
    existing_key_points: Optional[List[str]] = None,
    image_b64: Optional[str] = None,
) -> dict:
    kill = _gibberish_kill_switch(answer)
    if kill:
        return kill
    if is_intro_question(question_text, category):
        return await _evaluate_intro(question_text, answer)
    return await _evaluate_technical_single(
        question_text,
        answer,
        category,
        reference_answer,
        question_data,
        existing_key_points,
        image_b64=image_b64,
    )


def _item_score(q: dict) -> Optional[float]:
    v = q.get("score", q.get("average_score"))
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _render_session_summary(fields: Any, items: List[dict]) -> Optional[str]:
    if not isinstance(fields, dict):
        return None
    scored_items = [q for q in items if q.get("ai_used")]
    scores = [s for s in (_item_score(q) for q in scored_items) if s is not None]
    if not scores:
        return None
    avg = sum(scores) / len(scores)
    llm_grade = str(fields.get("final_technical_performance") or "").strip()
    band_grade = derive_technical_performance_grade(avg)
    if llm_grade and llm_grade != band_grade:
        logger.debug("[summary] LLM grade %r != band %r (avg %.2f); using band", llm_grade, band_grade, avg)
    return render_overall_summary(fields, avg)


def _to_summary_items(entries: List[dict]) -> List[dict]:
    items = []
    for q in entries:
        scores = q.get("scores") if isinstance(q.get("scores"), dict) else q
        items.append(
            {
                "id": q.get("id"),
                "topic": q.get("topic") or q.get("category") or "General",
                "correctness": scores.get("correctness"),
                "completeness": scores.get("completeness"),
                "clarity": scores.get("clarity"),
                "feedback": q.get("feedback") or "",
                "ai_used": bool(q.get("ai_used")),
                "skipped": bool(q.get("skipped", False)),
            }
        )
    return items


async def generate_technical_summary(entries: List[dict]) -> str:
    items = _to_summary_items(entries)
    scored = [it for it in items if it["ai_used"]]
    failed = [it for it in items if not it["ai_used"] and not it["skipped"]]
    if not scored or len(failed) > len(scored):
        return _SUMMARY_INCOMPLETE

    prompt = build_summary_prompt(scored)
    try:
        fields = await ai_client.call_with_tool(
            system=_SUMMARY_SYSTEM,
            user_prompt=prompt,
            tool=SUMMARY_TOOL,
            max_tokens=SUMMARY_MAX_TOKENS,
        )
        summary = _render_session_summary(fields, items)
        if summary:
            return summary
    except Exception as exc:
        logger.warning("[summary] AI summary failed (%s); using deterministic fallback", type(exc).__name__)
    return build_fallback_summary(scored) or _SUMMARY_UNAVAILABLE


async def _evaluate_chunk(chunk: List[dict]) -> Tuple[Dict[str, dict], List[dict]]:
    image_b64_list = [item["image_b64"] for item in chunk if item.get("image_b64")]
    image_questions = [str(item["id"]) for item in chunk if item.get("image_b64")]
    prompt = build_technical_batch_prompt(
        chunk,
        include_summary=False,
        has_images=bool(image_b64_list),
        image_questions=image_questions,
    )
    result = await ai_client.call_with_tool(
        system=_TECH_SYSTEM,
        user_prompt=prompt,
        tool=TECHNICAL_BATCH_TOOL,
        max_tokens=CHUNK_MAX_TOKENS,
        image_b64_list=image_b64_list or None,
    )
    evaluations = result.get("evaluations")
    if not isinstance(evaluations, list) or not evaluations:
        raise _ChunkEvaluationError("batch response missing non-empty 'evaluations' array")

    item_by_id = {str(item["id"]): item for item in chunk}
    scored: Dict[str, dict] = {}
    for ev in evaluations:
        if not isinstance(ev, dict):
            continue
        qid = str(ev.get("id"))
        if qid not in item_by_id or qid in scored:
            continue
        item = item_by_id[qid]
        scored[qid] = _finalize_evaluation(ev, item.get("existing_key_points"), item["answer"])

    missing = [item for item in chunk if str(item["id"]) not in scored]
    return scored, missing


async def _evaluate_chunk_with_summary(
    chunk: List[dict],
) -> Tuple[Dict[str, dict], List[dict], Optional[dict]]:
    image_b64_list = [item["image_b64"] for item in chunk if item.get("image_b64")]
    image_questions = [str(item["id"]) for item in chunk if item.get("image_b64")]
    prompt = build_technical_batch_prompt(
        chunk,
        include_summary=True,
        has_images=bool(image_b64_list),
        image_questions=image_questions,
    )
    result = await ai_client.call_with_tool(
        system=_TECH_SYSTEM,
        user_prompt=prompt,
        tool=BATCH_TOOL_WITH_SUMMARY,
        max_tokens=CHUNK_MAX_TOKENS,
        image_b64_list=image_b64_list or None,
    )
    evaluations = result.get("evaluations")
    if not isinstance(evaluations, list) or not evaluations:
        raise _ChunkEvaluationError("batch+summary response missing 'evaluations' array")

    item_by_id = {str(item["id"]): item for item in chunk}
    scored: Dict[str, dict] = {}
    for ev in evaluations:
        if not isinstance(ev, dict):
            continue
        qid = str(ev.get("id"))
        if qid not in item_by_id or qid in scored:
            continue
        item = item_by_id[qid]
        scored[qid] = _finalize_evaluation(ev, item.get("existing_key_points"), item["answer"])

    missing = [item for item in chunk if str(item["id"]) not in scored]
    summary_fields = result.get("overall_summary")
    return scored, missing, (summary_fields if isinstance(summary_fields, dict) else None)


async def _fanout_single(item: dict) -> dict:
    async with _get_llm_semaphore():
        return await evaluate_single_answer(
            item["question_text"],
            item["answer"],
            item.get("category", "General"),
            reference_answer=item.get("reference_answer"),
            question_data=item.get("question_data"),
            existing_key_points=item.get("existing_key_points"),
            image_b64=item.get("image_b64"),
        )


async def _fanout_to_singles(items: List[dict]) -> Dict[str, dict]:
    results = await asyncio.gather(*[_fanout_single(i) for i in items], return_exceptions=True)
    out: Dict[str, dict] = {}
    for item, res in zip(items, results):
        qid = str(item["id"])
        if isinstance(res, BaseException):
            out[qid] = _safe_fallback(item["answer"], f"single evaluation crashed: {res}")
        else:
            out[qid] = res
    return out


async def _run_chunk(chunk: List[dict]) -> Dict[str, dict]:
    async with _get_llm_semaphore():
        try:
            scored, missing = await _evaluate_chunk(chunk)
        except LLMProviderError as exc:
            logger.warning("[chunk] all providers failed (%s); skipping single-question retry", exc)
            return {str(item["id"]): _safe_fallback(item["answer"], str(exc)) for item in chunk}
        except Exception as exc:
            logger.warning("[chunk] failed (%s); fanning out to singles", type(exc).__name__)
            scored, missing = {}, list(chunk)
    if missing:
        scored.update(await _fanout_to_singles(missing))
    return scored


def _enrich(batch: List[dict]) -> List[dict]:
    return [{**item, "reference_answer": derive_reference_answer(item.get("reference_answer"), item.get("question_data"))} for item in batch]


def _backfill_missing(enriched: List[dict], results: Dict[str, dict]) -> Dict[str, dict]:
    for item in enriched:
        qid = str(item["id"])
        if qid not in results:
            results[qid] = _safe_fallback(item["answer"], "question lost during chunked evaluation")
    return results


async def evaluate_batch_answers(batch: List[dict]) -> Dict[str, dict]:
    if not batch:
        return {}
    enriched = _enrich(batch)
    clean, results = _split_gibberish(enriched)
    if clean:
        chunks = [clean[i : i + CHUNK_SIZE] for i in range(0, len(clean), CHUNK_SIZE)]
        chunk_results = await asyncio.gather(*[_run_chunk(c) for c in chunks], return_exceptions=True)
        for cr in chunk_results:
            if not isinstance(cr, BaseException):
                results.update(cr)
    return _backfill_missing(enriched, results)


async def evaluate_batch_with_summary(batch: List[dict]) -> dict:
    if not batch:
        return {"results": {}, "summary": None}

    enriched = _enrich(batch)
    clean, results = _split_gibberish(enriched)
    summary_fields: Optional[dict] = None

    if clean and len(clean) <= CHUNK_SIZE:
        async with _get_llm_semaphore():
            try:
                scored, missing, summary_fields = await _evaluate_chunk_with_summary(clean)
            except LLMProviderError as exc:
                logger.warning("[batch+summary] all providers failed (%s); skipping single-question retry", exc)
                scored = {str(item["id"]): _safe_fallback(item["answer"], str(exc)) for item in clean}
                missing = []
            except Exception as exc:
                logger.warning("[batch+summary] failed (%s); fanning out to singles", type(exc).__name__)
                scored, missing = {}, list(clean)
        if missing:
            scored.update(await _fanout_to_singles(missing))
        results.update(scored)
    elif clean:
        chunks = [clean[i : i + CHUNK_SIZE] for i in range(0, len(clean), CHUNK_SIZE)]
        chunk_results = await asyncio.gather(*[_run_chunk(c) for c in chunks], return_exceptions=True)
        for cr in chunk_results:
            if not isinstance(cr, BaseException):
                results.update(cr)

    results = _backfill_missing(enriched, results)

    summary = _render_session_summary(summary_fields, list(results.values()))
    if summary is None:
        summary = await generate_technical_summary([{**r, "id": qid} for qid, r in results.items()])
    return {"results": results, "summary": summary}


PENALTY_WEIGHTS = {
    "tab_switch": 3,
    "fullscreen_exit": 4,
    "devtools_attempt": 5,
    "escape_key_exit": 3,
    "multiple_faces_detected": 5,
    "multiple_speakers_detected": 4,
    "voice_mismatch": 5,
    "split_screen_detected": 4,
    "app_switcher_detected": 4,
    "face_mismatch": 5,
    "no_face_detected": 2,
    "looking_away": 2,
    "screenshot_attempt": 4,
    "multiple_screens_detected": 5,
}
PER_TYPE_PENALTY_CAPS = {
    "tab_switch": 12,
    "fullscreen_exit": 12,
    "devtools_attempt": 10,
    "escape_key_exit": 9,
    "multiple_faces_detected": 15,
    "multiple_speakers_detected": 12,
    "voice_mismatch": 15,
    "split_screen_detected": 12,
    "app_switcher_detected": 12,
    "face_mismatch": 15,
    "no_face_detected": 8,
    "looking_away": 8,
    "screenshot_attempt": 12,
    "multiple_screens_detected": 15,
}
MAX_PENALTY_PERCENTAGE = 40
DEBOUNCE_SECONDS = 3.0


def _event_timestamp(event: dict) -> Optional[float]:
    for key in ("timestamp", "ts", "t", "time"):
        v = event.get(key)
        if isinstance(v, (int, float)):
            return v / 1000.0 if v > 1e12 else float(v)
        if isinstance(v, str):
            try:
                f = float(v)
                return f / 1000.0 if f > 1e12 else f
            except ValueError:
                try:
                    from datetime import datetime
                    return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    continue
    return None


def compute_behavior_analysis(events: Optional[list]) -> dict:
    """Debounced, capped proctoring penalty calculation from session logs."""
    clean = [
        {**e, "type": e.get("type") or e.get("event")}
        for e in (events or [])
        if isinstance(e, dict) and isinstance(e.get("type") or e.get("event"), str) and (e.get("type") or e.get("event"))
    ]
    clean.sort(key=lambda e: (_event_timestamp(e) is None, _event_timestamp(e) or 0.0))

    counts: Dict[str, int] = {}
    debounced: Dict[str, int] = {}
    last_counted_at: Dict[str, float] = {}
    for e in clean:
        etype = e["type"]
        counts[etype] = counts.get(etype, 0) + 1
        ts = _event_timestamp(e)
        if ts is None:
            debounced[etype] = debounced.get(etype, 0) + 1
            continue
        last = last_counted_at.get(etype)
        if last is None or (ts - last) >= DEBOUNCE_SECONDS:
            debounced[etype] = debounced.get(etype, 0) + 1
            last_counted_at[etype] = ts

    penalty = 0
    for etype, count in debounced.items():
        per_type = min(
            PENALTY_WEIGHTS.get(etype, 0) * count,
            PER_TYPE_PENALTY_CAPS.get(etype, MAX_PENALTY_PERCENTAGE),
        )
        penalty += per_type
    penalty = min(MAX_PENALTY_PERCENTAGE, penalty)

    total_critical = sum(cnt for et, cnt in counts.items() if et in PENALTY_WEIGHTS)
    return {
        "classification": "Malpractices" if total_critical >= 2 else "fair",
        "events_count": sum(counts.values()),
        "critical_count": total_critical,
        "violations": counts,
        "penalty_percentage": penalty,
        "reasoning": f"Detected {total_critical} critical violation(s); total {sum(counts.values())} event(s).",
    }
