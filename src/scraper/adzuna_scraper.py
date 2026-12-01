"""Scraper implementation for the Adzuna Jobs API (credentials via .env)."""

from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv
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

ADZUNA_API_URL_TEMPLATE = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
DEFAULT_COUNTRY = "de"
DEFAULT_RESULTS_PER_PAGE = 50

_COUNTRY_CURRENCY: dict[str, str] = {
    "de": "EUR",
    "at": "EUR",
    "fr": "EUR",
    "nl": "EUR",
    "es": "EUR",
    "it": "EUR",
    "be": "EUR",
    "ch": "CHF",
    "gb": "GBP",
    "us": "USD",
    "ca": "CAD",
    "au": "AUD",
}
_REMOTE_HINT_KEYWORDS = ("remote", "homeoffice", "home office", "home-office", "work from home")


class AdzunaScraper(BaseScraper):
    """Fetches jobs from the Adzuna API using ADZUNA_APP_ID and ADZUNA_APP_KEY."""

    source_name = "adzuna"

    def __init__(
        self,
        *,
        profile: CandidateProfile | None = None,
        country: str = DEFAULT_COUNTRY,
        page: int = 1,
        results_per_page: int = DEFAULT_RESULTS_PER_PAGE,
        app_id: str | None = None,
        app_key: str | None = None,
        load_env: bool = True,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        if load_env:
            load_dotenv()

        self.profile = profile
        self.country = country.strip().lower() or DEFAULT_COUNTRY
        self.page = max(1, page)
        self.results_per_page = results_per_page
        self.app_id = (app_id if app_id is not None else os.getenv("ADZUNA_APP_ID", "")).strip()
        self.app_key = (app_key if app_key is not None else os.getenv("ADZUNA_APP_KEY", "")).strip()

    def _build_query(self) -> str:
        """Build an Adzuna 'what' search query from profile settings."""
        parts: list[str] = []
        if self.profile is not None:
            if self.profile.must_have_skills:
                parts.append(self.profile.must_have_skills[0])
            elif self.profile.target_roles:
                parts.append(self.profile.target_roles[0])
            if self.profile.remote_only:
                parts.append("remote")
        return " ".join(parts).strip() or "software developer remote"

    def fetch_jobs(self) -> list[JobPosting]:
        """Query Adzuna API or skip cleanly with an info log when credentials are missing."""
        if not self.app_id or not self.app_key:
            self.skipped = True
            self.skip_reason = "ADZUNA_APP_ID oder ADZUNA_APP_KEY nicht gesetzt"
            self.logger.info(
                "Adzuna-Scraper übersprungen: %s. Lege die Zugangsdaten in `.env` an, um Adzuna zu aktivieren.",
                self.skip_reason,
            )
            return []

        self.skipped = False
        self.skip_reason = None

        url = ADZUNA_API_URL_TEMPLATE.format(country=self.country, page=self.page)
        params: dict[str, Any] = {
            "app_id": self.app_id,
            "app_key": self.app_key,
            "results_per_page": self.results_per_page,
            "what": self._build_query(),
            "content-type": "application/json",
        }

        payload = self._get_json(url, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ScraperError(
                f"[{self.source_name}] Unexpected Adzuna API payload: missing 'results' list"
            )

        postings: list[JobPosting] = []
        for raw_job in payload["results"]:
            if not isinstance(raw_job, dict):
                continue
            posting = self._parse_job(raw_job)
            if posting is not None:
                postings.append(posting)

        return postings

    def _parse_job(self, raw_job: dict[str, Any]) -> JobPosting | None:
        """Convert a single Adzuna result dictionary into a JobPosting."""
        title = self.clean_html(raw_job.get("title", ""))
        company_obj = raw_job.get("company")
        company = (
            str(company_obj.get("display_name") or "").strip()
            if isinstance(company_obj, dict)
            else ""
        ) or "Unbekannt"

        location_obj = raw_job.get("location")
        location = (
            str(location_obj.get("display_name") or "").strip()
            if isinstance(location_obj, dict)
            else None
        )

        description = self.clean_html(raw_job.get("description"))

        tags: list[str] = []
        category_obj = raw_job.get("category")
        if isinstance(category_obj, dict) and category_obj.get("label"):
            tags.append(str(category_obj["label"]).strip())
        for field in ("contract_time", "contract_type"):
            val = raw_job.get(field)
            if isinstance(val, str) and val.strip():
                tags.append(val.strip())

        combined = f"{title} {location or ''} {description}".casefold()
        is_remote = any(keyword in combined for keyword in _REMOTE_HINT_KEYWORDS)

        salary_min = raw_job.get("salary_min")
        salary_max = raw_job.get("salary_max")
        has_salary = bool(
            (isinstance(salary_min, (int, float)) and salary_min > 0)
            or (isinstance(salary_max, (int, float)) and salary_max > 0)
        )
        currency = _COUNTRY_CURRENCY.get(self.country, "EUR") if has_salary else None

        try:
            return JobPosting(
                source=self.source_name,
                external_id=raw_job.get("id"),
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                url=raw_job.get("redirect_url", ""),
                description=description,
                tags=tags,
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency=currency,
                published_at=raw_job.get("created"),
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Adzuna job entry (id=%s): %s",
                raw_job.get("id"),
                exc,
            )
            return None
