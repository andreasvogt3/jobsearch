"""Decluttered sidebar: instant filters on top, pipeline & profile editor collapsed below."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pydantic import ValidationError
import streamlit as st

from src.config_loader import (
    CandidateProfile,
    DEFAULT_PROFILE_PATH,
    SUPPORTED_SOURCES,
    dump_profile_yaml,
    parse_profile_yaml,
    save_profile,
)
from src.database import JobDatabase
from src.models import VALID_JOB_STATUSES
from src.scoring.pipeline import DEFAULT_LLM_LIMIT
from src.ui.filters import (
    JobFilterCriteria,
    STATUS_LABELS,
    parse_multiline_or_csv,
)
from src.ui.state import run_rescore, run_scrape_and_score

_STATUS_FILTER_OPTIONS: tuple[str, ...] = ("all", *VALID_JOB_STATUSES)
_STATUS_FILTER_LABELS: dict[str, str] = {"all": "Alle", **STATUS_LABELS}


def _persist_profile_safely(profile: CandidateProfile, profile_path: Path) -> bool:
    """Persist profile.yaml to disk if writable, falling back gracefully on read-only hosts."""
    try:
        save_profile(profile, profile_path)
        return True
    except OSError:
        return False


def _render_filters(available_sources: list[str]) -> JobFilterCriteria:
    """Render compact, tag-clutter-free filters in strict priority order."""
    # 1. Free-text search
    search_query = st.text_input(
        "Suche",
        placeholder="Titel, Firma oder Skill...",
        label_visibility="collapsed",
        key="sidebar_search_query",
    )

    # 2. Minimum score slider
    min_score = float(
        st.slider(
            "Mindest-Score (final_score)",
            min_value=0,
            max_value=100,
            value=25,
            step=5,
            key="sidebar_min_score",
        )
    )

    # 3. Compact status pills & workation checkbox
    selected_status = st.pills(
        "Status",
        options=list(_STATUS_FILTER_OPTIONS),
        default="all",
        format_func=lambda key: _STATUS_FILTER_LABELS.get(key, key),
        selection_mode="single",
        key="sidebar_status_pills",
    )
    active_statuses = (
        [] if (not selected_status or selected_status == "all") else [str(selected_status)]
    )

    workation_only = st.checkbox(
        "Nur Workation-freundlich",
        value=False,
        key="sidebar_workation_only",
        help="Zeigt nur Stellen an, die in der LLM-Analyse als Workation-freundlich eingestuft wurden.",
    )
    include_disqualified = st.checkbox(
        "Disqualifizierte anzeigen",
        value=False,
        key="sidebar_include_disqualified",
    )

    # 4. Compact source filter without prefilled tag blocks
    source_options = available_sources or list(SUPPORTED_SOURCES)
    selected_sources = st.multiselect(
        "Quellen",
        options=source_options,
        default=[],
        placeholder="Alle Quellen",
        key="sidebar_source_filter",
    )

    return JobFilterCriteria(
        min_score=min_score,
        sources=selected_sources,
        statuses=active_statuses,
        workation_only=workation_only,
        include_disqualified=include_disqualified,
        search_query=search_query,
    )


def _render_pipeline_expander(
    *,
    db: JobDatabase,
    profile: CandidateProfile,
) -> None:
    """Render collapsed pipeline actions for scraping and rescoring."""
    with st.expander("⚙️ Pipeline (Scrape & Scoring)", expanded=False):
        override_sources = st.multiselect(
            "Quellen für Scrape",
            options=list(SUPPORTED_SOURCES),
            default=[],
            placeholder="Alle Profil-Quellen",
            help="Leer lassen, um alle in config/profile.yaml aktivierten Quellen abzurufen.",
            key="pipeline_sources_override",
        )
        effective_sources = override_sources or [
            src for src in profile.enabled_sources if src in SUPPORTED_SOURCES
        ]

        use_llm = st.toggle(
            "LLM-Bewertung (Phase 2)",
            value=False,
            help="Semantische Bewertung für Top-Treffer über Ollama (lokal) oder Gemini (Cloud).",
            key="pipeline_use_llm",
        )
        llm_limit = DEFAULT_LLM_LIMIT
        if use_llm:
            llm_limit = int(
                st.number_input(
                    "LLM-Limit (Top-N)",
                    min_value=1,
                    max_value=100,
                    value=DEFAULT_LLM_LIMIT,
                    step=5,
                    key="pipeline_llm_limit",
                )
            )

        load_clicked = st.button(
            "Neue Jobs laden",
            type="primary",
            width="stretch",
            disabled=not effective_sources,
            key="pipeline_scrape_btn",
        )
        rescore_clicked = st.button(
            "Alle neu bewerten",
            width="stretch",
            key="pipeline_rescore_btn",
        )

        if load_clicked:
            with st.spinner("Lade neue Stellenanzeigen und bewerte sie …"):
                per_source, summary = run_scrape_and_score(
                    db,
                    profile,
                    enabled_sources=effective_sources,
                    use_llm=use_llm,
                    llm_limit=llm_limit,
                )
            total_fetched = sum(result.fetched_count for result, _ in per_source)
            total_saved = sum(saved for _, saved in per_source)
            errors = [
                f"{result.source}: {result.error}"
                for result, _ in per_source
                if result.error
            ]
            st.session_state["last_action_notice"] = {
                "level": "warning" if errors else "success",
                "message": (
                    f"Scrape abgeschlossen: {total_fetched} abgerufen, {total_saved} neu, "
                    f"{summary.qualified_count} qualifiziert"
                    + (f", {summary.llm_evaluated_count} per LLM" if use_llm else "")
                    + "."
                ),
                "details": errors,
            }
            st.rerun()

        if rescore_clicked:
            with st.spinner("Bewerte alle gespeicherten Jobs neu …"):
                summary = run_rescore(
                    db,
                    profile,
                    use_llm=use_llm,
                    llm_limit=llm_limit,
                )
            st.session_state["last_action_notice"] = {
                "level": "success",
                "message": (
                    f"Rescore abgeschlossen: {summary.total_evaluated} bewertet "
                    f"({summary.qualified_count} qualifiziert, {summary.disqualified_count} disqualifiziert"
                    + (f", {summary.llm_evaluated_count} per LLM" if use_llm else "")
                    + ")."
                ),
                "details": [summary.llm_skipped_reason]
                if use_llm and summary.llm_skipped_reason
                else [],
            }
            st.rerun()


def _render_profile_expander(
    *,
    db: JobDatabase,
    profile: CandidateProfile,
    profile_path: Path,
) -> None:
    """Render collapsed live profile editor with YAML upload and export."""
    with st.expander("👤 Suchprofil & Skills bearbeiten", expanded=False):
        st.caption(
            "Passe Rollen, Skills und Ausschlussbegriffe direkt an oder lade "
            "eine eigene `profile.yaml` hoch."
        )

        uploaded = st.file_uploader(
            "Eigene profile.yaml hochladen",
            type=["yaml", "yml"],
            key="profile_yaml_uploader",
        )
        if uploaded is not None:
            raw_bytes = uploaded.getvalue()
            digest = hashlib.sha256(raw_bytes).hexdigest()
            if st.session_state.get("last_uploaded_profile_digest") != digest:
                try:
                    uploaded_profile = parse_profile_yaml(raw_bytes)
                    st.session_state["active_profile"] = uploaded_profile
                    st.session_state["last_uploaded_profile_digest"] = digest
                    saved_to_disk = _persist_profile_safely(uploaded_profile, profile_path)
                    with st.spinner("Bewerte Stellen mit hochgeladenem Profil neu …"):
                        summary = run_rescore(db, uploaded_profile, use_llm=False)
                    st.session_state["last_action_notice"] = {
                        "level": "success",
                        "message": (
                            f"Profil '{uploaded.name}' geladen"
                            + (" & gespeichert" if saved_to_disk else " (Session)")
                            + f" — {summary.qualified_count} qualifizierte Treffer."
                        ),
                        "details": [],
                    }
                    st.rerun()
                except (ValueError, ValidationError) as exc:
                    st.error(f"Ungültige YAML-Konfiguration: {exc}")

        with st.form("live_profile_editor_form", clear_on_submit=False):
            target_roles_text = st.text_area(
                "Zielrollen (target_roles)",
                value="\n".join(profile.target_roles),
                height=68,
            )
            must_have_text = st.text_area(
                "Must-Have-Skills",
                value="\n".join(profile.must_have_skills),
                height=64,
            )
            core_skills_text = st.text_area(
                "Core-Skills (hoch gewichtet)",
                value="\n".join(profile.core_skills),
                height=92,
            )
            nice_skills_text = st.text_area(
                "Nice-to-Have-Skills",
                value="\n".join(profile.nice_to_have_skills),
                height=92,
            )
            exclude_text = st.text_area(
                "Ausschlussbegriffe (exclude_keywords)",
                value="\n".join(profile.exclude_keywords),
                height=72,
            )
            remote_only = st.checkbox(
                "Nur Remote-Stellen (remote_only)",
                value=profile.remote_only,
            )
            min_llm_score = float(
                st.number_input(
                    "LLM-Mindest-Rule-Score",
                    min_value=0.0,
                    max_value=100.0,
                    value=float(profile.min_rule_score_for_llm),
                    step=5.0,
                )
            )

            submitted = st.form_submit_button(
                "Profil speichern & neu bewerten",
                type="primary",
                width="stretch",
            )

        if submitted:
            try:
                updated_profile = CandidateProfile(
                    target_roles=parse_multiline_or_csv(target_roles_text),
                    must_have_skills=parse_multiline_or_csv(must_have_text),
                    core_skills=parse_multiline_or_csv(core_skills_text),
                    nice_to_have_skills=parse_multiline_or_csv(nice_skills_text),
                    exclude_keywords=parse_multiline_or_csv(exclude_text),
                    remote_only=remote_only,
                    min_rule_score_for_llm=min_llm_score,
                    enabled_sources=profile.enabled_sources,
                )
            except ValidationError as exc:
                st.error(f"Profil konnte nicht validiert werden: {exc}")
            else:
                st.session_state["active_profile"] = updated_profile
                saved_to_disk = _persist_profile_safely(updated_profile, profile_path)
                with st.spinner("Bewerte gespeicherte Jobs mit aktualisiertem Profil neu …"):
                    summary = run_rescore(db, updated_profile, use_llm=False)
                st.session_state["last_action_notice"] = {
                    "level": "success",
                    "message": (
                        "Profil aktualisiert"
                        + (" (gespeichert)" if saved_to_disk else " (Session)")
                        + f" — {summary.qualified_count} qualifizierte Treffer."
                    ),
                    "details": [],
                }
                st.rerun()

        st.download_button(
            label="Profil als YAML exportieren",
            data=dump_profile_yaml(profile).encode("utf-8"),
            file_name="profile.yaml",
            mime="application/x-yaml",
            width="stretch",
        )


def render_sidebar(
    *,
    db: JobDatabase,
    profile: CandidateProfile,
    available_sources: list[str],
    profile_path: Path = DEFAULT_PROFILE_PATH,
) -> JobFilterCriteria:
    """Render the decluttered sidebar and return active JobFilterCriteria."""
    logo_path = Path(__file__).resolve().parent.parent.parent / "assets" / "logo.png"
    with st.sidebar:
        if logo_path.is_file():
            brand_icon, brand_title = st.columns([0.24, 0.76], vertical_alignment="center")
            with brand_icon:
                st.image(str(logo_path), width=34)
            with brand_title:
                st.markdown("### jobsearch")
        else:
            st.markdown("### jobsearch")
        criteria = _render_filters(available_sources=available_sources)

        st.divider()
        _render_pipeline_expander(db=db, profile=profile)
        _render_profile_expander(db=db, profile=profile, profile_path=profile_path)

    return criteria
