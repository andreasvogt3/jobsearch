"""Unit tests for the multi-source jobsearch pipeline."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import date, datetime, timezone
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
from pydantic import ValidationError
import requests

import main as cli_main
from src.config_loader import (
    CandidateProfile,
    DEFAULT_ENABLED_SOURCES,
    DEFAULT_PROFILE_PATH,
    SUPPORTED_SOURCES,
    load_profile,
)
from src.database import JobDatabase
from src.models import JobPosting
from src.scraper.adzuna_scraper import AdzunaScraper
from src.scraper.arbeitnow_scraper import ARBEITNOW_API_URL, ArbeitnowScraper
from src.scraper.arbeitsagentur_scraper import (
    ARBEITSAGENTUR_API_KEY,
    ARBEITSAGENTUR_API_URL,
    ARBEITSAGENTUR_API_URL_V6,
    ArbeitsagenturScraper,
)
from src.scraper.base_scraper import (
    BaseScraper,
    DEFAULT_USER_AGENT,
    ScraperError,
    clean_html,
    parse_salary_text,
)
from src.scraper.indeed_de_scraper import IndeedDEScraper
from src.scraper.jobicy_scraper import JOBICY_API_URL, JobicyScraper
from src.scraper.jooble_scraper import JOOBLE_API_BASE_URL, JoobleScraper
from src.scraper.manager import ScraperManager, ScraperRunResult
from src.scraper.remoteok_scraper import REMOTEOK_API_URL, RemoteOKScraper
from src.scraper.remotive_scraper import REMOTIVE_API_URL, RemotiveScraper
from src.scraper.wwr_scraper import WWRScraper


def _mock_response(
    *,
    json_data: object = None,
    text: str = "",
    status_code: int = 200,
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_data
    if status_code >= 400:
        http_err = requests.HTTPError(f"{status_code} Error", response=resp)
        resp.raise_for_status.side_effect = http_err
    else:
        resp.raise_for_status.return_value = None
    return resp


class ConfigLoaderTests(unittest.TestCase):
    def test_load_default_profile_includes_enabled_sources(self) -> None:
        profile = load_profile(DEFAULT_PROFILE_PATH)
        self.assertIsInstance(profile, CandidateProfile)
        self.assertTrue(profile.remote_only)
        self.assertEqual(profile.enabled_sources, list(DEFAULT_ENABLED_SOURCES))
        self.assertIn("jooble", profile.enabled_sources)
        self.assertNotIn("indeed_de", profile.enabled_sources)
        self.assertIn("indeed_de", SUPPORTED_SOURCES)

    def test_missing_profile_raises_file_not_found(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_profile(Path("/nonexistent/profile.yaml"))

    def test_normalizes_lists_and_enabled_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            profile_file = Path(tmpdir) / "profile.yaml"
            profile_file.write_text(
                "\n".join(
                    [
                        "target_roles:",
                        "  - '  Backend Developer  '",
                        "  - 'backend developer'",
                        "must_have_skills:",
                        "enabled_sources:",
                        "  - 'Remotive'",
                        "  - 'remotive'",
                        "  - 'arbeitnow'",
                    ]
                ),
                encoding="utf-8",
            )
            profile = load_profile(profile_file)
            self.assertEqual(profile.target_roles, ["Backend Developer"])
            self.assertEqual(profile.must_have_skills, [])
            self.assertEqual(profile.enabled_sources, ["remotive", "arbeitnow"])

    def test_unknown_source_or_key_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_key = Path(tmpdir) / "bad_key.yaml"
            bad_key.write_text("unknown_field: ['foo']\n", encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_profile(bad_key)

            bad_src = Path(tmpdir) / "bad_src.yaml"
            bad_src.write_text("enabled_sources:\n  - 'not_a_board'\n", encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_profile(bad_src)


class BaseHelpersAndModelTests(unittest.TestCase):
    def test_clean_html_strips_tags_and_preserves_structure(self) -> None:
        raw_html = (
            "<style>body { color: red; }</style>"
            "<script>alert('x')</script>"
            "<p>Build <strong>Backend</strong> &amp; <em>API</em> services.</p>"
            "<ul><li>Service A</li><li>Service&nbsp;B</li></ul>"
            "<p>Line 1<br>Line 2</p>"
        )
        cleaned = clean_html(raw_html)
        self.assertNotIn("<", cleaned)
        self.assertNotIn("alert", cleaned)
        self.assertIn("Build Backend & API services.", cleaned)
        self.assertIn("Service A", cleaned)
        self.assertIn("Service B", cleaned)
        self.assertIn("Line 1\nLine 2", cleaned)
        self.assertEqual(clean_html(None), "")

    def test_parse_salary_text(self) -> None:
        self.assertEqual(parse_salary_text("$100k - $140k"), (100000.0, 140000.0, "USD"))
        self.assertEqual(parse_salary_text("€65.000 - €85.000"), (65000.0, 85000.0, "EUR"))
        self.assertEqual(parse_salary_text("90,000 EUR"), (90000.0, 90000.0, "EUR"))
        self.assertEqual(parse_salary_text("Competitive"), (None, None, None))

    def test_job_posting_normalizes_zero_salary_and_timestamps(self) -> None:
        posting = JobPosting(
            source="RemoteOK",
            external_id=12345,
            title="  Software Engineer  ",
            company="  Acme  ",
            location="",
            is_remote=True,
            url="https://example.com/jobs/12345",
            tags=["Backend", "backend", "  "],
            salary_min=0,
            salary_max=0,
            salary_currency="usd",
            published_at=1700000000,
        )
        self.assertEqual(posting.source, "remoteok")
        self.assertEqual(posting.external_id, "12345")
        self.assertIsNone(posting.location)
        self.assertEqual(posting.tags, ["Backend"])
        self.assertIsNone(posting.salary_min)
        self.assertIsNone(posting.salary_max)
        self.assertIsNone(posting.salary_currency)
        self.assertIsInstance(posting.published_at, datetime)


class ScraperImplementationTests(unittest.TestCase):
    def test_remotive_scraper(self) -> None:
        session = MagicMock()
        session.get.return_value = _mock_response(
            json_data={
                "jobs": [
                    {
                        "id": 101,
                        "title": "Backend Engineer",
                        "company_name": "Acme Corp ",
                        "url": "https://remotive.com/remote-jobs/software-dev/backend-101",
                        "description": "<p>Remote <b>backend</b> role.</p>",
                        "tags": ["backend", "api", "Backend"],
                        "publication_date": "2026-11-25T11:26:35",
                        "candidate_required_location": "Europe",
                        "salary": "$90k - $120k",
                    }
                ]
            }
        )
        scraper = RemotiveScraper(session=session)
        jobs = scraper.fetch_jobs()

        call_args, call_kwargs = session.get.call_args
        self.assertEqual(call_args[0], REMOTIVE_API_URL)
        self.assertEqual(call_kwargs["params"], {"category": "software-dev"})
        self.assertEqual(call_kwargs["headers"]["User-Agent"], DEFAULT_USER_AGENT)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source, "remotive")
        self.assertEqual(jobs[0].external_id, "101")
        self.assertEqual(jobs[0].salary_min, 90000.0)
        self.assertEqual(jobs[0].salary_max, 120000.0)
        self.assertEqual(jobs[0].salary_currency, "USD")
        self.assertTrue(jobs[0].is_remote)

    def test_arbeitnow_scraper(self) -> None:
        session = MagicMock()
        session.get.return_value = _mock_response(
            json_data={
                "data": [
                    {
                        "slug": "backend-berlin-1",
                        "company_name": "BerlinTech",
                        "title": "Backend Developer",
                        "description": "<p>Work from anywhere.</p>",
                        "remote": True,
                        "url": "https://www.arbeitnow.com/jobs/berlintech/backend-berlin-1",
                        "tags": ["Software Development"],
                        "job_types": ["full time"],
                        "location": "Berlin",
                        "created_at": 1764000000,
                    },
                    {
                        "slug": "onsite-munich-2",
                        "company_name": "MunichCo",
                        "title": "Systems Engineer",
                        "description": "<p>Office role.</p>",
                        "remote": False,
                        "url": "https://www.arbeitnow.com/jobs/munichco/onsite-munich-2",
                        "tags": ["Systems"],
                        "job_types": [],
                        "location": "Munich",
                        "created_at": 1764000100,
                    },
                ],
                "links": {"next": None},
            }
        )
        scraper = ArbeitnowScraper(session=session)
        jobs = scraper.fetch_jobs()

        self.assertEqual(session.get.call_args[0][0], ARBEITNOW_API_URL)
        self.assertEqual(len(jobs), 2)
        self.assertTrue(jobs[0].is_remote)
        self.assertFalse(jobs[1].is_remote)
        self.assertEqual(jobs[0].location, "Berlin")
        self.assertEqual(jobs[0].tags, ["Software Development", "full time"])
        self.assertEqual(jobs[0].external_id, "backend-berlin-1")

    def test_wwr_scraper_reads_feeds_and_deduplicates(self) -> None:
        rss_backend = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Acme Labs: Senior Backend Engineer</title>
            <region>Europe</region>
            <skills>APIs, Databases</skills>
            <category>Back-End Programming</category>
            <type>Full-Time</type>
            <description>&lt;p&gt;Great &lt;strong&gt;remote&lt;/strong&gt; role.&lt;/p&gt;</description>
            <pubDate>Tue, 01 Dec 2026 06:02:12 +0000</pubDate>
            <guid>https://weworkremotely.com/remote-jobs/acme-backend</guid>
            <link>https://weworkremotely.com/remote-jobs/acme-backend</link>
          </item>
        </channel></rss>"""

        rss_fullstack = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Acme Labs: Senior Backend Engineer</title>
            <region>Europe</region>
            <description>&lt;p&gt;Duplicate across feeds.&lt;/p&gt;</description>
            <pubDate>Tue, 01 Dec 2026 06:02:12 +0000</pubDate>
            <link>https://weworkremotely.com/remote-jobs/acme-backend</link>
          </item>
          <item>
            <title>Beta Inc: Full Stack Engineer</title>
            <region>Anywhere in the World</region>
            <category>Full-Stack Programming</category>
            <description>&lt;p&gt;Full stack web apps.&lt;/p&gt;</description>
            <pubDate>Mon, 30 Nov 2026 10:00:00 +0000</pubDate>
            <link>https://weworkremotely.com/remote-jobs/beta-fullstack</link>
          </item>
        </channel></rss>"""

        session = MagicMock()
        session.get.side_effect = [
            _mock_response(text=rss_backend),
            _mock_response(text=rss_fullstack),
        ]

        scraper = WWRScraper(session=session)
        jobs = scraper.fetch_jobs()

        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].company, "Acme Labs")
        self.assertEqual(jobs[0].title, "Senior Backend Engineer")
        self.assertEqual(jobs[0].location, "Europe")
        self.assertEqual(jobs[0].description, "Great remote role.")
        self.assertIn("APIs", jobs[0].tags)
        self.assertTrue(jobs[0].is_remote)

    def test_jobicy_scraper(self) -> None:
        session = MagicMock()
        session.get.return_value = _mock_response(
            json_data={
                "jobs": [
                    {
                        "id": 999,
                        "url": "https://jobicy.com/jobs/999-platform-engineer",
                        "jobTitle": "Platform &amp; Cloud Engineer",
                        "companyName": "CloudCo",
                        "jobIndustry": ["Engineering &amp; Dev"],
                        "jobType": ["Full-Time"],
                        "jobGeo": "Europe",
                        "jobLevel": "Senior",
                        "jobDescription": "<p>Build scalable platforms.</p>",
                        "pubDate": "2026-12-01T03:00:20+00:00",
                        "salaryMin": 80000,
                        "salaryMax": 110000,
                        "salaryCurrency": "EUR",
                    }
                ]
            }
        )
        scraper = JobicyScraper(count=50, session=session)
        jobs = scraper.fetch_jobs()

        self.assertEqual(session.get.call_args[0][0], JOBICY_API_URL)
        self.assertEqual(session.get.call_args[1]["params"], {"count": 50})
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Platform & Cloud Engineer")
        self.assertEqual(jobs[0].location, "Europe")
        self.assertEqual(jobs[0].salary_min, 80000.0)
        self.assertEqual(jobs[0].salary_max, 110000.0)
        self.assertEqual(jobs[0].salary_currency, "EUR")
        self.assertIn("Engineering & Dev", jobs[0].tags)
        self.assertIn("Senior", jobs[0].tags)

    def test_remoteok_scraper_skips_legal_notice(self) -> None:
        session = MagicMock()
        session.get.return_value = _mock_response(
            json_data=[
                {"last_updated": 1796013638, "legal": "By using Remote OK API..."},
                {
                    "id": "1138360",
                    "company": "ElevenLabs",
                    "position": "Distributed Systems Engineer",
                    "tags": ["backend", "cloud"],
                    "location": "Worldwide",
                    "salary_min": 140000,
                    "salary_max": 180000,
                    "date": "2026-11-30T04:40:38+00:00",
                    "url": "https://remoteok.com/remote-jobs/1138360",
                    "description": "<p>Scale low-latency APIs.</p>",
                },
                {
                    "id": "1138361",
                    "company": "Startup",
                    "position": "Full Stack Dev",
                    "tags": ["web"],
                    "location": "",
                    "salary_min": 0,
                    "salary_max": 0,
                    "epoch": 1796013638,
                    "url": "https://remoteok.com/remote-jobs/1138361",
                    "description": "Plain text",
                },
            ]
        )
        scraper = RemoteOKScraper(session=session)
        jobs = scraper.fetch_jobs()

        self.assertEqual(session.get.call_args[0][0], REMOTEOK_API_URL)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].external_id, "1138360")
        self.assertEqual(jobs[0].salary_currency, "USD")
        self.assertIsNone(jobs[1].salary_min)
        self.assertIsNone(jobs[1].salary_currency)
        self.assertEqual(jobs[1].location, "Worldwide")

    def test_arbeitsagentur_scraper_v6_filters_and_jobdetails_enrichment(self) -> None:
        profile = CandidateProfile(
            target_roles=["Backend Developer"],
            must_have_skills=["Softwareentwicklung"],
            remote_only=True,
        )

        # v6 search with berufsfeld=Informatik & veroeffentlichtseit=14 + detail endpoint enrichment
        session_v6 = MagicMock()
        session_v6.get.side_effect = [
            _mock_response(
                json_data={
                    "ergebnisliste": [
                        {
                            "referenznummer": "10001-999999-S",
                            "stellenangebotsTitel": "Backend Developer (m/w/d)",
                            "firma": "RemoteTech GmbH",
                            "hauptberuf": "Softwareentwickler/in",
                            "homeofficemoeglich": False,
                            "gehaltsspanneVon": 65000,
                            "gehaltsspanneBis": 80000,
                            "datumErsteVeroeffentlichung": "2026-11-29",
                            "stellenlokationen": [
                                {"adresse": {"ort": "Hamburg", "land": "DEUTSCHLAND"}}
                            ],
                        }
                    ]
                }
            ),
            _mock_response(
                json_data={
                    "referenznummer": "10001-999999-S",
                    "stellenangebotsTitel": "Backend Developer (m/w/d)",
                    "stellenangebotsBeschreibung": "<p>Moderne Backend-Entwicklung mit Quarkus und PostgreSQL.</p>",
                    "arbeitszeitHeimarbeitTelearbeit": True,
                    "externeUrl": "https://careers.remotetech.de/jobs/999999",
                }
            ),
        ]

        scraper_v6 = ArbeitsagenturScraper(
            profile=profile,
            max_terms=1,
            fetch_details=True,
            session=session_v6,
        )
        jobs_v6 = scraper_v6.fetch_jobs()

        search_args, search_kwargs = session_v6.get.call_args_list[0]
        self.assertEqual(search_args[0], ARBEITSAGENTUR_API_URL_V6)
        self.assertEqual(search_kwargs["headers"]["X-API-Key"], ARBEITSAGENTUR_API_KEY)
        self.assertEqual(search_kwargs["params"]["berufsfeld"], "Informatik")
        self.assertEqual(search_kwargs["params"]["veroeffentlichtseit"], 14)

        detail_args, _ = session_v6.get.call_args_list[1]
        self.assertIn("/pc/v4/jobdetails/", detail_args[0])

        self.assertEqual(len(jobs_v6), 1)
        self.assertIn("Quarkus und PostgreSQL", jobs_v6[0].description)
        self.assertTrue(jobs_v6[0].is_remote)
        self.assertEqual(str(jobs_v6[0].url), "https://careers.remotetech.de/jobs/999999")
        self.assertEqual(jobs_v6[0].salary_min, 65000.0)
        self.assertEqual(jobs_v6[0].salary_max, 80000.0)
        self.assertEqual(jobs_v6[0].salary_currency, "EUR")

        # Legacy v4 explicit URL falls back automatically to v6 on HTTP 403
        session_fallback = MagicMock()
        session_fallback.get.side_effect = [
            _mock_response(status_code=403),
            _mock_response(
                json_data={
                    "ergebnisliste": [
                        {
                            "referenznummer": "10001-123456-S",
                            "stellenangebotsTitel": "Backend Entwickler - 100% Remote",
                            "firma": "Beispiel GmbH",
                            "hauptberuf": "Softwareentwickler/in",
                            "homeofficemoeglich": True,
                            "datumErsteVeroeffentlichung": "2026-11-28",
                        }
                    ]
                }
            ),
        ]
        scraper_fallback = ArbeitsagenturScraper(
            profile=profile,
            api_url=ARBEITSAGENTUR_API_URL,
            max_terms=1,
            fetch_details=False,
            session=session_fallback,
        )
        jobs_fb = scraper_fallback.fetch_jobs()
        self.assertEqual(session_fallback.get.call_args_list[1][0][0], ARBEITSAGENTUR_API_URL_V6)
        self.assertEqual(len(jobs_fb), 1)
        self.assertEqual(
            str(jobs_fb[0].url),
            "https://www.arbeitsagentur.de/jobsuche/jobdetail/10001-123456-S",
        )

    def test_jooble_scraper_skips_cleanly_when_key_missing(self) -> None:
        session = MagicMock()
        scraper = JoobleScraper(api_key="", load_env=False, session=session)
        with self.assertLogs("jobsearch.scraper.jooble", level="INFO") as logs:
            jobs = scraper.fetch_jobs()

        self.assertEqual(jobs, [])
        self.assertTrue(scraper.skipped)
        self.assertIsNotNone(scraper.skip_reason)
        session.post.assert_not_called()
        self.assertTrue(any("übersprungen" in line for line in logs.output))

    def test_jooble_scraper_posts_query_and_parses_results(self) -> None:
        profile = CandidateProfile(
            target_roles=["Backend Developer"],
            must_have_skills=["Backend"],
            remote_only=True,
        )
        session = MagicMock()
        session.post.return_value = _mock_response(
            json_data={
                "totalCount": 1,
                "jobs": [
                    {
                        "id": 987654,
                        "title": "<b>Backend</b> Entwickler (m/w/d) - 100% Homeoffice",
                        "location": "Deutschland",
                        "snippet": "<p>Ortsunabhängiges Arbeiten mit modernen APIs.</p>",
                        "salary": "65.000 - 80.000",
                        "source": "stepstone.de",
                        "type": "Vollzeit",
                        "link": "https://de.jooble.org/desc/987654",
                        "company": "DACH Tech GmbH",
                        "updated": "2026-11-30T09:15:00+00:00",
                    }
                ],
            }
        )

        scraper = JoobleScraper(
            profile=profile,
            api_key="secret-jooble-key",
            load_env=False,
            session=session,
        )
        jobs = scraper.fetch_jobs()

        call_args, call_kwargs = session.post.call_args
        self.assertEqual(call_args[0], f"{JOOBLE_API_BASE_URL}/secret-jooble-key")
        self.assertEqual(call_kwargs["json"]["keywords"], "Backend Remote")
        self.assertEqual(call_kwargs["json"]["location"], "Deutschland")

        self.assertFalse(scraper.skipped)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source, "jooble")
        self.assertEqual(jobs[0].external_id, "987654")
        self.assertEqual(jobs[0].title, "Backend Entwickler (m/w/d) - 100% Homeoffice")
        self.assertTrue(jobs[0].is_remote)
        self.assertEqual(jobs[0].salary_min, 65000.0)
        self.assertEqual(jobs[0].salary_max, 80000.0)
        self.assertEqual(jobs[0].salary_currency, "EUR")

        # Verify API key is redacted in ScraperError messages
        session_err = MagicMock()
        session_err.post.return_value = _mock_response(status_code=403)
        scraper_err = JoobleScraper(
            api_key="super-secret-token",
            load_env=False,
            session=session_err,
        )
        with self.assertRaises(ScraperError) as ctx:
            scraper_err.fetch_jobs()
        self.assertNotIn("super-secret-token", str(ctx.exception))

    def test_indeed_de_scraper_skips_cleanly_without_jobspy_and_parses_dataframe(self) -> None:
        # Case 1: python-jobspy not installed -> skips cleanly without error
        scraper_missing = IndeedDEScraper()
        with patch.object(scraper_missing, "_load_scrape_jobs", return_value=None):
            with self.assertLogs("jobsearch.scraper.indeed_de", level="INFO") as logs:
                jobs_missing = scraper_missing.fetch_jobs()
        self.assertEqual(jobs_missing, [])
        self.assertTrue(scraper_missing.skipped)
        self.assertTrue(any("python-jobspy" in line for line in logs.output))

        # Case 2: python-jobspy available -> calls scrape_jobs and maps DataFrame rows
        sample_df = pd.DataFrame(
            [
                {
                    "id": "ind-42",
                    "title": "Senior Software Engineer (m/w/d)",
                    "company": "NordicTech GmbH",
                    "location": "Berlin, Deutschland",
                    "is_remote": True,
                    "job_url": "https://de.indeed.com/viewjob?jk=ind-42",
                    "description": "<p>Deutschlandweit remote arbeiten.</p>",
                    "job_type": "fulltime",
                    "interval": "yearly",
                    "min_amount": 75000.0,
                    "max_amount": 92000.0,
                    "currency": "EUR",
                    "date_posted": date(2026, 11, 29),
                }
            ]
        )
        mock_scrape_jobs = MagicMock(return_value=sample_df)
        profile = CandidateProfile(target_roles=["Backend Developer"], remote_only=True)

        scraper_ok = IndeedDEScraper(profile=profile, scrape_fn=mock_scrape_jobs)
        jobs_ok = scraper_ok.fetch_jobs()

        mock_scrape_jobs.assert_called_once_with(
            site_name=["indeed"],
            search_term="Backend Developer",
            location="Deutschland",
            country_indeed="Germany",
            is_remote=True,
            results_wanted=25,
        )
        self.assertFalse(scraper_ok.skipped)
        self.assertEqual(len(jobs_ok), 1)
        self.assertEqual(jobs_ok[0].source, "indeed_de")
        self.assertEqual(jobs_ok[0].salary_min, 75000.0)
        self.assertEqual(jobs_ok[0].salary_currency, "EUR")
        self.assertTrue(jobs_ok[0].is_remote)

    def test_adzuna_scraper_skips_cleanly_when_keys_missing(self) -> None:
        session = MagicMock()
        scraper = AdzunaScraper(
            app_id="",
            app_key="",
            load_env=False,
            session=session,
        )
        with self.assertLogs("jobsearch.scraper.adzuna", level="INFO") as logs:
            jobs = scraper.fetch_jobs()

        self.assertEqual(jobs, [])
        self.assertTrue(scraper.skipped)
        self.assertIsNotNone(scraper.skip_reason)
        session.get.assert_not_called()
        self.assertTrue(any("übersprungen" in line for line in logs.output))

    def test_adzuna_scraper_parses_results_when_keys_set(self) -> None:
        session = MagicMock()
        session.get.return_value = _mock_response(
            json_data={
                "results": [
                    {
                        "id": "551234",
                        "title": "<strong>Senior</strong> Backend Developer (Remote)",
                        "company": {"display_name": "TechDE GmbH"},
                        "location": {"display_name": "Berlin, Deutschland"},
                        "description": "<p>Remote engineering team.</p>",
                        "redirect_url": "https://www.adzuna.de/land/ad/551234",
                        "category": {"label": "IT Jobs"},
                        "contract_time": "full_time",
                        "salary_min": 70000,
                        "salary_max": 90000,
                        "created": "2026-11-29T12:00:00Z",
                    }
                ]
            }
        )
        scraper = AdzunaScraper(
            app_id="demo-id",
            app_key="demo-key",
            load_env=False,
            session=session,
        )
        jobs = scraper.fetch_jobs()

        self.assertFalse(scraper.skipped)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source, "adzuna")
        self.assertEqual(jobs[0].title, "Senior Backend Developer (Remote)")
        self.assertEqual(jobs[0].salary_min, 70000.0)
        self.assertEqual(jobs[0].salary_max, 90000.0)
        self.assertEqual(jobs[0].salary_currency, "EUR")
        self.assertTrue(jobs[0].is_remote)


class ScraperManagerTests(unittest.TestCase):
    def test_manager_isolates_source_errors_and_merges_results(self) -> None:
        class GoodScraper(BaseScraper):
            source_name = "good"

            def fetch_jobs(self) -> list[JobPosting]:
                return [
                    JobPosting(
                        source=self.source_name,
                        external_id="g1",
                        title="Engineer",
                        company="GoodCo",
                        url="https://example.com/jobs/g1",
                    )
                ]

        class BrokenScraper(BaseScraper):
            source_name = "broken"

            def fetch_jobs(self) -> list[JobPosting]:
                raise ScraperError("simulated HTTP 500")

        class SkippedScraper(BaseScraper):
            source_name = "skipped"

            def fetch_jobs(self) -> list[JobPosting]:
                self.skipped = True
                self.skip_reason = "missing credentials"
                return []

        manager = ScraperManager(
            scrapers=[GoodScraper(), BrokenScraper(), SkippedScraper()]
        )
        merged = manager.fetch_all_jobs()

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].source, "good")
        self.assertEqual(len(manager.last_results), 3)
        self.assertEqual(manager.last_results[0].fetched_count, 1)
        self.assertIn("simulated HTTP 500", manager.last_results[1].error or "")
        self.assertTrue(manager.last_results[2].skipped)


class JobDatabaseTests(unittest.TestCase):
    def _sample_posting(self, suffix: str, source: str = "remotive") -> JobPosting:
        return JobPosting(
            source=source,
            external_id=f"ext-{suffix}",
            title=f"Backend Developer {suffix}",
            company="Example GmbH",
            location="Europe",
            is_remote=True,
            url=f"https://example.com/jobs/{suffix}",
            description="Clean job description.",
            tags=["Backend", "API"],
            salary_min=70000.0,
            salary_max=90000.0,
            salary_currency="EUR",
            published_at=datetime(2026, 11, 20, 9, 0, 0, tzinfo=timezone.utc),
        )

    def test_save_jobs_persists_salary_source_and_deduplicates_by_url(self) -> None:
        job_a = self._sample_posting("1", source="remotive")
        job_b = self._sample_posting("2", source="jobicy")
        dup_a = self._sample_posting("1", source="arbeitnow")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "jobs.db"
            with JobDatabase(db_path) as db:
                self.assertEqual(db.save_jobs([job_a, dup_a, job_b]), 2)
                self.assertEqual(db.save_jobs([job_a, job_b]), 0)
                self.assertEqual(db.count_jobs(), 2)
                self.assertEqual(db.count_jobs_by_source(), {"jobicy": 1, "remotive": 1})

                stored = db.get_all_jobs()
                self.assertEqual(len(stored), 2)
                self.assertEqual(stored[0].salary_min, 70000.0)
                self.assertEqual(stored[0].salary_max, 90000.0)
                self.assertEqual(stored[0].salary_currency, "EUR")
                self.assertTrue(stored[0].is_remote)

    def test_migrates_legacy_sqlite_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url VARCHAR(2048) NOT NULL UNIQUE,
                    title VARCHAR(512) NOT NULL,
                    company VARCHAR(256) NOT NULL,
                    description TEXT NOT NULL,
                    tags JSON NOT NULL,
                    published_at DATETIME,
                    source VARCHAR(64) NOT NULL,
                    location VARCHAR(256),
                    salary VARCHAR(256),
                    created_at DATETIME NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()

            with JobDatabase(db_path) as db:
                inserted = db.save_jobs([self._sample_posting("migrated")])
                self.assertEqual(inserted, 1)
                loaded = db.get_all_jobs()
                self.assertEqual(loaded[0].external_id, "ext-migrated")
                self.assertEqual(loaded[0].salary_currency, "EUR")


class CliMainTests(unittest.TestCase):
    def test_cli_prints_per_source_statistics(self) -> None:
        mocked_results = [
            ScraperRunResult(
                source="remotive",
                jobs=[
                    JobPosting(
                        source="remotive",
                        external_id="r1",
                        title="Backend Engineer",
                        company="TestCo",
                        url="https://example.com/jobs/r1",
                    )
                ],
            ),
            ScraperRunResult(
                source="adzuna",
                jobs=[],
                skipped=True,
                skip_reason="ADZUNA_APP_ID oder ADZUNA_APP_KEY nicht gesetzt",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cli.db"
            with patch.object(ScraperManager, "run", return_value=mocked_results):
                buf1 = io.StringIO()
                with redirect_stdout(buf1):
                    rc1 = cli_main.main(["--db", str(db_path), "--no-llm"])
                self.assertEqual(rc1, 0)
                out1 = buf1.getvalue()
                self.assertIn("remotive", out1)
                self.assertIn("adzuna", out1)
                self.assertIn("Übersprungen", out1)
                self.assertIn("Gesamtbestand in Datenbank: 1", out1)

                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = cli_main.main(["--db", str(db_path), "--no-llm"])
                self.assertEqual(rc2, 0)
                self.assertIn("Gesamtbestand in Datenbank: 1", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
