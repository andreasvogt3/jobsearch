"""Base scraper interface and shared HTML sanitization helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
import re

from bs4 import BeautifulSoup

from src.models import JobListing

_BLOCK_TAGS = (
    "p",
    "div",
    "li",
    "ul",
    "ol",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "tr",
    "section",
    "article",
    "blockquote",
    "header",
    "footer",
    "hr",
)
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t\f\v]+")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")


def clean_html(raw_html: str | None) -> str:
    """Strip HTML markup and normalize whitespace while keeping readable line breaks."""
    if not raw_html:
        return ""

    soup = BeautifulSoup(raw_html, "html.parser")

    for removable in soup(["script", "style", "noscript"]):
        removable.decompose()

    for br in soup.find_all("br"):
        br.replace_with("\n")

    for block in soup.find_all(_BLOCK_TAGS):
        block.insert_before("\n")
        block.append("\n")

    for cell in soup.find_all(["td", "th"]):
        cell.append(" ")

    text = soup.get_text()
    text = text.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")

    normalized_lines = [
        _HORIZONTAL_SPACE_RE.sub(" ", line).strip() for line in text.split("\n")
    ]
    cleaned = "\n".join(normalized_lines)
    cleaned = _EXCESS_NEWLINES_RE.sub("\n\n", cleaned)
    return cleaned.strip()


class BaseScraper(ABC):
    """Abstract base class for modular job board scrapers."""

    source_name: str = "unknown"

    @abstractmethod
    def fetch_jobs(self) -> list[JobListing]:
        """Fetch and return normalized job listings from this source."""
