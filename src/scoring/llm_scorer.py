"""Phase-2 optional semantic LLM scoring supporting Ollama and Google Gemini."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, field_validator
import requests

from src.config_loader import CandidateProfile
from src.models import JobPosting
from src.scoring.rule_scorer import RuleScoreResult

logger = logging.getLogger("jobsearch.scoring.llm")

DEFAULT_LLM_PROVIDER = "ollama"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "gemma4"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_LLM_TIMEOUT_SECONDS = 60
MAX_DESCRIPTION_CHARS = 4500

SUPPORTED_LLM_PROVIDERS = ("ollama", "gemini", "none")

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_SYSTEM_PROMPT = (
    "Du bist ein präziser technischer Recruiting-Analyst. "
    "Bewerte eine Stellenanzeige objektiv anhand eines Bewerberprofils und antworte "
    "AUSSCHLIESSLICH mit einem validen JSON-Objekt ohne zusätzlichen Fließtext."
)


class LLMScoreResult(BaseModel):
    """Structured semantic evaluation returned by an LLM backend."""

    llm_score: float = Field(..., ge=0.0, le=100.0, description="Semantic fit score (0-100)")
    summary: str = Field(
        ...,
        min_length=1,
        description="Two concise German sentences explaining why the job matches or not",
    )
    pros: list[str] = Field(
        default_factory=list,
        description="Key strengths and positive matching points",
    )
    cons: list[str] = Field(
        default_factory=list,
        description="Potential gaps or risks (e.g. timezone, language, missing skills)",
    )
    workation_friendly: bool = Field(
        default=False,
        description="Whether EU-wide or worldwide remote work appears feasible",
    )

    @field_validator("llm_score", mode="before")
    @classmethod
    def clamp_score(cls, value: Any) -> float:
        numeric = float(value)
        return round(min(100.0, max(0.0, numeric)), 2)

    @field_validator("summary", mode="before")
    @classmethod
    def clean_summary(cls, value: Any) -> str:
        return str(value or "").strip()

    @field_validator("pros", "cons", mode="before")
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            text = value.strip()
            return [text] if text else []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []

    @field_validator("workation_friendly", mode="before")
    @classmethod
    def normalize_bool(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().casefold() in {"true", "yes", "ja", "1"}
        return bool(value)


def compute_final_score(
    rule_score: float,
    llm_score: float | None,
    *,
    rule_weight: float = 0.4,
    llm_weight: float = 0.6,
) -> float:
    """Combine rule_score and optional llm_score into a 0-100 final score."""
    if llm_score is None:
        return round(min(100.0, max(0.0, rule_score)), 2)
    combined = rule_weight * rule_score + llm_weight * llm_score
    return round(min(100.0, max(0.0, combined)), 2)


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    """Parse JSON from an LLM response, tolerating markdown code fences."""
    cleaned = _JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise
        parsed = json.loads(cleaned[start : end + 1])

    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
    return parsed


def build_llm_prompt(
    job: JobPosting,
    profile: CandidateProfile,
    rule_result: RuleScoreResult | None = None,
) -> str:
    """Construct a structured German evaluation prompt for the LLM backend."""
    description = (job.description or "").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = description[:MAX_DESCRIPTION_CHARS] + "\n...[gekürzt]"

    salary_text = "nicht angegeben"
    if job.salary_min is not None or job.salary_max is not None:
        currency = job.salary_currency or ""
        salary_text = f"{job.salary_min or '?'} - {job.salary_max or '?'} {currency}".strip()

    rule_context = ""
    if rule_result is not None:
        rule_context = (
            f"\nVorab-Regelscore: {rule_result.score}/100\n"
            f"Gefundene Must-Have-Skills: {', '.join(rule_result.matched_must_have) or '-'}\n"
            f"Gefundene Core-Skills: {', '.join(rule_result.matched_core) or '-'}\n"
            f"Gefundene Nice-to-Have-Skills: {', '.join(rule_result.matched_nice_to_have) or '-'}\n"
        )

    return (
        "Bewerte, wie gut folgende Stellenanzeige zum Bewerberprofil passt.\n\n"
        "=== BEWERBERPROFIL ===\n"
        f"Zielrollen: {', '.join(profile.target_roles) or '-'}\n"
        f"Must-Have-Skills: {', '.join(profile.must_have_skills) or '-'}\n"
        f"Core-Skills (hoch gewichtet): {', '.join(profile.core_skills) or '-'}\n"
        f"Nice-to-Have-Skills: {', '.join(profile.nice_to_have_skills) or '-'}\n"
        f"Ausschlussbegriffe: {', '.join(profile.exclude_keywords) or '-'}\n"
        f"Nur Remote gewünscht: {profile.remote_only}\n"
        f"{rule_context}\n"
        "=== STELLENANZEIGE ===\n"
        f"Titel: {job.title}\n"
        f"Firma: {job.company}\n"
        f"Quelle: {job.source}\n"
        f"Standort / Geo: {job.location or 'nicht angegeben'}\n"
        f"Als Remote markiert: {job.is_remote}\n"
        f"Gehalt: {salary_text}\n"
        f"Tags: {', '.join(job.tags) or '-'}\n"
        f"Beschreibung:\n{description or '(keine Beschreibung vorhanden)'}\n\n"
        "=== ANTWORTFORMAT (strikt als JSON-Objekt) ===\n"
        "{\n"
        '  "llm_score": <Zahl 0-100>,\n'
        '  "summary": "<Genau 2 prägnante Sätze auf Deutsch, warum die Stelle passt oder nicht>",\n'
        '  "pros": ["<Stärke 1>", "<Stärke 2>"],\n'
        '  "cons": ["<Lücke oder Risiko, z. B. Zeitzone/Sprache/Standort>"],\n'
        '  "workation_friendly": <true wenn EU-weit oder weltweit remote plausibel möglich ist, sonst false>\n'
        "}\n"
    )


class LLMScorer:
    """Optional semantic job scorer supporting local Ollama and cloud Gemini backends."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        ollama_base_url: str | None = None,
        ollama_model: str | None = None,
        gemini_api_key: str | None = None,
        gemini_model: str | None = None,
        timeout: int = DEFAULT_LLM_TIMEOUT_SECONDS,
        load_env: bool = True,
        session: requests.Session | None = None,
        genai_client: Any = None,
    ) -> None:
        if load_env:
            load_dotenv()

        raw_provider = (
            provider
            if provider is not None
            else os.getenv("LLM_PROVIDER", DEFAULT_LLM_PROVIDER)
        )
        self.provider = raw_provider.strip().lower() or DEFAULT_LLM_PROVIDER
        if self.provider not in SUPPORTED_LLM_PROVIDERS:
            logger.warning(
                "Unbekannter LLM_PROVIDER '%s'; deaktiviere LLM-Scoring (Fallback auf 'none').",
                self.provider,
            )
            self.provider = "none"

        self.ollama_base_url = (
            ollama_base_url
            if ollama_base_url is not None
            else os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_BASE_URL)
        ).rstrip("/")
        self.ollama_model = (
            ollama_model
            if ollama_model is not None
            else os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)
        ).strip() or DEFAULT_OLLAMA_MODEL

        self.gemini_api_key = (
            gemini_api_key
            if gemini_api_key is not None
            else os.getenv("GEMINI_API_KEY", "")
        ).strip()
        self.gemini_model = (
            gemini_model
            if gemini_model is not None
            else os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        ).strip() or DEFAULT_GEMINI_MODEL

        self.timeout = timeout
        self.session = session or requests.Session()
        self._genai_client = genai_client
        self._disabled_reason: str | None = None

        if self.provider == "none":
            self._disabled_reason = "LLM_PROVIDER ist auf 'none' gesetzt"
        elif self.provider == "gemini" and not self.gemini_api_key and self._genai_client is None:
            self._disabled_reason = "GEMINI_API_KEY nicht gesetzt"
            logger.info(
                "LLM-Scoring (gemini) deaktiviert: %s. Fallback auf Rule-Score.",
                self._disabled_reason,
            )

    @property
    def disabled_reason(self) -> str | None:
        return self._disabled_reason

    def is_available(self) -> bool:
        """Return whether the configured LLM backend can currently be called."""
        return self.provider != "none" and self._disabled_reason is None

    def should_score(
        self,
        rule_result: RuleScoreResult,
        profile: CandidateProfile,
    ) -> bool:
        """Check whether a job meets threshold and backend availability for LLM scoring."""
        if not self.is_available():
            return False
        if rule_result.disqualified:
            return False
        return rule_result.score >= profile.min_rule_score_for_llm

    def score(
        self,
        job: JobPosting,
        profile: CandidateProfile,
        rule_result: RuleScoreResult | None = None,
    ) -> LLMScoreResult | None:
        """Evaluate a qualified JobPosting via Ollama or Gemini, falling back safely to None."""
        if not self.is_available():
            return None
        if rule_result is not None and not self.should_score(rule_result, profile):
            return None

        prompt = build_llm_prompt(job, profile, rule_result)

        try:
            if self.provider == "ollama":
                raw_content = self._call_ollama(prompt)
            elif self.provider == "gemini":
                raw_content = self._call_gemini(prompt)
            else:
                return None

            parsed = _extract_json_payload(raw_content)
            return LLMScoreResult.model_validate(parsed)
        except (requests.ConnectionError, requests.Timeout) as exc:
            # Trip circuit breaker so we do not stall the pipeline on unreachable local Ollama
            self._disabled_reason = (
                f"LLM-Backend '{self.provider}' nicht erreichbar ({exc})"
            )
            logger.warning(
                "%s. Restliche Jobs verwenden automatisch den Rule-Score.",
                self._disabled_reason,
            )
            return None
        except (requests.RequestException, ValueError, ValidationError, RuntimeError) as exc:
            logger.warning(
                "LLM-Bewertung für '%s' (%s) fehlgeschlagen: %s",
                job.title,
                self.provider,
                exc,
            )
            return None
        except Exception as exc:  # noqa: BLE001 — LLM errors must never abort the pipeline
            logger.warning(
                "Unerwarteter Fehler bei LLM-Bewertung (%s) für '%s': %s",
                self.provider,
                job.title,
                exc,
            )
            return None

    def _call_ollama(self, prompt: str) -> str:
        """Invoke Ollama's /api/chat endpoint with JSON output formatting."""
        url = f"{self.ollama_base_url}/api/chat"
        payload = {
            "model": self.ollama_model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1},
        }
        response = self.session.post(url, json=payload, timeout=self.timeout)
        response.raise_for_status()
        body = response.json()
        message = body.get("message") if isinstance(body, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Leere oder ungültige Antwort von Ollama /api/chat")
        return content

    def _get_gemini_client(self) -> Any:
        """Lazily initialize the google-genai SDK client."""
        if self._genai_client is not None:
            return self._genai_client
        try:
            from google import genai
        except ImportError as exc:
            self._disabled_reason = "Paket 'google-genai' nicht installiert"
            raise RuntimeError(self._disabled_reason) from exc

        self._genai_client = genai.Client(api_key=self.gemini_api_key)
        return self._genai_client

    def _call_gemini(self, prompt: str) -> str:
        """Invoke Google Gemini via the google-genai SDK with JSON response schema."""
        client = self._get_gemini_client()

        config: Any = {"response_mime_type": "application/json", "temperature": 0.1}
        try:
            from google.genai import types

            config = types.GenerateContentConfig(
                system_instruction=_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=LLMScoreResult,
                temperature=0.1,
            )
        except ImportError:
            pass

        response = client.models.generate_content(
            model=self.gemini_model,
            contents=prompt,
            config=config,
        )
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Leere Antwort von Gemini API")
        return text
