"""Optional local-only Indeed DE scraper powered by python-jobspy."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timezone
import math
from typing import Any

from pydantic import ValidationError
import requests

from src.config_loader import CandidateProfile
from src.models import JobPosting
from src.scraper.base_scraper import (
    BaseScraper,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_USER_AGENT,
    ScraperError,
)

DEFAULT_LOCATION = "Deutschland"
DEFAULT_COUNTRY_INDEED = "Germany"
DEFAULT_RESULTS_WANTED = 25


def _clean_cell(value: Any) -> Any:
    """Convert pandas NaN / NaT values into None."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    # Handle pandas NaT / pd.NA cleanly without requiring pandas import at call site
    text_repr = str(value).strip()
    if text_repr in {"NaT", "<NA>", "nan", "None"}:
        return None
    return value


class IndeedDEScraper(BaseScraper):
    """Optional local scraper for Indeed Germany via ``python-jobspy``.

    Disabled by default in ``config/profile.yaml`` to avoid cloud IP blocks.
    If ``python-jobspy`` is not installed, this scraper skips itself cleanly.
    """

    source_name = "indeed_de"

    def __init__(
        self,
        *,
        profile: CandidateProfile | None = None,
        search_term: str | None = None,
        location: str = DEFAULT_LOCATION,
        country_indeed: str = DEFAULT_COUNTRY_INDEED,
        results_wanted: int = DEFAULT_RESULTS_WANTED,
        scrape_fn: Callable[..., Any] | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        self.profile = profile
        self.search_term = search_term
        self.location = location.strip() or DEFAULT_LOCATION
        self.country_indeed = country_indeed
        self.results_wanted = max(1, results_wanted)
        self._scrape_fn = scrape_fn

    def _resolve_search_term(self) -> str:
        """Build a concise Indeed DE query from explicit term or profile.yaml."""
        if self.search_term and self.search_term.strip():
            return self.search_term.strip()

        if self.profile is not None:
            if self.profile.target_roles:
                return self.profile.target_roles[0]
            if self.profile.must_have_skills:
                return f"{self.profile.must_have_skills[0]} Developer"

        return "Softwareentwickler"

    def _load_scrape_jobs(self) -> Callable[..., Any] | None:
        """Import jobspy.scrape_jobs lazily so Cloud deployments work without python-jobspy."""
        if self._scrape_fn is not None:
            return self._scrape_fn
        try:
            from jobspy import scrape_jobs
        except ImportError:
            return None
        return scrape_jobs

    def fetch_jobs(self) -> list[JobPosting]:
        """Scrape Indeed Germany using python-jobspy, or skip cleanly if not installed."""
        scrape_jobs_fn = self._load_scrape_jobs()
        if scrape_jobs_fn is None:
            self.skipped = True
            self.skip_reason = (
                "Optionales Paket 'python-jobspy' nicht installiert "
                "(lokal nachinstallierbar via `pip install python-jobspy`)"
            )
            self.logger.info("Indeed-DE-Scraper übersprungen: %s", self.skip_reason)
            return []

        self.skipped = False
        self.skip_reason = None

        is_remote = self.profile.remote_only if self.profile is not None else True
        search_term = self._resolve_search_term()

        try:
            df = scrape_jobs_fn(
                site_name=["indeed"],
                search_term=search_term,
                location=self.location,
                country_indeed=self.country_indeed,
                is_remote=is_remote,
                results_wanted=self.results_wanted,
            )
        except Exception as exc:  # noqa: BLE001 — isolate third-party jobspy failures
            raise ScraperError(f"[{self.source_name}] python-jobspy Fehler: {exc}") from exc

        if df is None or getattr(df, "empty", False):
            return []

        records = df.to_dict(orient="records") if hasattr(df, "to_dict") else list(df)

        postings: list[JobPosting] = []
        seen_urls: set[str] = set()
        for row in records:
            if not isinstance(row, dict):
                continue
            posting = self._parse_row(row, default_is_remote=is_remote)
            if posting is None:
                continue
            url_str = str(posting.url)
            if url_str in seen_urls:
                continue
            seen_urls.add(url_str)
            postings.append(posting)

        return postings

    def _parse_row(
        self,
        row: dict[str, Any],
        *,
        default_is_remote: bool,
    ) -> JobPosting | None:
        """Convert a python-jobspy DataFrame row into a validated JobPosting."""
        title = str(_clean_cell(row.get("title")) or "").strip()
        company = str(_clean_cell(row.get("company")) or "").strip() or "Unbekannt"
        url = str(
            _clean_cell(row.get("job_url"))
            or _clean_cell(row.get("job_url_direct"))
            or ""
        ).strip()

        location_val = _clean_cell(row.get("location"))
        if location_val:
            location: str | None = str(location_val).strip()
        else:
            parts = [
                str(_clean_cell(row.get(k))).strip()
                for k in ("city", "state")
                if _clean_cell(row.get(k))
            ]
            location = ", ".join(parts) if parts else self.location

        raw_is_remote = _clean_cell(row.get("is_remote"))
        is_remote = bool(raw_is_remote) if raw_is_remote is not None else default_is_remote

        raw_desc = _clean_cell(row.get("description"))
        description = self.clean_html(str(raw_desc)) if raw_desc else ""

        tags: list[str] = []
        for field in ("job_type", "interval"):
            val = _clean_cell(row.get(field))
            if val:
                tags.append(str(val).strip())

        salary_min = _clean_cell(row.get("min_amount"))
        salary_max = _clean_cell(row.get("max_amount"))
        currency = _clean_cell(row.get("currency"))
        has_salary = bool(
            (isinstance(salary_min, (int, float)) and salary_min > 0)
            or (isinstance(salary_max, (int, float)) and salary_max > 0)
        )
        salary_currency = (
            str(currency).strip().upper()
            if currency
            else ("EUR" if has_salary else None)
        )

        raw_date = _clean_cell(row.get("date_posted"))
        published_at: Any = raw_date
        if isinstance(raw_date, date) and not isinstance(raw_date, datetime):
            published_at = datetime(
                raw_date.year, raw_date.month, raw_date.day, tzinfo=timezone.utc
            )

        try:
            return JobPosting(
                source=self.source_name,
                external_id=_clean_cell(row.get("id")),
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                url=url,
                description=description,
                tags=tags,
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency=salary_currency,
                published_at=published_at,
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Indeed-DE entry (title=%s): %s",
                title,
                exc,
            )
            return None
