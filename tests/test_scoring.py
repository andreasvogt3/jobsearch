"""Unit tests for the two-phase scoring engine (RuleScorer, LLMScorer, ScoringPipeline)."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock

import requests

import main as cli_main
from src.config_loader import CandidateProfile
from src.database import JobDatabase
from src.models import JobPosting
from src.scoring.llm_scorer import (
    LLMScoreResult,
    LLMScorer,
    compute_final_score,
)
from src.scoring.pipeline import ScoringPipeline
from src.scoring.rule_scorer import RuleScorer, compile_keyword_pattern


def _make_job(**overrides: object) -> JobPosting:
    defaults: dict[str, object] = {
        "source": "remotive",
        "external_id": "job-1",
        "title": "Backend Developer",
        "company": "Acme GmbH",
        "location": "Europe",
        "is_remote": True,
        "url": "https://example.com/jobs/1",
        "description": "We build microservices.",
        "tags": [],
        "published_at": datetime(2026, 11, 25, 10, 0, 0, tzinfo=timezone.utc),
    }
    defaults.update(overrides)
    return JobPosting(**defaults)  # type: ignore[arg-type]


class KeywordPatternTests(unittest.TestCase):
    def test_special_characters_and_word_boundaries(self) -> None:
        # C++ and C# match cleanly next to punctuation/spaces
        cpp = compile_keyword_pattern("C++")
        self.assertIsNotNone(cpp.search("Experience with C++, Rust, and Go"))
        self.assertIsNotNone(cpp.search("Modern (C++) systems"))
        self.assertIsNone(cpp.search("AC++ custom tool"))

        csharp = compile_keyword_pattern("C#")
        self.assertIsNotNone(csharp.search("Backend with C# / .NET"))
        self.assertIsNone(csharp.search("AC#"))

        nodejs = compile_keyword_pattern("Node.js")
        self.assertIsNotNone(nodejs.search("Building APIs in Node.js and TypeScript"))
        self.assertIsNone(nodejs.search("NodeXjs"))

        dotnet = compile_keyword_pattern(".NET")
        self.assertIsNotNone(dotnet.search("ASP.NET Core backend"))

        # Multi-word keyword tolerates variable whitespace
        javaee = compile_keyword_pattern("Java EE")
        self.assertIsNotNone(javaee.search("Migration from Java  EE to modern runtimes"))

        # Exact word boundary prevents substring false positives
        java = compile_keyword_pattern("Java")
        self.assertIsNone(java.search("Senior JavaScript Developer"))
        self.assertIsNotNone(java.search("Java/Kotlin Engineer"))

        rest = compile_keyword_pattern("REST")
        self.assertIsNone(rest.search("An interesting opportunity"))
        self.assertIsNotNone(rest.search("Design REST-APIs"))


class RuleScorerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = CandidateProfile(
            target_roles=["Java Full Stack Developer", "Backend Developer"],
            must_have_skills=["Java"],
            core_skills=["Quarkus", "Spring Boot", "Java EE", "Apache Kafka", "PostgreSQL"],
            nice_to_have_skills=["Docker", "REST", "JUnit", "Selenium", "Python", "Oracle"],
            exclude_keywords=["Angular", "Senior Architect", "On-site only"],
            remote_only=True,
        )
        self.scorer = RuleScorer(self.profile)

    def test_disqualifies_non_remote_when_remote_only_enabled(self) -> None:
        job = _make_job(
            title="Backend Developer",
            is_remote=False,
            description="Java, Quarkus, Spring Boot. Office in Munich.",
        )
        result = self.scorer.score(job)
        self.assertTrue(result.disqualified)
        self.assertEqual(result.score, 0.0)
        self.assertIn("Nicht remote", result.disqualification_reason or "")

    def test_remote_text_indicator_rescues_false_flag_unless_negated(self) -> None:
        german_remote_phrases = (
            "Java und Spring Boot. 100% Homeoffice möglich.",
            "Java Backend-Rolle mit ortsunabhängig flexiblem Arbeiten.",
            "Java Entwickler – deutschlandweit remote im agilen Team.",
            "Java und PostgreSQL mit modernem mobiles Arbeiten Konzept.",
        )
        for desc in german_remote_phrases:
            with self.subTest(desc=desc):
                job = _make_job(title="Backend Developer", is_remote=False, description=desc)
                result = self.scorer.score(job)
                self.assertFalse(result.disqualified, f"Expected remote rescue for: {desc}")
                self.assertGreater(result.score, 0.0)

        negated_phrases = (
            "Java role. Not remote, office attendance required.",
            "Java Entwickler, kein Homeoffice, Präsenzpflicht vor Ort.",
        )
        for desc in negated_phrases:
            with self.subTest(negated=desc):
                job = _make_job(title="Backend Developer", is_remote=False, description=desc)
                result = self.scorer.score(job)
                self.assertTrue(result.disqualified)
                self.assertEqual(result.score, 0.0)

    def test_disqualifies_on_exclude_keywords_in_title_or_strongly_in_description(self) -> None:
        # Excluded keyword in title
        title_excluded = _make_job(
            title="Angular & Java Backend Developer",
            description="Java, Quarkus, PostgreSQL",
        )
        res_title = self.scorer.score(title_excluded)
        self.assertTrue(res_title.disqualified)
        self.assertEqual(res_title.score, 0.0)
        self.assertIn("Angular", res_title.matched_excluded)

        # Excluded keyword repeated (>= 2x) in description
        desc_strong = _make_job(
            title="Backend Developer",
            description="Java and Quarkus backend plus Angular SPA and Angular Material UI.",
        )
        res_strong = self.scorer.score(desc_strong)
        self.assertTrue(res_strong.disqualified)
        self.assertEqual(res_strong.score, 0.0)

        # Single-hit location exclusion ("On-site only") in description
        onsite_desc = _make_job(
            title="Backend Developer",
            description="Java, Spring Boot. Note: On-site only in Frankfurt.",
        )
        res_onsite = self.scorer.score(onsite_desc)
        self.assertTrue(res_onsite.disqualified)
        self.assertEqual(res_onsite.score, 0.0)

        # Single casual mention in description is penalized but does not hard-disqualify
        soft_mention = _make_job(
            title="Backend Developer",
            description="Java, Quarkus, Spring Boot, PostgreSQL. Collaborates with Senior Architect.",
        )
        res_soft = self.scorer.score(soft_mention)
        self.assertFalse(res_soft.disqualified)
        self.assertIn("Senior Architect", res_soft.matched_excluded)
        self.assertGreater(res_soft.score, 0.0)

    def test_disqualifies_when_no_must_have_skill_matches(self) -> None:
        job = _make_job(
            title="Backend Developer",
            description="TypeScript, JavaScript, Node.js, PostgreSQL, Docker.",
            tags=["JavaScript", "PostgreSQL"],
        )
        result = self.scorer.score(job)
        self.assertTrue(result.disqualified)
        self.assertEqual(result.score, 0.0)
        self.assertEqual(result.matched_must_have, [])

    def test_weighted_scoring_and_core_title_bonus_capped_at_100(self) -> None:
        # Exact match: must_have=1/1 (25), core=2/5 (20), nice=2/6 (5), role=1.0 (10) -> 60.0
        job_standard = _make_job(
            title="Backend Developer",
            description="Work with Java, Quarkus, PostgreSQL, Docker and REST APIs.",
        )
        res_std = self.scorer.score(job_standard)
        self.assertFalse(res_std.disqualified)
        self.assertEqual(res_std.score, 60.0)
        self.assertEqual(res_std.matched_must_have, ["Java"])
        self.assertEqual(res_std.matched_core, ["Quarkus", "PostgreSQL"])
        self.assertEqual(res_std.matched_nice_to_have, ["Docker", "REST"])

        # Same skills + core skill directly in title -> +5 bonus = 65.0
        job_bonus = _make_job(
            title="Backend Developer (Quarkus)",
            description="Work with Java, Quarkus, PostgreSQL, Docker and REST APIs.",
        )
        res_bonus = self.scorer.score(job_bonus)
        self.assertEqual(res_bonus.score, 65.0)

        # All skills matched + core skill in title -> capped cleanly at 100.0
        job_perfect = _make_job(
            title="Java Full Stack Developer - Spring Boot",
            description=(
                "Java, Quarkus, Spring Boot, Java EE, Apache Kafka, PostgreSQL, "
                "Docker, REST, JUnit, Selenium, Python, Oracle"
            ),
        )
        res_perfect = self.scorer.score(job_perfect)
        self.assertEqual(res_perfect.score, 100.0)


class LLMScorerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = CandidateProfile(
            target_roles=["Backend Developer"],
            must_have_skills=["Python"],
            core_skills=["FastAPI", "PostgreSQL"],
            min_rule_score_for_llm=50.0,
        )
        self.job = _make_job(
            title="Backend Developer (FastAPI)",
            description="Python, FastAPI, PostgreSQL. Remote across EU.",
        )
        self.rule_high = RuleScorer(self.profile).score(self.job)

    def test_ollama_backend_parses_structured_json(self) -> None:
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "message": {
                "content": json.dumps(
                    {
                        "llm_score": 88,
                        "summary": (
                            "Die Stelle passt hervorragend zu den gesuchten Backend-Skills. "
                            "EU-weites Remote-Arbeiten unterstützt das Profil optimal."
                        ),
                        "pros": ["Starker Skill-Match", "100% Remote in der EU"],
                        "cons": ["Keine Gehaltsangabe"],
                        "workation_friendly": True,
                    }
                )
            }
        }
        session = MagicMock()
        session.post.return_value = mock_resp

        scorer = LLMScorer(
            provider="ollama",
            ollama_base_url="http://localhost:11434",
            ollama_model="gemma4",
            load_env=False,
            session=session,
        )
        result = scorer.score(self.job, self.profile, self.rule_high)

        self.assertIsInstance(result, LLMScoreResult)
        assert result is not None
        self.assertEqual(result.llm_score, 88.0)
        self.assertTrue(result.workation_friendly)
        self.assertEqual(len(result.pros), 2)
        self.assertEqual(result.cons, ["Keine Gehaltsangabe"])

        call_args, call_kwargs = session.post.call_args
        self.assertEqual(call_args[0], "http://localhost:11434/api/chat")
        self.assertEqual(call_kwargs["json"]["model"], "gemma4")
        self.assertEqual(call_kwargs["json"]["format"], "json")

    def test_gemini_backend_parses_structured_json(self) -> None:
        mock_response = MagicMock()
        mock_response.text = json.dumps(
            {
                "llm_score": 82.5,
                "summary": "Guter Match für Backend-Entwicklung. Zeitzonenanforderung unklar.",
                "pros": ["Passender Tech-Stack"],
                "cons": ["Zeitzone prüfen"],
                "workation_friendly": False,
            }
        )
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = mock_response

        scorer = LLMScorer(
            provider="gemini",
            gemini_api_key="test-key",
            gemini_model="gemini-2.5-flash",
            load_env=False,
            genai_client=mock_client,
        )
        result = scorer.score(self.job, self.profile, self.rule_high)

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.llm_score, 82.5)
        self.assertFalse(result.workation_friendly)
        mock_client.models.generate_content.assert_called_once()

    def test_unreachable_ollama_trips_circuit_breaker_and_falls_back_safely(self) -> None:
        session = MagicMock()
        session.post.side_effect = requests.ConnectionError("Connection refused")

        scorer = LLMScorer(
            provider="ollama",
            load_env=False,
            session=session,
        )
        first = scorer.score(self.job, self.profile, self.rule_high)
        second = scorer.score(self.job, self.profile, self.rule_high)

        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertFalse(scorer.is_available())
        # Should only attempt once before tripping the circuit breaker
        self.assertEqual(session.post.call_count, 1)

    def test_none_provider_and_missing_gemini_key_skip_gracefully(self) -> None:
        none_scorer = LLMScorer(provider="none", load_env=False)
        self.assertFalse(none_scorer.is_available())
        self.assertIsNone(none_scorer.score(self.job, self.profile, self.rule_high))

        gemini_no_key = LLMScorer(provider="gemini", gemini_api_key="", load_env=False)
        self.assertFalse(gemini_no_key.is_available())
        self.assertIsNone(gemini_no_key.score(self.job, self.profile, self.rule_high))

    def test_compute_final_score(self) -> None:
        self.assertEqual(compute_final_score(80.0, None), 80.0)
        self.assertEqual(compute_final_score(80.0, 90.0), 86.0)
        self.assertEqual(compute_final_score(50.0, 100.0), 80.0)


class ScoringPipelineAndMigrationTests(unittest.TestCase):
    def test_database_migrates_pre_scoring_schema_and_supports_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "pre_scoring.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source VARCHAR(64) NOT NULL,
                    external_id VARCHAR(256),
                    url VARCHAR(2048) NOT NULL UNIQUE,
                    title VARCHAR(512) NOT NULL,
                    company VARCHAR(256) NOT NULL,
                    location VARCHAR(256),
                    is_remote BOOLEAN NOT NULL DEFAULT 1,
                    description TEXT NOT NULL,
                    tags JSON NOT NULL,
                    salary_min FLOAT,
                    salary_max FLOAT,
                    salary_currency VARCHAR(16),
                    published_at DATETIME,
                    created_at DATETIME NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO jobs (source, url, title, company, is_remote, description, tags, created_at)
                VALUES ('remotive', 'https://example.com/jobs/legacy', 'Backend Developer', 'LegacyCo', 1, 'Python FastAPI PostgreSQL', '[]', '2026-11-20 10:00:00')
                """
            )
            conn.commit()
            conn.close()

            profile = CandidateProfile(
                target_roles=["Backend Developer"],
                must_have_skills=["Python"],
                core_skills=["FastAPI", "PostgreSQL"],
            )
            with JobDatabase(db_path) as db:
                pipeline = ScoringPipeline(profile=profile, db=db, use_llm=False)
                summary = pipeline.run()
                self.assertEqual(summary.total_evaluated, 1)
                self.assertEqual(summary.qualified_count, 1)

                top = db.get_top_jobs(limit=5)
                self.assertEqual(len(top), 1)
                self.assertEqual(top[0].status, "new")
                self.assertEqual(top[0].final_score, 100.0)
                self.assertIsNotNone(top[0].scored_at)

                self.assertTrue(db.update_job_status(top[0].id, "saved"))
                self.assertEqual(db.get_top_jobs(limit=5)[0].status, "saved")

                with self.assertRaises(ValueError):
                    db.update_job_status(top[0].id, "invalid_status")

    def test_pipeline_applies_llm_limit_to_top_candidates_and_respects_rescore(self) -> None:
        profile = CandidateProfile(
            target_roles=["Backend Developer"],
            must_have_skills=["Python"],
            core_skills=["FastAPI", "PostgreSQL"],
            min_rule_score_for_llm=50.0,
        )
        jobs = [
            _make_job(
                url="https://example.com/jobs/high",
                title="Backend Developer (FastAPI)",
                description="Python, FastAPI, PostgreSQL",
            ),
            _make_job(
                url="https://example.com/jobs/mid",
                title="Backend Developer",
                description="Python, FastAPI",
            ),
            _make_job(
                url="https://example.com/jobs/low",
                title="Sales Manager",
                description="No coding skills.",
            ),
        ]

        mock_llm = MagicMock(spec=LLMScorer)
        mock_llm.provider = "ollama"
        mock_llm.disabled_reason = None
        mock_llm.is_available.return_value = True
        mock_llm.score.return_value = LLMScoreResult(
            llm_score=95.0,
            summary="Sehr guter Fit. Remote problemlos möglich.",
            pros=["Voller Core-Match"],
            cons=[],
            workation_friendly=True,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "pipeline.db"
            with JobDatabase(db_path) as db:
                db.save_jobs(jobs)

                # llm_limit=1 -> only the highest rule-score candidate is sent to LLM
                pipeline = ScoringPipeline(
                    profile=profile,
                    db=db,
                    llm_scorer=mock_llm,
                    use_llm=True,
                    llm_limit=1,
                )
                summary = pipeline.run(rescore=False)
                self.assertEqual(summary.total_evaluated, 3)
                self.assertEqual(summary.qualified_count, 2)
                self.assertEqual(summary.disqualified_count, 1)
                self.assertEqual(summary.llm_eligible_count, 2)
                self.assertEqual(summary.llm_evaluated_count, 1)

                # Verify LLM received the highest-scoring job first
                scored_job_arg = mock_llm.score.call_args[0][0]
                self.assertEqual(str(scored_job_arg.url), "https://example.com/jobs/high")

                # Second run without rescore skips already-scored jobs
                summary_2 = pipeline.run(rescore=False)
                self.assertEqual(summary_2.total_evaluated, 0)

                # Second run with rescore re-evaluates all 3
                summary_3 = pipeline.run(rescore=True)
                self.assertEqual(summary_3.total_evaluated, 3)

    def test_cli_score_only_and_top_ranking_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "cli_score.db"
            with JobDatabase(db_path) as db:
                db.save_jobs(
                    [
                        _make_job(
                            url="https://example.com/jobs/java-top",
                            title="Backend Developer (Quarkus)",
                            company="TopCorp",
                            description="Java, Quarkus, Spring Boot, PostgreSQL, Docker, REST.",
                        ),
                        _make_job(
                            url="https://example.com/jobs/non-match",
                            title="Marketing Manager",
                            company="AdCorp",
                            description="Social media campaigns.",
                        ),
                    ]
                )

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main.main(
                    ["--db", str(db_path), "--score-only", "--no-llm", "--top", "5"]
                )
            self.assertEqual(rc, 0)
            output = buf.getvalue()
            self.assertIn("SCORING-ZUSAMMENFASSUNG", output)
            self.assertIn("TOP-5 TREFFER", output)
            self.assertIn("TopCorp", output)
            self.assertNotIn("AdCorp", output)


if __name__ == "__main__":
    unittest.main()
