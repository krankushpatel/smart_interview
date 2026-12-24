"""Modular AI evaluation service, attempt preview, re-evaluation, and live proctoring helpers."""
from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import os
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status

from app.config import settings
from app.db import get_db
from app.realtime.admin_ws_manager import admin_ws_manager
from app.realtime.screen_manager import screen_manager
from app.services.media_utils import finalize_recording_file
from app.evaluation import ai_client
from app.evaluation.ai_evaluation import (
    compute_behavior_analysis,
    evaluate_batch_with_summary,
    evaluate_single_answer,
    generate_technical_summary,
    is_intro_question,
)
from app.evaluation.scoring_engine import (
    SCORING_ENGINE_VERSION,
    align_summary_with_final_result,
    clamp_answer_words,
    clean_summary_text,
    is_empty_answer,
    is_skipped_answer,
)
from app.services.settings_resolver import get_org_exam_settings

logger = logging.getLogger("interview_new.evaluation_service")
EVAL_TOTAL_TIMEOUT_S = int(os.getenv("EVAL_TOTAL_TIMEOUT_S", "420"))
EVAL_HEARTBEAT_STALE_S = max(30, int(os.getenv("EVAL_HEARTBEAT_STALE_S", "90")))


def _round_half_up(x: float) -> int:
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _coerce_qid(value: Any, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _age_seconds(iso_ts: Any) -> float:
    try:
        dt = datetime.fromisoformat(str(iso_ts))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except (ValueError, TypeError):
        return float("inf")


def _load_question_image_b64(image_url: Optional[str]) -> Optional[str]:
    """Safely load an uploaded question image from /uploads/... as a base64 data URL."""
    if not image_url or not str(image_url).startswith("/uploads/"):
        return None
    try:
        rel = str(image_url)[len("/uploads/") :].lstrip("/\\")
        base = settings.uploads_dir.resolve()
        target = (base / rel).resolve()
        if not str(target).startswith(str(base)) or not target.exists() or not target.is_file():
            return None
        mime, _ = mimetypes.guess_type(str(target))
        mime = mime or "image/jpeg"
        b64 = base64.b64encode(target.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception as exc:
        logger.warning("[image] Failed to load question image %s: %s", image_url, exc)
        return None


def _submission_sort_key(doc: Dict[str, Any]) -> Tuple[int, int, int, str]:
    """Preserve exact interview question_order when present; fallback to numeric question_id for legacy records."""
    raw_order = doc.get("question_order")
    try:
        q_order = int(raw_order) if raw_order is not None else 0
    except (TypeError, ValueError):
        q_order = 0
    qid = _coerce_qid(doc.get("question_id") if doc.get("question_id") is not None else doc.get("id"), 0)
    if q_order > 0:
        return (0, q_order, qid, str(doc.get("submitted_at") or ""))
    return (1, 0, qid, str(doc.get("submitted_at") or ""))


def _sort_submissions(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(rows, key=_submission_sort_key)


def _skipped_entry(
    qid: int,
    q_text: str,
    answer: str,
    category: str,
    image_url: Optional[str] = None,
    hide_from_student: bool = False,
    send_text_only: bool = False,
    question_order: Optional[int] = None,
) -> Dict[str, Any]:
    return {
        "id": qid,
        "question_id": qid,
        **({"question_order": question_order} if question_order is not None else {}),
        "question": q_text,
        "question_text": q_text,
        "question_image": image_url,
        "hide_from_student": hide_from_student,
        "send_text_only_to_ai": send_text_only,
        "answer": answer,
        "answer_original": answer,
        "answer_corrected": None,
        "category": category,
        "scores": {"correctness": 0, "completeness": 0, "clarity": 0},
        "average_score": 0.0,
        "score": 0.0,
        "feedback": "Question was skipped or left empty.",
        "topic": None,
        "evidence": None,
        "expected_key_points": [],
        "ai_used": False,
        "skipped": True,
        "needs_human_review": False,
        "review_reasons": [],
        "scoring_engine_version": SCORING_ENGINE_VERSION,
    }


def _to_report_entry(item: Dict[str, Any], res: Dict[str, Any]) -> Dict[str, Any]:
    answer_original = res.get("answer_original", item["answer"])
    answer_corrected = res.get("answer_corrected")
    avg_10 = float(res.get("score", 0.0) or 0.0)
    return {
        "id": item["id"],
        "question_id": item["id"],
        **({"question_order": item["question_order"]} if item.get("question_order") is not None else {}),
        "question": item["question_text"],
        "question_text": item["question_text"],
        "question_image": item.get("question_image"),
        "hide_from_student": item.get("hide_from_student", False),
        "send_text_only_to_ai": item.get("send_text_only_to_ai", False),
        "answer": answer_corrected or answer_original,
        "answer_original": answer_original,
        "answer_corrected": answer_corrected,
        "category": item["category"],
        "scores": {
            "correctness": res.get("correctness", 0),
            "completeness": res.get("completeness", 0),
            "clarity": res.get("clarity", 0),
        },
        "average_score": avg_10,
        "score": round(avg_10 * 10, 1),
        "feedback": res.get("feedback", ""),
        "topic": res.get("topic"),
        "evidence": res.get("evidence"),
        "expected_key_points": res.get("expected_key_points", []),
        "ai_used": bool(res.get("ai_used")),
        "skipped": False,
        "needs_human_review": bool(res.get("needs_human_review")),
        "review_reasons": res.get("review_reasons", []),
        "scoring_engine_version": res.get("scoring_engine_version", SCORING_ENGINE_VERSION),
    }


def _collect_attempt_inputs(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Gather deduplicated answer payloads from db.submissions or existing evaluation in exact interview order."""
    subs = _sort_submissions(
        list(
            db.submissions.find(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"_id": 0},
            )
        )
    )
    existing_eval = db.evaluations.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0},
    )
    answers: List[Dict[str, Any]] = []
    seen = set()

    for idx, s in enumerate(subs):
        qid = _coerce_qid(s.get("question_id", idx + 1), idx + 1)
        if str(qid) in seen:
            continue
        seen.add(str(qid))
        q_order = s.get("question_order")
        answers.append(
            {
                "question_id": qid,
                **({"question_order": int(q_order)} if q_order is not None else {}),
                "question_text": s.get("question_text") or s.get("question") or "",
                "category": s.get("question_category") or s.get("category") or "General",
                "answer": s.get("answer_original") or s.get("answer") or "",
            }
        )

    if not answers and existing_eval and existing_eval.get("questions"):
        for idx, q in enumerate(_sort_submissions(list(existing_eval["questions"]))):
            qid = _coerce_qid(q.get("question_id") or q.get("id") or (idx + 1), idx + 1)
            if str(qid) in seen:
                continue
            seen.add(str(qid))
            q_order = q.get("question_order")
            answers.append(
                {
                    "question_id": qid,
                    **({"question_order": int(q_order)} if q_order is not None else {}),
                    "question_text": q.get("question_text") or q.get("question") or "",
                    "category": q.get("category") or "General",
                    "answer": q.get("answer_original") or q.get("answer") or "",
                }
            )

    sess_col = getattr(db, "exam_sessions", None)
    sess_doc = (
        sess_col.find_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0, "ended_reason": 1, "assigned_questions": 1, "total_questions": 1},
        )
        if sess_col is not None
        else None
    ) or {}
    ended_reason = str(sess_doc.get("ended_reason") or "").strip()
    is_time_limit_cutoff = ended_reason == "time_limit_cutoff"
    assigned = sess_doc.get("assigned_questions") or []
    # Keep empty answers -> 404 when nothing was answered; for non-cutoff exits with >=1 entry, score full assigned set.
    if answers and not is_time_limit_cutoff and assigned:
        for aq_idx, aq in enumerate(assigned):
            if not isinstance(aq, dict):
                continue
            qid = _coerce_qid(aq.get("question_id", aq_idx + 1), aq_idx + 1)
            if str(qid) in seen:
                continue
            seen.add(str(qid))
            q_order = aq.get("question_order") or (aq_idx + 1)
            answers.append(
                {
                    "question_id": qid,
                    "question_order": int(q_order),
                    "question_text": str(aq.get("question_text") or aq.get("question") or ""),
                    "category": str(aq.get("category") or "General"),
                    "answer": "",
                }
            )

    return answers, existing_eval


def _derive_decision_and_grade(
    adjusted_score: int,
    ai_scored_count: int,
    failed_count: int,
    pass_threshold: int,
    excellent_threshold: int,
) -> Tuple[str, str]:
    if ai_scored_count == 0 and failed_count > 0:
        return "Needs Review", "Pending"
    if failed_count > ai_scored_count:
        return "Needs Review", "Incomplete"
    if adjusted_score >= excellent_threshold:
        return "Selected", "Excellent"
    if adjusted_score >= pass_threshold:
        return "Selected", "Good"
    if adjusted_score >= 40:
        return "Rejected", "Fair"
    return "Rejected", "Poor"


async def _evaluate_session_core(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    answers: List[Dict[str, Any]],
    existing_eval: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    stored: Dict[str, Any] = (existing_eval or {}).get("question_results") or {}
    results_map: Dict[int, Dict[str, Any]] = {}
    intro_items: List[Dict[str, Any]] = []
    technical_batch: List[Dict[str, Any]] = []
    intro_ids = set()

    for idx, ans in enumerate(answers):
        qid = _coerce_qid(ans.get("question_id", idx + 1), idx + 1)
        q_order = ans.get("question_order")
        q_text = str(ans.get("question_text") or "")
        answer = clamp_answer_words(str(ans.get("answer") or ""))
        category = str(ans.get("category") or "General")

        q_doc = await asyncio.to_thread(
            db.questions.find_one,
            {"tenant_id": tenant_id, "question_id": qid},
            {
                "_id": 0,
                "question": 1,
                "image_url": 1,
                "send_text_only_to_ai": 1,
                "hide_from_student": 1,
                "keywords": 1,
                "reference_answer": 1,
            },
        )
        if q_doc and q_doc.get("question") and (not q_text or q_text == "[Image Question]"):
            q_text = str(q_doc["question"])

        image_url = (q_doc or {}).get("image_url")
        send_text_only = bool((q_doc or {}).get("send_text_only_to_ai", False))
        hide_from_student = bool((q_doc or {}).get("hide_from_student", False))

        if is_empty_answer(answer) or is_skipped_answer(answer):
            results_map[qid] = _skipped_entry(
                qid,
                q_text,
                answer,
                category,
                image_url=image_url,
                hide_from_student=hide_from_student,
                send_text_only=send_text_only,
                question_order=q_order,
            )
            continue

        prior = stored.get(str(qid))
        if (
            prior
            and prior.get("ai_used")
            and prior.get("scoring_engine_version") == SCORING_ENGINE_VERSION
        ):
            results_map[qid] = {
                **prior,
                "id": qid,
                "question_id": qid,
                **({"question_order": q_order} if q_order is not None else {}),
                "question": q_text,
                "question_text": q_text,
                "question_image": image_url,
                "hide_from_student": hide_from_student,
                "send_text_only_to_ai": send_text_only,
            }
            continue

        image_b64 = None if send_text_only else _load_question_image_b64(image_url)
        item = {
            "id": qid,
            "question_order": q_order,
            "question_text": q_text,
            "answer": answer,
            "category": category,
            "question_image": image_url,
            "image_b64": image_b64,
            "hide_from_student": hide_from_student,
            "send_text_only_to_ai": send_text_only,
            "reference_answer": (q_doc or {}).get("reference_answer"),
            "question_data": {"keywords": (q_doc or {}).get("keywords") or []} if q_doc else None,
            "existing_key_points": (prior or {}).get("expected_key_points"),
        }

        if is_intro_question(q_text, category):
            intro_items.append(item)
            intro_ids.add(qid)
        else:
            technical_batch.append(item)

    for item in intro_items:
        res = await evaluate_single_answer(
            item["question_text"],
            item["answer"],
            item["category"],
            reference_answer=item.get("reference_answer"),
            question_data=item.get("question_data"),
            image_b64=item.get("image_b64"),
        )
        results_map[item["id"]] = _to_report_entry(item, res)

    ai_summary: Optional[str] = None
    if technical_batch:
        combined = await evaluate_batch_with_summary(technical_batch)
        for item in technical_batch:
            res = combined["results"].get(str(item["id"])) or {
                "score": 0.0,
                "correctness": 0,
                "completeness": 0,
                "clarity": 0,
                "feedback": "Evaluation missing for this question.",
                "topic": None,
                "ai_used": False,
                "answer_original": item["answer"],
                "answer_corrected": None,
                "needs_human_review": True,
                "review_reasons": ["Result missing after batch evaluation."],
                "scoring_engine_version": SCORING_ENGINE_VERSION,
            }
            results_map[item["id"]] = _to_report_entry(item, res)
        ai_summary = combined.get("summary")

    question_results: List[Dict[str, Any]] = []
    for idx, ans in enumerate(answers):
        qid = _coerce_qid(ans.get("question_id", idx + 1), idx + 1)
        entry = results_map.get(qid)
        if entry:
            question_results.append(entry)

    proctor_logs = await asyncio.to_thread(
        lambda: list(
            db.proctoring_logs.find(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"_id": 0},
            )
        )
    )
    behavior = compute_behavior_analysis(proctor_logs)

    sess_col = getattr(db, "exam_sessions", None)
    sess_meta = (
        await asyncio.to_thread(
            sess_col.find_one,
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0, "ended_reason": 1, "total_questions": 1},
        )
        if sess_col is not None
        else None
    ) or {}
    ended_reason = str(sess_meta.get("ended_reason") or "").strip()
    is_time_limit_cutoff = ended_reason == "time_limit_cutoff"
    try:
        declared_total = int(sess_meta.get("total_questions") or 0) if not is_time_limit_cutoff else 0
    except (TypeError, ValueError):
        declared_total = 0

    scored = [q for q in question_results if q.get("ai_used") or q.get("skipped")]
    ai_scored_count = sum(1 for q in question_results if q.get("ai_used"))
    failed = [q for q in question_results if not q.get("ai_used") and not q.get("skipped")]

    total = sum(float(q.get("average_score", 0.0)) for q in scored)
    denom = len(scored) if is_time_limit_cutoff else max(len(scored), declared_total)
    raw_score = _round_half_up((total / denom) * 10) if scored and denom > 0 else 0
    penalty = behavior["penalty_percentage"]
    adjusted_score = max(0, _round_half_up(raw_score - penalty))

    org_settings = await asyncio.to_thread(get_org_exam_settings, db, tenant_id)
    pass_threshold = int(org_settings.get("pass_score_threshold", 55))
    excellent_threshold = max(pass_threshold + 1, int(org_settings.get("excellent_score_threshold", 70)))

    decision, grade = _derive_decision_and_grade(
        adjusted_score, ai_scored_count, len(failed), pass_threshold, excellent_threshold
    )

    if ai_scored_count == 0 and failed:
        ai_summary = (
            "Automatic AI scoring could not run (verify Gemini / OpenRouter API keys in Super Admin Settings). "
            "Candidate answers are saved and flagged for manual review."
        )
    else:
        if ai_summary is None:
            technical_entries = [q for q in question_results if q["id"] not in intro_ids and not q.get("skipped")]
            ai_summary = await generate_technical_summary(technical_entries or question_results)
        if ai_summary:
            ai_summary = align_summary_with_final_result(ai_summary, adjusted_score, grade, decision)

    review_reasons = [r for q in question_results for r in (q.get("review_reasons") or [])][:20]
    if failed:
        review_reasons.insert(
            0,
            f"{len(failed)} answer(s) failed automatic AI evaluation and require manual review.",
        )

    user_doc = await asyncio.to_thread(
        db.users.find_one,
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"_id": 0, "name": 1},
    )
    now = datetime.now(timezone.utc).isoformat()

    return {
        "tenant_id": tenant_id,
        "username": username,
        "student_name": (user_doc or {}).get("name") or username,
        "session_id": session_id,
        "evaluated_at": now,
        "ai_powered": ai_scored_count > 0,
        "questions": question_results,
        "behavior_analysis": behavior,
        "final_result": {
            "raw_score": raw_score,
            "adjusted_score": adjusted_score,
            "decision": decision,
            "grade": grade,
            "pass_threshold": pass_threshold,
            "excellent_threshold": excellent_threshold,
            "scoring_scope": "displayed_only" if is_time_limit_cutoff else "full_assigned",
            "ended_reason": ended_reason or "completed",
            "displayed_questions_count": len(question_results),
            "summary": ai_summary,
        },
        "needs_human_review": bool(review_reasons),
        "review_reasons": review_reasons,
        "failed_question_ids": [q["id"] for q in failed],
        "ai_scored_count": ai_scored_count,
        "failed_count": len(failed),
        "evaluation_incomplete": bool(failed and (ai_scored_count == 0 or len(failed) > ai_scored_count)),
        "scoring_engine_version": SCORING_ENGINE_VERSION,
    }


def _sync_submissions_and_session(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    final: Dict[str, Any],
) -> None:
    """Propagate evaluated scores and feedback to db.submissions and db.exam_sessions."""
    decision = final["final_result"]["decision"]
    adj_score = final["final_result"]["adjusted_score"]
    now = final["evaluated_at"]

    for q in final.get("questions") or []:
        qid = q.get("question_id") or q.get("id")
        db.submissions.update_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id, "question_id": qid},
            {
                "$set": {
                    "score": q.get("score", 0.0),
                    "average_score": q.get("average_score", 0.0),
                    "scores": q.get("scores"),
                    "feedback": q.get("feedback", ""),
                    "topic": q.get("topic"),
                    "answer": q.get("answer"),
                    "answer_original": q.get("answer_original"),
                    "answer_corrected": q.get("answer_corrected"),
                    "decision": decision,
                    "evaluated_at": now,
                }
            },
        )

    db.exam_sessions.update_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {
            "$set": {
                "score": adj_score,
                "decision": decision,
                "evaluation_status": "done",
                "evaluated_at": now,
            }
        },
    )


async def run_session_ai_evaluation(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """Run full AI evaluation for an exam session and guarantee a terminal DB state."""
    query = {"tenant_id": tenant_id, "username": username, "session_id": session_id}
    answers, existing = await asyncio.to_thread(_collect_attempt_inputs, db, tenant_id, username, session_id)

    if not answers:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No submitted answers found for this exam session.",
        )

    if not force and existing:
        if existing.get("status") == "done" and existing.get("done"):
            return existing
        if existing.get("status") == "processing":
            last_hb = existing.get("heartbeat_at") or existing.get("started_at")
            if _age_seconds(last_hb) < EVAL_HEARTBEAT_STALE_S and _age_seconds(existing.get("started_at")) < EVAL_TOTAL_TIMEOUT_S:
                return existing
            logger.warning(
                "[evaluate] Reclaiming stale processing evaluation lock tenant=%s user=%s session=%s",
                tenant_id,
                username,
                session_id,
            )

    ai_client.set_usage_session(session_id, username)
    now_iso = datetime.now(timezone.utc).isoformat()
    start_update: Dict[str, Any] = {
        "tenant_id": tenant_id,
        "username": username,
        "session_id": session_id,
        "status": "processing",
        "done": False,
        "started_at": now_iso,
        "heartbeat_at": now_iso,
        "error": None,
    }
    update_ops: Dict[str, Any] = {"$set": start_update}
    if force:
        update_ops["$unset"] = {"question_results": ""}
    await asyncio.to_thread(db.evaluations.update_one, query, update_ops, True)

    async def _heartbeat_loop() -> None:
        interval_s = min(20.0, max(5.0, EVAL_HEARTBEAT_STALE_S / 3.0))
        while True:
            await asyncio.sleep(interval_s)
            try:
                await asyncio.to_thread(
                    db.evaluations.update_one,
                    query,
                    {"$set": {"heartbeat_at": datetime.now(timezone.utc).isoformat()}},
                )
            except Exception:
                pass

    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        final = await asyncio.wait_for(
            _evaluate_session_core(
                db,
                tenant_id,
                username,
                session_id,
                answers,
                None if force else existing,
            ),
            timeout=EVAL_TOTAL_TIMEOUT_S,
        )
        final_doc = {**final, "status": "done", "done": True}
        await asyncio.to_thread(db.evaluations.update_one, query, {"$set": final_doc}, True)
        await asyncio.to_thread(_sync_submissions_and_session, db, tenant_id, username, session_id, final)
        return final_doc
    except asyncio.TimeoutError:
        err = "AI evaluation timed out. Please retry via Admin Re-Evaluate."
        await asyncio.to_thread(
            db.evaluations.update_one,
            query,
            {"$set": {"status": "failed", "done": False, "error": err}},
            True,
        )
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=err)
    except Exception as exc:
        err = str(exc)[:300]
        logger.exception("[evaluate] failed tenant=%s user=%s session=%s", tenant_id, username, session_id)
        await asyncio.to_thread(
            db.evaluations.update_one,
            query,
            {"$set": {"status": "failed", "done": False, "error": err}},
            True,
        )
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"AI evaluation failed: {err}")
    finally:
        hb_task.cancel()
        try:
            await hb_task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        ai_client.log_interview_usage(session_id, note="session evaluation finished")


async def run_session_ai_evaluation_task(tenant_id: str, username: str, session_id: str) -> None:
    """BackgroundTasks entrypoint invoked when a student ends or is terminated from an exam."""
    db = get_db()
    has_subs = await asyncio.to_thread(
        db.submissions.count_documents,
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
    )
    if has_subs == 0:
        return
    try:
        existing_eval = await asyncio.to_thread(
            db.evaluations.find_one,
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0, "done": 1, "questions": 1},
        )
        needs_force = bool(
            existing_eval
            and existing_eval.get("done")
            and len(existing_eval.get("questions") or []) < has_subs
        )
        await run_session_ai_evaluation(db, tenant_id, username, session_id, force=needs_force)
    except Exception as exc:
        logger.warning("[eval-bg] Background evaluation ended with error for %s/%s: %s", username, session_id, exc)


def _is_question_attempted(doc: Dict[str, Any]) -> bool:
    if bool(doc.get("skipped")):
        return False
    if str(doc.get("status") or "").strip().lower() == "skipped":
        return False
    ans = doc.get("answer_original") if doc.get("answer_original") is not None else doc.get("answer")
    ans_str = str(ans or "")
    return not is_empty_answer(ans_str) and not is_skipped_answer(ans_str)


def _is_explicit_skip(doc: Dict[str, Any]) -> bool:
    if str(doc.get("status") or "").strip().lower() == "skipped":
        return True
    ans = doc.get("answer_original") if doc.get("answer_original") is not None else doc.get("answer")
    ans_str = str(ans or "").strip()
    return bool(ans_str) and (is_skipped_answer(ans_str) or is_empty_answer(ans_str))


def summarize_attempt_questions(
    submissions: List[Dict[str, Any]],
    result: Optional[Dict[str, Any]] = None,
    session_doc: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Merge submissions, evaluation results, and assigned questions into canonical counts + overview rows."""
    sess = session_doc or {}
    res = result or {}
    sub_list = list(submissions or [])
    res_qs = list(res.get("questions") or []) if isinstance(res.get("questions"), list) else []
    assigned = list(sess.get("assigned_questions") or []) if isinstance(sess.get("assigned_questions"), list) else []
    ended_reason = str(sess.get("ended_reason") or "").strip()
    is_cutoff = ended_reason == "time_limit_cutoff"

    # Prefer evaluated result.questions when complete/populated, else build from submissions + assigned_questions.
    sub_by_qid: Dict[int, Dict[str, Any]] = {}
    for idx, s in enumerate(sub_list):
        qid = _coerce_qid(s.get("question_id") if s.get("question_id") is not None else s.get("id"), idx + 1)
        if qid not in sub_by_qid:
            sub_by_qid[qid] = s

    overview: List[Dict[str, Any]] = []
    seen_qids = set()

    source_rows = res_qs if len(res_qs) >= len(sub_list) and len(res_qs) > 0 else sub_list
    for idx, q in enumerate(source_rows):
        qid = _coerce_qid(q.get("question_id") if q.get("question_id") is not None else q.get("id"), idx + 1)
        if qid in seen_qids:
            continue
        seen_qids.add(qid)
        sub_fallback = sub_by_qid.get(qid) or {}
        ans = q.get("answer") if q.get("answer") is not None else sub_fallback.get("answer", "")
        ans_orig = q.get("answer_original") if q.get("answer_original") is not None else sub_fallback.get("answer_original", ans)
        attempted = _is_question_attempted({**q, "answer": ans, "answer_original": ans_orig})
        overview.append(
            {
                **sub_fallback,
                **q,
                "id": qid,
                "question_id": qid,
                "question": q.get("question_text") or q.get("question") or sub_fallback.get("question_text") or "",
                "question_text": q.get("question_text") or q.get("question") or sub_fallback.get("question_text") or "",
                "category": q.get("question_category") or q.get("category") or sub_fallback.get("question_category") or "General",
                "answer": ans,
                "answer_original": ans_orig,
                "skipped": not attempted,
            }
        )

    if not is_cutoff and assigned:
        for aq_idx, aq in enumerate(assigned):
            if not isinstance(aq, dict):
                continue
            qid = _coerce_qid(aq.get("question_id", aq_idx + 1), aq_idx + 1)
            if qid in seen_qids:
                continue
            seen_qids.add(qid)
            q_order = aq.get("question_order") or (aq_idx + 1)
            q_text = str(aq.get("question_text") or aq.get("question") or "")
            q_cat = str(aq.get("category") or "General")
            overview.append(
                _skipped_entry(
                    qid,
                    q_text,
                    "",
                    q_cat,
                    question_order=int(q_order),
                )
            )

    overview = _sort_submissions(overview)
    try:
        declared_total = int(sess.get("total_questions") or 0)
    except (TypeError, ValueError):
        declared_total = 0

    total_questions = len(overview) if is_cutoff else max(declared_total, len(assigned), len(overview))
    attempted_count = sum(1 for row in overview if _is_question_attempted(row))
    explicit_skipped_count = sum(1 for row in overview if not _is_question_attempted(row) and _is_explicit_skip(row))
    skipped_count = max(0, total_questions - attempted_count)
    unanswered_count = max(0, skipped_count - explicit_skipped_count)

    return {
        "questions_overview": overview,
        "summary": {
            "total_questions": total_questions,
            "attempted_count": attempted_count,
            "skipped_count": skipped_count,
            "explicit_skipped_count": explicit_skipped_count,
            "unanswered_count": unanswered_count,
        },
    }


def get_attempt_full_details(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
) -> Dict[str, Any]:
    """Return full attempt preview data: AI evaluation, Q&A, recordings, snapshots, and logs."""
    result = db.evaluations.find_one(
        {"tenant_id": tenant_id, "username": username, "session_id": session_id},
        {"_id": 0},
    )
    sess_coll = getattr(db, "exam_sessions", None)
    session_doc = (
        sess_coll.find_one(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0, "voice_embedding": 0},
        )
        if sess_coll is not None
        else None
    ) or {}
    submissions = _sort_submissions(
        list(
            db.submissions.find(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"_id": 0},
            )
        )
    )
    if result and isinstance(result.get("questions"), list):
        result["questions"] = _sort_submissions(list(result["questions"]))
    if result and isinstance(result.get("final_result"), dict) and result["final_result"].get("summary"):
        result["final_result"] = {
            **result["final_result"],
            "summary": clean_summary_text(result["final_result"].get("summary")),
        }
    recordings = list(
        db.exam_recordings.find(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0},
        )
    )
    screen_recordings = list(
        db.screen_recordings.find(
            {"tenant_id": tenant_id, "username": username, "session_id": session_id},
            {"_id": 0},
        )
    )
    primary_cam_rel = str(recordings[0].get("video_file") or "") if recordings else None
    for col_name, rows, fallback_aud in (
        ("exam_recordings", recordings, None),
        ("screen_recordings", screen_recordings, primary_cam_rel),
    ):
        for r in rows:
            rel = str(r.get("video_file") or "")
            if rel and not r.get("seekable_fixed"):
                meta = finalize_recording_file(
                    settings.uploads_dir,
                    rel,
                    reported_duration_sec=int(r.get("duration_sec") or 0),
                    audio_source_rel=fallback_aud,
                )
                r.update(meta)
                db[col_name].update_one(
                    {"tenant_id": tenant_id, "username": username, "session_id": session_id, "video_file": rel},
                    {"$set": meta},
                )
    evidence = sorted(
        list(
            db.proctoring_evidence.find(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"_id": 0},
            )
        ),
        key=lambda d: str(d.get("timestamp") or ""),
    )
    proctor_coll = getattr(db, "proctoring_logs", None)
    proctoring = (
        sorted(
            list(
                proctor_coll.find(
                    {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                    {"_id": 0},
                )
            ),
            key=lambda d: str(d.get("timestamp") or ""),
        )
        if proctor_coll is not None
        else []
    )
    session_logs = sorted(
        list(
            db.session_logs.find(
                {"tenant_id": tenant_id, "username": username, "session_id": session_id},
                {"_id": 0},
            )
        ),
        key=lambda d: str(d.get("timestamp") or ""),
    )

    overview_pack = summarize_attempt_questions(submissions, result, session_doc)
    behavior_analysis = (result or {}).get("behavior_analysis") or compute_behavior_analysis(proctoring)
    session_meta = {
        "session_id": session_id,
        "status": str(session_doc.get("status") or "").strip().lower(),
        "attempt_number": session_doc.get("attempt_number"),
        "total_questions": overview_pack["summary"]["total_questions"],
        "mode": str(session_doc.get("mode") or "web_portal").strip() or "web_portal",
        "termination_reason": str(session_doc.get("termination_reason") or "").strip(),
        "ended_reason": str(session_doc.get("ended_reason") or "").strip(),
        "started_at": session_doc.get("started_at"),
        "ended_at": session_doc.get("ended_at"),
    }

    return {
        "result": result,
        "submissions": submissions,
        "questions_overview": overview_pack["questions_overview"],
        "attempt_summary": overview_pack["summary"],
        "session": session_meta,
        "behavior_analysis": behavior_analysis,
        "recordings": recordings,
        "screen_recordings": screen_recordings,
        "evidence": evidence,
        "proctoring": proctoring,
        "session_logs": session_logs,
    }


async def re_evaluate_attempt(
    db: Any,
    tenant_id: str,
    username: str,
    session_id: str,
) -> Dict[str, Any]:
    """Re-run full AI evaluation against current organization pass/excellent thresholds."""
    return await run_session_ai_evaluation(db, tenant_id, username, session_id, force=True)


def force_terminate_live_exam(db: Any, tenant_id: str, username: str) -> None:
    """Terminate an active live exam session and mark student as terminated."""
    now = datetime.now(timezone.utc).isoformat()
    reason = "Terminated by Admin during live tracking"
    active_rows = list(
        db.live_exams.find({"tenant_id": tenant_id, "username": username, "is_live": True}, {"_id": 0, "session_id": 1})
    )
    res = db.live_exams.update_many(
        {"tenant_id": tenant_id, "username": username, "is_live": True},
        {"$set": {"is_live": False, "status": "terminated", "terminated_at": now, "updated_at": now}},
    )
    for row in active_rows:
        sid = row.get("session_id")
        if sid:
            db.exam_sessions.update_one(
                {"tenant_id": tenant_id, "username": username, "session_id": sid},
                {"$set": {"status": "terminated", "ended_at": now, "termination_reason": reason}},
            )
    db.exam_sessions.update_many(
        {"tenant_id": tenant_id, "username": username, "status": "started"},
        {"$set": {"status": "terminated", "ended_at": now, "termination_reason": reason}},
    )
    db.users.update_one(
        {"tenant_id": tenant_id, "username": username, "role": "student"},
        {"$set": {"is_terminated": True, "termination_reason": reason, "terminated_at": now}},
    )
    screen_manager.clear_user_frames(tenant_id, username)
    if res.matched_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active live exam not found for this student.")
    admin_ws_manager.schedule_broadcast(db, tenant_id)
