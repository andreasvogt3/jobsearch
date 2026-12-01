"""Dark-Slate Master-Detail dashboard: compact KPIs, 2-column cockpit, dossier & analytics."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import html
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from src.config_loader import CandidateProfile
from src.database import JobDatabase
from src.models import ScoredJob, VALID_JOB_STATUSES
from src.ui.filters import (
    STATUS_BADGE_COLORS,
    compute_kpis,
    compute_skill_frequencies,
    compute_source_distribution,
    format_salary_range,
    format_status_label,
    jobs_to_csv_bytes,
    jobs_to_json_bytes,
)
from src.ui.state import invalidate_jobs_cache

_CUSTOM_CSS = """
<style>
.block-container {
    padding-top: 1.05rem;
    padding-bottom: 1.75rem;
    max-width: 1480px;
}
header[data-testid="stHeader"] {
    background: transparent;
}
h1 {
    font-size: 1.6rem !important;
    font-weight: 700 !important;
    letter-spacing: -0.02em;
    margin-bottom: 0 !important;
    padding-bottom: 0 !important;
}
[data-testid="stSidebar"] {
    border-right: 1px solid #1E293B;
}
[data-testid="stSidebar"] .block-container {
    padding-top: 1rem;
}
[data-testid="stMetric"] {
    background-color: #111827;
    border: 1px solid #1E293B;
    border-radius: 10px;
    padding: 0.65rem 0.9rem;
}
[data-testid="stMetricLabel"] {
    color: #94A3B8;
    font-size: 0.78rem;
    font-weight: 600;
    letter-spacing: 0.01em;
}
[data-testid="stMetricValue"] {
    color: #F1F5F9;
    font-size: 1.4rem;
    font-weight: 700;
}
[data-testid="stVerticalBlockBorderWrapper"] {
    border-color: #1E293B !important;
    border-radius: 10px !important;
    background-color: #111827;
}
.js-header-sub {
    color: #94A3B8;
    font-size: 0.85rem;
    margin-top: 0.1rem;
}
.js-badge-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.4rem;
    margin-bottom: 0.45rem;
}
.js-score-badge {
    display: inline-block;
    padding: 0.2rem 0.6rem;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 700;
    letter-spacing: 0.01em;
    border: 1px solid transparent;
}
.js-chip-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
    margin-top: 0.2rem;
    margin-bottom: 0.45rem;
}
.js-chip {
    display: inline-block;
    padding: 0.16rem 0.55rem;
    border-radius: 999px;
    font-size: 0.76rem;
    font-weight: 600;
    line-height: 1.35;
    border: 1px solid #1E293B;
}
.js-dossier-title {
    color: #F8FAFC;
    font-size: 1.25rem;
    font-weight: 700;
    line-height: 1.3;
    margin: 0.2rem 0 0.3rem 0;
}
.js-dossier-meta {
    color: #94A3B8;
    font-size: 0.86rem;
    margin-bottom: 0.65rem;
}
.js-score-strip {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 0.5rem;
    margin: 0.6rem 0 0.75rem 0;
}
.js-score-cell {
    background-color: #0B1120;
    border: 1px solid #1E293B;
    border-radius: 8px;
    padding: 0.45rem 0.65rem;
}
.js-score-cell-label {
    color: #94A3B8;
    font-size: 0.72rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
}
.js-score-cell-value {
    color: #F1F5F9;
    font-size: 1.1rem;
    font-weight: 700;
    margin-top: 0.1rem;
}
.js-llm-box {
    background-color: #0F1A2B;
    border: 1px solid #1E293B;
    border-radius: 8px;
    padding: 0.75rem 0.9rem;
    margin: 0.5rem 0 0.75rem 0;
}
.js-llm-summary {
    color: #E2E8F0;
    font-size: 0.88rem;
    line-height: 1.5;
    margin-bottom: 0.55rem;
}
.js-llm-cols {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0.75rem;
    font-size: 0.82rem;
    color: #CBD5E1;
}
.js-llm-cols ul {
    margin: 0.25rem 0 0 0;
    padding-left: 1.1rem;
}
.js-llm-cols li {
    margin-bottom: 0.2rem;
}
.js-description-body {
    white-space: pre-wrap;
    word-wrap: break-word;
    font-size: 0.86rem;
    line-height: 1.58;
    color: #CBD5E1;
    padding: 0.15rem 0.25rem;
}
.js-section-label {
    color: #94A3B8;
    font-size: 0.75rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    margin-bottom: 0.2rem;
}
</style>
"""


def inject_custom_styles() -> None:
    """Inject restrained Dark-Slate CSS matching .streamlit/config.toml."""
    st.markdown(_CUSTOM_CSS, unsafe_allow_html=True)


def _score_palette(score: float | None, disqualified: bool) -> tuple[str, str, str]:
    """Return (background, foreground, border) for a Dark-Slate score badge."""
    if disqualified or score is None:
        return "#1E293B", "#94A3B8", "#334155"
    if score >= 75.0:
        return "rgba(20, 184, 166, 0.18)", "#5EEAD4", "#0F766E"
    if score >= 50.0:
        return "rgba(56, 189, 248, 0.16)", "#7DD3FC", "#0369A1"
    if score >= 25.0:
        return "rgba(245, 158, 11, 0.16)", "#FCD34D", "#B45309"
    return "#1E293B", "#94A3B8", "#334155"


def _render_skill_pills(job: ScoredJob) -> None:
    """Render color-coded skill pills grouped cleanly in a compact block."""
    must_have = job.matched_skills.get("must_have", [])
    core = job.matched_skills.get("core", [])
    nice = job.matched_skills.get("nice_to_have", [])
    excluded = job.matched_skills.get("excluded", [])

    pills: list[str] = []
    for skill in must_have:
        pills.append(
            '<span class="js-chip" style="background:rgba(20,184,166,0.22);'
            f'color:#5EEAD4;border-color:#0F766E;">{html.escape(skill)}</span>'
        )
    for skill in core:
        pills.append(
            '<span class="js-chip" style="background:rgba(14,116,144,0.22);'
            f'color:#67E8F9;border-color:#155E75;">{html.escape(skill)}</span>'
        )
    for skill in nice:
        pills.append(
            '<span class="js-chip" style="background:#1E293B;'
            f'color:#CBD5E1;border-color:#334155;">{html.escape(skill)}</span>'
        )
    for kw in excluded:
        pills.append(
            '<span class="js-chip" style="background:rgba(239,68,68,0.18);'
            f'color:#FCA5A5;border-color:#991B1B;">✕ {html.escape(kw)}</span>'
        )

    st.markdown('<div class="js-section-label">Gematchte Skills</div>', unsafe_allow_html=True)
    if pills:
        st.markdown(f'<div class="js-chip-row">{"".join(pills)}</div>', unsafe_allow_html=True)
    else:
        st.caption("Keine Profil-Skills gematcht.")


def _render_action_notice() -> None:
    notice = st.session_state.pop("last_action_notice", None)
    if not notice:
        return
    level = notice.get("level", "info")
    msg = notice.get("message", "")
    details = notice.get("details") or []

    if level == "success":
        st.success(msg)
    elif level == "warning":
        st.warning(msg)
    else:
        st.info(msg)

    for detail in details:
        if detail:
            st.caption(f"Hinweis: {detail}")


def _render_header(
    *,
    profile: CandidateProfile,
    filtered_jobs: Sequence[ScoredJob],
) -> None:
    """Render a compact single-row header with title, profile info, and Export popover."""
    header_left, header_right = st.columns([5.2, 1.0], vertical_alignment="center")

    with header_left:
        st.title("Remote Job Radar")
        roles_preview = ", ".join(profile.target_roles[:2]) or "Beliebige Rollen"
        must_preview = ", ".join(profile.must_have_skills[:2])
        meta_parts = [roles_preview]
        if must_preview:
            meta_parts.append(f"Must-Have: {must_preview}")
        meta_parts.append(f"{len(profile.core_skills)} Core-Skills")
        st.markdown(
            f'<div class="js-header-sub">{html.escape(" · ".join(meta_parts))}</div>',
            unsafe_allow_html=True,
        )

    with header_right:
        with st.popover("Export", width="stretch"):
            st.caption(f"{len(filtered_jobs)} gefilterte Stellen")
            st.download_button(
                label="CSV herunterladen",
                data=jobs_to_csv_bytes(filtered_jobs),
                file_name="jobsearch_filtered_jobs.csv",
                mime="text/csv",
                width="stretch",
                disabled=len(filtered_jobs) == 0,
            )
            st.download_button(
                label="JSON herunterladen",
                data=jobs_to_json_bytes(filtered_jobs),
                file_name="jobsearch_filtered_jobs.json",
                mime="application/json",
                width="stretch",
                disabled=len(filtered_jobs) == 0,
            )


def _render_kpi_row(
    *,
    all_jobs: Sequence[ScoredJob],
    filtered_jobs: Sequence[ScoredJob],
    last_updated: datetime | None,
) -> None:
    """Render 4 sleek, scannable KPI metrics with minimal vertical footprint."""
    kpis = compute_kpis(all_jobs, last_updated)
    col1, col2, col3, col4 = st.columns(4)

    col1.metric(
        "Treffer angezeigt",
        f"{len(filtered_jobs)}",
        help=f"Gesamt gescrapt: {kpis['total_jobs']} | Qualifiziert: {kpis['qualified_jobs']}",
    )
    col2.metric("Top-Matches ≥ 60", f"{kpis['top_matches']}")
    col3.metric(
        "Gemerkt / Beworben",
        f"{kpis['tracked_count']}",
        help=f"Gemerkt: {kpis['saved_count']} | Beworben: {kpis['applied_count']}",
    )
    col4.metric(
        "Stand",
        kpis["last_updated_short"],
        help=f"Letzte Aktualisierung: {kpis['last_updated']}",
    )


def _build_master_dataframe(jobs: Sequence[ScoredJob]) -> pd.DataFrame:
    """Build a compact 4-column master table (Score, Stelle & Firma, Quelle, Status)."""
    rows: list[dict[str, Any]] = []
    for job in jobs:
        score = job.final_score if job.final_score is not None else (job.rule_score or 0.0)
        rows.append(
            {
                "Score": round(score, 1),
                "Stelle & Firma": f"{job.title} — {job.company}",
                "Quelle": job.source,
                "Status": format_status_label(job.status),
            }
        )
    return pd.DataFrame(rows)


def _render_detail_dossier(job: ScoredJob, db: JobDatabase) -> None:
    """Render the right-hand detail dossier directly alongside the master list."""
    bg_score, fg_score, border_score = _score_palette(job.final_score, job.disqualified)
    status_bg, status_fg, status_border = STATUS_BADGE_COLORS.get(
        job.status, ("#1E293B", "#CBD5E1", "#334155")
    )

    score_label = (
        "Disqualifiziert"
        if job.disqualified
        else f"Score {job.final_score:.1f}"
        if job.final_score is not None
        else "Unbewertet"
    )

    with st.container(border=True):
        # Header row: badges + title on left, primary link button on right
        head_left, head_right = st.columns([2.6, 1.3], vertical_alignment="top")
        with head_left:
            badges: list[str] = [
                f'<span class="js-score-badge" style="background:{bg_score};'
                f'color:{fg_score};border-color:{border_score};">'
                f"{html.escape(score_label)}</span>",
                f'<span class="js-chip" style="background:{status_bg};'
                f'color:{status_fg};border-color:{status_border};">'
                f"{html.escape(format_status_label(job.status))}</span>",
                f'<span class="js-chip" style="background:#0B1120;color:#94A3B8;'
                f'border-color:#1E293B;">{html.escape(job.source)}</span>',
            ]
            if job.is_remote:
                badges.append(
                    '<span class="js-chip" style="background:rgba(20,184,166,0.12);'
                    'color:#2DD4BF;border-color:#115E59;">Remote</span>'
                )
            if job.workation_friendly is True:
                badges.append(
                    '<span class="js-chip" style="background:rgba(16,185,129,0.16);'
                    'color:#6EE7B7;border-color:#047857;">Workation</span>'
                )
            st.markdown(
                f'<div class="js-badge-row">{"".join(badges)}</div>',
                unsafe_allow_html=True,
            )

        with head_right:
            st.link_button(
                "Zur Stellenanzeige ↗",
                url=str(job.url),
                type="primary",
                width="stretch",
            )

        st.markdown(
            f'<div class="js-dossier-title">{html.escape(job.title)}</div>',
            unsafe_allow_html=True,
        )

        meta_parts = [job.company]
        if job.location:
            meta_parts.append(job.location)
        salary_str = format_salary_range(job)
        if salary_str != "—":
            meta_parts.append(salary_str)
        if job.published_at:
            meta_parts.append(job.published_at.strftime("%d.%m.%Y"))
        st.markdown(
            f'<div class="js-dossier-meta">{html.escape(" · ".join(meta_parts))}</div>',
            unsafe_allow_html=True,
        )

        if job.disqualified and job.disqualification_reason:
            st.warning(f"Disqualifiziert: {job.disqualification_reason}")

        # Status switcher persisted directly to SQLite
        new_status = st.segmented_control(
            "Status",
            options=list(VALID_JOB_STATUSES),
            default=job.status if job.status in VALID_JOB_STATUSES else "new",
            format_func=format_status_label,
            selection_mode="single",
            key=f"status_switch_{job.id}",
            label_visibility="collapsed",
        )
        if new_status and new_status != job.status:
            db.update_job_status(job.id, new_status)
            invalidate_jobs_cache()
            st.toast(f"Status auf „{format_status_label(new_status)}“ gespeichert.")
            st.rerun()

        # Compact 3-cell score strip (Final / Rule / LLM)
        final_val = f"{job.final_score:.1f}" if job.final_score is not None else "—"
        rule_val = f"{job.rule_score:.1f}" if job.rule_score is not None else "—"
        llm_val = f"{job.llm_score:.1f}" if job.llm_score is not None else "—"
        st.markdown(
            f"""
            <div class="js-score-strip">
                <div class="js-score-cell">
                    <div class="js-score-cell-label">Final</div>
                    <div class="js-score-cell-value">{final_val}</div>
                </div>
                <div class="js-score-cell">
                    <div class="js-score-cell-label">Rule</div>
                    <div class="js-score-cell-value">{rule_val}</div>
                </div>
                <div class="js-score-cell">
                    <div class="js-score-cell-label">LLM</div>
                    <div class="js-score-cell-value">{llm_val}</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        # Matched skill pills
        _render_skill_pills(job)

        # Compact LLM summary, pros & cons box when available
        if job.llm_summary or job.llm_pros or job.llm_cons:
            pros_items = (
                "".join(f"<li>{html.escape(p)}</li>" for p in job.llm_pros)
                or "<li>Keine Angaben</li>"
            )
            cons_items = (
                "".join(f"<li>{html.escape(c)}</li>" for c in job.llm_cons)
                or "<li>Keine Risiken vermerkt</li>"
            )
            summary_html = (
                f'<div class="js-llm-summary">{html.escape(job.llm_summary)}</div>'
                if job.llm_summary
                else ""
            )
            st.markdown(
                f"""
                <div class="js-llm-box">
                    <div class="js-section-label">LLM-Einschätzung</div>
                    {summary_html}
                    <div class="js-llm-cols">
                        <div><strong>Stärken</strong><ul>{pros_items}</ul></div>
                        <div><strong>Risiken</strong><ul>{cons_items}</ul></div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        # Scrollable description container (directly readable, no nested expander)
        st.markdown(
            '<div class="js-section-label" style="margin-top:0.4rem;">Stellenbeschreibung</div>',
            unsafe_allow_html=True,
        )
        with st.container(height=320, border=True):
            if job.description:
                st.markdown(
                    f'<div class="js-description-body">{html.escape(job.description)}</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.caption("Keine Stellenbeschreibung verfügbar.")


def _render_cockpit_tab(
    *,
    filtered_jobs: Sequence[ScoredJob],
    db: JobDatabase,
) -> None:
    """Render the two-column Master-Detail cockpit."""
    if not filtered_jobs:
        st.info(
            "Keine Stellen entsprechen den aktuellen Filtern. Passe Suche, Mindest-Score, "
            "Status oder Quellen links in der Sidebar an."
        )
        return

    master_col, detail_col = st.columns([1.05, 1.15], gap="large")

    with master_col:
        master_df = _build_master_dataframe(filtered_jobs)
        selection_event = st.dataframe(
            master_df,
            width="stretch",
            height=640,
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key="jobs_master_table",
            column_config={
                "Score": st.column_config.ProgressColumn(
                    "Score",
                    min_value=0.0,
                    max_value=100.0,
                    format="%.0f",
                    width="small",
                ),
                "Stelle & Firma": st.column_config.TextColumn(
                    "Stelle & Firma",
                    width="large",
                ),
                "Quelle": st.column_config.TextColumn("Quelle", width="small"),
                "Status": st.column_config.TextColumn("Status", width="small"),
            },
        )

    jobs_by_id = {job.id: job for job in filtered_jobs}
    selected_rows = (
        selection_event.selection.rows
        if selection_event and hasattr(selection_event, "selection")
        else []
    )
    if selected_rows:
        idx = selected_rows[0]
        if 0 <= idx < len(filtered_jobs):
            st.session_state["selected_job_id"] = filtered_jobs[idx].id

    active_id = st.session_state.get("selected_job_id")
    if active_id not in jobs_by_id:
        active_id = filtered_jobs[0].id
        st.session_state["selected_job_id"] = active_id

    with detail_col:
        _render_detail_dossier(jobs_by_id[active_id], db)


def _render_analytics_tab(
    *,
    filtered_jobs: Sequence[ScoredJob],
    profile: CandidateProfile,
) -> None:
    """Render dark-slate harmonized Altair charts for skill demand and platform distribution."""
    if not filtered_jobs:
        st.info("Für die Analyse liegen mit den aktuellen Filtern keine Stellenanzeigen vor.")
        return

    skill_df = compute_skill_frequencies(filtered_jobs, profile)
    source_df = compute_source_distribution(filtered_jobs)

    chart_left, chart_right = st.columns([1.2, 1.0], gap="large")

    with chart_left:
        st.subheader("Gefragteste Profil-Skills")
        if skill_df.empty:
            st.caption(
                "In den aktuell gefilterten Stellen wurden keine Core- oder Nice-to-Have-Skills gematcht."
            )
        else:
            skill_chart = (
                alt.Chart(skill_df)
                .mark_bar(cornerRadiusEnd=4)
                .encode(
                    x=alt.X("Treffer:Q", title="Anzahl Stellenanzeigen"),
                    y=alt.Y("Skill:N", sort="-x", title=None),
                    color=alt.Color(
                        "Kategorie:N",
                        scale=alt.Scale(
                            domain=["Core-Skill", "Nice-to-Have"],
                            range=["#14B8A6", "#64748B"],
                        ),
                        legend=alt.Legend(orient="top", title=None),
                    ),
                    tooltip=["Skill", "Kategorie", "Treffer", "Anteil (%)"],
                )
                .properties(height=max(240, min(480, len(skill_df) * 30)))
            )
            st.altair_chart(skill_chart, width="stretch")

    with chart_right:
        st.subheader("Treffer nach Plattform")
        if source_df.empty:
            st.caption("Keine Quellen-Daten vorhanden.")
        else:
            source_chart = (
                alt.Chart(source_df)
                .mark_bar(cornerRadiusEnd=4, color="#14B8A6")
                .encode(
                    x=alt.X("Treffer:Q", title="Anzahl Stellenanzeigen"),
                    y=alt.Y("Quelle:N", sort="-x", title=None),
                    tooltip=["Quelle", "Treffer", "Ø Score", "Max Score", "Top-Matches (>=60)"],
                )
                .properties(height=max(220, len(source_df) * 38))
            )
            st.altair_chart(source_chart, width="stretch")

    st.divider()
    tbl_col, hist_col = st.columns([1.15, 1.0], gap="large")

    with tbl_col:
        st.subheader("Plattform-Vergleich")
        st.dataframe(source_df, width="stretch", hide_index=True)

    with hist_col:
        st.subheader("Score-Verteilung")
        scores_df = pd.DataFrame(
            {
                "Score": [
                    job.final_score if job.final_score is not None else (job.rule_score or 0.0)
                    for job in filtered_jobs
                ]
            }
        )
        hist_chart = (
            alt.Chart(scores_df)
            .mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3, color="#0D9488")
            .encode(
                x=alt.X("Score:Q", bin=alt.Bin(step=10, extent=[0, 100]), title="Final Score"),
                y=alt.Y("count():Q", title="Anzahl Stellen"),
                tooltip=[
                    alt.Tooltip("Score:Q", bin=alt.Bin(step=10), title="Score-Bereich"),
                    alt.Tooltip("count():Q", title="Stellen"),
                ],
            )
            .properties(height=220)
        )
        st.altair_chart(hist_chart, width="stretch")


def render_dashboard(
    *,
    all_jobs: Sequence[ScoredJob],
    filtered_jobs: Sequence[ScoredJob],
    last_updated: datetime | None,
    profile: CandidateProfile,
    db: JobDatabase,
) -> None:
    """Render the compact header, 4-metric KPI row, Master-Detail cockpit, and analytics tab."""
    _render_header(profile=profile, filtered_jobs=filtered_jobs)
    _render_action_notice()
    _render_kpi_row(
        all_jobs=all_jobs,
        filtered_jobs=filtered_jobs,
        last_updated=last_updated,
    )

    tab_cockpit, tab_analytics = st.tabs(
        ["Stellen-Cockpit", "Markt- & Skill-Analyse"]
    )

    with tab_cockpit:
        _render_cockpit_tab(filtered_jobs=filtered_jobs, db=db)

    with tab_analytics:
        _render_analytics_tab(filtered_jobs=filtered_jobs, profile=profile)
