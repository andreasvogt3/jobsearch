"""Pure filtering, KPI, analytics, formatting, and export helpers for the Streamlit UI."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
import json
from typing import Any

import pandas as pd

from src.config_loader import CandidateProfile
from src.models import ScoredJob, VALID_JOB_STATUSES

STATUS_LABELS: dict[str, str] = {
    "new": "Neu",
    "saved": "Gemerkt",
    "applied": "Beworben",
    "rejected": "Ausgeschlossen",
}

STATUS_BADGE_COLORS: dict[str, tuple[str, str, str]] = {
    "new": ("#1E293B", "#CBD5E1", "#334155"),
    "saved": ("rgba(20, 184, 166, 0.16)", "#5EEAD4", "#0F766E"),
    "applied": ("rgba(56, 189, 248, 0.16)", "#7DD3FC", "#0369A1"),
    "rejected": ("rgba(239, 68, 68, 0.16)", "#FCA5A5", "#991B1B"),
}


@dataclass
class JobFilterCriteria:
    """Active UI filter selections applied to cached ScoredJob records."""

    min_score: float = 25.0
    sources: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=lambda: list(VALID_JOB_STATUSES))
    workation_only: bool = False
    include_disqualified: bool = False
    search_query: str = ""


def format_salary_range(job: ScoredJob) -> str:
    """Format salary min/max and currency cleanly for table and dossier display."""
    if job.salary_min is None and job.salary_max is None:
        return "—"

    currency = job.salary_currency or ""
    fmt = lambda val: f"{val:,.0f}".replace(",", ".")  # noqa: E731

    if job.salary_min is not None and job.salary_max is not None:
        if abs(job.salary_min - job.salary_max) < 1.0:
            return f"{fmt(job.salary_min)} {currency}".strip()
        return f"{fmt(job.salary_min)} – {fmt(job.salary_max)} {currency}".strip()

    bound = job.salary_min if job.salary_min is not None else job.salary_max
    assert bound is not None
    return f"{fmt(bound)} {currency}".strip()


def format_status_label(status: str) -> str:
    """Map internal workflow status values to readable German labels."""
    return STATUS_LABELS.get(status, status)


def score_badge_label(score: float | None, *, disqualified: bool = False) -> str:
    """Return a concise score badge string for table display."""
    if disqualified:
        return "0.0 (Disq.)"
    if score is None:
        return "—"
    return f"{score:.1f}"


def parse_multiline_or_csv(raw_text: str) -> list[str]:
    """Parse newline- or comma-separated profile inputs into a clean deduplicated list."""
    items: list[str] = []
    seen: set[str] = set()
    for line in raw_text.splitlines():
        for part in line.split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            key = cleaned.casefold()
            if key not in seen:
                seen.add(key)
                items.append(cleaned)
    return items


def filter_jobs(
    jobs: Sequence[ScoredJob],
    criteria: JobFilterCriteria,
) -> list[ScoredJob]:
    """Filter ScoredJob records according to active sidebar criteria."""
    allowed_sources = {src.strip().lower() for src in criteria.sources if src.strip()}
    allowed_statuses = {st.strip().lower() for st in criteria.statuses if st.strip()}
    query = criteria.search_query.strip().casefold()

    filtered: list[ScoredJob] = []
    for job in jobs:
        if not criteria.include_disqualified and job.disqualified:
            continue

        score_value = job.final_score if job.final_score is not None else (job.rule_score or 0.0)
        if not criteria.include_disqualified and score_value < criteria.min_score:
            continue
        if criteria.include_disqualified and not job.disqualified and score_value < criteria.min_score:
            continue

        if allowed_sources and job.source.lower() not in allowed_sources:
            continue

        if allowed_statuses and (job.status or "new").lower() not in allowed_statuses:
            continue

        if criteria.workation_only and job.workation_friendly is not True:
            continue

        if query:
            matched_flat = " ".join(
                skill
                for skill_list in job.matched_skills.values()
                for skill in skill_list
            )
            haystack = " ".join(
                [
                    job.title,
                    job.company,
                    job.location or "",
                    job.source,
                    " ".join(job.tags),
                    matched_flat,
                ]
            ).casefold()
            if query not in haystack:
                continue

        filtered.append(job)

    filtered.sort(
        key=lambda j: (
            0 if j.disqualified else 1,
            j.final_score if j.final_score is not None else -1.0,
            j.rule_score if j.rule_score is not None else -1.0,
            j.published_at.timestamp() if j.published_at else 0.0,
        ),
        reverse=True,
    )
    return filtered


def compute_kpis(
    all_jobs: Sequence[ScoredJob],
    last_updated: datetime | None,
) -> dict[str, Any]:
    """Compute top-level dashboard KPIs across all persisted jobs."""
    total_jobs = len(all_jobs)
    qualified_jobs = sum(
        1 for job in all_jobs if not job.disqualified and job.scored_at is not None
    )
    top_matches = sum(
        1
        for job in all_jobs
        if not job.disqualified
        and job.final_score is not None
        and job.final_score >= 60.0
    )
    saved_count = sum(1 for job in all_jobs if job.status == "saved")
    applied_count = sum(1 for job in all_jobs if job.status == "applied")

    last_updated_label = (
        last_updated.strftime("%d.%m.%Y %H:%M UTC")
        if last_updated is not None
        else "Noch kein Lauf"
    )
    last_updated_short = (
        last_updated.strftime("%d.%m. %H:%M")
        if last_updated is not None
        else "—"
    )

    return {
        "total_jobs": total_jobs,
        "qualified_jobs": qualified_jobs,
        "top_matches": top_matches,
        "saved_count": saved_count,
        "applied_count": applied_count,
        "tracked_count": saved_count + applied_count,
        "last_updated": last_updated_label,
        "last_updated_short": last_updated_short,
    }


def compute_skill_frequencies(
    jobs: Sequence[ScoredJob],
    profile: CandidateProfile,
) -> pd.DataFrame:
    """Count matched core and nice-to-have skill demand across the filtered jobs."""
    core_counts: Counter[str] = Counter()
    nice_counts: Counter[str] = Counter()

    for job in jobs:
        for skill in job.matched_skills.get("core", []):
            core_counts[skill] += 1
        for skill in job.matched_skills.get("nice_to_have", []):
            nice_counts[skill] += 1

    total = max(1, len(jobs))
    rows: list[dict[str, Any]] = []

    for skill in profile.core_skills:
        count = core_counts.get(skill, 0)
        if count > 0:
            rows.append(
                {
                    "Skill": skill,
                    "Kategorie": "Core-Skill",
                    "Treffer": count,
                    "Anteil (%)": round((count / total) * 100.0, 1),
                }
            )

    for skill in profile.nice_to_have_skills:
        count = nice_counts.get(skill, 0)
        if count > 0:
            rows.append(
                {
                    "Skill": skill,
                    "Kategorie": "Nice-to-Have",
                    "Treffer": count,
                    "Anteil (%)": round((count / total) * 100.0, 1),
                }
            )

    # Also include any matched skills recorded from an earlier profile if not already listed
    listed_core = {s.casefold() for s in profile.core_skills}
    for skill, count in core_counts.items():
        if skill.casefold() not in listed_core and count > 0:
            rows.append(
                {
                    "Skill": skill,
                    "Kategorie": "Core-Skill",
                    "Treffer": count,
                    "Anteil (%)": round((count / total) * 100.0, 1),
                }
            )

    listed_nice = {s.casefold() for s in profile.nice_to_have_skills}
    for skill, count in nice_counts.items():
        if skill.casefold() not in listed_nice and count > 0:
            rows.append(
                {
                    "Skill": skill,
                    "Kategorie": "Nice-to-Have",
                    "Treffer": count,
                    "Anteil (%)": round((count / total) * 100.0, 1),
                }
            )

    if not rows:
        return pd.DataFrame(columns=["Skill", "Kategorie", "Treffer", "Anteil (%)"])

    df = pd.DataFrame(rows)
    return df.sort_values(by=["Treffer", "Skill"], ascending=[False, True]).reset_index(
        drop=True
    )


def compute_source_distribution(jobs: Sequence[ScoredJob]) -> pd.DataFrame:
    """Summarize filtered job counts and average scores per job platform."""
    if not jobs:
        return pd.DataFrame(
            columns=["Quelle", "Treffer", "Ø Score", "Max Score", "Top-Matches (>=60)"]
        )

    grouped: dict[str, list[float]] = {}
    for job in jobs:
        score = job.final_score if job.final_score is not None else (job.rule_score or 0.0)
        grouped.setdefault(job.source, []).append(score)

    rows = []
    for source, scores in grouped.items():
        rows.append(
            {
                "Quelle": source,
                "Treffer": len(scores),
                "Ø Score": round(sum(scores) / len(scores), 1),
                "Max Score": round(max(scores), 1),
                "Top-Matches (>=60)": sum(1 for s in scores if s >= 60.0),
            }
        )

    df = pd.DataFrame(rows)
    return df.sort_values(by=["Treffer", "Ø Score"], ascending=[False, False]).reset_index(
        drop=True
    )


def jobs_to_export_records(jobs: Sequence[ScoredJob]) -> list[dict[str, Any]]:
    """Convert ScoredJob objects into flat dictionaries suited for CSV/JSON export."""
    records: list[dict[str, Any]] = []
    for job in jobs:
        records.append(
            {
                "id": job.id,
                "final_score": job.final_score,
                "rule_score": job.rule_score,
                "llm_score": job.llm_score,
                "status": job.status,
                "title": job.title,
                "company": job.company,
                "source": job.source,
                "location": job.location or "",
                "is_remote": job.is_remote,
                "workation_friendly": job.workation_friendly,
                "salary_min": job.salary_min,
                "salary_max": job.salary_max,
                "salary_currency": job.salary_currency or "",
                "matched_must_have": ", ".join(job.matched_skills.get("must_have", [])),
                "matched_core": ", ".join(job.matched_skills.get("core", [])),
                "matched_nice_to_have": ", ".join(job.matched_skills.get("nice_to_have", [])),
                "llm_summary": job.llm_summary or "",
                "llm_pros": "; ".join(job.llm_pros),
                "llm_cons": "; ".join(job.llm_cons),
                "published_at": job.published_at.isoformat() if job.published_at else "",
                "url": str(job.url),
            }
        )
    return records


def jobs_to_csv_bytes(jobs: Sequence[ScoredJob]) -> bytes:
    """Serialize filtered jobs as UTF-8 CSV (with BOM for Excel compatibility)."""
    records = jobs_to_export_records(jobs)
    df = pd.DataFrame(records)
    return df.to_csv(index=False).encode("utf-8-sig")


def jobs_to_json_bytes(jobs: Sequence[ScoredJob]) -> bytes:
    """Serialize filtered jobs as pretty-printed UTF-8 JSON."""
    payload = [
        job.model_dump(mode="json", exclude={"description"})
        for job in jobs
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
