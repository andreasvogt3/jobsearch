"""Scraper implementation for the public Remotive remote-jobs API."""

from __future__ import annotations

import logging
from typing import Any

import requests
from pydantic import ValidationError

from src.models import JobListing
from src.scraper.base import BaseScraper, clean_html

logger = logging.getLogger(__name__)

REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs"
DEFAULT_CATEGORY = "software-dev"
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_USER_AGENT = "jobsearch-bot/0.1 (+https://github.com/andreasvogt3/jobsearch)"


class RemotiveScraper(BaseScraper):
    """Fetches remote software developer jobs from the public Remotive API."""

    source_name = "remotive"

    def __init__(
        self,
        category: str = DEFAULT_CATEGORY,
        limit: int | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        session: requests.Session | None = None,
    ) -> None:
        self.category = category
        self.limit = limit
        self.timeout = timeout
        self._session = session or requests.Session()

    def fetch_jobs(self) -> list[JobListing]:
        """Request current jobs from Remotive and return validated JobListing objects."""
        params: dict[str, Any] = {"category": self.category}
        if self.limit is not None:
            params["limit"] = self.limit

        response = self._session.get(
            REMOTIVE_API_URL,
            params=params,
            headers={"User-Agent": DEFAULT_USER_AGENT},
            timeout=self.timeout,
        )
        response.raise_for_status()

        payload = response.json()
        raw_jobs = payload.get("jobs")
        if not isinstance(raw_jobs, list):
            raise ValueError("Unexpected Remotive API response format: missing 'jobs' list")

        listings: list[JobListing] = []
        for raw_job in raw_jobs:
            if not isinstance(raw_job, dict):
                continue
            listing = self._parse_job(raw_job)
            if listing is not None:
                listings.append(listing)

        return listings

    def _parse_job(self, raw_job: dict[str, Any]) -> JobListing | None:
        """Transform a single Remotive API payload entry into a JobListing."""
        try:
            return JobListing(
                title=raw_job.get("title", ""),
                company=raw_job.get("company_name", ""),
                url=raw_job.get("url", ""),
                description=clean_html(raw_job.get("description")),
                tags=raw_job.get("tags") or [],
                published_at=raw_job.get("publication_date"),
                source=self.source_name,
                location=raw_job.get("candidate_required_location"),
                salary=raw_job.get("salary"),
                category=raw_job.get("category"),
                job_type=raw_job.get("job_type"),
            )
        except ValidationError as exc:
            logger.warning(
                "Skipping invalid Remotive job entry (id=%s): %s",
                raw_job.get("id"),
                exc,
            )
            return None
