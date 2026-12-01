"""CLI entry point to test profile loading, job scraping, and SQLite persistence."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests
from pydantic import ValidationError

from src.config_loader import DEFAULT_PROFILE_PATH, load_profile
from src.database import DEFAULT_DB_PATH, JobDatabase
from src.scraper.remotive_scraper import DEFAULT_CATEGORY, RemotiveScraper


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse optional CLI arguments for overriding config, database, or scraper settings."""
    parser = argparse.ArgumentParser(
        description="Load applicant profile, scrape remote jobs, and persist them in SQLite."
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
        "--category",
        type=str,
        default=DEFAULT_CATEGORY,
        help=f"Remotive job category slug (default: {DEFAULT_CATEGORY})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of jobs to request from Remotive",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the profile-load -> scrape -> persist pipeline and print a console summary."""
    args = parse_args(argv)

    try:
        profile = load_profile(args.profile)
    except (FileNotFoundError, ValueError, ValidationError) as exc:
        print(f"Fehler beim Laden des Profils ({args.profile}): {exc}", file=sys.stderr)
        return 1

    print(f"Profil erfolgreich geladen: {args.profile}")
    print(f"  Zielrollen:          {', '.join(profile.target_roles) or '-'}")
    print(f"  Must-Have Skills:    {', '.join(profile.must_have_skills) or '-'}")
    print(f"  Core Skills:         {', '.join(profile.core_skills) or '-'}")
    print(f"  Nice-to-Have Skills: {', '.join(profile.nice_to_have_skills) or '-'}")
    print(f"  Ausschlussbegriffe:  {', '.join(profile.exclude_keywords) or '-'}")
    print(f"  Nur Remote:          {profile.remote_only}")
    print()

    scraper = RemotiveScraper(category=args.category, limit=args.limit)
    print(f"Starte Remotive-Scraper (Kategorie: '{args.category}') ...")
    try:
        jobs = scraper.fetch_jobs()
    except (requests.RequestException, ValueError) as exc:
        print(f"Fehler beim Abrufen der Remotive-API: {exc}", file=sys.stderr)
        return 1

    print(f"Abgerufene Stellenanzeigen: {len(jobs)}")

    with JobDatabase(args.db) as db:
        inserted_count = db.save_jobs(jobs)
        total_count = db.count_jobs()

    skipped_count = len(jobs) - inserted_count
    print(f"Neu hinzugefügte Jobs:      {inserted_count}")
    print(f"Übersprungene Duplikate:    {skipped_count}")
    print(f"Gesamtbestand in Datenbank: {total_count} ({args.db})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
