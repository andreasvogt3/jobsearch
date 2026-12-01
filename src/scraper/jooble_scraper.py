"""Scraper implementation for the Jooble DE REST API (POST with JOOBLE_API_KEY)."""

from __future__ import annotations

import os
import re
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
    parse_salary_text,
)

JOOBLE_API_BASE_URL = "https://de.jooble.org/api"
DEFAULT_LOCATION = "Deutschland"
DEFAULT_RESULTS_PER_PAGE = 30

_REMOTE_HINT_RE = re.compile(
    r"(?:100\s*%\s*(?:remote|home[\s-]?office)|"
    r"\b(?:remote|homeoffice|home[\s-]office|telearbeit|heimarbeit|"
    r"ortsunabh(?:ä|ae)ngig(?:es?\s+arbeiten)?|"
    r"deutschlandweit\s+remote|bundesweit\s+remote|"
    r"mobiles?\s+arbeiten|mobile\s+arbeit)\b)",
    re.IGNORECASE,
)


class JoobleScraper(BaseScraper):
    """Fetches German remote jobs from the official Jooble DE POST API."""

    source_name = "jooble"

    def __init__(
        self,
        *,
        profile: CandidateProfile | None = None,
        location: str = DEFAULT_LOCATION,
        page: int = 1,
        results_per_page: int = DEFAULT_RESULTS_PER_PAGE,
        api_key: str | None = None,
        load_env: bool = True,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        if load_env:
            load_dotenv()

        self.profile = profile
        self.location = location.strip() or DEFAULT_LOCATION
        self.page = max(1, page)
        self.results_per_page = results_per_page
        self.api_key = (
            api_key if api_key is not None else os.getenv("JOOBLE_API_KEY", "")
        ).strip()

    def _build_keywords(self) -> str:
        """Derive a concise German/English search keyword phrase from profile.yaml."""
        parts: list[str] = []
        if self.profile is not None:
            if self.profile.must_have_skills:
                parts.append(self.profile.must_have_skills[0])
            elif self.profile.target_roles:
                parts.append(self.profile.target_roles[0])
            if self.profile.remote_only:
                parts.append("Remote")
        return " ".join(parts).strip() or "Softwareentwickler Remote"

    def fetch_jobs(self) -> list[JobPosting]:
        """POST search criteria to Jooble DE or skip cleanly when JOOBLE_API_KEY is unset."""
        if not self.api_key:
            self.skipped = True
            self.skip_reason = "JOOBLE_API_KEY nicht gesetzt"
            self.logger.info(
                "Jooble-Scraper übersprungen: %s. Lege den API-Key in `.env` oder "
                "Streamlit Secrets an, um Jooble DE zu aktivieren.",
                self.skip_reason,
            )
            return []

        self.skipped = False
        self.skip_reason = None

        endpoint = f"{JOOBLE_API_BASE_URL}/{self.api_key}"
        redacted_endpoint = f"{JOOBLE_API_BASE_URL}/***"
        body: dict[str, Any] = {
            "keywords": self._build_keywords(),
            "location": self.location,
            "page": self.page,
            "ResultOnPage": self.results_per_page,
        }

        payload = self._post_json(
            endpoint,
            json_body=body,
            headers={"Content-Type": "application/json"},
            safe_url_for_logs=redacted_endpoint,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ScraperError(
                f"[{self.source_name}] Unexpected Jooble API payload: missing 'jobs' list"
            )

        postings: list[JobPosting] = []
        seen_urls: set[str] = set()
        for raw_job in payload["jobs"]:
            if not isinstance(raw_job, dict):
                continue
            posting = self._parse_job(raw_job)
            if posting is None:
                continue
            url_str = str(posting.url)
            if url_str in seen_urls:
                continue
            seen_urls.add(url_str)
            postings.append(posting)

        return postings

    def _parse_job(self, raw_job: dict[str, Any]) -> JobPosting | None:
        """Convert a single Jooble API job entry into a JobPosting."""
        title = self.clean_html(raw_job.get("title", ""))
        company = str(raw_job.get("company") or "").strip() or "Unbekannt"
        location = str(raw_job.get("location") or "").strip() or self.location
        description = self.clean_html(raw_job.get("snippet"))

        tags: list[str] = []
        for field in ("type", "source"):
            val = raw_job.get(field)
            if isinstance(val, str) and val.strip():
                tags.append(val.strip())

        salary_min, salary_max, salary_currency = parse_salary_text(raw_job.get("salary"))
        if (salary_min is not None or salary_max is not None) and salary_currency is None:
            salary_currency = "EUR"

        combined = f"{title} {location} {description}"
        is_remote = bool(_REMOTE_HINT_RE.search(combined))

        try:
            return JobPosting(
                source=self.source_name,
                external_id=raw_job.get("id"),
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                url=raw_job.get("link", ""),
                description=description,
                tags=tags,
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency=salary_currency,
                published_at=raw_job.get("updated"),
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Jooble job entry (id=%s): %s",
                raw_job.get("id"),
                exc,
            )
            return None
