"""YAML profile loader and Pydantic schema validation for candidate profiles."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "config" / "profile.yaml"


class CandidateProfile(BaseModel):
    """Configurable applicant profile used to filter and score job listings."""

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
                raise TypeError(f"Expected string entries in profile list, got {type(item).__name__}")
            normalized = item.strip()
            if not normalized:
                continue
            key = normalized.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(normalized)
        return cleaned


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

    with path.open("r", encoding="utf-8") as handle:
        raw_data = yaml.safe_load(handle)

    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, dict):
        raise ValueError(
            f"Profile configuration must be a YAML mapping, got {type(raw_data).__name__}"
        )

    return CandidateProfile.model_validate(raw_data)
