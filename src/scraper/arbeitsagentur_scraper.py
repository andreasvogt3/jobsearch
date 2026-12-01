"""Scraper implementation for the Bundesagentur für Arbeit Jobsuche API (v6 + jobdetails)."""

from __future__ import annotations

import base64
import re
from typing import Any

from pydantic import ValidationError
import requests

from src.config_loader import CandidateProfile
from src.models import JobPosting
from src.scraper.base_scraper import (
    BaseScraper,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_USER_AGENT,
    ScraperError,
)

ARBEITSAGENTUR_API_URL = (
    "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobs"
)
ARBEITSAGENTUR_API_URL_V6 = (
    "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
)
ARBEITSAGENTUR_JOBDETAILS_URL = (
    "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/{encoded_refnr}"
)
ARBEITSAGENTUR_WEB_DETAIL_URL = (
    "https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}"
)
ARBEITSAGENTUR_API_KEY = "jobboerse-jobsuche"
DEFAULT_BERUFSFELD = "Informatik"
DEFAULT_PUBLISHED_SINCE_DAYS = 14

_REMOTE_HINT_RE = re.compile(
    r"(?:100\s*%\s*(?:remote|home[\s-]?office)|"
    r"\b(?:remote|homeoffice|home[\s-]office|telearbeit|heimarbeit|"
    r"ortsunabh(?:ä|ae)ngig(?:es?\s+arbeiten)?|"
    r"deutschlandweit\s+remote|bundesweit\s+remote|"
    r"mobiles?\s+arbeiten|mobile\s+arbeit)\b)",
    re.IGNORECASE,
)


class ArbeitsagenturScraper(BaseScraper):
    """Fetches German IT/remote jobs from the Bundesagentur für Arbeit API."""

    source_name = "arbeitsagentur"

    def __init__(
        self,
        *,
        profile: CandidateProfile | None = None,
        search_terms: list[str] | None = None,
        berufsfeld: str | None = DEFAULT_BERUFSFELD,
        published_since_days: int | None = DEFAULT_PUBLISHED_SINCE_DAYS,
        size: int = 25,
        max_terms: int = 3,
        fetch_details: bool = True,
        max_detail_fetches: int | None = 50,
        api_url: str = ARBEITSAGENTUR_API_URL_V6,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
        session: requests.Session | None = None,
    ) -> None:
        super().__init__(timeout=timeout, user_agent=user_agent, session=session)
        self.profile = profile
        self.search_terms = search_terms
        self.berufsfeld = berufsfeld
        self.published_since_days = published_since_days
        self.size = size
        self.max_terms = max(1, max_terms)
        self.fetch_details = fetch_details
        self.max_detail_fetches = max_detail_fetches
        self.api_url = api_url
        self._api_headers = {
            "X-API-Key": ARBEITSAGENTUR_API_KEY,
            "Accept": "application/json",
        }

    def _resolve_search_terms(self) -> list[str]:
        """Derive concise search queries from explicit terms or profile.yaml."""
        if self.search_terms:
            return [term.strip() for term in self.search_terms if term.strip()][: self.max_terms]

        terms: list[str] = []
        seen: set[str] = set()
        if self.profile is not None:
            for candidate in (*self.profile.must_have_skills, *self.profile.target_roles):
                cleaned = candidate.strip()
                if cleaned and cleaned.casefold() not in seen:
                    seen.add(cleaned.casefold())
                    terms.append(cleaned)
                    if len(terms) >= self.max_terms:
                        break

        return terms or ["Softwareentwickler"]

    def _is_remote_only(self) -> bool:
        return self.profile.remote_only if self.profile is not None else True

    def _build_v6_params(
        self,
        term: str,
        *,
        remote_only: bool,
        include_berufsfeld: bool,
    ) -> dict[str, Any]:
        query_term = term
        if remote_only and "remote" not in term.casefold():
            query_term = f"{term} Remote"

        params: dict[str, Any] = {
            "was": query_term,
            "angebotsart": 1,
            "size": self.size,
            "page": 1,
        }
        if include_berufsfeld and self.berufsfeld:
            params["berufsfeld"] = self.berufsfeld
        if self.published_since_days is not None:
            params["veroeffentlichtseit"] = self.published_since_days
        return params

    def _query_endpoint(
        self,
        term: str,
        *,
        use_v6: bool,
        remote_only: bool,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Run a search query against v6 (or v4 with automatic v6 fallback)."""
        if not use_v6:
            params: dict[str, Any] = {
                "was": term,
                "angebotsart": 1,
                "size": self.size,
                "page": 1,
            }
            if remote_only:
                params["arbeitszeit"] = "ho"
            if self.berufsfeld:
                params["berufsfeld"] = self.berufsfeld
            if self.published_since_days is not None:
                params["veroeffentlichtseit"] = self.published_since_days

            try:
                payload = self._get_json(
                    self.api_url,
                    params=params,
                    headers=self._api_headers,
                )
                return self._extract_items(payload), False
            except ScraperError as exc:
                if self.api_url == ARBEITSAGENTUR_API_URL and (
                    "HTTP 403" in str(exc) or "HTTP 404" in str(exc)
                ):
                    self.logger.info(
                        "Arbeitsagentur v4-Endpunkt nicht mehr verfügbar (%s); wechsle auf v6-Endpunkt.",
                        exc,
                    )
                    return self._query_endpoint(term, use_v6=True, remote_only=remote_only)
                raise

        v6_url = (
            self.api_url
            if self.api_url != ARBEITSAGENTUR_API_URL
            else ARBEITSAGENTUR_API_URL_V6
        )
        params = self._build_v6_params(
            term,
            remote_only=remote_only,
            include_berufsfeld=bool(self.berufsfeld),
        )
        payload = self._get_json(v6_url, params=params, headers=self._api_headers)
        items = self._extract_items(payload)

        # English role titles sometimes match 0 rows when combined with berufsfeld=Informatik;
        # retry once without berufsfeld while preserving recency & remote query filters.
        if not items and self.berufsfeld:
            relaxed_params = self._build_v6_params(
                term,
                remote_only=remote_only,
                include_berufsfeld=False,
            )
            payload = self._get_json(v6_url, params=relaxed_params, headers=self._api_headers)
            items = self._extract_items(payload)

        return items, True

    @staticmethod
    def _extract_items(payload: Any) -> list[dict[str, Any]]:
        """Extract job rows from either v4 ('stellenangebote') or v6 ('ergebnisliste')."""
        if not isinstance(payload, dict):
            return []
        for key in ("stellenangebote", "ergebnisliste"):
            items = payload.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
        return []

    def _fetch_job_details(self, refnr: str) -> dict[str, Any] | None:
        """Fetch full job details from /pc/v4/jobdetails/{base64(refnr)}."""
        encoded_ref = base64.b64encode(refnr.encode("utf-8")).decode("ascii")
        detail_url = ARBEITSAGENTUR_JOBDETAILS_URL.format(encoded_refnr=encoded_ref)
        try:
            detail_payload = self._get_json(detail_url, headers=self._api_headers)
        except ScraperError as exc:
            self.logger.debug("Detailabruf für %s fehlgeschlagen: %s", refnr, exc)
            return None

        return detail_payload if isinstance(detail_payload, dict) else None

    def fetch_jobs(self) -> list[JobPosting]:
        """Query Bundesagentur für Arbeit and enrich matches with full job details."""
        terms = self._resolve_search_terms()
        remote_only = self._is_remote_only()
        use_v6 = self.api_url != ARBEITSAGENTUR_API_URL

        postings: list[JobPosting] = []
        seen_keys: set[str] = set()
        detail_fetches_done = 0

        for term in terms:
            items, use_v6 = self._query_endpoint(
                term,
                use_v6=use_v6,
                remote_only=remote_only,
            )

            for raw_job in items:
                refnr = str(
                    raw_job.get("referenznummer") or raw_job.get("refnr") or ""
                ).strip()
                dedup_key = refnr or str(raw_job.get("externeUrl") or "")
                if dedup_key and dedup_key in seen_keys:
                    continue

                detail_payload: dict[str, Any] | None = None
                within_limit = (
                    self.max_detail_fetches is None
                    or detail_fetches_done < self.max_detail_fetches
                )
                if self.fetch_details and refnr and within_limit:
                    detail_fetches_done += 1
                    detail_payload = self._fetch_job_details(refnr)

                posting = self._parse_job(
                    raw_job,
                    detail_payload=detail_payload,
                    queried_homeoffice=remote_only and not use_v6,
                )
                if posting is None:
                    continue
                if dedup_key:
                    seen_keys.add(dedup_key)
                seen_keys.add(str(posting.url))
                postings.append(posting)

        return postings

    @staticmethod
    def _extract_location(raw_job: dict[str, Any]) -> str | None:
        """Format location from v4 'arbeitsort' or v6 'stellenlokationen'."""
        address: dict[str, Any] | None = None
        if isinstance(raw_job.get("arbeitsort"), dict):
            address = raw_job["arbeitsort"]
        elif isinstance(raw_job.get("stellenlokationen"), list) and raw_job["stellenlokationen"]:
            first_loc = raw_job["stellenlokationen"][0]
            if isinstance(first_loc, dict) and isinstance(first_loc.get("adresse"), dict):
                address = first_loc["adresse"]

        if not address:
            return None

        parts: list[str] = []
        for key in ("ort", "region", "land"):
            val = str(address.get(key) or "").strip()
            if val and val.casefold() not in {p.casefold() for p in parts}:
                parts.append(val)
        return ", ".join(parts) if parts else None

    def _parse_job(
        self,
        raw_job: dict[str, Any],
        *,
        detail_payload: dict[str, Any] | None = None,
        queried_homeoffice: bool = False,
    ) -> JobPosting | None:
        """Merge search result and optional detail payload into a JobPosting."""
        detail = detail_payload or {}

        refnr = str(
            detail.get("referenznummer")
            or raw_job.get("referenznummer")
            or raw_job.get("refnr")
            or ""
        ).strip()
        title = str(
            detail.get("stellenangebotsTitel")
            or raw_job.get("stellenangebotsTitel")
            or raw_job.get("titel")
            or raw_job.get("beruf")
            or raw_job.get("hauptberuf")
            or ""
        ).strip()
        company = str(
            detail.get("firma")
            or raw_job.get("firma")
            or raw_job.get("arbeitgeber")
            or "Unbekannt"
        ).strip()

        # Prefer valid external application URL from detail/search payload, fallback to BA web URL
        external_url = str(
            detail.get("externeUrl") or raw_job.get("externeUrl") or ""
        ).strip()
        if external_url.startswith(("http://", "https://")):
            url = external_url
        elif refnr:
            url = ARBEITSAGENTUR_WEB_DETAIL_URL.format(refnr=refnr)
        else:
            return None

        tags: list[str] = []
        for source_dict in (detail, raw_job):
            for field in ("hauptberuf", "beruf"):
                val = source_dict.get(field)
                if isinstance(val, str) and val.strip():
                    tags.append(val.strip())
            for list_field in ("alleBerufe", "weitereBerufe"):
                vals = source_dict.get(list_field)
                if isinstance(vals, list):
                    tags.extend(str(item).strip() for item in vals if item)

        telearbeit_flag = bool(
            detail.get("arbeitszeitHeimarbeitTelearbeit")
            or raw_job.get("arbeitszeitHeimarbeitTelearbeit")
        )
        homeoffice_possible = bool(
            detail.get("homeofficemoeglich") or raw_job.get("homeofficemoeglich")
        )
        homeoffice_pct = detail.get("homeofficeprozent")
        if homeoffice_pct is None:
            homeoffice_pct = raw_job.get("homeofficeprozent")

        if telearbeit_flag or homeoffice_possible or (
            isinstance(homeoffice_pct, (int, float)) and homeoffice_pct > 0
        ):
            tags.append("Homeoffice")

        raw_description = (
            detail.get("stellenangebotsBeschreibung")
            or raw_job.get("stellenangebotsBeschreibung")
        )
        if isinstance(raw_description, str) and raw_description.strip():
            description = self.clean_html(raw_description)
        else:
            fallback_parts = [
                part for part in (raw_job.get("hauptberuf"), raw_job.get("beruf")) if part
            ]
            if homeoffice_pct:
                fallback_parts.append(f"Homeoffice: {homeoffice_pct}%")
            description = self.clean_html(" | ".join(str(p) for p in fallback_parts))

        combined_text = f"{title} {description}"
        is_remote = (
            queried_homeoffice
            or telearbeit_flag
            or homeoffice_possible
            or (isinstance(homeoffice_pct, (int, float)) and homeoffice_pct > 0)
            or bool(_REMOTE_HINT_RE.search(combined_text))
        )

        salary_min = (
            detail.get("gehaltsspanneVon")
            if detail.get("gehaltsspanneVon") is not None
            else raw_job.get("gehaltsspanneVon")
        )
        salary_max = (
            detail.get("gehaltsspanneBis")
            if detail.get("gehaltsspanneBis") is not None
            else raw_job.get("gehaltsspanneBis")
        )
        has_salary = bool(
            (isinstance(salary_min, (int, float)) and salary_min > 0)
            or (isinstance(salary_max, (int, float)) and salary_max > 0)
        )

        published_at = (
            detail.get("aenderungsdatum")
            or raw_job.get("aenderungsdatum")
            or detail.get("datumErsteVeroeffentlichung")
            or raw_job.get("datumErsteVeroeffentlichung")
            or raw_job.get("aktuelleVeroeffentlichungsdatum")
        )
        location = self._extract_location(detail) or self._extract_location(raw_job)

        try:
            return JobPosting(
                source=self.source_name,
                external_id=refnr or None,
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                url=url,
                description=description,
                tags=tags,
                salary_min=salary_min,
                salary_max=salary_max,
                salary_currency="EUR" if has_salary else None,
                published_at=published_at,
            )
        except ValidationError as exc:
            self.logger.warning(
                "Skipping invalid Arbeitsagentur job entry (refnr=%s): %s",
                refnr,
                exc,
            )
            return None
