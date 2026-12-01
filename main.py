"""CLI entry point for multi-source job scraping, two-phase scoring, and ranking."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

from dotenv import load_dotenv
from pydantic import ValidationError

from src.config_loader import DEFAULT_PROFILE_PATH, load_profile
from src.database import DEFAULT_DB_PATH, JobDatabase
from src.models import ScoredJob
from src.scoring.pipeline import DEFAULT_LLM_LIMIT, ScoringPipeline, ScoringSummary
from src.scraper.manager import ScraperManager, ScraperRunResult


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for scraping, two-phase scoring, and console reporting."""
    parser = argparse.ArgumentParser(
        description=(
            "Load applicant profile, scrape enabled job sources, run two-phase scoring "
            "(RuleScorer + optional LLMScorer), persist to SQLite, and display Top-10 matches."
        )
    )
    parser.add_argument(
        "--profile",
        type=Path,
        default=DEFAULT_PROFILE_PATH,
        help=f"Path to candidate profile YAML (default: {DEFAULT_PROFILE_PATH})",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Path to SQLite database file (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=None,
        help="Optional comma-separated list of sources overriding enabled_sources in profile.yaml",
    )
    parser.add_argument(
        "--score-only",
        action="store_true",
        help="Skip scraping and only score jobs already present in the database",
    )
    parser.add_argument(
        "--rescore",
        action="store_true",
        help="Re-evaluate all jobs in the database instead of only unscored ones",
    )

    llm_group = parser.add_mutually_exclusive_group()
    llm_group.add_argument(
        "--use-llm",
        dest="use_llm",
        action="store_true",
        default=True,
        help="Enable optional Phase-2 LLM scoring for top qualified jobs (default: enabled with safe fallback)",
    )
    llm_group.add_argument(
        "--no-llm",
        dest="use_llm",
        action="store_false",
        help="Disable Phase-2 LLM scoring and use rule-based scoring only",
    )

    parser.add_argument(
        "--llm-limit",
        type=int,
        default=DEFAULT_LLM_LIMIT,
        help=f"Maximum number of top qualified jobs evaluated via LLM (default: {DEFAULT_LLM_LIMIT})",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="Number of top-ranked jobs to display in the console (default: 10)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging output",
    )
    return parser.parse_args(argv)


def _format_status(result: ScraperRunResult) -> str:
    if result.error:
        return "Fehler"
    if result.skipped:
        return "Übersprungen"
    return "OK"


def _truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def _print_scraping_statistics(
    rows: list[tuple[ScraperRunResult, int]],
    *,
    total_in_db: int,
    db_path: Path,
) -> None:
    """Render an aligned per-source scraping summary table."""
    header = (
        f"{'Quelle':<16} | {'Status':<13} | {'Abgerufen':>9} | "
        f"{'Neu gespeichert':>15} | {'Duplikate':>9}"
    )
    separator = "-" * len(header)

    print()
    print("=== SCRAPING-STATISTIK ===")
    print(header)
    print(separator)

    total_fetched = 0
    total_saved = 0
    total_duplicates = 0

    for result, saved_count in rows:
        fetched = result.fetched_count
        duplicates = max(0, fetched - saved_count)
        total_fetched += fetched
        total_saved += saved_count
        total_duplicates += duplicates

        print(
            f"{result.source:<16} | {_format_status(result):<13} | "
            f"{fetched:>9} | {saved_count:>15} | {duplicates:>9}"
        )

    print(separator)
    print(
        f"{'Gesamt':<16} | {'':<13} | "
        f"{total_fetched:>9} | {total_saved:>15} | {total_duplicates:>9}"
    )
    print(f"Gesamtbestand in Datenbank: {total_in_db} ({db_path})")

    for result, _ in rows:
        if result.skipped and result.skip_reason:
            print(f"Hinweis [{result.source}]: {result.skip_reason}")
        elif result.error:
            print(f"Fehler  [{result.source}]: {result.error}")


def _print_scoring_summary(summary: ScoringSummary) -> None:
    """Print concise Phase-1 & Phase-2 scoring metrics."""
    print()
    print("=== SCORING-ZUSAMMENFASSUNG ===")
    print(f"  Bewertete Jobs:          {summary.total_evaluated}")
    print(f"  Qualifiziert:            {summary.qualified_count}")
    print(f"  Disqualifiziert:         {summary.disqualified_count}")
    print(f"  LLM-Kandidaten (Schw.):  {summary.llm_eligible_count}")
    print(f"  Per LLM bewertet:        {summary.llm_evaluated_count} (Provider: {summary.llm_provider})")
    if summary.llm_skipped_reason:
        print(f"  LLM-Hinweis:             {summary.llm_skipped_reason}")


def _print_top_ranking(top_jobs: list[ScoredJob], *, top_n: int) -> None:
    """Print a compact Top-N ranking table of the highest-scoring qualified jobs."""
    print()
    print(f"=== TOP-{top_n} TREFFER ===")
    if not top_jobs:
        print("Keine qualifizierten Treffer in der Datenbank vorhanden.")
        return

    header = (
        f"{'#':>2} | {'Final':>5} | {'Rule':>5} | {'LLM':>5} | "
        f"{'Quelle':<14} | {'Titel':<34} | {'Firma':<20} | {'Skills'}"
    )
    separator = "-" * max(len(header), 108)
    print(header)
    print(separator)

    for idx, job in enumerate(top_jobs, start=1):
        final_str = f"{job.final_score:5.1f}" if job.final_score is not None else "    -"
        rule_str = f"{job.rule_score:5.1f}" if job.rule_score is not None else "    -"
        llm_str = f"{job.llm_score:5.1f}" if job.llm_score is not None else "    -"

        matched_core = job.matched_skills.get("core", [])
        matched_must = job.matched_skills.get("must_have", [])
        skill_preview = ", ".join((matched_must + matched_core)[:4]) or "-"

        print(
            f"{idx:>2} | {final_str} | {rule_str} | {llm_str} | "
            f"{job.source:<14} | {_truncate(job.title, 34):<34} | "
            f"{_truncate(job.company, 20):<20} | {skill_preview}"
        )
        print(f"     URL: {job.url}")
        if job.llm_summary:
            workation_label = "Ja" if job.workation_friendly else "Nein"
            print(f"     LLM (Workation: {workation_label}): {job.llm_summary}")


def main(argv: list[str] | None = None) -> int:
    """Run the profile-load -> optional scrape -> two-phase score -> Top-N pipeline."""
    load_dotenv()
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s [%(name)s] %(message)s",
    )

    try:
        profile = load_profile(args.profile)
    except (FileNotFoundError, ValueError, ValidationError) as exc:
        print(f"Fehler beim Laden des Profils ({args.profile}): {exc}", file=sys.stderr)
        return 1

    enabled_sources = (
        [item.strip() for item in args.sources.split(",") if item.strip()]
        if args.sources
        else profile.enabled_sources
    )

    print(f"Profil erfolgreich geladen: {args.profile}")
    print(f"  Zielrollen:          {', '.join(profile.target_roles) or '-'}")
    print(f"  Must-Have Skills:    {', '.join(profile.must_have_skills) or '-'}")
    print(f"  Core Skills:         {', '.join(profile.core_skills) or '-'}")
    print(f"  Nice-to-Have Skills: {', '.join(profile.nice_to_have_skills) or '-'}")
    print(f"  Ausschlussbegriffe:  {', '.join(profile.exclude_keywords) or '-'}")
    print(f"  Nur Remote:          {profile.remote_only}")
    print(f"  LLM-Schwelle:        >= {profile.min_rule_score_for_llm:.1f} (Limit: {args.llm_limit})")
    if not args.score_only:
        print(f"  Aktivierte Quellen:  {', '.join(enabled_sources) or '-'}")
    print(flush=True)

    with JobDatabase(args.db) as db:
        if not args.score_only:
            manager = ScraperManager(profile=profile, enabled_sources=enabled_sources)
            results = manager.run()

            stats_rows: list[tuple[ScraperRunResult, int]] = []
            for result in results:
                saved_count = db.save_jobs(result.jobs) if result.jobs else 0
                stats_rows.append((result, saved_count))
            total_in_db = db.count_jobs()
            _print_scraping_statistics(stats_rows, total_in_db=total_in_db, db_path=args.db)

        pipeline = ScoringPipeline(
            profile=profile,
            db=db,
            use_llm=args.use_llm,
            llm_limit=args.llm_limit,
        )
        scoring_summary = pipeline.run(rescore=args.rescore)
        _print_scoring_summary(scoring_summary)

        top_jobs = db.get_top_jobs(limit=args.top, include_disqualified=False)
        _print_top_ranking(top_jobs, top_n=args.top)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
