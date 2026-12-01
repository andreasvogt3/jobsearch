"""Abstract BaseScraper interface, HTTP helpers, and HTML/salary normalization."""

from __future__ import annotations

from abc import ABC, abstractmethod
import html
import logging
import re
from typing import Any

from bs4 import BeautifulSoup
import requests

from src.models import JobPosting

DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_USER_AGENT = "jobsearch/0.2 (+https://github.com/andreasvogt3/jobsearch)"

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

_CURRENCY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(€|\bEUR\b)", re.IGNORECASE), "EUR"),
    (re.compile(r"(£|\bGBP\b)", re.IGNORECASE), "GBP"),
    (re.compile(r"(\bCHF\b)", re.IGNORECASE), "CHF"),
    (re.compile(r"(\bCAD\b|C\$)", re.IGNORECASE), "CAD"),
    (re.compile(r"(\bAUD\b|A\$)", re.IGNORECASE), "AUD"),
    (re.compile(r"(\$|\bUSD\b)", re.IGNORECASE), "USD"),
)
_SALARY_NUMBER_RE = re.compile(r"(\d[\d,\.]*)\s*([kK])?")


class ScraperError(RuntimeError):
    """Raised when a scraper encounters an unrecoverable network or payload error."""


def clean_html(raw_html: str | None) -> str:
    """Strip HTML markup and normalize whitespace while preserving readable line breaks."""
    if not raw_html:
        return ""

    # Unescape double-escaped HTML occasionally returned by RSS feeds/APIs
    decoded = html.unescape(raw_html)
    soup = BeautifulSoup(decoded, "html.parser")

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


def _parse_numeric_token(raw_number: str, has_k_suffix: bool) -> float | None:
    """Parse EU/US formatted salary tokens like '120,000', '75.000', or '95k'."""
    token = raw_number.strip()
    if not token:
        return None

    if "," in token and "." in token:
        # Assume whichever separator appears last is the decimal separator
        if token.rfind(",") > token.rfind("."):
            token = token.replace(".", "").replace(",", ".")
        else:
            token = token.replace(",", "")
    elif "," in token:
        parts = token.split(",")
        if len(parts[-1]) == 3 and all(p.isdigit() for p in parts):
            token = "".join(parts)
        else:
            token = token.replace(",", ".")
    elif "." in token:
        parts = token.split(".")
        if len(parts[-1]) == 3 and all(p.isdigit() for p in parts):
            token = "".join(parts)

    try:
        value = float(token)
    except ValueError:
        return None

    if has_k_suffix:
        value *= 1000.0
    return value if value > 0 else None


def parse_salary_text(
    raw_salary: str | None,
) -> tuple[float | None, float | None, str | None]:
    """Extract (salary_min, salary_max, salary_currency) from free-form salary text."""
    if not raw_salary or not raw_salary.strip():
        return None, None, None

    text = raw_salary.strip()
    currency: str | None = None
    for pattern, code in _CURRENCY_PATTERNS:
        if pattern.search(text):
            currency = code
            break

    numbers: list[float] = []
    for match in _SALARY_NUMBER_RE.finditer(text):
        parsed = _parse_numeric_token(match.group(1), bool(match.group(2)))
        if parsed is not None:
            numbers.append(parsed)

    if not numbers:
        return None, None, None
    if len(numbers) == 1:
        return numbers[0], numbers[0], currency
    return min(numbers[0], numbers[1]), max(numbers[0], numbers[1]), currency


class BaseScraper(ABC):
    """Abstract base class for modular multi-source job scrapers."""

    source_name: str = "unknown"

    def __init__(
        self,
        *,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        self.timeout = timeout
        self.user_agent = user_agent
        self.session = session or requests.Session()
        self.logger = logging.getLogger(f"jobsearch.scraper.{self.source_name}")
        self.skipped: bool = False
        self.skip_reason: str | None = None

    def _build_headers(self, extra_headers: dict[str, str] | None = None) -> dict[str, str]:
        """Build default request headers including the custom User-Agent."""
        headers = {"User-Agent": self.user_agent}
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _request(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> requests.Response:
        """Execute an HTTP GET request with timeout, User-Agent, and error handling."""
        try:
            response = self.session.get(
                url,
                params=params,
                headers=self._build_headers(headers),
                timeout=self.timeout,
            )
            response.raise_for_status()
            return response
        except requests.Timeout as exc:
            raise ScraperError(
                f"[{self.source_name}] Request timed out after {self.timeout}s: {url}"
            ) from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise ScraperError(
                f"[{self.source_name}] HTTP {status} error for {url}"
            ) from exc
        except requests.RequestException as exc:
            raise ScraperError(
                f"[{self.source_name}] Network error while requesting {url}: {exc}"
            ) from exc

    def _get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Fetch and decode a JSON response from the given URL."""
        response = self._request(url, params=params, headers=headers)
        try:
            return response.json()
        except ValueError as exc:
            raise ScraperError(
                f"[{self.source_name}] Failed to decode JSON response from {url}: {exc}"
            ) from exc

    def _post_json(
        self,
        url: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
        safe_url_for_logs: str | None = None,
    ) -> Any:
        """Send an HTTP POST JSON request with timeout, User-Agent, and safe error logging."""
        log_url = safe_url_for_logs or url
        try:
            response = self.session.post(
                url,
                json=json_body,
                headers=self._build_headers(headers),
                timeout=self.timeout,
            )
            response.raise_for_status()
        except requests.Timeout as exc:
            raise ScraperError(
                f"[{self.source_name}] POST request timed out after {self.timeout}s: {log_url}"
            ) from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            raise ScraperError(
                f"[{self.source_name}] HTTP {status} error for {log_url}"
            ) from exc
        except requests.RequestException as exc:
            raise ScraperError(
                f"[{self.source_name}] Network error while posting to {log_url}: {exc}"
            ) from exc

        try:
            return response.json()
        except ValueError as exc:
            raise ScraperError(
                f"[{self.source_name}] Failed to decode JSON response from {log_url}: {exc}"
            ) from exc

    def _get_text(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        """Fetch raw text content (e.g. RSS/XML feeds) from the given URL."""
        response = self._request(url, params=params, headers=headers)
        return response.text

    @staticmethod
    def clean_html(raw_html: str | None) -> str:
        """Clean HTML content using BeautifulSoup."""
        return clean_html(raw_html)

    @abstractmethod
    def fetch_jobs(self) -> list[JobPosting]:
        """Fetch and return normalized JobPosting objects from this source."""
