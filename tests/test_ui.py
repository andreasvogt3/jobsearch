"""Unit tests and headless Streamlit AppTest checks for the jobsearch UI."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from streamlit.testing.v1 import AppTest

from src.config_loader import (
    CandidateProfile,
    dump_profile_yaml,
    load_profile,
    parse_profile_yaml,
    save_profile,
)
from src.models import ScoredJob
from src.ui.filters import (
    JobFilterCriteria,
    compute_kpis,
    compute_skill_frequencies,
    compute_source_distribution,
    filter_jobs,
    format_salary_range,
    jobs_to_csv_bytes,
    jobs_to_json_bytes,
    parse_multiline_or_csv,
)


def _sample_scored_job(job_id: int, **overrides: object) -> ScoredJob:
    defaults: dict[str, object] = {
        "id": job_id,
        "source": "remotive",
        "external_id": f"ext-{job_id}",
        "title": f"Backend Developer {job_id}",
        "company": "Acme GmbH",
        "location": "Europe",
        "is_remote": True,
        "url": f"https://example.com/jobs/{job_id}",
        "description": "Clean description.",
        "tags": ["Backend"],
        "salary_min": 70000.0,
        "salary_max": 90000.0,
        "salary_currency": "EUR",
        "published_at": datetime(2026, 11, 25, 10, 0, 0, tzinfo=timezone.utc),
        "rule_score": 65.0,
        "llm_score": None,
        "final_score": 65.0,
        "matched_skills": {
            "must_have": ["LangA"],
            "core": ["FrameworkA", "DatabaseA"],
            "nice_to_have": ["ContainerTech"],
            "excluded": [],
            "roles": ["Backend Developer"],
        },
        "llm_summary": None,
        "llm_pros": [],
        "llm_cons": [],
        "workation_friendly": None,
        "disqualified": False,
        "disqualification_reason": None,
        "scored_at": datetime(2026, 11, 26, 12, 0, 0),
        "status": "new",
    }
    defaults.update(overrides)
    return ScoredJob(**defaults)  # type: ignore[arg-type]


class ProfilePersistenceTests(unittest.TestCase):
    def test_parse_dump_and_save_profile_roundtrip(self) -> None:
        profile = CandidateProfile(
            target_roles=["Software Engineer"],
            must_have_skills=["LangA"],
            core_skills=["FrameworkA", "DatabaseA"],
            nice_to_have_skills=["ContainerTech"],
            exclude_keywords=["On-site only"],
            remote_only=True,
            min_rule_score_for_llm=55.0,
            enabled_sources=["remotive", "arbeitnow"],
        )
        raw_yaml = dump_profile_yaml(profile)
        parsed = parse_profile_yaml(raw_yaml.encode("utf-8"))
        self.assertEqual(parsed, profile)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "custom_profile.yaml"
            save_profile(profile, target)
            loaded = load_profile(target)
            self.assertEqual(loaded, profile)


class UiFilterAndAnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = CandidateProfile(
            target_roles=["Backend Developer"],
            must_have_skills=["LangA"],
            core_skills=["FrameworkA", "DatabaseA"],
            nice_to_have_skills=["ContainerTech", "APIDesign"],
        )
        self.jobs = [
            _sample_scored_job(
                1,
                source="remotive",
                title="Senior Backend Developer",
                company="Alpha Labs",
                final_score=82.0,
                rule_score=70.0,
                llm_score=90.0,
                workation_friendly=True,
                status="saved",
            ),
            _sample_scored_job(
                2,
                source="arbeitnow",
                title="Platform Engineer",
                company="Beta GmbH",
                final_score=45.0,
                rule_score=45.0,
                workation_friendly=False,
                status="applied",
                matched_skills={
                    "must_have": ["LangA"],
                    "core": ["FrameworkA"],
                    "nice_to_have": ["APIDesign"],
                    "excluded": [],
                    "roles": [],
                },
            ),
            _sample_scored_job(
                3,
                source="wwr",
                title="Marketing Lead",
                company="Gamma Inc",
                final_score=0.0,
                rule_score=0.0,
                disqualified=True,
                disqualification_reason="Kein Must-Have-Skill gefunden",
                status="rejected",
                matched_skills={"must_have": [], "core": [], "nice_to_have": [], "excluded": [], "roles": []},
            ),
        ]

    def test_filter_jobs_applies_score_source_status_workation_and_search(self) -> None:
        # Default criteria (min_score=25, exclude disqualified) returns jobs 1 & 2 sorted desc
        res_default = filter_jobs(self.jobs, JobFilterCriteria(min_score=25.0))
        self.assertEqual([j.id for j in res_default], [1, 2])

        # Workation-only returns only job 1
        res_workation = filter_jobs(
            self.jobs,
            JobFilterCriteria(min_score=0.0, workation_only=True),
        )
        self.assertEqual([j.id for j in res_workation], [1])

        # Source & status filter
        res_source = filter_jobs(
            self.jobs,
            JobFilterCriteria(min_score=0.0, sources=["arbeitnow"], statuses=["applied"]),
        )
        self.assertEqual([j.id for j in res_source], [2])

        # Free-text search matches matched skills and company name
        res_search = filter_jobs(
            self.jobs,
            JobFilterCriteria(min_score=0.0, search_query="apidesign"),
        )
        self.assertEqual([j.id for j in res_search], [2])

        # Including disqualified includes job 3 at the bottom
        res_all = filter_jobs(
            self.jobs,
            JobFilterCriteria(min_score=0.0, include_disqualified=True),
        )
        self.assertEqual([j.id for j in res_all], [1, 2, 3])

    def test_compute_kpis_and_analytics_dataframes(self) -> None:
        kpis = compute_kpis(self.jobs, datetime(2026, 12, 1, 8, 30))
        self.assertEqual(kpis["total_jobs"], 3)
        self.assertEqual(kpis["qualified_jobs"], 2)
        self.assertEqual(kpis["top_matches"], 1)
        self.assertEqual(kpis["saved_count"], 1)
        self.assertEqual(kpis["applied_count"], 1)
        self.assertEqual(kpis["tracked_count"], 2)
        self.assertEqual(kpis["last_updated"], "01.12.2026 08:30 UTC")

        qualified = self.jobs[:2]
        skill_df = compute_skill_frequencies(qualified, self.profile)
        self.assertFalse(skill_df.empty)
        self.assertEqual(skill_df.iloc[0]["Skill"], "FrameworkA")
        self.assertEqual(skill_df.iloc[0]["Treffer"], 2)

        source_df = compute_source_distribution(qualified)
        self.assertEqual(len(source_df), 2)
        self.assertEqual(set(source_df["Quelle"]), {"remotive", "arbeitnow"})

    def test_formatting_parsing_and_exports(self) -> None:
        self.assertEqual(format_salary_range(self.jobs[0]), "70.000 – 90.000 EUR")
        no_sal = _sample_scored_job(99, salary_min=None, salary_max=None, salary_currency=None)
        self.assertEqual(format_salary_range(no_sal), "—")

        parsed_list = parse_multiline_or_csv("Skill A, Skill B\nskill a\n  Skill C  ")
        self.assertEqual(parsed_list, ["Skill A", "Skill B", "Skill C"])

        csv_bytes = jobs_to_csv_bytes(self.jobs[:2])
        self.assertIn("Alpha Labs", csv_bytes.decode("utf-8-sig"))
        self.assertIn("Beta GmbH", csv_bytes.decode("utf-8-sig"))

        json_bytes = jobs_to_json_bytes(self.jobs[:2])
        decoded = json.loads(json_bytes.decode("utf-8"))
        self.assertEqual(len(decoded), 2)
        self.assertEqual(decoded[0]["company"], "Alpha Labs")


class StreamlitAppSmokeTest(unittest.TestCase):
    def test_app_renders_master_detail_cockpit_and_decluttered_sidebar(self) -> None:
        app_path = Path(__file__).resolve().parent.parent / "app.py"
        at = AppTest.from_file(str(app_path), default_timeout=20)
        at.run()

        self.assertFalse(at.exception, f"Streamlit app raised exception: {at.exception}")
        self.assertTrue(len(at.title) >= 1)
        self.assertEqual(at.title[0].value, "Remote Job Radar")

        # Sleek 4-metric KPI row
        self.assertEqual(len(at.metric), 4)
        self.assertEqual(
            [m.label for m in at.metric],
            ["Treffer angezeigt", "Top-Matches ≥ 60", "Gemerkt / Beworben", "Stand"],
        )

        # Two main tabs: Cockpit & Analytics
        self.assertEqual(len(at.tabs), 2)

        # Master table has exact 4 compact columns and NO redundant selectbox below it
        self.assertGreaterEqual(len(at.dataframe), 1)
        master_df = at.dataframe[0].value
        self.assertEqual(
            list(master_df.columns),
            ["Score", "Stelle & Firma", "Quelle", "Status"],
        )
        self.assertEqual(len(at.selectbox), 0)

        # Decluttered sidebar: status pills default to 'all', source multiselect starts empty
        status_pills = at.sidebar.pills(key="sidebar_status_pills")
        self.assertEqual(status_pills.value, "all")
        source_filter = at.sidebar.multiselect(key="sidebar_source_filter")
        self.assertEqual(source_filter.value, [])

        # Two collapsed expanders at bottom of sidebar (Pipeline & Profile Editor)
        self.assertEqual(len(at.sidebar.expander), 2)
        self.assertEqual(at.sidebar.expander[0].label, "⚙️ Pipeline (Scrape & Scoring)")
        self.assertEqual(at.sidebar.expander[1].label, "👤 Suchprofil & Skills bearbeiten")
        self.assertFalse(at.sidebar.expander[0].proto.expanded)
        self.assertFalse(at.sidebar.expander[1].proto.expanded)

        # Interact with sidebar min_score slider, status pills, and free-text search
        at.sidebar.slider(key="sidebar_min_score").set_value(40).run()
        self.assertFalse(at.exception)
        at.sidebar.pills(key="sidebar_status_pills").set_value("saved").run()
        self.assertFalse(at.exception)
        at.sidebar.pills(key="sidebar_status_pills").set_value("all").run()
        at.sidebar.text_input(key="sidebar_search_query").set_value("nonexistent_query_xyz").run()
        self.assertFalse(at.exception)
        self.assertTrue(any("Keine Stellen" in info.value for info in at.info))

    def test_empty_db_triggers_initial_cloud_bootstrap_without_llm(self) -> None:
        from unittest.mock import patch
        from src.database import JobDatabase
        from src.scoring.pipeline import ScoringSummary
        from src.ui.state import ensure_initial_data

        with tempfile.TemporaryDirectory() as tmpdir:
            db = JobDatabase(Path(tmpdir) / "empty.db")
            db.init_db()
            profile = CandidateProfile(enabled_sources=["remotive"])

            mock_summary = ScoringSummary(total_evaluated=5, qualified_count=3)
            with (
                patch("src.ui.state.st.session_state", {}),
                patch("src.ui.state.st.status") as mock_status,
                patch("src.ui.state.st.write"),
                patch(
                    "src.ui.state.run_scrape_and_score",
                    return_value=([], mock_summary),
                ) as mock_run,
            ):
                mock_status.return_value.__enter__.return_value = mock_status
                result = ensure_initial_data(db, profile)

            self.assertIsNotNone(result)
            mock_run.assert_called_once()
            self.assertFalse(mock_run.call_args.kwargs["use_llm"])
            db.close()

    def test_sync_secrets_bridges_jooble_api_key(self) -> None:
        import os
        from unittest.mock import patch
        from src.ui.state import sync_secrets_to_env

        fake_env: dict[str, str] = {}
        with (
            patch.dict(os.environ, fake_env, clear=True),
            patch("src.ui.state.load_dotenv"),
            patch("src.ui.state.st.secrets", {"JOOBLE_API_KEY": "demo-jooble-secret"}),
        ):
            sync_secrets_to_env()
            self.assertEqual(os.environ.get("JOOBLE_API_KEY"), "demo-jooble-secret")


if __name__ == "__main__":
    unittest.main()
