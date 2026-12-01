"""Unit tests for the jobsearch foundation."""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from pydantic import ValidationError

import main as cli_main
from src.config_loader import CandidateProfile, DEFAULT_PROFILE_PATH, load_profile
from src.database import JobDatabase
from src.models import JobListing
from src.scraper.base import clean_html
from src.scraper.remotive_scraper import REMOTIVE_API_URL, RemotiveScraper


class ConfigLoaderTests(unittest.TestCase):
    def test_load_default_profile(self) -> None:
        profile = load_profile(DEFAULT_PROFILE_PATH)
        self.assertIsInstance(profile, CandidateProfile)
        self.assertIn("Java Full Stack Developer", profile.target_roles)
        self.assertIn("Java", profile.must_have_skills)
        self.assertIn("Quarkus", profile.core_skills)
        self.assertIn("Docker", profile.nice_to_have_skills)
        self.assertIn("Angular", profile.exclude_keywords)
        self.assertTrue(profile.remote_only)

    def test_missing_profile_raises_file_not_found(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_profile(Path("/nonexistent/profile.yaml"))

    def test_normalizes_whitespace_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            profile_file = Path(tmpdir) / "profile.yaml"
            profile_file.write_text(
                "\n".join(
                    [
                        "target_roles:",
                        "  - '  Backend Developer  '",
                        "  - 'backend developer'",
                        "must_have_skills:",
                        "core_skills:",
                        "  - 'Java'",
                        "  - ''",
                    ]
                ),
                encoding="utf-8",
            )
            profile = load_profile(profile_file)
            self.assertEqual(profile.target_roles, ["Backend Developer"])
            self.assertEqual(profile.must_have_skills, [])
            self.assertEqual(profile.core_skills, ["Java"])
            self.assertTrue(profile.remote_only)

    def test_unknown_key_rejected_by_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            profile_file = Path(tmpdir) / "bad_profile.yaml"
            profile_file.write_text("unknown_field: ['foo']\n", encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_profile(profile_file)


class CleanHtmlTests(unittest.TestCase):
    def test_strips_tags_scripts_and_preserves_readability(self) -> None:
        raw_html = (
            "<style>body { color: red; }</style>"
            "<script>alert('x')</script>"
            "<p>We build <strong>Java</strong> &amp; <em>Quarkus</em> services.</p>"
            "<ul><li>Spring Boot</li><li>Apache&nbsp;Kafka</li></ul>"
            "<p>Line 1<br>Line 2</p>"
        )
        cleaned = clean_html(raw_html)
        self.assertNotIn("<", cleaned)
        self.assertNotIn("alert", cleaned)
        self.assertNotIn("color: red", cleaned)
        self.assertIn("We build Java & Quarkus services.", cleaned)
        self.assertIn("Spring Boot", cleaned)
        self.assertIn("Apache Kafka", cleaned)
        self.assertIn("Line 1\nLine 2", cleaned)

    def test_empty_input_returns_empty_string(self) -> None:
        self.assertEqual(clean_html(None), "")
        self.assertEqual(clean_html(""), "")


class RemotiveScraperTests(unittest.TestCase):
    def test_fetch_jobs_calls_expected_endpoint_and_parses_listings(self) -> None:
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "jobs": [
                {
                    "id": 101,
                    "title": "  Java Backend Developer ",
                    "company_name": "Acme Corp ",
                    "url": "https://remotive.com/remote-jobs/software-development/java-backend-101",
                    "description": "<p>Experience with <b>Quarkus</b> &amp; Kafka.</p>",
                    "tags": ["Java", "Quarkus", "java", "  "],
                    "publication_date": "2026-11-25T11:26:35",
                    "candidate_required_location": "Europe",
                    "salary": "80k - 100k EUR",
                    "category": "Software Development",
                    "job_type": "full_time",
                },
                {
                    "id": 102,
                    "title": "",
                    "company_name": "Broken Inc",
                    "url": "not-a-valid-url",
                },
            ]
        }

        mock_session = MagicMock()
        mock_session.get.return_value = mock_response

        scraper = RemotiveScraper(category="software-dev", session=mock_session)
        jobs = scraper.fetch_jobs()

        mock_session.get.assert_called_once()
        call_args, call_kwargs = mock_session.get.call_args
        self.assertEqual(call_args[0], REMOTIVE_API_URL)
        self.assertEqual(call_kwargs["params"], {"category": "software-dev"})

        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job.title, "Java Backend Developer")
        self.assertEqual(job.company, "Acme Corp")
        self.assertEqual(
            str(job.url),
            "https://remotive.com/remote-jobs/software-development/java-backend-101",
        )
        self.assertEqual(job.description, "Experience with Quarkus & Kafka.")
        self.assertEqual(job.tags, ["Java", "Quarkus"])
        self.assertEqual(job.published_at, datetime(2026, 11, 25, 11, 26, 35))
        self.assertEqual(job.source, "remotive")


class JobDatabaseTests(unittest.TestCase):
    def _sample_job(self, suffix: str) -> JobListing:
        return JobListing(
            title=f"Backend Developer {suffix}",
            company="Example GmbH",
            url=f"https://remotive.com/remote-jobs/software-development/job-{suffix}",
            description="Java and PostgreSQL role.",
            tags=["Java", "PostgreSQL"],
            published_at=datetime(2026, 11, 20, 9, 0, 0),
        )

    def test_save_jobs_prevents_duplicates_by_url(self) -> None:
        job_a = self._sample_job("1")
        job_b = self._sample_job("2")
        duplicate_a = self._sample_job("1")

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "jobs.db"
            with JobDatabase(db_path) as db:
                # Duplicate within the same batch
                inserted_first = db.save_jobs([job_a, duplicate_a, job_b])
                self.assertEqual(inserted_first, 2)
                self.assertEqual(db.count_jobs(), 2)

                # Duplicate across separate calls
                job_c = self._sample_job("3")
                inserted_second = db.save_jobs([job_a, job_b, job_c])
                self.assertEqual(inserted_second, 1)
                self.assertEqual(db.count_jobs(), 3)

                stored = db.get_all_jobs()
                self.assertEqual(len(stored), 3)
                self.assertEqual(stored[0].tags, ["Java", "PostgreSQL"])


class CliMainTests(unittest.TestCase):
    def test_cli_runs_pipeline_and_reports_new_jobs(self) -> None:
        sample_jobs = [
            JobListing(
                title="Java Developer",
                company="TestCo",
                url="https://remotive.com/remote-jobs/software-development/java-dev-1",
                description="Java & Quarkus",
                tags=["Java", "Quarkus"],
                published_at=datetime(2026, 11, 25, 10, 0, 0),
            )
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            with patch.object(RemotiveScraper, "fetch_jobs", return_value=sample_jobs):
                buf1 = io.StringIO()
                with redirect_stdout(buf1):
                    rc1 = cli_main.main(["--db", str(db_path)])
                self.assertEqual(rc1, 0)
                self.assertIn("Neu hinzugefügte Jobs:      1", buf1.getvalue())

                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = cli_main.main(["--db", str(db_path)])
                self.assertEqual(rc2, 0)
                self.assertIn("Neu hinzugefügte Jobs:      0", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
