"""Scraper orchestrator executing all enabled job sources with fault isolation."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import logging

from src.config_loader import CandidateProfile, DEFAULT_ENABLED_SOURCES
from src.models import JobPosting
from src.scraper.adzuna_scraper import AdzunaScraper
from src.scraper.arbeitnow_scraper import ArbeitnowScraper
from src.scraper.arbeitsagentur_scraper import ArbeitsagenturScraper
from src.scraper.base_scraper import BaseScraper, ScraperError
from src.scraper.indeed_de_scraper import IndeedDEScraper
from src.scraper.jobicy_scraper import JobicyScraper
from src.scraper.jooble_scraper import JoobleScraper
from src.scraper.remoteok_scraper import RemoteOKScraper
from src.scraper.remotive_scraper import RemotiveScraper
from src.scraper.wwr_scraper import WWRScraper

logger = logging.getLogger("jobsearch.scraper.manager")

ScraperFactory = Callable[[CandidateProfile | None], BaseScraper]

SCRAPER_REGISTRY: dict[str, ScraperFactory] = {
    "remotive": lambda _profile: RemotiveScraper(),
    "arbeitnow": lambda _profile: ArbeitnowScraper(),
    "wwr": lambda _profile: WWRScraper(),
    "jobicy": lambda _profile: JobicyScraper(),
    "remoteok": lambda _profile: RemoteOKScraper(),
    "arbeitsagentur": lambda profile: ArbeitsagenturScraper(profile=profile),
    "adzuna": lambda profile: AdzunaScraper(profile=profile),
    "jooble": lambda profile: JoobleScraper(profile=profile),
    "indeed_de": lambda profile: IndeedDEScraper(profile=profile),
}


@dataclass
class ScraperRunResult:
    """Outcome of running a single job source scraper."""

    source: str
    jobs: list[JobPosting] = field(default_factory=list)
    skipped: bool = False
    skip_reason: str | None = None
    error: str | None = None

    @property
    def fetched_count(self) -> int:
        return len(self.jobs)


class ScraperManager:
    """Runs all enabled scrapers sequentially, isolating per-source failures."""

    def __init__(
        self,
        *,
        profile: CandidateProfile | None = None,
        enabled_sources: Sequence[str] | None = None,
        scrapers: Sequence[BaseScraper] | None = None,
        registry: dict[str, ScraperFactory] | None = None,
    ) -> None:
        self.profile = profile
        self._registry = registry or SCRAPER_REGISTRY
        self.last_results: list[ScraperRunResult] = []

        if scrapers is not None:
            self.scrapers: list[BaseScraper] = list(scrapers)
        else:
            if enabled_sources is not None:
                source_names = [src.strip().lower() for src in enabled_sources if src.strip()]
            elif profile is not None:
                source_names = list(profile.enabled_sources)
            else:
                source_names = list(DEFAULT_ENABLED_SOURCES)

            self.scrapers = self._build_scrapers(source_names)

    def _build_scrapers(self, source_names: Sequence[str]) -> list[BaseScraper]:
        """Instantiate scrapers for all requested source names in configured order."""
        instances: list[BaseScraper] = []
        seen: set[str] = set()
        for name in source_names:
            if name in seen:
                continue
            seen.add(name)
            factory = self._registry.get(name)
            if factory is None:
                logger.warning("Unbekannte Job-Quelle '%s' wird ignoriert.", name)
                continue
            instances.append(factory(self.profile))
        return instances

    def run(self) -> list[ScraperRunResult]:
        """Execute each enabled scraper and return detailed per-source results."""
        results: list[ScraperRunResult] = []

        for scraper in self.scrapers:
            source = scraper.source_name
            logger.info("Starte Scraper für Quelle '%s' ...", source)
            try:
                jobs = scraper.fetch_jobs()
            except ScraperError as exc:
                logger.error("Quelle '%s' fehlgeschlagen: %s", source, exc)
                results.append(ScraperRunResult(source=source, error=str(exc)))
                continue
            except Exception as exc:  # noqa: BLE001 — isolate unexpected source crashes
                logger.exception("Unerwarteter Fehler in Quelle '%s': %s", source, exc)
                results.append(ScraperRunResult(source=source, error=str(exc)))
                continue

            if scraper.skipped:
                results.append(
                    ScraperRunResult(
                        source=source,
                        jobs=[],
                        skipped=True,
                        skip_reason=scraper.skip_reason,
                    )
                )
            else:
                logger.info("Quelle '%s': %d Stellen abgerufen.", source, len(jobs))
                results.append(ScraperRunResult(source=source, jobs=jobs))

        self.last_results = results
        return results

    def fetch_all_jobs(self) -> list[JobPosting]:
        """Execute all enabled scrapers and return a merged list of JobPostings."""
        results = self.run()
        merged: list[JobPosting] = []
        for result in results:
            merged.extend(result.jobs)
        return merged
