"""Streamlit state, secrets bridging, caching, and pipeline orchestration helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
import streamlit as st

from src.config_loader import CandidateProfile, DEFAULT_PROFILE_PATH, load_profile
from src.database import DEFAULT_DB_PATH, JobDatabase
from src.models import ScoredJob
from src.scoring.pipeline import DEFAULT_LLM_LIMIT, ScoringPipeline, ScoringSummary
from src.scraper.manager import ScraperManager, ScraperRunResult

_SECRET_KEYS: tuple[str, ...] = (
    "ADZUNA_APP_ID",
    "ADZUNA_APP_KEY",
    "JOOBLE_API_KEY",
    "LLM_PROVIDER",
    "OLLAMA_BASE_URL",
    "OLLAMA_MODEL",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
)


def sync_secrets_to_env() -> None:
    """Load local .env and bridge Streamlit Community Cloud secrets into os.environ."""
    load_dotenv()

    try:
        secrets_obj = st.secrets
        for key in _SECRET_KEYS:
            if key in secrets_obj:
                value = str(secrets_obj[key]).strip()
                if value:
                    os.environ.setdefault(key, value)
    except Exception:  # noqa: BLE001 — local runs without secrets.toml are normal
        pass

    # On Streamlit Community Cloud, if GEMINI_API_KEY is configured via Secrets
    # and LLM_PROVIDER was not explicitly set, default automatically to Gemini.
    if os.getenv("GEMINI_API_KEY") and not os.getenv("LLM_PROVIDER"):
        os.environ["LLM_PROVIDER"] = "gemini"


@st.cache_resource(show_spinner=False)
def get_database(db_path: str = str(DEFAULT_DB_PATH)) -> JobDatabase:
    """Return a cached, initialized JobDatabase instance."""
    db = JobDatabase(Path(db_path))
    db.init_db()
    return db


@st.cache_data(ttl=300, show_spinner=False)
def load_jobs_cached(db_path: str = str(DEFAULT_DB_PATH)) -> list[ScoredJob]:
    """Load all persisted ScoredJob records with caching for instant UI filtering."""
    db = get_database(db_path)
    return db.get_scored_jobs(include_disqualified=True)


@st.cache_data(ttl=300, show_spinner=False)
def load_last_updated_cached(db_path: str = str(DEFAULT_DB_PATH)) -> datetime | None:
    """Load the latest scrape/scoring timestamp from SQLite."""
    db = get_database(db_path)
    return db.get_last_updated()


def invalidate_jobs_cache() -> None:
    """Clear cached database queries after any write (scrape, score, status update)."""
    load_jobs_cached.clear()
    load_last_updated_cached.clear()


def get_active_profile(profile_path: Path = DEFAULT_PROFILE_PATH) -> CandidateProfile:
    """Load the active CandidateProfile into session_state if not already present."""
    if "active_profile" not in st.session_state:
        if profile_path.is_file():
            st.session_state["active_profile"] = load_profile(profile_path)
        else:
            st.session_state["active_profile"] = CandidateProfile()
    return st.session_state["active_profile"]


def run_scrape_and_score(
    db: JobDatabase,
    profile: CandidateProfile,
    *,
    enabled_sources: Sequence[str],
    use_llm: bool,
    llm_limit: int = DEFAULT_LLM_LIMIT,
) -> tuple[list[tuple[ScraperRunResult, int]], ScoringSummary]:
    """Execute enabled scrapers, persist new postings, and run two-phase scoring."""
    manager = ScraperManager(profile=profile, enabled_sources=list(enabled_sources))
    scrape_results = manager.run()

    per_source_counts: list[tuple[ScraperRunResult, int]] = []
    for result in scrape_results:
        saved = db.save_jobs(result.jobs) if result.jobs else 0
        per_source_counts.append((result, saved))

    pipeline = ScoringPipeline(
        profile=profile,
        db=db,
        use_llm=use_llm,
        llm_limit=llm_limit,
    )
    scoring_summary = pipeline.run(rescore=False)
    invalidate_jobs_cache()
    return per_source_counts, scoring_summary


def run_rescore(
    db: JobDatabase,
    profile: CandidateProfile,
    *,
    use_llm: bool,
    llm_limit: int = DEFAULT_LLM_LIMIT,
) -> ScoringSummary:
    """Re-evaluate all stored jobs against the active profile."""
    pipeline = ScoringPipeline(
        profile=profile,
        db=db,
        use_llm=use_llm,
        llm_limit=llm_limit,
    )
    scoring_summary = pipeline.run(rescore=True)
    invalidate_jobs_cache()
    return scoring_summary


def ensure_initial_data(
    db: JobDatabase,
    profile: CandidateProfile,
) -> dict[str, Any] | None:
    """Auto-bootstrap initial scrape & rule-scoring when data/jobs.db is empty (Cloud/Demo)."""
    if st.session_state.get("initial_bootstrap_done"):
        return None

    if db.count_jobs() > 0:
        st.session_state["initial_bootstrap_done"] = True
        return None

    with st.status(
        "Initialer Datenabruf läuft (Datenbank ist noch leer) …",
        expanded=True,
    ) as status_box:
        st.write("Rufe aktuelle Remote-Stellenanzeigen aus den aktivierten Quellen ab …")
        per_source, scoring_summary = run_scrape_and_score(
            db,
            profile,
            enabled_sources=profile.enabled_sources,
            use_llm=False,
        )
        total_saved = sum(saved for _, saved in per_source)
        st.write(
            f"{total_saved} Stellen gespeichert, {scoring_summary.qualified_count} qualifizierte Treffer bewertet."
        )
        status_box.update(
            label=f"Initialer Datenabruf abgeschlossen ({total_saved} Stellen geladen)",
            state="complete",
            expanded=False,
        )

    st.session_state["initial_bootstrap_done"] = True
    return {"saved": total_saved, "scoring": scoring_summary}
