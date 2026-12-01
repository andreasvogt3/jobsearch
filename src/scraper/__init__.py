"""Modular multi-source job scrapers and orchestration manager."""

from src.models import JobListing, JobPosting
from src.scraper.adzuna_scraper import AdzunaScraper
from src.scraper.arbeitnow_scraper import ArbeitnowScraper
from src.scraper.arbeitsagentur_scraper import ArbeitsagenturScraper
from src.scraper.base_scraper import BaseScraper, ScraperError, clean_html, parse_salary_text
from src.scraper.indeed_de_scraper import IndeedDEScraper
from src.scraper.jobicy_scraper import JobicyScraper
from src.scraper.jooble_scraper import JoobleScraper
from src.scraper.manager import SCRAPER_REGISTRY, ScraperManager, ScraperRunResult
from src.scraper.remoteok_scraper import RemoteOKScraper
from src.scraper.remotive_scraper import RemotiveScraper
from src.scraper.wwr_scraper import WWRScraper

__all__ = [
    "AdzunaScraper",
    "ArbeitnowScraper",
    "ArbeitsagenturScraper",
    "BaseScraper",
    "IndeedDEScraper",
    "JobListing",
    "JobPosting",
    "JobicyScraper",
    "JoobleScraper",
    "RemoteOKScraper",
    "RemotiveScraper",
    "SCRAPER_REGISTRY",
    "ScraperError",
    "ScraperManager",
    "ScraperRunResult",
    "WWRScraper",
    "clean_html",
    "parse_salary_text",
]
