"""CLI entry point to run the multi-source scraping pipeline and persist results."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

from dotenv import load_dotenv
from pydantic import ValidationError

from src.config_loader import DEFAULT_PROFILE_PATH, load_profile
from src.database import DEFAULT_DB_PATH, JobDatabase
from src.scraper.manager import ScraperManager, ScraperRunResult


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse optional CLI arguments for profile, database, sources, and logging."""
    parser = argparse.ArgumentParser(
        description=(
            "Load applicant profile, run all enabled job scrapers, "
            "persist postings to SQLite, and print per-source statistics."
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


def _print_statistics(
    rows: list[tuple[ScraperRunResult, int]],
    *,
    total_in_db: int,
    db_path: Path,
) -> None:
    """Render an aligned per-source summary table to stdout."""
    header = (
        f"{'Quelle':<16} | {'Status':<13} | {'Abgerufen':>9} | "
        f"{'Neu gespeichert':>15} | {'Duplikate':>9}"
    )
    separator = "-" * len(header)

    print()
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
    print()
    print(f"Gesamtbestand in Datenbank: {total_in_db} ({db_path})")

    for result, _ in rows:
        if result.skipped and result.skip_reason:
            print(f"Hinweis [{result.source}]: {result.skip_reason}")
        elif result.error:
            print(f"Fehler  [{result.source}]: {result.error}")


def main(argv: list[str] | None = None) -> int:
    """Run the profile-load -> multi-source scrape -> persist pipeline."""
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
    print(f"  Aktivierte Quellen:  {', '.join(enabled_sources) or '-'}")
    print(flush=True)

    manager = ScraperManager(profile=profile, enabled_sources=enabled_sources)
    results = manager.run()

    stats_rows: list[tuple[ScraperRunResult, int]] = []
    with JobDatabase(args.db) as db:
        for result in results:
            saved_count = db.save_jobs(result.jobs) if result.jobs else 0
            stats_rows.append((result, saved_count))
        total_in_db = db.count_jobs()

    _print_statistics(stats_rows, total_in_db=total_in_db, db_path=args.db)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
