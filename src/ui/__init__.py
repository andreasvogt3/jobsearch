"""Streamlit UI package for jobsearch."""

from src.ui.dashboard import inject_custom_styles, render_dashboard
from src.ui.filters import (
    JobFilterCriteria,
    STATUS_LABELS,
    compute_kpis,
    compute_skill_frequencies,
    compute_source_distribution,
    filter_jobs,
    format_salary_range,
    jobs_to_csv_bytes,
    jobs_to_json_bytes,
)
from src.ui.sidebar import render_sidebar
from src.ui.state import (
    ensure_initial_data,
    get_active_profile,
    get_database,
    invalidate_jobs_cache,
    load_jobs_cached,
    load_last_updated_cached,
    sync_secrets_to_env,
)

__all__ = [
    "JobFilterCriteria",
    "STATUS_LABELS",
    "compute_kpis",
    "compute_skill_frequencies",
    "compute_source_distribution",
    "ensure_initial_data",
    "filter_jobs",
    "format_salary_range",
    "get_active_profile",
    "get_database",
    "inject_custom_styles",
    "invalidate_jobs_cache",
    "jobs_to_csv_bytes",
    "jobs_to_json_bytes",
    "load_jobs_cached",
    "load_last_updated_cached",
    "render_dashboard",
    "render_sidebar",
    "sync_secrets_to_env",
]
