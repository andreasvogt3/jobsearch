"""Modular job scrapers for remote job boards."""

from src.models import JobListing
from src.scraper.base import BaseScraper, clean_html
from src.scraper.remotive_scraper import RemotiveScraper

__all__ = [
    "BaseScraper",
    "JobListing",
    "RemotiveScraper",
    "clean_html",
]
