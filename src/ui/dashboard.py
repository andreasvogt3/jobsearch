"""Main dashboard UI: KPI bar, interactive job overview, detail dossier, analytics & export."""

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
    STATUS_LABELS,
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
    padding-top: 1.5rem;
    padding-bottom: 2.5rem;
}
[data-testid="stMetric"] {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    padding: 0.85rem 1rem;
    box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
}
[data-testid="stMetricLabel"] {
    color: #475569;
    font-size: 0.82rem;
    font-weight: 600;
}
[data-testid="stMetricValue"] {
    color: #0F172A;
    font-size: 1.65rem;
    font-weight: 700;
}
.js-chip-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
    margin-top: 0.25rem;
    margin-bottom: 0.4rem;
}
.js-chip {
    display: inline-block;
    padding: 0.18rem 0.58rem;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
    line-height: 1.35;
}
.js-score-badge {
    display: inline-block;
    padding: 0.22rem 0.65rem;
    border-radius: 999px;
    font-size: 0.82rem;
    font-weight: 700;
    letter-spacing: 0.01em;
}
.js-summary-box {
    background-color: #F0FDFA;
    border: 1px solid #99F6E4;
    border-radius: 8px;
    padding: 0.85rem 1rem;
    color: #134E4A;
    line-height: 1.5;
    margin-bottom: 0.75rem;
}
.js-meta-line {
    color: #475569;
    font-size: 0.9rem;
    margin-bottom: 0.5rem;
}
</style>
"""


def inject_custom_styles() -> None:
    """Apply subtle, legible editorial CSS refinements matching .streamlit/config.toml."""
    st.markdown(_CUSTOM_CSS, unsafe_allow_html=True)


def _score_colors(score: float | None, disqualified: bool) -> tuple[str, str]:
    if disqualified or score is None:
        return "#F1F5F9", "#475569"
    if score >= 75.0:
        return "#D1FAE5", "#065F46"
    if score >= 50.0:
        return "#CCFBF1", "#0F766E"
    if score >= 25.0:
        return "#FEF3C7", "#92400E"
    return "#F1F5F9", "#475569"


def _render_chips(items: Sequence[str], *, bg: str, fg: str) -> None:
    if not items:
        st.caption("Keine Treffer")
        return
    chips_html = "".join(
        f'<span class="js-chip" style="background:{bg};color:{fg};">'
        f"{html.escape(item)}</span>"
        for item in items
    )
    st.markdown(f'<div class="js-chip-row">{chips_html}</div>', unsafe_allow_html=True)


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


def _render_kpi_bar(all_jobs: Sequence[ScoredJob], last_updated: datetime | None) -> None:
    kpis = compute_kpis(all_jobs, last_updated)
    col1, col2, col3, col4, col5 = st.columns(5)

    col1.metric("Gescrapt gesamt", f"{kpis['total_jobs']}")
    col2.metric("Qualifizierte Treffer", f"{kpis['qualified_jobs']}")
    col3.metric("Top-Matches (≥ 60)", f"{kpis['top_matches']}")
    col4.metric(
        "Gemerkt / Beworben",
        f"{kpis['tracked_count']}",
        help=f"Gemerkt: {kpis['saved_count']} | Beworben: {kpis['applied_count']}",
    )
    col5.metric("Letzte Aktualisierung", kpis["last_updated"])


def _build_overview_dataframe(jobs: Sequence[ScoredJob]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for job in jobs:
        score = job.final_score if job.final_score is not None else (job.rule_score or 0.0)
        rows.append(
            {
                "Score": round(score, 1),
                "Titel": job.title,
                "Firma": job.company,
                "Quelle": job.source,
                "Standort": job.location or ("Remote" if job.is_remote else "—"),
                "Gehalt": format_salary_range(job),
                "Core-Skills": list(job.matched_skills.get("core", [])),
                "Status": format_status_label(job.status),
                "Veröffentlicht": (
                    job.published_at.strftime("%Y-%m-%d") if job.published_at else "—"
                ),
            }
        )
    return pd.DataFrame(rows)


def _render_job_dossier(job: ScoredJob, db: JobDatabase) -> None:
    """Render the detailed dossier panel for the currently selected job."""
    bg_score, fg_score = _score_colors(job.final_score, job.disqualified)
    status_bg, status_fg = STATUS_BADGE_COLORS.get(job.status, ("#E2E8F0", "#334155"))

    score_display = (
        "Disqualifiziert (0.0)"
        if job.disqualified
        else f"Score {job.final_score:.1f} / 100"
        if job.final_score is not None
        else "Noch nicht bewertet"
    )

    with st.container(border=True):
        top_left, top_right = st.columns([3, 1.2])
        with top_left:
            badges_html = (
                f'<span class="js-score-badge" style="background:{bg_score};color:{fg_score};">'
                f"{html.escape(score_display)}</span> "
                f'<span class="js-chip" style="background:{status_bg};color:{status_fg};">'
                f"{html.escape(format_status_label(job.status))}</span> "
                f'<span class="js-chip" style="background:#F1F5F9;color:#334155;">'
                f"{html.escape(job.source)}</span>"
            )
            if job.workation_friendly is True:
                badges_html += (
                    ' <span class="js-chip" style="background:#ECFDF5;color:#047857;">'
                    "Workation-freundlich</span>"
                )
            st.markdown(badges_html, unsafe_allow_html=True)
            st.markdown(f"### {job.title}")

            meta_parts = [
                f"**{job.company}**",
                job.location or ("Remote" if job.is_remote else "Standort nicht angegeben"),
                f"Gehalt: {format_salary_range(job)}",
            ]
            if job.published_at:
                meta_parts.append(f"Veröffentlicht: {job.published_at.strftime('%d.%m.%Y')}")
            st.markdown(" · ".join(meta_parts))

        with top_right:
            st.link_button(
                "Zur Stellenanzeige ↗",
                url=str(job.url),
                type="primary",
                width="stretch",
            )

        if job.disqualified and job.disqualification_reason:
            st.warning(f"Disqualifiziert: {job.disqualification_reason}")

        # Workflow status switcher persisted immediately in SQLite
        st.markdown("**Bewerbungs-Status**")
        new_status = st.segmented_control(
            "Status auswählen",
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

        st.divider()

        # Score breakdown: Final vs Rule vs LLM
        score_col1, score_col2, score_col3 = st.columns(3)
        score_col1.metric(
            "Final Score",
            f"{job.final_score:.1f}" if job.final_score is not None else "—",
        )
        score_col2.metric(
            "Rule Score (Phase 1)",
            f"{job.rule_score:.1f}" if job.rule_score is not None else "—",
        )
        score_col3.metric(
            "LLM Score (Phase 2)",
            f"{job.llm_score:.1f}" if job.llm_score is not None else "—",
        )

        # Matched skills breakdown
        st.markdown("**Gematchte Skills**")
        sk1, sk2, sk3 = st.columns(3)
        with sk1:
            st.caption("Must-Have")
            _render_chips(
                job.matched_skills.get("must_have", []),
                bg="#0F766E",
                fg="#FFFFFF",
            )
        with sk2:
            st.caption("Core-Skills")
            _render_chips(
                job.matched_skills.get("core", []),
                bg="#CCFBF1",
                fg="#115E59",
            )
        with sk3:
            st.caption("Nice-to-Have")
            _render_chips(
                job.matched_skills.get("nice_to_have", []),
                bg="#E2E8F0",
                fg="#334155",
            )

        excluded_hits = job.matched_skills.get("excluded", [])
        if excluded_hits:
            st.caption("Gefundene Ausschlussbegriffe")
            _render_chips(excluded_hits, bg="#FEE2E2", fg="#991B1B")

        # LLM analysis section (if available)
        st.divider()
        if job.llm_summary or job.llm_pros or job.llm_cons:
            st.markdown("**LLM-Bewertung**")
            if job.llm_summary:
                st.markdown(
                    f'<div class="js-summary-box">{html.escape(job.llm_summary)}</div>',
                    unsafe_allow_html=True,
                )

            pros_col, cons_col = st.columns(2)
            with pros_col:
                st.markdown("**Stärken (Pros)**")
                if job.llm_pros:
                    for pro in job.llm_pros:
                        st.markdown(f"- {pro}")
                else:
                    st.caption("Keine Angaben")
            with cons_col:
                st.markdown("**Lücken & Risiken (Cons)**")
                if job.llm_cons:
                    for con in job.llm_cons:
                        st.markdown(f"- {con}")
                else:
                    st.caption("Keine Risiken vermerkt")

            workation_text = (
                "Ja — EU-weit oder weltweit remote plausibel möglich"
                if job.workation_friendly is True
                else "Nein / eingeschränkt (z. B. Länder- oder Zeitzonenbindung)"
                if job.workation_friendly is False
                else "Keine Einschätzung"
            )
            st.caption(f"Workation-Einschätzung: {workation_text}")
        else:
            st.caption(
                "Für diese Stelle liegt noch keine LLM-Bewertung vor. Aktiviere in der "
                "Sidebar „LLM-Bewertung aktivieren (Phase 2)“ (lokal via Ollama oder in der "
                "Cloud via GEMINI_API_KEY)."
            )

        # Cleaned plain-text description
        with st.expander("Bereinigte Stellenbeschreibung anzeigen", expanded=False):
            if job.description:
                st.text(job.description)
            else:
                st.caption("Keine Beschreibung verfügbar.")


def _render_jobs_tab(
    *,
    filtered_jobs: Sequence[ScoredJob],
    total_count: int,
    db: JobDatabase,
) -> None:
    bar_left, bar_csv, bar_json = st.columns([3.5, 1.1, 1.1])
    with bar_left:
        st.markdown(f"**{len(filtered_jobs)}** von **{total_count}** Stellenanzeigen angezeigt")
    with bar_csv:
        st.download_button(
            label="CSV exportieren",
            data=jobs_to_csv_bytes(filtered_jobs),
            file_name="jobsearch_filtered_jobs.csv",
            mime="text/csv",
            width="stretch",
            disabled=len(filtered_jobs) == 0,
        )
    with bar_json:
        st.download_button(
            label="JSON exportieren",
            data=jobs_to_json_bytes(filtered_jobs),
            file_name="jobsearch_filtered_jobs.json",
            mime="application/json",
            width="stretch",
            disabled=len(filtered_jobs) == 0,
        )

    if not filtered_jobs:
        st.info(
            "Keine Stellen entsprechen den aktuellen Filtern. Senke den Mindest-Score "
            "oder passe Quellen-, Status- und Suchfilter in der Sidebar an."
        )
        return

    overview_df = _build_overview_dataframe(filtered_jobs)

    selection_event = st.dataframe(
        overview_df,
        width="stretch",
        height=360,
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        key="jobs_overview_table",
        column_config={
            "Score": st.column_config.ProgressColumn(
                "Score",
                min_value=0.0,
                max_value=100.0,
                format="%.1f",
                width="small",
            ),
            "Titel": st.column_config.TextColumn("Titel", width="large"),
            "Firma": st.column_config.TextColumn("Firma", width="medium"),
            "Quelle": st.column_config.TextColumn("Quelle", width="small"),
            "Standort": st.column_config.TextColumn("Standort", width="medium"),
            "Gehalt": st.column_config.TextColumn("Gehalt", width="medium"),
            "Core-Skills": st.column_config.ListColumn("Core-Skills", width="medium"),
            "Status": st.column_config.TextColumn("Status", width="small"),
            "Veröffentlicht": st.column_config.TextColumn("Datum", width="small"),
        },
    )

    st.caption(
        "Tipp: Klicke eine Zeile in der Tabelle an oder wähle unten direkt eine Stelle aus, "
        "um das vollständige Detail-Dossier zu öffnen."
    )

    jobs_by_id = {job.id: job for job in filtered_jobs}
    selected_rows = (
        selection_event.selection.rows
        if selection_event and hasattr(selection_event, "selection")
        else []
    )
    if selected_rows:
        chosen_idx = selected_rows[0]
        if 0 <= chosen_idx < len(filtered_jobs):
            st.session_state["selected_job_id"] = filtered_jobs[chosen_idx].id

    current_selected_id = st.session_state.get("selected_job_id")
    if current_selected_id not in jobs_by_id:
        current_selected_id = filtered_jobs[0].id
        st.session_state["selected_job_id"] = current_selected_id

    job_ids = [job.id for job in filtered_jobs]
    selected_id = st.selectbox(
        "Detail-Dossier auswählen",
        options=job_ids,
        index=job_ids.index(current_selected_id),
        format_func=lambda jid: (
            f"[{jobs_by_id[jid].final_score or 0:.1f}] "
            f"{jobs_by_id[jid].title} — {jobs_by_id[jid].company} ({jobs_by_id[jid].source})"
        ),
        key="dossier_job_selector",
    )
    st.session_state["selected_job_id"] = selected_id
    selected_job = jobs_by_id[selected_id]

    _render_job_dossier(selected_job, db)


def _render_analytics_tab(
    *,
    filtered_jobs: Sequence[ScoredJob],
    profile: CandidateProfile,
) -> None:
    if not filtered_jobs:
        st.info("Für die Analyse liegen mit den aktuellen Filtern keine Stellenanzeigen vor.")
        return

    skill_df = compute_skill_frequencies(filtered_jobs, profile)
    source_df = compute_source_distribution(filtered_jobs)

    chart_left, chart_right = st.columns([1.25, 1])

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
                            range=["#0F766E", "#64748B"],
                        ),
                        legend=alt.Legend(orient="top", title=None),
                    ),
                    tooltip=["Skill", "Kategorie", "Treffer", "Anteil (%)"],
                )
                .properties(height=max(240, min(520, len(skill_df) * 32)))
            )
            st.altair_chart(skill_chart, width="stretch")

    with chart_right:
        st.subheader("Treffer nach Job-Plattform")
        if source_df.empty:
            st.caption("Keine Quellen-Daten vorhanden.")
        else:
            source_chart = (
                alt.Chart(source_df)
                .mark_bar(cornerRadiusEnd=4, color="#0F766E")
                .encode(
                    x=alt.X("Treffer:Q", title="Anzahl Stellenanzeigen"),
                    y=alt.Y("Quelle:N", sort="-x", title=None),
                    tooltip=["Quelle", "Treffer", "Ø Score", "Max Score", "Top-Matches (>=60)"],
                )
                .properties(height=max(220, len(source_df) * 40))
            )
            st.altair_chart(source_chart, width="stretch")

    st.divider()
    st.subheader("Plattform-Vergleich & Score-Verteilung")

    tbl_col, hist_col = st.columns([1.15, 1])
    with tbl_col:
        st.dataframe(source_df, width="stretch", hide_index=True)

    with hist_col:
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
            .mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3, color="#14B8A6")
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
    """Render the main dashboard header, KPI bar, jobs tab, and analytics tab."""
    st.title("Remote Job Radar")
    roles_preview = ", ".join(profile.target_roles[:3]) or "Beliebige Rollen"
    st.caption(
        f"Aktives Profil: {roles_preview} · "
        f"{len(profile.must_have_skills)} Must-Have · "
        f"{len(profile.core_skills)} Core-Skills · "
        f"{len(profile.nice_to_have_skills)} Nice-to-Have"
    )

    _render_action_notice()
    _render_kpi_bar(all_jobs, last_updated)

    st.markdown("")
    tab_jobs, tab_analytics = st.tabs(
        ["Stellenübersicht & Dossier", "Markt- & Skill-Analyse"]
    )

    with tab_jobs:
        _render_jobs_tab(
            filtered_jobs=filtered_jobs,
            total_count=len(all_jobs),
            db=db,
        )

    with tab_analytics:
        _render_analytics_tab(
            filtered_jobs=filtered_jobs,
            profile=profile,
        )
