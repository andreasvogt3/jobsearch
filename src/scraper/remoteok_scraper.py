"""Scraper implementation for the public RemoteOK JSON feed."""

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
)

REMOTEOK_API_URL = "https://remoteok.com/api"


class RemoteOKScraper(BaseScraper):
    """Fetches remote job listings from the public RemoteOK JSON API."""

    source_name = "remoteok"

    def __init__(
        self,
        *,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)

    def fetch_jobs(self) -> list[JobPosting]:
        """Fetch RemoteOK listings, skipping the leading legal-notice element."""
        payload = self._get_json(REMOTEOK_API_URL)
        if not isinstance(payload, list):
            raise ScraperError(
                f"[{self.source_name}] Unexpected RemoteOK API payload: expected JSON list"
            )

        # Element 0 of RemoteOK's API response is always a legal notice metadata object.
        job_entries = payload[1:] if payload else []

        postings: list[JobPosting] = []
        for raw_job in job_entries:
            if not isinstance(raw_job, dict):
                continue
            if "legal" in raw_job and "position" not in raw_job:
                continue
            posting = self._parse_job(raw_job)
            if posting is not None:
                postings.append(posting)

        return postings

    def _parse_job(self, raw_job: dict[str, Any]) -> JobPosting | None:
        """Convert a single RemoteOK JSON object into a JobPosting."""
        salary_min = raw_job.get("salary_min")
        salary_max = raw_job.get("salary_max")
        has_salary = bool(
            (isinstance(salary_min, (int, float)) and salary_min > 0)
            or (isinstance(salary_max, (int, float)) and salary_max > 0)
        )

        url = raw_job.get("url") or raw_job.get("apply_url") or ""
        location = raw_job.get("location") or "Worldwide"

        try:
            return JobPosting(
                source=self.source_name,
                external_id=raw_job.get("id") or raw_job.get("slug"),
                title=raw_job.get("position", ""),
                company=raw_job.get("company", ""),
                location=location,
                is_remote=True,
                url=url,
                description=self.clean_html(raw_job.get("description")),
                tags=raw_job.get("tags") or [],
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency="USD" if has_salary else None,
                published_at=raw_job.get("date") or raw_job.get("epoch"),
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid RemoteOK job entry (id=%s): %s",
                raw_job.get("id"),
                exc,
            )
            return None
