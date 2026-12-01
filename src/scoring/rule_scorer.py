"""Phase-1 deterministic rule-based pre-scoring for job postings."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from src.config_loader import CandidateProfile
from src.models import JobPosting

WEIGHT_MUST_HAVE = 25.0
WEIGHT_CORE = 50.0
WEIGHT_NICE_TO_HAVE = 15.0
WEIGHT_TARGET_ROLE = 10.0
CORE_TITLE_BONUS = 5.0
SOFT_EXCLUDE_PENALTY = 10.0

_REMOTE_POSITIVE_RE = re.compile(
    r"(?:100\s*%\s*(?:remote|home[\s-]?office)|"
    r"\b(?:remote|homeoffice|home[\s-]office|telearbeit|heimarbeit|fernarbeit|"
    r"ortsunabh(?:ä|ae)ngig(?:es?\s+arbeiten)?|"
    r"deutschlandweit\s+remote|remote\s+deutschlandweit|bundesweit\s+remote|"
    r"mobiles?\s+arbeiten|mobile\s+arbeit|"
    r"work\s+from\s+home|wfh|fully\s+remote)\b)",
    re.IGNORECASE,
)
_REMOTE_NEGATIVE_RE = re.compile(
    r"\b(?:not\s+remote|no\s+remote|non[\s-]remote|on[\s-]site\s+only|"
    r"onsite\s+only|keine?\s+home[\s-]?office|kein\s+remote|"
    r"keine?\s+telearbeit|kein\s+mobiles?\s+arbeiten|präsenzpflicht)\b",
    re.IGNORECASE,
)
_SINGLE_HIT_EXCLUDE_HINTS = (
    "only",
    "on-site",
    "onsite",
    "no remote",
    "vor ort",
    "präsenz",
)
_ROLE_STOPWORDS = frozenset({"m", "w", "d", "f", "x", "div", "gn", "and", "or", "und", "oder"})


def compile_keyword_pattern(keyword: str) -> re.Pattern[str]:
    """Compile a case-insensitive boundary-aware regex for technical keywords.

    Properly handles terms with special characters such as ``C++``, ``C#``,
    ``Node.js``, ``.NET``, or multi-word skills like ``Java EE`` and ``Spring Boot``.
    """
    cleaned = keyword.strip()
    if not cleaned:
        raise ValueError("Keyword must not be empty")

    tokens = cleaned.split()
    escaped_body = r"\s+".join(re.escape(token) for token in tokens)

    # Use \b when the edge is a word character; otherwise use a negative word-char
    # lookaround so terms like C++, C#, or .NET still match cleanly next to spaces/punctuation.
    starts_word = bool(re.match(r"^\w", cleaned))
    ends_word = bool(re.search(r"\w$", cleaned))

    prefix = r"\b" if starts_word else r""
    suffix = r"\b" if ends_word else r"(?!\w)"
    return re.compile(f"{prefix}{escaped_body}{suffix}", re.IGNORECASE)


class RuleScoreResult(BaseModel):
    """Structured result of deterministic rule-based pre-scoring."""

    score: float = Field(..., ge=0.0, le=100.0, description="Rule-based score (0-100)")
    matched_must_have: list[str] = Field(default_factory=list)
    matched_core: list[str] = Field(default_factory=list)
    matched_nice_to_have: list[str] = Field(default_factory=list)
    matched_excluded: list[str] = Field(default_factory=list)
    matched_roles: list[str] = Field(default_factory=list)
    disqualified: bool = Field(default=False)
    disqualification_reason: str | None = Field(default=None)

    def matched_skills_payload(self) -> dict[str, list[str]]:
        """Return a JSON-serializable summary of matched skills for persistence."""
        return {
            "must_have": list(self.matched_must_have),
            "core": list(self.matched_core),
            "nice_to_have": list(self.matched_nice_to_have),
            "excluded": list(self.matched_excluded),
            "roles": list(self.matched_roles),
        }


class RuleScorer:
    """Evaluates JobPosting objects against a configurable CandidateProfile."""

    def __init__(
        self,
        profile: CandidateProfile,
        *,
        exclude_description_threshold: int = 2,
    ) -> None:
        self.profile = profile
        self.exclude_description_threshold = max(1, exclude_description_threshold)

        self._must_have_patterns = [
            (skill, compile_keyword_pattern(skill)) for skill in profile.must_have_skills
        ]
        self._core_patterns = [
            (skill, compile_keyword_pattern(skill)) for skill in profile.core_skills
        ]
        self._nice_patterns = [
            (skill, compile_keyword_pattern(skill)) for skill in profile.nice_to_have_skills
        ]
        self._exclude_patterns = [
            (kw, compile_keyword_pattern(kw)) for kw in profile.exclude_keywords
        ]
        self._role_patterns = [
            (role, compile_keyword_pattern(role)) for role in profile.target_roles
        ]

    @staticmethod
    def _has_remote_indicator(job: JobPosting) -> bool:
        """Detect textual remote indicators when job.is_remote is False."""
        combined = " ".join(
            part for part in (job.title, job.location or "", job.description) if part
        )
        if not combined:
            return False
        if _REMOTE_NEGATIVE_RE.search(combined):
            return False
        return bool(_REMOTE_POSITIVE_RE.search(combined))

    @staticmethod
    def _is_single_hit_exclusion(keyword: str) -> bool:
        lowered = keyword.casefold()
        return any(hint in lowered for hint in _SINGLE_HIT_EXCLUDE_HINTS)

    def _compute_role_match(self, title: str) -> tuple[float, list[str]]:
        """Evaluate how closely the job title matches configured target_roles."""
        if not self._role_patterns or not title.strip():
            return 0.0, []

        exact_matches: list[str] = []
        for role, pattern in self._role_patterns:
            if pattern.search(title):
                exact_matches.append(role)
        if exact_matches:
            return 1.0, exact_matches

        title_tokens = {
            tok.casefold()
            for tok in re.findall(r"[A-Za-z0-9+#.]+", title)
            if tok.casefold() not in _ROLE_STOPWORDS
        }
        if not title_tokens:
            return 0.0, []

        best_ratio = 0.0
        best_role: str | None = None
        for role, _ in self._role_patterns:
            role_tokens = [
                tok.casefold()
                for tok in re.findall(r"[A-Za-z0-9+#.]+", role)
                if tok.casefold() not in _ROLE_STOPWORDS
            ]
            if not role_tokens:
                continue
            overlap = sum(1 for tok in role_tokens if tok in title_tokens)
            ratio = overlap / len(role_tokens)
            if ratio >= 0.5 and ratio > best_ratio:
                best_ratio = ratio
                best_role = role

        if best_role is not None:
            # Cap partial token match slightly below an exact role phrase match
            return min(0.85, best_ratio), [best_role]
        return 0.0, []

    def score(self, job: JobPosting) -> RuleScoreResult:
        """Score a single JobPosting against the configured CandidateProfile."""
        title = job.title or ""
        tags_text = " , ".join(job.tags) if job.tags else ""
        description = job.description or ""
        searchable_text = "\n".join(part for part in (title, tags_text, description) if part)
        title_and_tags = "\n".join(part for part in (title, tags_text) if part)

        matched_must_have = [
            skill for skill, pat in self._must_have_patterns if pat.search(searchable_text)
        ]
        matched_core = [
            skill for skill, pat in self._core_patterns if pat.search(searchable_text)
        ]
        matched_nice = [
            skill for skill, pat in self._nice_patterns if pat.search(searchable_text)
        ]
        role_ratio, matched_roles = self._compute_role_match(title)

        matched_excluded: list[str] = []
        hard_excluded: list[str] = []
        for keyword, pat in self._exclude_patterns:
            in_title_or_tags = bool(pat.search(title_and_tags))
            desc_hits = len(pat.findall(description))
            if in_title_or_tags or desc_hits > 0:
                matched_excluded.append(keyword)
            if (
                in_title_or_tags
                or desc_hits >= self.exclude_description_threshold
                or (desc_hits >= 1 and self._is_single_hit_exclusion(keyword))
            ):
                hard_excluded.append(keyword)

        disqualification_reasons: list[str] = []

        # Hard filter 1: remote_only
        if self.profile.remote_only and not job.is_remote and not self._has_remote_indicator(job):
            disqualification_reasons.append("Nicht remote (remote_only im Profil aktiv)")

        # Hard filter 2: exclude_keywords in title/tags or strongly in description
        if hard_excluded:
            disqualification_reasons.append(
                f"Ausschlussbegriff gefunden: {', '.join(hard_excluded)}"
            )

        # Hard filter 3: must_have_skills missing
        if self.profile.must_have_skills and not matched_must_have:
            disqualification_reasons.append(
                f"Kein Must-Have-Skill gefunden ({', '.join(self.profile.must_have_skills)})"
            )

        if disqualification_reasons:
            return RuleScoreResult(
                score=0.0,
                matched_must_have=matched_must_have,
                matched_core=matched_core,
                matched_nice_to_have=matched_nice,
                matched_excluded=matched_excluded,
                matched_roles=matched_roles,
                disqualified=True,
                disqualification_reason="; ".join(disqualification_reasons),
            )

        # Qualified job score calculation (weights: 25% must_have, 50% core, 15% nice, 10% role)
        weighted_components: list[tuple[float, float]] = []
        if self.profile.must_have_skills:
            weighted_components.append(
                (WEIGHT_MUST_HAVE, len(matched_must_have) / len(self.profile.must_have_skills))
            )
        if self.profile.core_skills:
            weighted_components.append(
                (WEIGHT_CORE, len(matched_core) / len(self.profile.core_skills))
            )
        if self.profile.nice_to_have_skills:
            weighted_components.append(
                (WEIGHT_NICE_TO_HAVE, len(matched_nice) / len(self.profile.nice_to_have_skills))
            )
        if self.profile.target_roles:
            weighted_components.append((WEIGHT_TARGET_ROLE, role_ratio))

        total_active_weight = sum(weight for weight, _ in weighted_components)
        if total_active_weight > 0:
            raw_score = (
                sum(weight * ratio for weight, ratio in weighted_components)
                / total_active_weight
                * 100.0
            )
        else:
            raw_score = 0.0

        # Bonus (+5, capped at 100) when at least one core skill appears directly in the job title
        core_in_title = any(pat.search(title) for _, pat in self._core_patterns)
        if core_in_title:
            raw_score += CORE_TITLE_BONUS

        # Soft penalty if an excluded keyword appeared only once in the description
        if matched_excluded:
            raw_score -= SOFT_EXCLUDE_PENALTY

        final_rule_score = round(min(100.0, max(0.0, raw_score)), 2)

        return RuleScoreResult(
            score=final_rule_score,
            matched_must_have=matched_must_have,
            matched_core=matched_core,
            matched_nice_to_have=matched_nice,
            matched_excluded=matched_excluded,
            matched_roles=matched_roles,
            disqualified=False,
            disqualification_reason=None,
        )
