"""Scraper implementation for the public Jobicy v2 remote-jobs API."""

from __future__ import annotations

import html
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

JOBICY_API_URL = "https://jobicy.com/api/v2/remote-jobs"
DEFAULT_COUNT = 50


class JobicyScraper(BaseScraper):
    """Fetches remote job postings from the Jobicy v2 JSON API."""

    source_name = "jobicy"

    def __init__(
        self,
        *,
        count: int = DEFAULT_COUNT,
        geo: str | None = None,
        industry: str | None = None,
        tag: str | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        self.count = count
        self.geo = geo
        self.industry = industry
        self.tag = tag

    def fetch_jobs(self) -> list[JobPosting]:
        """Fetch remote job listings from Jobicy and convert them into JobPostings."""
        params: dict[str, Any] = {"count": self.count}
        if self.geo:
            params["geo"] = self.geo
        if self.industry:
            params["industry"] = self.industry
        if self.tag:
            params["tag"] = self.tag

        payload = self._get_json(JOBICY_API_URL, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise ScraperError(
                f"[{self.source_name}] Unexpected Jobicy API payload: missing 'jobs' list"
            )

        postings: list[JobPosting] = []
        for raw_job in payload["jobs"]:
            if not isinstance(raw_job, dict):
                continue
            posting = self._parse_job(raw_job)
            if posting is not None:
                postings.append(posting)

        return postings

    @staticmethod
    def _extract_tags(raw_job: dict[str, Any]) -> list[str]:
        """Collect industry, employment type, and seniority tags from Jobicy fields."""
        tags: list[str] = []
        for field_name in ("jobIndustry", "jobType", "jobLevel"):
            value = raw_job.get(field_name)
            if isinstance(value, list):
                for item in value:
                    if item:
                        tags.append(html.unescape(str(item)).strip())
            elif isinstance(value, str) and value.strip():
                tags.append(html.unescape(value).strip())
        return tags

    def _parse_job(self, raw_job: dict[str, Any]) -> JobPosting | None:
        """Convert a single Jobicy payload entry into a JobPosting."""
        title = html.unescape(str(raw_job.get("jobTitle") or "")).strip()
        company = html.unescape(str(raw_job.get("companyName") or "")).strip()
        raw_geo = raw_job.get("jobGeo")
        location = html.unescape(str(raw_geo)).strip() if raw_geo else None

        salary_min = raw_job.get("salaryMin")
        if salary_min is None:
            salary_min = raw_job.get("annualSalaryMin")
        salary_max = raw_job.get("salaryMax")
        if salary_max is None:
            salary_max = raw_job.get("annualSalaryMax")

        raw_description = raw_job.get("jobDescription") or raw_job.get("jobExcerpt") or ""

        try:
            return JobPosting(
                source=self.source_name,
                external_id=raw_job.get("id"),
                title=title,
                company=company,
                location=location,
                is_remote=True,
                url=raw_job.get("url", ""),
                description=self.clean_html(raw_description),
                tags=self._extract_tags(raw_job),
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency=raw_job.get("salaryCurrency"),
                published_at=raw_job.get("pubDate"),
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Jobicy job entry (id=%s): %s",
                raw_job.get("id"),
                exc,
            )
            return None
