"""Versioned BARS scoring contract, tool schemas, deterministic validators, and 4-line summary renderer."""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple

SCORING_ENGINE_VERSION = "v3.2-stt-correction"

_EMPTY_PLACEHOLDERS = {
    "[No answer — timed out]",
    "[No answer - timed out]",
    "[Skipped by student]",
    "[No answer captured]",
    "[No answer]",
    "",
}


def is_empty_answer(text: Optional[str]) -> bool:
    """Return True if an answer string is empty or a timeout/empty placeholder."""
    if text is None:
        return True
    s = str(text).strip()
    return s == "" or s in _EMPTY_PLACEHOLDERS


def is_skipped_answer(answer: Optional[str]) -> bool:
    """Return True if the answer matches a skip placeholder."""
    if not answer:
        return True
    return bool(re.match(r"^\s*\[?\s*skip", str(answer).strip(), re.IGNORECASE))


CORRECTNESS_ANCHORS = {
    "9-10": "All technical claims are accurate; no misconceptions; correctly handles edge cases where relevant.",
    "6-8": "Core claims are correct; at most one minor inaccuracy that doesn't change the overall validity of the answer.",
    "3-5": "Mix of correct and incorrect claims, OR one significant factual/conceptual error.",
    "0-2": "Answer is largely incorrect, contradicts fundamental concepts, or is unrelated to the question.",
}

COMPLETENESS_ANCHORS = {
    "9-10": "Covers essentially all key points a strong answer would include; no important gap.",
    "6-8": "Covers most key points; one moderately important point missing or underdeveloped.",
    "3-5": "Covers only some key points; several important points missing.",
    "0-2": "Barely addresses the question; most expected content is missing.",
}

CLARITY_ANCHORS = {
    "9-10": "Logically structured, easy to follow, precise terminology, no rambling.",
    "6-8": "Understandable with minor structural issues or some imprecise wording.",
    "3-5": "Hard to follow in places; disorganized or vague language.",
    "0-2": "Incoherent, very hard to follow, or so terse it can't be assessed for structure.",
}


def anchors_as_text(anchors: Dict[str, str]) -> str:
    """Render an anchor dictionary as prompt-ready bullet text."""
    return "\n".join(f"  {band}: {desc}" for band, desc in anchors.items())


TECHNICAL_GRADE_BANDS: Tuple[Tuple[str, float], ...] = (
    ("Excellent", 8.0),
    ("Good", 6.5),
    ("Poor", 4.0),
    ("Very Poor", 0.0),
)


def derive_technical_performance_grade(average_score: float) -> str:
    for name, floor in TECHNICAL_GRADE_BANDS:
        if average_score >= floor:
            return name
    return "Very Poor"


def format_grade_bands_for_prompt() -> str:
    """Format grade bands for LLM summary prompts from the single source of truth."""
    out = []
    for i, (name, floor) in enumerate(TECHNICAL_GRADE_BANDS):
        if i == 0:
            out.append(f'"{name}" (average score >= {floor:.1f})')
        elif i == len(TECHNICAL_GRADE_BANDS) - 1:
            out.append(f'"{name}" (average score < {floor:.1f})')
        else:
            top = TECHNICAL_GRADE_BANDS[i - 1][1]
            out.append(f'"{name}" (average score {floor:.1f}-{top - 0.1:.1f})')
    return ", ".join(out)


MAX_ANSWER_WORDS = 1000


def clamp_answer_words(answer: str, max_words: int = MAX_ANSWER_WORDS) -> str:
    """Truncate answers exceeding max_words to prevent token spikes."""
    if not answer or not isinstance(answer, str):
        return ""
    words = answer.split()
    if len(words) <= max_words:
        return answer
    return " ".join(words[:max_words])


def compute_average_score(correctness: float, completeness: float, clarity: float) -> float:
    """Unweighted average of correctness, completeness, and clarity (0-10 scale, 1 decimal)."""
    return round((correctness + completeness + clarity) / 3, 1)


def clamp_score(value: Any) -> int:
    """Coerce a returned sub-score into an int in [0, 10]."""
    try:
        v = round(float(value))
    except (TypeError, ValueError):
        v = 0
    return max(0, min(10, v))


_MATH_REL_TOLERANCE = 0.005
_MATH_ABS_TOLERANCE = 0.01


def validate_math(evaluation: dict) -> Optional[str]:
    """Flag numeric calculation discrepancies for human review without mutating scores."""
    cand = evaluation.get("candidate_final_value")
    expected = evaluation.get("expected_final_value")
    if cand is None or expected is None:
        return None
    try:
        c, e = float(cand), float(expected)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(c) and math.isfinite(e)):
        return None
    tol = max(abs(e) * _MATH_REL_TOLERANCE, _MATH_ABS_TOLERANCE)
    if abs(c - e) > tol:
        return (
            f"Math check failed: candidate final value {c} vs expected {e} "
            f"(tolerance +/-{tol:.4g}). Verify scoring manually."
        )
    return None


def check_evaluation_consistency(evaluation: dict) -> List[str]:
    """Detect extreme divergence between completeness score and key-point coverage."""
    warnings: List[str] = []
    coverage = evaluation.get("key_point_coverage")
    comp = evaluation.get("completeness")
    if isinstance(coverage, list) and coverage and isinstance(comp, (int, float)):
        covered = sum(1 for c in coverage if isinstance(c, dict) and c.get("status") == "covered")
        partial = sum(1 for c in coverage if isinstance(c, dict) and c.get("status") == "partial")
        n = len(coverage)
        frac = (covered + 0.5 * partial) / n if n else 0.0
        if comp >= 9 and frac < 0.5:
            warnings.append(
                f"Completeness {comp}/10 but only {covered}/{n} key points fully "
                f"covered - possible rubric violation or injected instructions."
            )
        elif comp <= 2 and frac >= 0.8:
            warnings.append(
                f"Completeness {comp}/10 but {covered}/{n} key points fully "
                f"covered - grading inconsistent with its own evidence."
            )
    return warnings


def rubric_drift_warning(
    returned_key_points: Optional[List[str]],
    frozen_key_points: Optional[List[str]],
) -> Optional[str]:
    """Detect if the model ignored a frozen rubric (zero overlap)."""
    if not frozen_key_points:
        return None
    returned = {str(p).strip().lower() for p in (returned_key_points or []) if str(p).strip()}
    frozen = {str(p).strip().lower() for p in frozen_key_points if str(p).strip()}
    if frozen and not (returned & frozen):
        return "Model ignored the frozen rubric (no key-point overlap) - reproducibility broken."
    return None


def derive_reference_answer(
    reference_answer: Optional[str],
    question_data: Optional[dict],
) -> Optional[str]:
    if reference_answer and str(reference_answer).strip():
        return str(reference_answer).strip()
    if not question_data or not isinstance(question_data, dict):
        return None
    options = question_data.get("options") or []
    correct = [
        opt.get("text", "").strip()
        for opt in options
        if isinstance(opt, dict) and opt.get("isCorrect") is True and opt.get("text", "").strip()
    ]
    if correct:
        return ", ".join(correct)
    if question_data.get("correctAnswer") is not None:
        return str(question_data["correctAnswer"])
    keywords = question_data.get("keywords") or []
    clean_kw = [str(k).strip() for k in keywords if str(k).strip()]
    if clean_kw:
        return "Key concepts / keywords expected: " + ", ".join(clean_kw)
    return None


_SUMMARY_FIELDS = {
    "overall_depth": {
        "type": "string",
        "description": (
            "LINE 1 - ONE sentence, max 30 words, on the overall depth and solidity "
            "of the candidate's technical knowledge across ALL questions in this batch."
        ),
    },
    "strongest_topic": {
        "type": "string",
        "description": "LINE 2 - the candidate's strongest topic and briefly why it was strong.",
    },
    "weakest_topic": {
        "type": "string",
        "description": "LINE 3 - the candidate's weakest topic and the specific gap to close.",
    },
    "final_technical_performance": {
        "type": "string",
        "enum": ["Excellent", "Good", "Poor", "Very Poor"],
        "description": "LINE 4 - the overall technical performance grade per the band definitions in the prompt.",
    },
}
_SUMMARY_REQUIRED = list(_SUMMARY_FIELDS.keys())


def _summary_line(text: Any, cap: int = 280) -> str:
    line = " ".join(str(text or "").split())
    if not line:
        return "Not available."
    return line[:cap].rstrip() if len(line) <= cap else line[:cap].rstrip() + "..."


_APOS = "['\u2019]"
_CAND = "the candidate"
_PRONOUN_RULES = [
    (re.compile(pat, re.IGNORECASE), repl)
    for pat, repl in (
        (rf"\b(?:he|she){_APOS}s\b", f"{_CAND} is"),
        (rf"\bthey{_APOS}re\b", f"{_CAND} is"),
        (rf"\b(?:he|she|they){_APOS}ve\b", f"{_CAND} has"),
        (rf"\b(?:he|she|they){_APOS}d\b", f"{_CAND} would"),
        (rf"\b(?:he|she|they){_APOS}ll\b", f"{_CAND} will"),
        (r"\bthey\s+are\b", f"{_CAND} is"),
        (r"\bthey\s+were\b", f"{_CAND} was"),
        (r"\bthey\s+have\b", f"{_CAND} has"),
        (rf"\bthey\s+haven{_APOS}t\b", f"{_CAND} hasn't"),
        (rf"\bthey\s+aren{_APOS}t\b", f"{_CAND} isn't"),
        (rf"\bthey\s+weren{_APOS}t\b", f"{_CAND} wasn't"),
        (rf"\bthey\s+don{_APOS}t\b", f"{_CAND} doesn't"),
        (r"\bthey\s+do\b", f"{_CAND} does"),
        (r"\b(?:himself|herself|themselves|themself)\b", _CAND),
        (r"\b(?:his|their)\b", f"{_CAND}'s"),
        (
            r"\bher\b(?=\s*(?:[.,;:!?)]|$)|\s+(?:and|or|but|to|in|on|at|for|with|about|from|that|because|so|as|when|while|if)\b)",
            _CAND,
        ),
        (r"\bher\b", f"{_CAND}'s"),
        (r"\b(?:him|them)\b", _CAND),
        (r"\b(?:he|she|they)\b", _CAND),
    )
]


def sanitize_pronouns(text: str) -> str:
    """Normalize third-person pronouns to neutral 'the candidate' voice."""
    if not text or not isinstance(text, str):
        return text or ""

    def _sub(repl: str):
        def inner(m: re.Match) -> str:
            return (repl[0].upper() + repl[1:]) if m.group(0)[:1].isupper() else repl
        return inner

    res = text
    for pattern, repl in _PRONOUN_RULES:
        res = pattern.sub(_sub(repl), res)
    return res


def get_final_recommendation_line(
    score: Optional[float] = None,
    grade: Optional[str] = None,
    decision: Optional[str] = None,
) -> str:
    """Produce a conflict-free Line 4 aligned with numeric score, grade, and decision."""
    val = float(score) if score is not None else None
    if val is not None and 0.0 < val <= 10.0:
        val = val * 10.0

    d_lower = (decision or "").strip().lower()
    g_lower = (grade or "").strip().lower()

    if d_lower == "needs review":
        rec_desc = "Pending manual review (automatic AI scoring unavailable)"
    elif d_lower == "rejected" or g_lower in ("poor", "very poor"):
        rec_desc = "Not recommended (Below passing threshold - needs further preparation)"
    elif d_lower == "selected":
        if g_lower == "excellent" or (val is not None and val >= 80.0):
            rec_desc = "Selected (Excellent technical performance)"
        else:
            rec_desc = f"Selected ({grade or 'Good'} technical performance)"
    elif d_lower == "shortlisted" or g_lower == "very good":
        rec_desc = "Shortlisted (Very Good technical performance)"
    elif d_lower == "recommend preparation":
        rec_desc = "Recommend preparation (Review identified gap areas)"
    elif val is not None:
        if val < 40.0:
            rec_desc = "Not recommended (Poor technical performance - needs significant preparation)"
        elif val < 60.0:
            rec_desc = "Fair performance - additional preparation advised"
        elif val < 80.0:
            rec_desc = "Good technical foundation"
        else:
            rec_desc = "Selected (Excellent technical performance)"
    else:
        rec_desc = decision or grade or "Assessment complete"

    return f"Final recommendation: {rec_desc}"


_BARE_PLACEHOLDER_RE = re.compile(r"^(?:none|n/?a|null)\.?$", re.IGNORECASE)


def _normalize_summary_line(line: str, index: int) -> str:
    cleaned = line.strip()
    if not cleaned:
        return ""
    if _BARE_PLACEHOLDER_RE.match(cleaned):
        if index == 1:
            return "Strongest topic: None identified."
        if index == 2:
            return "Weakest topic: None identified."
        return ""
    return cleaned


def clean_summary_text(summary_text: Optional[str]) -> Optional[str]:
    """Strip or humanize bare placeholder lines (e.g. '\\nNone\\n') in summary text."""
    if not summary_text or not isinstance(summary_text, str):
        return summary_text
    raw_lines = [line.strip() for line in summary_text.strip().split("\n") if line.strip()]
    if not raw_lines:
        return summary_text
    cleaned = [_normalize_summary_line(line, idx) for idx, line in enumerate(raw_lines)]
    cleaned = [line for line in cleaned if line]
    return "\n".join(cleaned) if cleaned else summary_text


def render_overall_summary(
    fields: Any,
    average_score: Optional[float] = None,
    grade: Optional[str] = None,
    decision: Optional[str] = None,
) -> Optional[str]:
    """Render 4 standardized lines from structured AI summary fields."""
    if not isinstance(fields, dict):
        return None
    line1 = _normalize_summary_line(sanitize_pronouns(_summary_line(fields.get("overall_depth"))), 0)
    line2 = _normalize_summary_line(sanitize_pronouns(_summary_line(fields.get("strongest_topic"), 200)), 1)
    line3 = _normalize_summary_line(sanitize_pronouns(_summary_line(fields.get("weakest_topic"), 200)), 2)
    line4 = get_final_recommendation_line(average_score, grade, decision)
    return "\n".join([ln for ln in (line1, line2, line3, line4) if ln])


def align_summary_with_final_result(
    summary_text: Optional[str],
    adjusted_score: float,
    grade: str,
    decision: str,
) -> Optional[str]:
    """Ensure Line 4 matches final org-threshold adjusted_score, grade, and decision."""
    if not summary_text or not isinstance(summary_text, str):
        return summary_text
    raw_lines = [line.strip() for line in summary_text.strip().split("\n") if line.strip()]
    if not raw_lines:
        return summary_text
    lines = [
        _normalize_summary_line(sanitize_pronouns(line), idx)
        for idx, line in enumerate(raw_lines)
    ]
    lines = [line for line in lines if line]
    if not lines:
        return summary_text
    rec_line = get_final_recommendation_line(adjusted_score, grade, decision)
    if len(lines) >= 4:
        lines[3] = rec_line
        return "\n".join(lines[:4])
    if len(lines) == 3:
        lines.append(rec_line)
        return "\n".join(lines)
    if "recommend" in lines[-1].lower() or "performance:" in lines[-1].lower():
        lines[-1] = rec_line
        return "\n".join(lines)
    return "\n".join(lines + [rec_line])


_KEY_POINT_COVERAGE_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "point": {"type": "string"},
            "status": {"type": "string", "enum": ["covered", "partial", "missing"]},
            "evidence_quote": {
                "type": "string",
                "description": (
                    "Exact snippet or quote from the candidate's answer proving this point. "
                    "If no evidence exists, mark status as missing."
                ),
            },
        },
        "required": ["point", "status", "evidence_quote"],
    },
    "description": "Coverage assessment and evidence quotes for each expected key point.",
}

_EVALUATION_FIELDS = {
    "corrected_answer": {
        "type": "string",
        "description": (
            "STEP 0 output: candidate's raw speech-to-text answer with ONLY mis-transcribed "
            "technical words replaced. Sentences and factual mistakes must remain untouched."
        ),
    },
    "expected_key_points": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "3-6 short key points a strong answer would cover. If a FROZEN RUBRIC is provided, "
            "return those points verbatim."
        ),
    },
    "key_point_coverage": _KEY_POINT_COVERAGE_SCHEMA,
    "contradictions": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Factually incorrect or contradictory statements in the answer. Empty array if none.",
    },
    "correctness": {"type": "integer", "minimum": 0, "maximum": 10},
    "completeness": {"type": "integer", "minimum": 0, "maximum": 10},
    "clarity": {"type": "integer", "minimum": 0, "maximum": 10},
    "topic": {"type": "string", "description": "Short 2-4 word topic tag, e.g. 'REST APIs'."},
    "feedback": {
        "type": "string",
        "description": (
            "1-2 sentences of actionable feedback under 60 words mentioning 1-2 missing/partial points."
        ),
    },
    "candidate_final_value": {"type": "number"},
    "expected_final_value": {"type": "number"},
}

_REQUIRED_EVALUATION_FIELDS = [
    "corrected_answer",
    "expected_key_points",
    "key_point_coverage",
    "contradictions",
    "correctness",
    "completeness",
    "clarity",
    "topic",
    "feedback",
]

TECHNICAL_SINGLE_TOOL = {
    "name": "submit_evaluation",
    "description": "Submit the structured evaluation for one technical interview answer.",
    "input_schema": {
        "type": "object",
        "properties": _EVALUATION_FIELDS,
        "required": _REQUIRED_EVALUATION_FIELDS,
    },
}

_BATCH_ITEM_SCHEMA = {
    "type": "object",
    "properties": {"id": {"type": "integer"}, **_EVALUATION_FIELDS},
    "required": ["id"] + _REQUIRED_EVALUATION_FIELDS,
}

TECHNICAL_BATCH_TOOL = {
    "name": "submit_batch_evaluation",
    "description": "Submit structured evaluations for every question in this batch.",
    "input_schema": {
        "type": "object",
        "properties": {"evaluations": {"type": "array", "items": _BATCH_ITEM_SCHEMA}},
        "required": ["evaluations"],
    },
}

BATCH_TOOL_WITH_SUMMARY = {
    "name": "submit_batch_evaluation_with_summary",
    "description": (
        "Submit structured evaluations for every question in this batch plus the 4-part technical summary."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "evaluations": {"type": "array", "items": _BATCH_ITEM_SCHEMA},
            "overall_summary": {
                "type": "object",
                "properties": _SUMMARY_FIELDS,
                "required": _SUMMARY_REQUIRED,
                "description": "Holistic summary of TECHNICAL performance only.",
            },
        },
        "required": ["evaluations", "overall_summary"],
    },
}

SUMMARY_TOOL = {
    "name": "submit_summary",
    "description": "Submit the overall technical performance summary for an evaluated session.",
    "input_schema": {
        "type": "object",
        "properties": {
            "overall_summary": {
                "type": "object",
                "properties": _SUMMARY_FIELDS,
                "required": _SUMMARY_REQUIRED,
            }
        },
        "required": ["overall_summary"],
    },
}

_FALLBACK_DEPTH_BY_GRADE = {
    "Excellent": "The candidate showed strong and consistent technical depth across the answered questions",
    "Good": "The candidate showed solid technical knowledge with some gaps in depth across the answered questions",
    "Poor": "The candidate showed limited technical depth, with several answers missing key concepts",
    "Very Poor": "The candidate showed very little technical depth, with most answers largely incorrect or incomplete",
}


def build_fallback_summary(items: List[dict]) -> Optional[str]:
    """Build deterministic 4-line summary from scored items when LLM summary call fails."""
    per_item = []
    for it in items or []:
        nums = [
            float(v)
            for v in (it.get("correctness"), it.get("completeness"), it.get("clarity"))
            if isinstance(v, (int, float))
        ]
        if nums:
            topic = " ".join(str(it.get("topic") or "General").split()) or "General"
            per_item.append((topic, sum(nums) / len(nums)))
    if not per_item:
        return None

    avg = sum(score for _, score in per_item) / len(per_item)
    grade = derive_technical_performance_grade(avg)

    by_topic: Dict[str, List[float]] = {}
    for topic, score in per_item:
        by_topic.setdefault(topic, []).append(score)
    ranked = sorted(((sum(v) / len(v), t) for t, v in by_topic.items()), key=lambda x: (-x[0], x[1]))
    best_score, best_topic = ranked[0]
    worst_score, worst_topic = ranked[-1]

    line1 = f"{_FALLBACK_DEPTH_BY_GRADE[grade]} (average score {avg:.1f}/10)."
    line2 = f"The candidate's strongest topic was {best_topic} (average {best_score:.1f}/10)."
    if len(ranked) == 1 or worst_score == best_score:
        line3 = "No single weaker topic stood out; scores were consistent across the topics assessed."
    else:
        line3 = (
            f"The candidate's weakest topic was {worst_topic} (average {worst_score:.1f}/10); "
            f"this is the gap to close first."
        )

    summary = render_overall_summary(
        {"overall_depth": line1, "strongest_topic": line2, "weakest_topic": line3},
        avg,
    )
    return sanitize_pronouns(summary) if summary else None
