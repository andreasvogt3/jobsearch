"""Domain models shared across scrapers, persistence, scoring, and UI."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class JobListing(BaseModel):
    """Structured representation of a scraped remote job listing."""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(..., min_length=1, description="Job title")
    company: str = Field(..., min_length=1, description="Hiring company name")
    url: HttpUrl = Field(..., description="Canonical URL of the job posting")
    description: str = Field(
        default="",
        description="Plain-text job description with HTML tags removed",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Normalized skill or category tags associated with the job",
    )
    published_at: datetime | None = Field(
        default=None,
        description="Publication timestamp of the job listing",
    )
    source: str = Field(
        default="remotive",
        min_length=1,
        description="Identifier of the scraper/source that produced this listing",
    )
    location: str | None = Field(
        default=None,
        description="Candidate required location or timezone constraints",
    )
    salary: str | None = Field(
        default=None,
        description="Optional salary information if provided by the source",
    )
    category: str | None = Field(
        default=None,
        description="Job category reported by the source",
    )
    job_type: str | None = Field(
        default=None,
        description="Employment type (e.g. full_time, contract)",
    )

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> list[str]:
        """Ensure tags are a clean list of non-empty strings without duplicates."""
        if value is None:
            return []
        if not isinstance(value, list):
            raise TypeError("tags must be a list of strings")

        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            text = str(item).strip()
            if not text:
                continue
            key = text.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(text)
        return cleaned

    @field_validator("published_at", mode="before")
    @classmethod
    def normalize_published_at(cls, value: Any) -> Any:
        """Treat blank publication date strings as None."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("location", "salary", "category", "job_type", mode="before")
    @classmethod
    def empty_str_to_none(cls, value: Any) -> Any:
        """Convert empty optional metadata strings to None."""
        if isinstance(value, str) and not value.strip():
            return None
        return value
