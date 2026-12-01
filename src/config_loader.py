"""YAML profile loader and Pydantic schema validation for candidate profiles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "config" / "profile.yaml"

DEFAULT_ENABLED_SOURCES: tuple[str, ...] = (
    "remotive",
    "arbeitnow",
    "wwr",
    "jobicy",
    "remoteok",
    "arbeitsagentur",
    "adzuna",
    "jooble",
)

SUPPORTED_SOURCES: tuple[str, ...] = (
    *DEFAULT_ENABLED_SOURCES,
    "indeed_de",
)


class CandidateProfile(BaseModel):
    """Configurable applicant profile used to filter, scrape, and score job postings."""

    model_config = ConfigDict(extra="forbid")

    target_roles: list[str] = Field(
        default_factory=list,
        description="Desired job titles or target roles",
    )
    must_have_skills: list[str] = Field(
        default_factory=list,
        description="Mandatory skills required for a match",
    )
    core_skills: list[str] = Field(
        default_factory=list,
        description="High-weight core technologies and frameworks",
    )
    nice_to_have_skills: list[str] = Field(
        default_factory=list,
        description="Bonus skills with lower weight",
    )
    exclude_keywords: list[str] = Field(
        default_factory=list,
        description="Keywords that disqualify or penalize a job listing",
    )
    remote_only: bool = Field(
        default=True,
        description="Restrict search results to remote positions only",
    )
    min_rule_score_for_llm: float = Field(
        default=50.0,
        ge=0.0,
        le=100.0,
        description="Minimum rule-based score required before running optional LLM scoring",
    )
    enabled_sources: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ENABLED_SOURCES),
        description="Enabled job board scraper identifiers",
    )

    @field_validator(
        "target_roles",
        "must_have_skills",
        "core_skills",
        "nice_to_have_skills",
        "exclude_keywords",
        mode="before",
    )
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        """Handle empty YAML sections, trim items, and drop case-insensitive duplicates."""
        if value is None:
            return []
        if not isinstance(value, list):
            raise TypeError("Expected a YAML list of strings")

        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                raise TypeError(
                    f"Expected string entries in profile list, got {type(item).__name__}"
                )
            normalized = item.strip()
            if not normalized:
                continue
            key = normalized.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(normalized)
        return cleaned

    @field_validator("enabled_sources", mode="before")
    @classmethod
    def normalize_enabled_sources(cls, value: Any) -> list[str]:
        """Normalize and validate enabled scraper identifiers."""
        if value is None:
            return []
        if not isinstance(value, list):
            raise TypeError("enabled_sources must be a YAML list of source identifiers")

        cleaned: list[str] = []
        seen: set[str] = set()
        supported = set(SUPPORTED_SOURCES)
        for item in value:
            if not isinstance(item, str):
                raise TypeError(
                    f"Expected string entries in enabled_sources, got {type(item).__name__}"
                )
            source_name = item.strip().lower()
            if not source_name:
                continue
            if source_name not in supported:
                valid_list = ", ".join(SUPPORTED_SOURCES)
                raise ValueError(
                    f"Unknown job source '{source_name}'. Supported sources: {valid_list}"
                )
            if source_name not in seen:
                seen.add(source_name)
                cleaned.append(source_name)
        return cleaned


def parse_profile_yaml(raw_yaml: str | bytes) -> CandidateProfile:
    """Parse and validate a candidate profile from raw YAML text or bytes."""
    text_content = raw_yaml.decode("utf-8") if isinstance(raw_yaml, bytes) else raw_yaml
    raw_data = yaml.safe_load(text_content)

    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, dict):
        raise ValueError(
            f"Profile configuration must be a YAML mapping, got {type(raw_data).__name__}"
        )

    return CandidateProfile.model_validate(raw_data)


def load_profile(profile_path: str | Path = DEFAULT_PROFILE_PATH) -> CandidateProfile:
    """Load and validate a candidate profile from a YAML file.

    Args:
        profile_path: Path to the YAML configuration file.

    Returns:
        Validated ``CandidateProfile`` instance.

    Raises:
        FileNotFoundError: If the configuration file does not exist.
        ValueError: If the YAML file cannot be parsed into a mapping.
        pydantic.ValidationError: If the configuration violates the schema.
    """
    path = Path(profile_path)
    if not path.is_file():
        raise FileNotFoundError(f"Profile configuration not found: {path}")

    return parse_profile_yaml(path.read_text(encoding="utf-8"))


def dump_profile_yaml(profile: CandidateProfile) -> str:
    """Serialize a validated CandidateProfile into readable YAML."""
    validated = CandidateProfile.model_validate(profile.model_dump())
    return yaml.safe_dump(
        validated.model_dump(),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def save_profile(
    profile: CandidateProfile,
    profile_path: str | Path = DEFAULT_PROFILE_PATH,
) -> Path:
    """Validate and persist a CandidateProfile to a YAML file."""
    path = Path(profile_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_profile_yaml(profile), encoding="utf-8")
    return path
