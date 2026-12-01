"""Scraper implementation for We Work Remotely RSS feeds."""

from __future__ import annotations

from collections.abc import Sequence
import html
from typing import Any

import feedparser
from pydantic import ValidationError
import requests

from src.models import JobPosting
from src.scraper.base_scraper import (
    BaseScraper,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_USER_AGENT,
    ScraperError,
)

DEFAULT_WWR_FEED_URLS: tuple[str, ...] = (
    "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
)


class WWRScraper(BaseScraper):
    """Fetches remote programming jobs from We Work Remotely RSS feeds."""

    source_name = "wwr"

    def __init__(
        self,
        *,
        feed_urls: Sequence[str] = DEFAULT_WWR_FEED_URLS,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        self.feed_urls = tuple(feed_urls)

    def fetch_jobs(self) -> list[JobPosting]:
        """Download and parse all configured WWR RSS feeds into JobPosting objects."""
        postings: list[JobPosting] = []
        seen_urls: set[str] = set()
        errors: list[str] = []

        for feed_url in self.feed_urls:
            try:
                xml_content = self._get_text(feed_url)
            except ScraperError as exc:
                self.logger.warning("Failed to fetch WWR feed %s: %s", feed_url, exc)
                errors.append(str(exc))
                continue

            parsed_feed = feedparser.parse(xml_content)
            if parsed_feed.bozo and not parsed_feed.entries:
                err_msg = f"[{self.source_name}] Invalid RSS XML from {feed_url}: {parsed_feed.bozo_exception}"
                self.logger.warning(err_msg)
                errors.append(err_msg)
                continue

            for entry in parsed_feed.entries:
                posting = self._parse_entry(entry)
                if posting is None:
                    continue
                url_str = str(posting.url)
                if url_str in seen_urls:
                    continue
                seen_urls.add(url_str)
                postings.append(posting)

        if errors and not postings and len(errors) == len(self.feed_urls):
            raise ScraperError("; ".join(errors))

        return postings

    @staticmethod
    def _split_company_and_title(raw_title: str) -> tuple[str, str]:
        """Split WWR RSS titles formatted as 'Company: Job Title'."""
        decoded = html.unescape(raw_title).strip()
        if ":" in decoded:
            company, title = decoded.split(":", 1)
            company = company.strip()
            title = title.strip()
            if company and title:
                return company, title
        return "Unknown", decoded

    def _parse_entry(self, entry: Any) -> JobPosting | None:
        """Convert a single feedparser RSS entry into a JobPosting."""
        raw_title = str(entry.get("title") or "").strip()
        company, title = self._split_company_and_title(raw_title)

        url = str(entry.get("link") or entry.get("id") or "").strip()
        external_id = str(entry.get("id") or entry.get("guid") or url).strip() or None

        location_parts: list[str] = []
        region = str(entry.get("region") or "").strip()
        if region:
            location_parts.append(html.unescape(region))
        else:
            for field in ("country", "state"):
                value = str(entry.get(field) or "").strip()
                if value:
                    location_parts.append(html.unescape(value))
        location = ", ".join(location_parts) if location_parts else "Remote"

        tags: list[str] = []
        raw_skills = str(entry.get("skills") or "").strip()
        if raw_skills:
            tags.extend(
                html.unescape(skill).strip()
                for skill in raw_skills.split(",")
                if skill.strip()
            )
        for field in ("category", "type"):
            value = str(entry.get(field) or "").strip()
            if value:
                tags.append(html.unescape(value))
        for tag_obj in entry.get("tags") or []:
            term = str(tag_obj.get("term") or "").strip() if isinstance(tag_obj, dict) else ""
            if term:
                tags.append(html.unescape(term))

        raw_description = entry.get("summary") or entry.get("description") or ""
        published_value = entry.get("published") or entry.get("published_parsed")

        try:
            return JobPosting(
                source=self.source_name,
                external_id=external_id,
                title=title,
                company=company,
                location=location,
                is_remote=True,
                url=url,
                description=self.clean_html(raw_description),
                tags=tags,
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                published_at=published_value,
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid WWR RSS entry (link=%s): %s",
                url,
                exc,
            )
            return None
