<p align="left">
  <img src="assets/logo.svg" alt="jobsearch Logo" width="56" />
</p>

# jobsearch

`jobsearch` ist ein modulares, tech-stack-neutrales Python-Projekt zum automatisierten Scrapen von Remote-Stellenanzeigen aus mehreren Quellen, zur zweiphasigen Bewertung anhand eines frei konfigurierbaren Bewerberprofils und zur interaktiven Auswertung in einer Streamlit-Weboberfläche.

Über eine austauschbare YAML-Konfiguration (oder direkt über den Live-Editor in der Streamlit-Sidebar) lässt sich die Jobsuche flexibel an beliebige Rollen, Schwerpunkte und Technologien anpassen (z. B. Backend, Frontend, Full Stack, Data oder DevOps).

## Inhaltsverzeichnis

- [Überblick & Features](#überblick--features)
- [Unterstützte Job-Quellen](#unterstützte-job-quellen)
- [Zweiphasige Scoring-Engine](#zweiphasige-scoring-engine)
- [Projektstruktur](#projektstruktur)
- [Voraussetzungen & Installation](#voraussetzungen--installation)
- [Konfiguration (Profil & Umgebungsvariablen)](#konfiguration-profil--umgebungsvariablen)
- [Streamlit-Weboberfläche starten (lokal)](#streamlit-weboberfläche-starten-lokal)
- [Deployment auf der Streamlit Community Cloud](#deployment-auf-der-streamlit-community-cloud)
- [Verwendung per CLI](#verwendung-per-cli)
- [Datenbank & Deduplizierung](#datenbank--deduplizierung)
- [Erweiterbarkeit](#erweiterbarkeit)
- [Tests ausführen](#tests-ausführen)

---

## Überblick & Features

- **Einheitliches Datenmodell (`JobPosting` & `ScoredJob`)**: Quellenunabhängige Pydantic-Modelle (`src/models.py`) inkl. Standort, Remote-Flag, normalisierter Tags, Gehaltsspannen, Scoring-Ergebnissen und Bewerbungsstatus.
- **Multi-Source-Scraper-Architektur**: Abstrakte Basisklasse `BaseScraper` (`src/scraper/base_scraper.py`) mit zentralem Error-Handling, Request-Timeouts, Custom User-Agent und HTML-Bereinigung via BeautifulSoup sowie 7 angebundenen Job-Quellen und fehlertolerantem `ScraperManager` (`src/scraper/manager.py`).
- **Zweiphasige Scoring-Engine (`src/scoring/`)**:
  - **Phase 1 (`RuleScorer`)**: Deterministisches Pre-Scoring mit Word-Boundary-Regex-Matching (inkl. Sonderzeichen wie `C++`, `C#`, `Node.js`, `.NET`), Hard-Filtern und gewichteter Punkteberechnung (0–100).
  - **Phase 2 (`LLMScorer`)**: Optionale semantische Bewertung für qualifizierte Top-Kandidaten über lokales **Ollama** oder **Google Gemini** (`google-genai`) mit automatischem, absturzsicherem Fallback auf den Rule-Score.
- **Interaktive Streamlit-Oberfläche (`app.py` & `src/ui/`)**:
  - **Cloud- & Demo-Bootstrap**: Automatisches initiales Scraping & Rule-Scoring (ohne LLM), wenn `data/jobs.db` beim Start leer oder noch nicht vorhanden ist.
  - **Sidebar**: Schlanke Sofort-Filter (Freitext, Score-Slider, Status-Pills, Workation, eingeklappter Quellen-Filter) sowie zwei eingeklappte Expander für Pipeline-Aktionen und den Live-Profil-Editor inkl. `profile.yaml`-Upload/-Export.
  - **Master-Detail-Cockpit**: Kompakte 4er-KPI-Leiste, Export-Popover (CSV/JSON), zweispaltiges Cockpit aus 4-spaltiger Job-Liste und direktem Detail-Dossier (Bewerbungslink, SQLite-Status-Umschalter, Score-Aufschlüsselung, Skill-Pills, LLM-Fazit & scrollbare Stellenbeschreibung) sowie Markt- & Skill-Analyse-Charts.
- **Lokale Persistenz & automatische Migration**: SQLite-Datenbank (`data/jobs.db`) über SQLAlchemy 2.0 (`src/database.py`) mit URL-Deduplizierung und automatischer Spalten-Migration für bestehende Datenbanken.

---

## Unterstützte Job-Quellen

| Quelle (`enabled_sources`) | Schnittstelle | API-Key nötig? | Besonderheiten |
| :--- | :--- | :--- | :--- |
| `remotive` | Remotive Public API (JSON) | Nein | Remote-Stellen inkl. Tags & optionaler Gehaltsangaben |
| `arbeitnow` | Arbeitnow Job Board API (JSON) | Nein | Mappt Remote-Status (`is_remote`), Standort und Tags |
| `wwr` | We Work Remotely (RSS-Feeds) | Nein | Liest Back-End- und Full-Stack-RSS-Feeds per `feedparser` aus |
| `jobicy` | Jobicy v2 API (JSON) | Nein | Extrahiert Tags, Geo-Einschränkungen und Gehaltsspannen |
| `remoteok` | RemoteOK JSON Feed | Nein | Überspringt das führende Legal-Notice-Objekt und normalisiert Gehälter |
| `arbeitsagentur` | Bundesagentur für Arbeit Jobsuche-API | Öffentlicher Client-Key (`jobboerse-jobsuche`) | Nutzt Suchbegriffe aus `profile.yaml` inkl. Remote-/Homeoffice-Abfrage |
| `adzuna` | Adzuna API (JSON) | Ja (`ADZUNA_APP_ID`, `ADZUNA_APP_KEY`) | Wird bei fehlenden Keys sauber mit Info-Logmeldung übersprungen |

---

## Zweiphasige Scoring-Engine

1. **Phase 1 — Regelbasiertes Pre-Scoring (`src/scoring/rule_scorer.py`)**
   - **Hard-Filter (Disqualifikation → `score = 0`)**:
     - `remote_only: true`, wenn weder `is_remote` gesetzt ist noch Remote-Indikatoren im Text vorkommen.
     - Treffer aus `exclude_keywords` im Titel/Tags oder stark gewichtet in der Beschreibung.
     - Fehlender Treffer bei definierten `must_have_skills`.
   - **Gewichtete Bewertung (0–100)** für qualifizierte Stellen:
     - `must_have_skills`: **25 %**
     - `core_skills`: **50 %**
     - `nice_to_have_skills`: **15 %**
     - `target_roles` (Titel-Match): **10 %**
     - **Bonus**: **+5 Punkte** (gedeckelt bei 100), wenn mindestens ein Core-Skill direkt im Job-Titel steht.

2. **Phase 2 — Optionales LLM-Scoring (`src/scoring/llm_scorer.py`)**
   - Läuft nur für qualifizierte Top-Kandidaten mit `rule_score >= min_rule_score_for_llm` (Standard `50.0`), standardmäßig begrenzt auf die besten `--llm-limit` (Standard `20`) Stellen.
   - Liefert strukturiertes JSON: `llm_score` (0–100), `summary` (2 Sätze auf Deutsch), `pros`, `cons` und `workation_friendly` (Boolean).
   - **Gesamtscore**: `final_score = 0.4 * rule_score + 0.6 * llm_score` (bzw. `final_score = rule_score`, falls kein LLM-Score vorliegt).
   - Unterstützt `ollama` (lokal), `gemini` (Cloud via `google-genai`) und `none` inkl. automatischem Fallback bei Nichterreichbarkeit.

---

## Projektstruktur

```text
jobsearch/
├── .streamlit/
│   └── config.toml                    # Dark-Slate-Theme & Server-Einstellungen
├── config/
│   └── profile.yaml                   # Austauschbare Profil-, Scoring- & Quellen-Konfiguration
├── data/
│   └── .gitkeep                       # Speicherort für data/jobs.db (DB-Dateien git-ignored)
├── src/
│   ├── __init__.py
│   ├── config_loader.py               # Pydantic-Schema (CandidateProfile) & YAML-Loader/-Saver
│   ├── database.py                    # SQLAlchemy-ORM (JobRecord) & SQLite-Layer (JobDatabase)
│   ├── models.py                      # Einheitliche Pydantic-Modelle (JobPosting, ScoredJob)
│   ├── scraper/
│   │   ├── __init__.py
│   │   ├── base_scraper.py            # BaseScraper-Basisklasse, HTTP-Helper & HTML-Bereinigung
│   │   ├── manager.py                 # ScraperManager zur Orchestrierung & Fehlerisolation
│   │   ├── remotive_scraper.py        # Remotive-Scraper
│   │   ├── arbeitnow_scraper.py       # Arbeitnow-Scraper
│   │   ├── wwr_scraper.py             # We Work Remotely RSS-Scraper
│   │   ├── jobicy_scraper.py          # Jobicy-v2-Scraper
│   │   ├── remoteok_scraper.py        # RemoteOK-Scraper
│   │   ├── arbeitsagentur_scraper.py  # Bundesagentur-für-Arbeit-Scraper
│   │   └── adzuna_scraper.py          # Adzuna-Scraper (optional über .env / Secrets)
│   ├── scoring/
│   │   ├── __init__.py
│   │   ├── rule_scorer.py             # Phase 1: Deterministisches Rule-Scoring
│   │   ├── llm_scorer.py              # Phase 2: Optionales LLM-Scoring (Ollama / Gemini)
│   │   └── pipeline.py                # ScoringPipeline (DB laden -> bewerten -> speichern)
│   └── ui/
│       ├── __init__.py
│       ├── state.py                   # Secrets-Bridge, Caching, Demo-Bootstrap & Aktionen
│       ├── filters.py                 # Filterlogik, KPIs, Skill-/Plattform-Analytics & Export
│       ├── sidebar.py                 # Pipeline-Steuerung, Filter & Live-Profil-Editor
│       └── dashboard.py               # KPI-Leiste, Übersichtstabelle, Detail-Dossier & Charts
├── tests/
│   ├── test_jobsearch.py              # Unit-Tests für Config, Scraper, DB & CLI
│   ├── test_scoring.py                # Unit-Tests für RuleScorer, LLMScorer, Pipeline & Migration
│   └── test_ui.py                     # Unit-Tests für UI-Filter, Analytics, Export & AppTest
├── .env.example                       # Vorlage für optionale API- & LLM-Zugangsdaten
├── .gitignore
├── app.py                             # Streamlit-Weboberfläche (Einstiegspunkt)
├── main.py                            # CLI-Einstiegspunkt (Scrapen, Bewerten, Top-10-Ranking)
├── README.md
└── requirements.txt
```

---

## Voraussetzungen & Installation

- **Python**: Version 3.10 oder neuer (getestet mit Python 3.12)

### 1. Repository klonen

```bash
git clone https://github.com/andreasvogt3/jobsearch.git
cd jobsearch
```

### 2. Virtuelle Umgebung anlegen & aktivieren

**Linux / macOS:**

```bash
python3 -m venv venv
source venv/bin/activate
```

**Windows (PowerShell):**

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

### 3. Abhängigkeiten installieren

```bash
pip install --upgrade pip
pip install -r requirements.txt
```

Enthaltene Kernpakete: `requests`, `beautifulsoup4`, `feedparser`, `python-dotenv`, `google-genai`, `streamlit`, `pydantic`, `sqlalchemy`, `pyyaml`.

---

## Konfiguration (Profil & Umgebungsvariablen)

### Bewerberprofil (`config/profile.yaml`)

Das Bewerberprofil liegt unter `config/profile.yaml` und kann jederzeit in der Datei oder direkt über den Live-Editor in der Streamlit-Sidebar angepasst bzw. per Upload ausgetauscht werden:

```yaml
target_roles:
  - "Software Engineer"
  - "Backend Developer"

must_have_skills:
  - "Hauptprogrammiersprache"

core_skills:
  - "Kern-Framework A"
  - "Kern-Framework B"
  - "Datenbank-Technologie"
  - "Messaging / Architektur"

nice_to_have_skills:
  - "Containerisierung"
  - "API-Design"
  - "Test-Automatisierung"
  - "Cloud / CI/CD"

exclude_keywords:
  - "Unerwünschtes Framework"
  - "Unerwünschte Senioritätsstufe"
  - "On-site only"

remote_only: true
min_rule_score_for_llm: 50.0

enabled_sources:
  - "remotive"
  - "arbeitnow"
  - "wwr"
  - "jobicy"
  - "remoteok"
  - "arbeitsagentur"
  - "adzuna"
```

#### Schema-Felder (`src/config_loader.py`)

| Feld | Typ | Standard | Beschreibung |
| :--- | :--- | :--- | :--- |
| `target_roles` | `list[str]` | `[]` | Gewünschte Zielrollen / Jobtitel |
| `must_have_skills` | `list[str]` | `[]` | Zwingend erforderliche Skills |
| `core_skills` | `list[str]` | `[]` | Hoch gewichtete Kern-Technologien |
| `nice_to_have_skills` | `list[str]` | `[]` | Zusätzliche vorteilhafte Skills |
| `exclude_keywords` | `list[str]` | `[]` | Ausschlussbegriffe (z. B. unerwünschte Frameworks oder Arbeitsmodelle) |
| `remote_only` | `bool` | `true` | Beschränkung auf reine Remote-Stellen |
| `min_rule_score_for_llm` | `float` | `50.0` | Mindest-Rule-Score (0–100) für Phase-2-LLM-Bewertung |
| `enabled_sources` | `list[str]` | alle 7 Quellen | Aktivierte Scraper-Quellen (flexible Aktivierung/Deaktivierung) |

### Optionale API- & LLM-Zugangsdaten (`.env`)

Für Adzuna sowie das optionale LLM-Scoring steht eine Vorlage unter `.env.example` bereit:

```bash
cp .env.example .env
```

Verfügbare Umgebungsvariablen:
- **Adzuna**: `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`
- **LLM-Provider**: `LLM_PROVIDER` (`ollama`, `gemini` oder `none`)
- **Ollama (lokal)**: `OLLAMA_BASE_URL` (Standard `http://localhost:11434`), `OLLAMA_MODEL` (z. B. `gemma4` oder `qwen3.6`)
- **Gemini (Cloud)**: `GEMINI_API_KEY`, `GEMINI_MODEL` (Standard `gemini-2.5-flash`)

---

## Streamlit-Weboberfläche starten (lokal)

```bash
streamlit run app.py
```

Beim ersten Start ohne bestehende `data/jobs.db` führt die App automatisch einen initialen Scrape- und Rule-Scoring-Lauf (ohne LLM) aus, sodass direkt echte Stellenanzeigen im Dashboard erscheinen.

Über die Sidebar lassen sich anschließend jederzeit:
- neue Jobs aus ausgewählten Quellen scrapen & (optional mit LLM) bewerten,
- alle gespeicherten Jobs neu bewerten (`Rescore`),
- Score-, Quellen-, Status-, Workation- und Freitext-Filter sofort ohne Datenbank-Verzögerung anwenden,
- sowie das Bewerberprofil direkt bearbeiten, speichern oder als `profile.yaml` hoch- und herunterladen.

---

## Deployment auf der Streamlit Community Cloud

Die App ist direkt für ein Ein-Klick-Deployment auf der [Streamlit Community Cloud](https://share.streamlit.io/) vorbereitet:

1. Repository auf GitHub verbinden (`Branch: main`).
2. Als **Main file path** `app.py` angeben.
3. Optional unter **App settings → Secrets** Zugangsdaten hinterlegen (für Cloud-LLM-Scoring über Gemini und/oder Adzuna):

```toml
LLM_PROVIDER = "gemini"
GEMINI_API_KEY = "dein-gemini-api-key"
GEMINI_MODEL = "gemini-2.5-flash"

# Optional für zusätzliche deutsche Stellen über Adzuna:
ADZUNA_APP_ID = ""
ADZUNA_APP_KEY = ""
```

Hinweise zum Cloud-Betrieb:
- Ist `GEMINI_API_KEY` in den Streamlit Secrets gesetzt, aktiviert die App automatisch das Gemini-Backend, sobald in der Sidebar „LLM-Bewertung aktivieren (Phase 2)“ eingeschaltet wird.
- Ohne Secrets funktioniert die App vollständig mit dem deterministischen `RuleScorer` und lädt beim ersten Start automatisch aktuelle Demo-Daten in die lokale Container-SQLite-Datenbank.

---

## Verwendung per CLI

Komplettlauf (Scrapen → zweiphasiges Scoring → Top-10-Rangliste):

```bash
python main.py
```

### CLI-Parameter

| Option | Standardwert | Beschreibung |
| :--- | :--- | :--- |
| `--profile` | `config/profile.yaml` | Pfad zu einer alternativen Profil-YAML-Datei |
| `--db` | `data/jobs.db` | Pfad zur SQLite-Datenbankdatei |
| `--sources` | *(aus `profile.yaml`)* | Kommagetrennte Quellenliste zum gezielten Scrapen |
| `--score-only` | `false` | Überspringt das Scraping und bewertet nur bestehende DB-Einträge |
| `--rescore` | `false` | Bewertet alle Jobs in der Datenbank erneut (statt nur unbewerteter) |
| `--use-llm` / `--no-llm` | `--use-llm` | Aktiviert bzw. deaktiviert Phase-2-LLM-Scoring |
| `--llm-limit` | `20` | Maximale Anzahl an Top-Kandidaten für das LLM-Scoring |
| `--top` | `10` | Anzahl der angezeigten Top-Treffer in der Konsolen-Rangliste |
| `--verbose` | `false` | Aktiviert detaillierte Debug-Logs |

### Beispiele

```bash
# Nur bestehende Datenbank ohne LLM neu bewerten
python main.py --score-only --rescore --no-llm

# Gezielt bestimmte Quellen scrapen und Top-15 per LLM bewerten
python main.py --sources remotive,arbeitnow,wwr --use-llm --llm-limit 15
```

---

## Datenbank & Deduplizierung

Die abgerufenen Stellenanzeigen und Bewertungen werden über SQLAlchemy in der lokalen SQLite-Datenbank `data/jobs.db` (Tabelle `jobs`) gespeichert:

- **Identifikation & Quelle**: `id`, `source`, `external_id`, `url` (`UNIQUE`, indiziert).
- **Stellendaten**: `title`, `company`, `location`, `is_remote`, `description` (HTML-bereinigter Klartext), `tags` (`JSON`), `salary_min`, `salary_max`, `salary_currency`, `published_at`, `created_at`.
- **Scoring & Workflow**: `rule_score`, `llm_score`, `final_score`, `matched_skills` (`JSON`), `llm_summary`, `llm_pros` (`JSON`), `llm_cons` (`JSON`), `workation_friendly`, `disqualified`, `disqualification_reason`, `scored_at`, `status` (`new`, `saved`, `applied`, `rejected`).
- **Automatische Migration & Duplikatschutz**: Bestehende lokale SQLite-Datenbanken werden beim Start automatisch um fehlende Spalten erweitert. Doppelte Job-URLs werden per `INSERT ... ON CONFLICT (url) DO NOTHING` ignoriert.

---

## Erweiterbarkeit

Neue Job-Quellen lassen sich modular anbinden, indem eine Klasse von `BaseScraper` (`src/scraper/base_scraper.py`) erbt, `fetch_jobs() -> list[JobPosting]` implementiert und in `SCRAPER_REGISTRY` (`src/scraper/manager.py`) sowie `SUPPORTED_SOURCES` (`src/config_loader.py`) registriert wird:

```python
from src.models import JobPosting
from src.scraper.base_scraper import BaseScraper


class CustomBoardScraper(BaseScraper):
    source_name = "custom-board"

    def fetch_jobs(self) -> list[JobPosting]:
        payload = self._get_json("https://example.com/api/jobs")
        # Einträge in JobPosting umwandeln und HTML via self.clean_html() bereinigen
        return []
```

Alle Scraper liefern einheitliche `JobPosting`-Objekte (`src/models.py`), sodass Datenbank, Scoring und UI unabhängig von der jeweiligen Datenquelle arbeiten.

---

## Tests ausführen

Die Test-Suite nutzt das Python-Standardmodul `unittest` inkl. Streamlit `AppTest` und deckt Profil-Loader, alle 7 Scraper, Fehlerisolation im `ScraperManager`, `RuleScorer`, `LLMScorer` (Ollama & Gemini inkl. Fallback), `ScoringPipeline`, SQLite-Migration, UI-Filter/Analytics/Export sowie das Rendering von `app.py` ab:

```bash
python -m unittest discover -s tests -v
```