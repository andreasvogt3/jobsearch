"""Two-phase job scoring package (deterministic RuleScorer + optional LLMScorer)."""

from src.scoring.llm_scorer import LLMScoreResult, LLMScorer, build_llm_prompt, compute_final_score
from src.scoring.pipeline import DEFAULT_LLM_LIMIT, ScoringPipeline, ScoringSummary
from src.scoring.rule_scorer import RuleScoreResult, RuleScorer, compile_keyword_pattern

__all__ = [
    "DEFAULT_LLM_LIMIT",
    "LLMScoreResult",
    "LLMScorer",
    "RuleScoreResult",
    "RuleScorer",
    "ScoringPipeline",
    "ScoringSummary",
    "build_llm_prompt",
    "compile_keyword_pattern",
    "compute_final_score",
]
