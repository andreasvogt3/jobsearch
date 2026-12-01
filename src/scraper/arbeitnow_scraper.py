"""Scraper implementation for the public Arbeitnow Job Board API."""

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

ARBEITNOW_API_URL = "https://www.arbeitnow.com/api/job-board-api"


class ArbeitnowScraper(BaseScraper):
    """Fetches jobs from Arbeitnow's public JSON API."""

    source_name = "arbeitnow"

    def __init__(
        self,
        *,
        max_pages: int = 1,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        self.max_pages = max(1, max_pages)

    def fetch_jobs(self) -> list[JobPosting]:
        """Fetch job postings across up to ``max_pages`` pages from Arbeitnow."""
        postings: list[JobPosting] = []
        seen_urls: set[str] = set()
        next_url: str | None = ARBEITNOW_API_URL

        for _ in range(self.max_pages):
            if not next_url:
                break

            payload = self._get_json(next_url)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise ScraperError(
                    f"[{self.source_name}] Unexpected Arbeitnow API payload: missing 'data' list"
                )

            for raw_job in payload["data"]:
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

            links = payload.get("links")
            next_url = links.get("next") if isinstance(links, dict) else None

        return postings

    def _parse_job(self, raw_job: dict[str, Any]) -> JobPosting | None:
        """Convert a single Arbeitnow payload item into a JobPosting."""
        raw_tags: list[str] = []
        for field_name in ("tags", "job_types"):
            values = raw_job.get(field_name)
            if isinstance(values, list):
                raw_tags.extend(str(item) for item in values if item)

        try:
            return JobPosting(
                source=self.source_name,
                external_id=raw_job.get("slug"),
                title=raw_job.get("title", ""),
                company=raw_job.get("company_name", ""),
                location=raw_job.get("location"),
                is_remote=bool(raw_job.get("remote", False)),
                url=raw_job.get("url", ""),
                description=self.clean_html(raw_job.get("description")),
                tags=raw_tags,
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                published_at=raw_job.get("created_at"),
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Arbeitnow job entry (slug=%s): %s",
                raw_job.get("slug"),
                exc,
            )
            return None
