"""Unified domain models shared across scrapers, persistence, scoring, and UI."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator


def parse_timestamp(value: Any) -> datetime | None:
    """Parse ISO-8601, RFC-2822, Unix epoch, or struct_time values into datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, time.struct_time):
        return datetime.fromtimestamp(time.mktime(value), tz=timezone.utc)
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        # Handle millisecond epochs defensively
        epoch = value / 1000.0 if value > 1e11 else float(value)
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        # Numeric string epoch
        if text.isdigit():
            return parse_timestamp(int(text))
        # ISO-8601 (including trailing Z)
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            return datetime.fromisoformat(iso_candidate)
        except ValueError:
            pass
        # RFC-2822 (common in RSS feeds like We Work Remotely)
        try:
            return parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    return None


class JobPosting(BaseModel):
    """Unified, source-agnostic representation of a scraped job posting."""

    model_config = ConfigDict(str_strip_whitespace=True)

    source: str = Field(..., min_length=1, description="Identifier of the job source")
    external_id: str | None = Field(
        default=None,
        description="Unique identifier assigned by the source platform",
    )
    title: str = Field(..., min_length=1, description="Job title")
    company: str = Field(..., min_length=1, description="Hiring company name")
    location: str | None = Field(
        default=None,
        description="Job location or geographic/timezone restriction",
    )
    is_remote: bool = Field(
        default=True,
        description="Whether the role supports remote work",
    )
    url: HttpUrl = Field(..., description="Canonical URL of the job posting")
    description: str = Field(
        default="",
        description="Plain-text job description with HTML tags removed",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Normalized skill, category, or employment tags",
    )
    salary_min: float | None = Field(
        default=None,
        ge=0,
        description="Minimum salary if provided by the source",
    )
    salary_max: float | None = Field(
        default=None,
        ge=0,
        description="Maximum salary if provided by the source",
    )
    salary_currency: str | None = Field(
        default=None,
        description="ISO currency code for salary figures (e.g. EUR, USD)",
    )
    published_at: datetime | None = Field(
        default=None,
        description="Publication timestamp of the job posting",
    )

    @field_validator("source", mode="before")
    @classmethod
    def normalize_source(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("external_id", mode="before")
    @classmethod
    def normalize_external_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("location", mode="before")
    @classmethod
    def normalize_location(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str]:
        """Ensure tags are a clean list of non-empty strings without duplicates."""
        if value is None:
            return []
        if isinstance(value, str):
            raw_items = [part for part in value.split(",")]
        elif isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            raise TypeError("tags must be a list of strings")

        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            if item is None:
                continue
            text = str(item).strip()
            if not text:
                continue
            key = text.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(text)
        return cleaned

    @field_validator("salary_min", "salary_max", mode="before")
    @classmethod
    def normalize_salary_value(cls, value: Any) -> float | None:
        """Convert blank or zero salary values (e.g. RemoteOK defaults) to None."""
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, str):
            stripped = value.strip().replace(",", "")
            if not stripped:
                return None
            try:
                numeric = float(stripped)
            except ValueError:
                return None
        elif isinstance(value, (int, float)):
            numeric = float(value)
        else:
            return None
        return numeric if numeric > 0 else None

    @field_validator("salary_currency", mode="before")
    @classmethod
    def normalize_currency(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip().upper()
        return text or None

    @field_validator("published_at", mode="before")
    @classmethod
    def normalize_published_at(cls, value: Any) -> datetime | None:
        return parse_timestamp(value)

    @model_validator(mode="after")
    def normalize_salary_range(self) -> JobPosting:
        """Ensure salary_min <= salary_max and clear orphan currency codes."""
        if (
            self.salary_min is not None
            and self.salary_max is not None
            and self.salary_min > self.salary_max
        ):
            self.salary_min, self.salary_max = self.salary_max, self.salary_min
        if self.salary_min is None and self.salary_max is None:
            self.salary_currency = None
        return self


VALID_JOB_STATUSES: tuple[str, ...] = ("new", "saved", "applied", "rejected")


class ScoredJob(JobPosting):
    """Persisted JobPosting enriched with scoring outputs and workflow status."""

    id: int = Field(..., description="Primary key in the local SQLite database")
    rule_score: float | None = Field(default=None, ge=0.0, le=100.0)
    llm_score: float | None = Field(default=None, ge=0.0, le=100.0)
    final_score: float | None = Field(default=None, ge=0.0, le=100.0)
    matched_skills: dict[str, list[str]] = Field(default_factory=dict)
    llm_summary: str | None = None
    llm_pros: list[str] = Field(default_factory=list)
    llm_cons: list[str] = Field(default_factory=list)
    workation_friendly: bool | None = None
    disqualified: bool = False
    disqualification_reason: str | None = None
    scored_at: datetime | None = None
    status: str = Field(default="new")


# Backwards-compatible alias for earlier imports
JobListing = JobPosting
