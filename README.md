<p align="left">
  <img src="assets/logo.svg" alt="jobsearch Logo" width="56" />
</p>

# jobsearch

`jobsearch` sammelt Remote-Stellenanzeigen aus mehreren Job-Plattformen, bewertet sie anhand deines eigenen Suchprofils und bereitet die besten Treffer in einem übersichtlichen Web-Cockpit auf.

Deine Zielrollen, Skills und Ausschlusskriterien pflegst du in einer einfachen YAML-Datei oder direkt über den Live-Editor in der Oberfläche – ohne feste Bindung an eine bestimmte Programmiersprache oder Rolle.

## Was das Tool kann

- **9 Job-Quellen (inkl. DACH-Fokus)**: Ruft Stellenanzeigen über APIs und RSS-Feeds ab, lädt vollständige Beschreibungen nach, bereinigt HTML und verhindert Duplikate automatisch in einer lokalen SQLite-Datenbank (`data/jobs.db`).
- **Zweiphasiges Scoring**: Filtert unpassende Stellen über Hard-Filter aus (inkl. deutscher & englischer Remote-Begriffe), berechnet einen deterministischen Match-Score (0–100) und bewertet die Top-Kandidaten optional semantisch per LLM (lokal mit Ollama oder in der Cloud mit Gemini).
- **Aufgeräumtes Master-Detail-Cockpit**: Dark-Slate-Weboberfläche (Streamlit) mit Sofort-Filtern, Detail-Dossier neben der Liste, Bewerbungs-Status-Tracking (`Neu`, `Gemerkt`, `Beworben`, `Ausgeschlossen`), Skill- & Plattform-Charts sowie CSV-/JSON-Export.
- **Sofort anpassbares Suchprofil**: Alle Kriterien lassen sich über `config/profile.yaml`, den Live-Editor in der Sidebar oder per Datei-Upload austauschen und direkt neu bewerten.

---

## Schnellstart (lokal)

Voraussetzung: **Python 3.10+** (getestet mit Python 3.12).

```bash
git clone https://github.com/andreasvogt3/jobsearch.git
cd jobsearch

python3 -m venv venv
source venv/bin/activate          # Windows (PowerShell): .\venv\Scripts\Activate.ps1

pip install -r requirements.txt
streamlit run app.py
```

Beim ersten Start mit leerer Datenbank ruft die App automatisch aktuelle Stellen aus den aktivierten Quellen ab und führt das regelbasierte Scoring aus, sodass sofort echte Treffer angezeigt werden.

---

## Deployment auf der Streamlit Community Cloud

1. Repository auf [Streamlit Community Cloud](https://share.streamlit.io/) verbinden (`Branch: main`, **Main file path**: `app.py`).
2. Optional unter **App settings → Secrets** Zugangsdaten hinterlegen, um Cloud-LLM-Scoring (Gemini), Jooble DE oder Adzuna zu aktivieren:

```toml
LLM_PROVIDER = "gemini"
GEMINI_API_KEY = "dein-gemini-api-key"
GEMINI_MODEL = "gemini-2.5-flash"

# Optionale DACH-Job-APIs:
JOOBLE_API_KEY = ""
ADZUNA_APP_ID = ""
ADZUNA_APP_KEY = ""
```

Ohne Secrets läuft die App direkt im Demo-Modus mit regelbasiertem Scoring und lädt beim ersten Start automatisch aktuelle Daten.

---

## Konfiguration

### Suchprofil (`config/profile.yaml`)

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
  - "Architektur / Messaging"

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
  - "jooble"
  # - "indeed_de"  # Optional für lokalen Betrieb (benötigt `pip install python-jobspy`)
```

### Optionale Umgebungsvariablen (`.env`)

Für den lokalen Betrieb `.env.example` nach `.env` kopieren:

```bash
cp .env.example .env
```

- **LLM-Scoring**: `LLM_PROVIDER` (`ollama` | `gemini` | `none`), `OLLAMA_BASE_URL` (Standard `http://localhost:11434`), `OLLAMA_MODEL` (z. B. `gemma4`, `qwen3.6`), `GEMINI_API_KEY`, `GEMINI_MODEL` (Standard `gemini-2.5-flash`). Ist kein LLM erreichbar oder kein Key gesetzt, fällt die Pipeline automatisch und ohne Abbruch auf den Rule-Score zurück.
- **Jooble DE**: `JOOBLE_API_KEY` (kostenloser Key unter `de.jooble.org/api/about`; ohne Key wird Jooble sauber übersprungen).
- **Adzuna DE**: `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` (ohne Keys wird Adzuna sauber übersprungen).

---

## Unterstützte Job-Quellen

| Quelle | Typ | API-Key | Besonderheiten |
| :--- | :--- | :--- | :--- |
| `remotive` | JSON-API | Nein | Remote-Stellen inkl. Tags & Gehaltsangaben |
| `arbeitnow` | JSON-API | Nein | Remote-Status (`is_remote`), Standort & Tags |
| `wwr` | RSS-Feeds | Nein | We Work Remotely (Back-End- & Full-Stack-Feeds) |
| `jobicy` | JSON-API v2 | Nein | Geo-Einschränkungen, Tags & Gehaltsspannen |
| `remoteok` | JSON-Feed | Nein | Remote-Stellen inkl. normalisierter Gehälter |
| `arbeitsagentur` | REST-API v6 | Öffentlicher Key | Bundesagentur für Arbeit (`berufsfeld=Informatik`, letzte 14 Tage) inkl. Detailabruf für volle Beschreibung & externe URL |
| `jooble` | POST-API | Ja (optional) | Jooble DE (`de.jooble.org`) mit Suchbegriffen aus `profile.yaml` |
| `adzuna` | JSON-API | Ja (optional) | Zusätzliche Stellen für DE über `.env` / Secrets |
| `indeed_de` | `python-jobspy` | Nein (lokal) | Standardmäßig deaktiviert (Cloud-Schutz); lokal optional über `pip install python-jobspy` aktivierbar |

---

## Scoring-Logik

1. **Phase 1 – Regelbasiert (`0–100`)**
   - **Hard-Filter (`score = 0`)**: Nicht-remote Stellen bei `remote_only: true`, Ausschlussbegriffe aus `exclude_keywords` (im Titel oder gehäuft in der Beschreibung) sowie fehlende `must_have_skills`.
   - **Gewichtung**: `core_skills` **50 %**, `must_have_skills` **25 %**, `nice_to_have_skills` **15 %**, Zielrollen-Match im Titel **10 %** (+5 Bonus bis max. 100 bei Core-Skill direkt im Titel).
2. **Phase 2 – Optionales LLM-Scoring (`0–100`)**
   - Bewertet maximal die Top-N qualifizierten Treffer ab `min_rule_score_for_llm` und liefert eine deutsche Kurzbewertung, Stärken (`pros`), Risiken (`cons`) sowie eine Workation-Einschätzung.
   - **Gesamtscore**: `0.4 * rule_score + 0.6 * llm_score` (ohne LLM entspricht `final_score` dem `rule_score`).

---

## CLI-Nutzung

Die Pipeline lässt sich auch ohne Weboberfläche direkt über das Terminal ausführen:

```bash
# Alle aktivierten Quellen scrapen, bewerten und Top-10 ausgeben
python main.py

# Bestehende Datenbank ohne LLM neu bewerten
python main.py --score-only --rescore --no-llm

# Gezielte Quellen abrufen und Top-15 per LLM bewerten
python main.py --sources remotive,arbeitnow,wwr --use-llm --llm-limit 15
```

Wichtige Flags: `--profile`, `--db`, `--sources`, `--score-only`, `--rescore`, `--use-llm` / `--no-llm`, `--llm-limit`, `--top`, `--verbose`.

---

## Projektstruktur & Tests

```text
jobsearch/
├── .streamlit/config.toml     # Dark-Slate-Theme
├── assets/                    # Logo (SVG & PNG)
├── config/profile.yaml        # Austauschbares Bewerberprofil
├── data/                      # Lokale SQLite-DB (data/jobs.db, git-ignored)
├── src/
│   ├── config_loader.py       # YAML-Loader/-Saver & Pydantic-Schema
│   ├── database.py            # SQLAlchemy/SQLite-Layer inkl. Auto-Migration
│   ├── models.py              # JobPosting & ScoredJob
│   ├── scraper/               # BaseScraper, ScraperManager & 9 Quellen
│   ├── scoring/               # RuleScorer, LLMScorer & ScoringPipeline
│   └── ui/                    # Sidebar, Master-Detail-Dashboard, Filter & State
├── tests/                     # Unit- & Streamlit-AppTest-Suite
├── app.py                     # Streamlit-Einstiegspunkt
└── main.py                    # CLI-Einstiegspunkt
```

Neue Job-Quellen lassen sich über eine Unterklasse von `BaseScraper` (`src/scraper/base_scraper.py`) und Registrierung in `src/scraper/manager.py` ergänzen.

### Tests ausführen

```bash
python -m unittest discover -s tests -v
```