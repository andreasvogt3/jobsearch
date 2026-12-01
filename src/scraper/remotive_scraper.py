"""Scraper implementation for the public Remotive remote-jobs API."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
import requests

from src.models import JobPosting
from src.scraper.base_scraper import (
    BaseScraper,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_USER_AGENT,
    ScraperError,
    parse_salary_text,
)

REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs"
DEFAULT_CATEGORY = "software-dev"


class RemotiveScraper(BaseScraper):
    """Fetches remote software developer jobs from the public Remotive API."""

    source_name = "remotive"

    def __init__(
        self,
        category: str = DEFAULT_CATEGORY,
        limit: int | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        self.category = category
        self.limit = limit

    def fetch_jobs(self) -> list[JobPosting]:
        """Request current jobs from Remotive and return validated JobPosting objects."""
        params: dict[str, Any] = {"category": self.category}
        if self.limit is not None:
            params["limit"] = self.limit

        payload = self._get_json(REMOTIVE_API_URL, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ScraperError(
                f"[{self.source_name}] Unexpected Remotive API payload: missing 'jobs' list"
            )

        postings: list[JobPosting] = []
        for raw_job in payload["jobs"]:
            if not isinstance(raw_job, dict):
                continue
            posting = self._parse_job(raw_job)
            if posting is not None:
                postings.append(posting)

        return postings

    def _parse_job(self, raw_job: dict[str, Any]) -> JobPosting | None:
        """Transform a single Remotive API payload entry into a JobPosting."""
        salary_min, salary_max, salary_currency = parse_salary_text(raw_job.get("salary"))
        try:
            return JobPosting(
                source=self.source_name,
                external_id=raw_job.get("id"),
                title=raw_job.get("title", ""),
                company=raw_job.get("company_name", ""),
                location=raw_job.get("candidate_required_location"),
                is_remote=True,
                url=raw_job.get("url", ""),
                description=self.clean_html(raw_job.get("description")),
                tags=raw_job.get("tags") or [],
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency=salary_currency,
                published_at=raw_job.get("publication_date"),
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Remotive job entry (id=%s): %s",
                raw_job.get("id"),
                exc,
            )
            return None
