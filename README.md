# jobsearch

`jobsearch` ist ein modulares, tech-stack-neutrales Python-Projekt zum automatisierten Scrapen von Remote-Stellenanzeigen aus mehreren Quellen, zur Bewertung anhand eines frei konfigurierbaren Bewerberprofils und zur anschließenden Darstellung in einer Streamlit-Oberfläche.

Über eine austauschbare YAML-Konfiguration lässt sich die Jobsuche flexibel an beliebige Rollen, Schwerpunkte und Technologien anpassen (z. B. Backend, Frontend, Full Stack, Data oder DevOps).

## Inhaltsverzeichnis

- [Überblick & Status](#überblick--status)
- [Unterstützte Job-Quellen](#unterstützte-job-quellen)
- [Projektstruktur](#projektstruktur)
- [Voraussetzungen & Installation](#voraussetzungen--installation)
- [Konfiguration (Profil & Umgebungsvariablen)](#konfiguration-profil--umgebungsvariablen)
- [Verwendung (CLI)](#verwendung-cli)
- [Datenbank & Deduplizierung](#datenbank--deduplizierung)
- [Erweiterbarkeit](#erweiterbarkeit)
- [Tests ausführen](#tests-ausführen)

---

## Überblick & Status

### Bereits umgesetzt
- **Einheitliches Datenmodell (`JobPosting`)**: Quellenunabhängiges Pydantic-Modell (`src/models.py`) inkl. Standort, Remote-Flag, normalisierter Tags, Gehaltsspannen (`salary_min`, `salary_max`, `salary_currency`) und Veröffentlichungsdatum.
- **Multi-Source-Scraper-Architektur**: Abstrakte Basisklasse `BaseScraper` (`src/scraper/base_scraper.py`) mit zentralem Error-Handling, Request-Timeouts, Custom User-Agent und HTML-Bereinigung via BeautifulSoup sowie 7 angebundenen Job-Quellen.
- **Orchestrierung mit Fehlerisolation**: `ScraperManager` (`src/scraper/manager.py`) führt alle aktivierten Quellen nacheinander aus, fängt Fehler einzelner Quellen isoliert ab und liefert einheitliche `JobPosting`-Listen samt Quellen-Statistik.
- **Austauschbares Bewerberprofil**: YAML-Konfiguration unter `config/profile.yaml` inkl. `enabled_sources` und strikter Pydantic-Validierung (`src/config_loader.py`).
- **Lokale Persistenz mit Duplikatschutz**: SQLite-Datenbank (`data/jobs.db`) über SQLAlchemy 2.0 (`src/database.py`), die doppelte Stellenanzeigen anhand der Job-URL verhindert.
- **CLI-Pipeline & Unit-Tests**: `main.py` mit tabellarischer Pro-Quelle-Statistik sowie automatisierte Tests unter `tests/test_jobsearch.py`.

### Geplante nächste Schritte
- **Scoring-Engine (`src/scoring/`)**: Gewichtete Bewertung der gespeicherten Stellenanzeigen auf Basis von `must_have_skills`, `core_skills`, `nice_to_have_skills`, `target_roles` und `exclude_keywords`.
- **Streamlit-Oberfläche (`src/ui/`)**: Interaktive Filter-, Such- und Detailansicht für bewertete Remote-Jobs.

---

## Unterstützte Job-Quellen

| Quelle (`enabled_sources`) | Schnittstelle | API-Key nötig? | Besonderheiten |
| :--- | :--- | :--- | :--- |
| `remotive` | Remotive Public API (JSON) | Nein | Remote-Softwareentwicklungs-Stellen inkl. Tags & optionaler Gehaltsangaben |
| `arbeitnow` | Arbeitnow Job Board API (JSON) | Nein | Mappt Remote-Status (`is_remote`), Standort und Tags |
| `wwr` | We Work Remotely (RSS-Feeds) | Nein | Liest Back-End- und Full-Stack-RSS-Feeds per `feedparser` aus |
| `jobicy` | Jobicy v2 API (JSON) | Nein | Extrahiert Tags, Geo-Einschränkungen und Gehaltsspannen |
| `remoteok` | RemoteOK JSON Feed | Nein | Überspringt das führende Legal-Notice-Objekt und normalisiert Gehälter |
| `arbeitsagentur` | Bundesagentur für Arbeit Jobsuche-API | Öffentlicher Client-Key (`jobboerse-jobsuche`) | Nutzt Suchbegriffe aus `profile.yaml` inkl. Remote-/Homeoffice-Abfrage |
| `adzuna` | Adzuna API (JSON) | Ja (`ADZUNA_APP_ID`, `ADZUNA_APP_KEY`) | Wird bei fehlenden Keys sauber mit Info-Logmeldung übersprungen |

---

## Projektstruktur

```text
jobsearch/
├── config/
│   └── profile.yaml                   # Austauschbare Profil- & Quellen-Konfiguration
├── data/
│   └── .gitkeep                       # Speicherort für data/jobs.db (DB-Dateien git-ignored)
├── src/
│   ├── __init__.py
│   ├── config_loader.py               # Pydantic-Schema (CandidateProfile) & YAML-Loader
│   ├── database.py                    # SQLAlchemy-ORM (JobRecord) & SQLite-Layer (JobDatabase)
│   ├── models.py                      # Einheitliches Pydantic-Modell (JobPosting)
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
│   │   └── adzuna_scraper.py          # Adzuna-Scraper (optional über .env)
│   ├── scoring/
│   │   └── __init__.py                # Modul für profilbasiertes Scoring (vorbereitet)
│   └── ui/
│       └── __init__.py                # Modul für die Streamlit-Oberfläche (vorbereitet)
├── tests/
│   └── test_jobsearch.py              # Unit-Tests (unittest)
├── .env.example                       # Vorlage für optionale API-Zugangsdaten
├── .gitignore
├── main.py                            # CLI-Einstiegspunkt mit Pro-Quelle-Statistik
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

Enthaltene Kernpakete: `requests`, `beautifulsoup4`, `feedparser`, `python-dotenv`, `streamlit`, `pydantic`, `sqlalchemy`, `pyyaml`.

---

## Konfiguration (Profil & Umgebungsvariablen)

### Bewerberprofil (`config/profile.yaml`)

Das Bewerberprofil liegt unter `config/profile.yaml` und kann jederzeit bearbeitet oder durch eine andere YAML-Datei für einen beliebigen Tech-Stack ersetzt werden:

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
| `enabled_sources` | `list[str]` | alle 7 Quellen | Aktivierte Scraper-Quellen (flexible Aktivierung/Deaktivierung) |

### Optionale API-Zugangsdaten (`.env`)

Für Quellen mit API-Schlüssel (aktuell Adzuna) steht eine Vorlage unter `.env.example` bereit:

```bash
cp .env.example .env
```

Anschließend `ADZUNA_APP_ID` und `ADZUNA_APP_KEY` in `.env` eintragen. Sind die Variablen nicht gesetzt, überspringt sich der Adzuna-Scraper sauber mit einer Info-Logmeldung, ohne den Gesamtlauf zu beeinträchtigen.

---

## Verwendung (CLI)

Standardlauf mit `config/profile.yaml` und `data/jobs.db`:

```bash
python main.py
```

### Optionale CLI-Parameter

| Option | Standardwert | Beschreibung |
| :--- | :--- | :--- |
| `--profile` | `config/profile.yaml` | Pfad zu einer alternativen Profil-YAML-Datei |
| `--db` | `data/jobs.db` | Pfad zur SQLite-Datenbankdatei |
| `--sources` | *(aus `profile.yaml`)* | Kommagetrennte Quellenliste zum gezielten Ausführen (z. B. `remotive,arbeitnow`) |
| `--verbose` | `false` | Aktiviert detaillierte Debug-Logs |

Beispiel für einen gezielten Lauf mit ausgewählten Quellen:

```bash
python main.py --profile config/custom_profile.yaml --sources remotive,arbeitnow,wwr
```

### Beispielausgabe

```text
Profil erfolgreich geladen: .../config/profile.yaml
  Zielrollen:          Software Engineer, Backend Developer
  Must-Have Skills:    Hauptprogrammiersprache
  Core Skills:         Kern-Framework A, Kern-Framework B, Datenbank-Technologie, Messaging / Architektur
  Nice-to-Have Skills: Containerisierung, API-Design, Test-Automatisierung, Cloud / CI/CD
  Ausschlussbegriffe:  Unerwünschtes Framework, Unerwünschte Senioritätsstufe, On-site only
  Nur Remote:          True
  Aktivierte Quellen:  remotive, arbeitnow, wwr, jobicy, remoteok, arbeitsagentur, adzuna

Quelle           | Status        | Abgerufen | Neu gespeichert | Duplikate
----------------------------------------------------------------------------
remotive         | OK            |        15 |              15 |         0
arbeitnow        | OK            |       300 |             300 |         0
wwr              | OK            |        50 |              50 |         0
jobicy           | OK            |        50 |              50 |         0
remoteok         | OK            |       100 |             100 |         0
arbeitsagentur   | OK            |        40 |              40 |         0
adzuna           | Übersprungen  |         0 |               0 |         0
----------------------------------------------------------------------------
Gesamt           |               |       555 |             555 |         0

Gesamtbestand in Datenbank: 555 (.../data/jobs.db)
Hinweis [adzuna]: ADZUNA_APP_ID oder ADZUNA_APP_KEY nicht gesetzt
```

Bei einem erneuten Lauf werden bereits gespeicherte URLs automatisch übersprungen (`Neu gespeichert: 0`).

---

## Datenbank & Deduplizierung

Die abgerufenen Stellenanzeigen werden über SQLAlchemy in der lokalen SQLite-Datenbank `data/jobs.db` (Tabelle `jobs`) gespeichert:

- **Identifikation & Quelle**: `id`, `source`, `external_id`, `url` (`UNIQUE`, indiziert).
- **Stellendaten**: `title`, `company`, `location`, `is_remote`, `description` (HTML-bereinigter Klartext), `tags` (`JSON`-Liste).
- **Gehalt & Zeitstempel**: `salary_min`, `salary_max`, `salary_currency`, `published_at`, `created_at`.
- **Duplikatsschutz**: Mehrfach vorkommende Job-URLs werden sowohl innerhalb eines Durchlaufs als auch gegen den vorhandenen Datenbankbestand per `INSERT ... ON CONFLICT (url) DO NOTHING` ignoriert.

Da `data/*.db` in `.gitignore` steht, bleibt die lokale Datenbank aus dem Git-Repository ausgeschlossen.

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

Die Unit-Tests nutzen das Python-Standardmodul `unittest` (ohne zusätzliche Test-Abhängigkeiten) und prüfen Profil-Loader, `JobPosting`-Normalisierung, HTML- und Gehalts-Helper, alle 7 Scraper, Fehlerisolation im `ScraperManager`, Datenbank-Deduplizierung inkl. Schema-Migration sowie die CLI-Ausgabe:

```bash
python -m unittest discover -s tests -v
```