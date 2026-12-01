"""Two-phase scoring pipeline coordinating RuleScorer, optional LLMScorer, and persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Any

from src.config_loader import CandidateProfile
from src.database import JobDatabase
from src.models import JobPosting
from src.scoring.llm_scorer import LLMScoreResult, LLMScorer, compute_final_score
from src.scoring.rule_scorer import RuleScoreResult, RuleScorer

logger = logging.getLogger("jobsearch.scoring.pipeline")

DEFAULT_LLM_LIMIT = 20


@dataclass
class ScoringSummary:
    """Aggregate statistics produced by a ScoringPipeline run."""

    total_evaluated: int = 0
    qualified_count: int = 0
    disqualified_count: int = 0
    llm_eligible_count: int = 0
    llm_evaluated_count: int = 0
    llm_provider: str | None = None
    llm_skipped_reason: str | None = None


class ScoringPipeline:
    """Loads unscored jobs from SQLite, runs Phase-1 & Phase-2 scoring, and persists results."""

    def __init__(
        self,
        *,
        profile: CandidateProfile,
        db: JobDatabase,
        rule_scorer: RuleScorer | None = None,
        llm_scorer: LLMScorer | None = None,
        use_llm: bool = True,
        llm_limit: int = DEFAULT_LLM_LIMIT,
    ) -> None:
        self.profile = profile
        self.db = db
        self.rule_scorer = rule_scorer or RuleScorer(profile)
        self.use_llm = use_llm
        self.llm_limit = max(0, llm_limit)
        self.llm_scorer = llm_scorer if llm_scorer is not None else (LLMScorer() if use_llm else None)

    def run(self, *, rescore: bool = False) -> ScoringSummary:
        """Score unscored (or all when rescore=True) jobs in the database."""
        rows = self.db.get_jobs_for_scoring(rescore=rescore)
        if not rows:
            logger.info("Keine unbewerteten Jobs in der Datenbank gefunden.")
            return ScoringSummary(
                llm_provider=self.llm_scorer.provider if self.llm_scorer else "none",
                llm_skipped_reason=self._resolve_llm_skip_reason(),
            )

        logger.info("Phase 1 (RuleScorer): Bewerte %d Stellenanzeigen ...", len(rows))

        # Phase 1: Deterministic rule-based scoring across all target jobs
        phase1_results: list[tuple[int, JobPosting, RuleScoreResult]] = []
        qualified_count = 0
        disqualified_count = 0

        for job_id, job in rows:
            rule_result = self.rule_scorer.score(job)
            phase1_results.append((job_id, job, rule_result))
            if rule_result.disqualified:
                disqualified_count += 1
            else:
                qualified_count += 1

        # Select eligible candidates sorted by highest rule_score first
        eligible = [
            entry
            for entry in phase1_results
            if not entry[2].disqualified
            and entry[2].score >= self.profile.min_rule_score_for_llm
        ]
        eligible.sort(
            key=lambda entry: (
                entry[2].score,
                len(entry[2].matched_core),
                entry[1].published_at.timestamp() if entry[1].published_at else 0.0,
            ),
            reverse=True,
        )

        # Phase 2: Optional semantic LLM scoring for the top-N qualified candidates
        llm_results_by_id: dict[int, LLMScoreResult] = {}
        if (
            self.use_llm
            and self.llm_scorer is not None
            and self.llm_limit > 0
            and eligible
            and self.llm_scorer.is_available()
        ):
            top_candidates = eligible[: self.llm_limit]
            logger.info(
                "Phase 2 (LLMScorer '%s'): Bewerte Top %d von %d qualifizierten Kandidaten (Schwelle >= %.1f) ...",
                self.llm_scorer.provider,
                len(top_candidates),
                len(eligible),
                self.profile.min_rule_score_for_llm,
            )
            for job_id, job, rule_result in top_candidates:
                if not self.llm_scorer.is_available():
                    break
                llm_result = self.llm_scorer.score(job, self.profile, rule_result)
                if llm_result is not None:
                    llm_results_by_id[job_id] = llm_result

        # Combine scores and batch-persist all updates
        scored_timestamp = datetime.now(timezone.utc).replace(tzinfo=None)
        db_updates: list[dict[str, Any]] = []

        for job_id, _job, rule_result in phase1_results:
            llm_result = llm_results_by_id.get(job_id)
            final_score = (
                0.0
                if rule_result.disqualified
                else compute_final_score(
                    rule_result.score,
                    llm_result.llm_score if llm_result is not None else None,
                )
            )
            db_updates.append(
                {
                    "job_id": job_id,
                    "rule_score": rule_result.score,
                    "llm_score": llm_result.llm_score if llm_result is not None else None,
                    "final_score": final_score,
                    "matched_skills": rule_result.matched_skills_payload(),
                    "llm_summary": llm_result.summary if llm_result is not None else None,
                    "llm_pros": llm_result.pros if llm_result is not None else None,
                    "llm_cons": llm_result.cons if llm_result is not None else None,
                    "workation_friendly": (
                        llm_result.workation_friendly if llm_result is not None else None
                    ),
                    "disqualified": rule_result.disqualified,
                    "disqualification_reason": rule_result.disqualification_reason,
                    "scored_at": scored_timestamp,
                }
            )

        self.db.update_job_scores(db_updates)

        return ScoringSummary(
            total_evaluated=len(phase1_results),
            qualified_count=qualified_count,
            disqualified_count=disqualified_count,
            llm_eligible_count=len(eligible),
            llm_evaluated_count=len(llm_results_by_id),
            llm_provider=self.llm_scorer.provider if self.llm_scorer else "none",
            llm_skipped_reason=self._resolve_llm_skip_reason(),
        )

    def _resolve_llm_skip_reason(self) -> str | None:
        if not self.use_llm:
            return "LLM-Scoring per CLI deaktiviert (--no-llm)"
        if self.llm_limit <= 0:
            return "LLM-Limit ist 0 (--llm-limit 0)"
        if self.llm_scorer is None:
            return "Kein LLM-Scorer konfiguriert"
        return self.llm_scorer.disabled_reason
