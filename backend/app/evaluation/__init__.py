"""Modular AI Evaluation package for InterviewNew."""
from app.evaluation.ai_client import (
    LLMError,
    LLMInvalidResponseError,
    LLMProviderError,
    get_usage_snapshot,
    log_interview_usage,
    set_usage_session,
)
from app.evaluation.ai_evaluation import (
    compute_behavior_analysis,
    evaluate_batch_answers,
    evaluate_batch_with_summary,
    evaluate_single_answer,
    generate_technical_summary,
    is_intro_question,
)
from app.evaluation.scoring_engine import (
    SCORING_ENGINE_VERSION,
    align_summary_with_final_result,
    clamp_answer_words,
    is_empty_answer,
    is_skipped_answer,
)

__all__ = [
    "LLMError",
    "LLMInvalidResponseError",
    "LLMProviderError",
    "SCORING_ENGINE_VERSION",
    "align_summary_with_final_result",
    "clamp_answer_words",
    "compute_behavior_analysis",
    "evaluate_batch_answers",
    "evaluate_batch_with_summary",
    "evaluate_single_answer",
    "generate_technical_summary",
    "get_usage_snapshot",
    "is_empty_answer",
    "is_intro_question",
    "is_skipped_answer",
    "log_interview_usage",
    "set_usage_session",
]
