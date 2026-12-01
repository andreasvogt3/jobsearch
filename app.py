"""Streamlit web application entry point for jobsearch (local & Streamlit Community Cloud)."""

from __future__ import annotations

import logging
from pathlib import Path

import streamlit as st

from src.config_loader import DEFAULT_PROFILE_PATH
from src.database import DEFAULT_DB_PATH
from src.ui.dashboard import inject_custom_styles, render_dashboard
from src.ui.filters import filter_jobs
from src.ui.sidebar import render_sidebar
from src.ui.state import (
    ensure_initial_data,
    get_active_profile,
    get_database,
    load_jobs_cached,
    load_last_updated_cached,
    sync_secrets_to_env,
)

LOGO_PNG_PATH = Path(__file__).resolve().parent / "assets" / "logo.png"

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s [%(name)s] %(message)s",
)


def main() -> None:
    """Configure page, bootstrap DB if empty, and render sidebar + dashboard."""
    st.set_page_config(
        page_title="jobsearch — Remote Job Radar",
        page_icon=str(LOGO_PNG_PATH) if LOGO_PNG_PATH.is_file() else "🧭",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_custom_styles()
    sync_secrets_to_env()

    profile = get_active_profile(DEFAULT_PROFILE_PATH)
    db_path_str = str(DEFAULT_DB_PATH)
    db = get_database(db_path_str)

    # Automatic demo/cloud bootstrap if database does not exist yet or is empty
    ensure_initial_data(db, profile)

    all_jobs = load_jobs_cached(db_path_str)
    last_updated = load_last_updated_cached(db_path_str)
    available_sources = sorted({job.source for job in all_jobs})

    criteria = render_sidebar(
        db=db,
        profile=profile,
        available_sources=available_sources,
        profile_path=DEFAULT_PROFILE_PATH,
    )

    filtered_jobs = filter_jobs(all_jobs, criteria)

    render_dashboard(
        all_jobs=all_jobs,
        filtered_jobs=filtered_jobs,
        last_updated=last_updated,
        profile=profile,
        db=db,
    )


if __name__ == "__main__":
    main()
