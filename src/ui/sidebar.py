"""Sidebar controls: live scraping/scoring actions, filters, and live profile editor."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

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


def _persist_profile_safely(profile: CandidateProfile, profile_path: Path) -> bool:
    """Persist profile.yaml to disk if writable, falling back gracefully on read-only hosts."""
    try:
        save_profile(profile, profile_path)
        return True
    except OSError:
        return False


def _render_pipeline_controls(
    *,
    db: JobDatabase,
    profile: CandidateProfile,
) -> None:
    st.subheader("Pipeline")

    selected_sources = st.multiselect(
        "Aktive Quellen",
        options=list(SUPPORTED_SOURCES),
        default=[s for s in profile.enabled_sources if s in SUPPORTED_SOURCES],
        help="Wähle aus, welche Job-Plattformen beim nächsten Scrape-Lauf abgefragt werden.",
    )

    use_llm = st.toggle(
        "LLM-Bewertung aktivieren (Phase 2)",
        value=False,
        help="Führt für qualifizierte Top-Treffer eine semantische Bewertung über Ollama oder Gemini durch.",
    )
    llm_limit = DEFAULT_LLM_LIMIT
    if use_llm:
        llm_limit = int(
            st.number_input(
                "LLM-Limit (Top-N Jobs)",
                min_value=1,
                max_value=100,
                value=DEFAULT_LLM_LIMIT,
                step=5,
            )
        )

    scrape_clicked = st.button(
        "Neue Jobs scrapen & bewerten",
        type="primary",
        width="stretch",
        disabled=not selected_sources,
    )
    rescore_clicked = st.button(
        "Alle Jobs neu bewerten (Rescore)",
        width="stretch",
    )

    if scrape_clicked:
        with st.spinner("Scrape aktive Quellen und bewerte neue Stellen …"):
            per_source, summary = run_scrape_and_score(
                db,
                profile,
                enabled_sources=selected_sources,
                use_llm=use_llm,
                llm_limit=llm_limit,
            )
        total_fetched = sum(result.fetched_count for result, _ in per_source)
        total_saved = sum(saved for _, saved in per_source)
        errors = [
            f"{result.source}: {result.error}" for result, _ in per_source if result.error
        ]
        st.session_state["last_action_notice"] = {
            "level": "warning" if errors else "success",
            "message": (
                f"Scrape abgeschlossen: {total_fetched} abgerufen, {total_saved} neu gespeichert, "
                f"{summary.qualified_count} qualifiziert"
                + (f", {summary.llm_evaluated_count} per LLM bewertet" if use_llm else "")
                + "."
            ),
            "details": errors,
        }
        st.rerun()

    if rescore_clicked:
        with st.spinner("Bewerte alle gespeicherten Jobs anhand des aktiven Profils neu …"):
            summary = run_rescore(
                db,
                profile,
                use_llm=use_llm,
                llm_limit=llm_limit,
            )
        st.session_state["last_action_notice"] = {
            "level": "success",
            "message": (
                f"Rescore abgeschlossen: {summary.total_evaluated} Jobs bewertet "
                f"({summary.qualified_count} qualifiziert, {summary.disqualified_count} disqualifiziert"
                + (f", {summary.llm_evaluated_count} per LLM" if use_llm else "")
                + ")."
            ),
            "details": [summary.llm_skipped_reason]
            if use_llm and summary.llm_skipped_reason
            else [],
        }
        st.rerun()


def _render_filters(available_sources: list[str]) -> JobFilterCriteria:
    st.subheader("Filter")

    search_query = st.text_input(
        "Freitext-Suche",
        placeholder="Titel, Firma, Skill oder Standort …",
    )

    min_score = float(
        st.slider(
            "Mindest-Score (final_score)",
            min_value=0,
            max_value=100,
            value=25,
            step=5,
        )
    )

    source_options = available_sources or list(SUPPORTED_SOURCES)
    selected_sources = st.multiselect(
        "Quelle",
        options=source_options,
        default=source_options,
    )

    selected_statuses = st.multiselect(
        "Bewerbungs-Status",
        options=list(VALID_JOB_STATUSES),
        default=list(VALID_JOB_STATUSES),
        format_func=lambda key: STATUS_LABELS.get(key, key),
    )

    workation_only = st.checkbox(
        "Nur Workation-freundliche Jobs",
        value=False,
        help="Zeigt nur Stellen an, die in der LLM-Analyse als Workation-freundlich eingestuft wurden.",
    )

    include_disqualified = st.checkbox(
        "Disqualifizierte Stellen einblenden",
        value=False,
    )

    return JobFilterCriteria(
        min_score=min_score,
        sources=selected_sources,
        statuses=selected_statuses,
        workation_only=workation_only,
        include_disqualified=include_disqualified,
        search_query=search_query,
    )


def _render_profile_editor(
    *,
    db: JobDatabase,
    profile: CandidateProfile,
    profile_path: Path,
) -> None:
    with st.expander("Bewerberprofil bearbeiten / laden", expanded=False):
        st.caption(
            "Passe Rollen, Skills und Ausschlussbegriffe direkt hier an oder lade "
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
                            + f" — {summary.qualified_count} qualifizierte Treffer neu berechnet."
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
                height=72,
                help="Eine Rolle pro Zeile oder kommagetrennt.",
            )
            must_have_text = st.text_area(
                "Must-Have-Skills",
                value="\n".join(profile.must_have_skills),
                height=68,
            )
            core_skills_text = st.text_area(
                "Core-Skills (hoch gewichtet)",
                value="\n".join(profile.core_skills),
                height=96,
            )
            nice_skills_text = st.text_area(
                "Nice-to-Have-Skills",
                value="\n".join(profile.nice_to_have_skills),
                height=96,
            )
            exclude_text = st.text_area(
                "Ausschlussbegriffe (exclude_keywords)",
                value="\n".join(profile.exclude_keywords),
                height=76,
            )
            remote_only = st.checkbox("Nur Remote-Stellen (remote_only)", value=profile.remote_only)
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
                with st.spinner("Bewerte gespeicherte Jobs mit dem aktualisierten Profil neu …"):
                    summary = run_rescore(db, updated_profile, use_llm=False)
                st.session_state["last_action_notice"] = {
                    "level": "success",
                    "message": (
                        "Profil aktualisiert"
                        + (" (in config/profile.yaml gespeichert)" if saved_to_disk else " (Session)")
                        + f" — {summary.qualified_count} qualifizierte Treffer."
                    ),
                    "details": [],
                }
                st.rerun()

        st.download_button(
            label="Aktives Profil als YAML herunterladen",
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
    """Render the complete sidebar and return active JobFilterCriteria."""
    with st.sidebar:
        st.markdown("## jobsearch")
        st.caption("Multi-Source Remote Job Radar")
        st.divider()

        _render_pipeline_controls(db=db, profile=profile)
        st.divider()

        criteria = _render_filters(available_sources=available_sources)
        st.divider()

        _render_profile_editor(db=db, profile=profile, profile_path=profile_path)

    return criteria
