# jobsearch

`jobsearch` ist ein modulares, tech-stack-neutrales Python-Projekt zum automatisierten Scrapen von Remote-Stellenanzeigen, zur Bewertung anhand eines frei konfigurierbaren Bewerberprofils und zur anschließenden Darstellung in einer Streamlit-Oberfläche.

Über eine austauschbare YAML-Konfiguration lässt sich die Jobsuche flexibel an beliebige Rollen, Schwerpunkte und Technologien anpassen (z. B. Backend, Frontend, Full Stack, Data oder DevOps).

## Inhaltsverzeichnis

- [Überblick & Status](#überblick--status)
- [Projektstruktur](#projektstruktur)
- [Voraussetzungen & Installation](#voraussetzungen--installation)
- [Bewerberprofil konfigurieren](#bewerberprofil-konfigurieren)
- [Verwendung (CLI)](#verwendung-cli)
- [Datenbank & Deduplizierung](#datenbank--deduplizierung)
- [Erweiterbarkeit](#erweiterbarkeit)
- [Tests ausführen](#tests-ausführen)
- [Hinweis zur Remotive-API](#hinweis-zur-remotive-api)

---

## Überblick & Status

### Bereits umgesetzt (Grundstruktur)
- **Austauschbares Bewerberprofil**: YAML-Konfiguration unter `config/profile.yaml` mit strikter Pydantic-Validierung (`src/config_loader.py`).
- **Modularer Scraper-Aufbau**: Abstrakte Schnittstelle `BaseScraper` (`src/scraper/base.py`) inkl. HTML-Bereinigung (`BeautifulSoup`) und erste Implementierung für die öffentliche Remotive-API (`src/scraper/remotive_scraper.py`).
- **Lokale Persistenz mit Duplikatschutz**: SQLite-Datenbank (`data/jobs.db`) über SQLAlchemy 2.0 (`src/database.py`), die doppelte Stellenanzeigen anhand der eindeutigen Job-URL verhindert.
- **CLI-Testskript**: `main.py` zum Ausführen der Pipeline (Profil laden → Scrapen → Speichern → Konsolen-Zusammenfassung).
- **Automatisierte Unit-Tests**: Test-Suite unter `tests/test_jobsearch.py`.

### Geplante nächste Schritte
- **Scoring-Engine (`src/scoring/`)**: Gewichtete Bewertung der gespeicherten Stellenanzeigen auf Basis von `must_have_skills`, `core_skills`, `nice_to_have_skills`, `target_roles` und `exclude_keywords`.
- **Streamlit-Oberfläche (`src/ui/`)**: Interaktive Filter-, Such- und Detailansicht für bewertete Remote-Jobs.
- **Weitere Scraper (`src/scraper/`)**: Zusätzliche Remote-Jobbörsen über die gemeinsame `BaseScraper`-Schnittstelle.

---

## Projektstruktur

```text
jobsearch/
├── config/
│   └── profile.yaml              # Austauschbare Bewerberprofil-Konfiguration
├── data/
│   └── .gitkeep                  # Speicherort für data/jobs.db (DB-Dateien git-ignored)
├── src/
│   ├── __init__.py
│   ├── config_loader.py          # Pydantic-Schema (CandidateProfile) & YAML-Loader
│   ├── database.py               # SQLAlchemy-ORM (JobRecord) & SQLite-Layer (JobDatabase)
│   ├── models.py                 # Gemeinsames Pydantic-Modell (JobListing)
│   ├── scraper/
│   │   ├── __init__.py
│   │   ├── base.py               # BaseScraper-Basisklasse & clean_html()-Helper
│   │   └── remotive_scraper.py   # Scraper für die öffentliche Remotive-API
│   ├── scoring/
│   │   └── __init__.py           # Modul für profilbasiertes Scoring (vorbereitet)
│   └── ui/
│       └── __init__.py           # Modul für die Streamlit-Oberfläche (vorbereitet)
├── tests/
│   └── test_jobsearch.py         # Unit-Tests (unittest)
├── .gitignore
├── main.py                       # CLI-Einstiegspunkt zum Testen der Pipeline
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

Enthaltene Kernpakete: `requests`, `beautifulsoup4`, `streamlit`, `pydantic`, `sqlalchemy`, `pyyaml`.

---

## Bewerberprofil konfigurieren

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
```

### Schema-Felder (`src/config_loader.py`)

| Feld | Typ | Standard | Beschreibung |
| :--- | :--- | :--- | :--- |
| `target_roles` | `list[str]` | `[]` | Gewünschte Zielrollen / Jobtitel |
| `must_have_skills` | `list[str]` | `[]` | Zwingend erforderliche Skills |
| `core_skills` | `list[str]` | `[]` | Hoch gewichtete Kern-Technologien |
| `nice_to_have_skills` | `list[str]` | `[]` | Zusätzliche vorteilhafte Skills |
| `exclude_keywords` | `list[str]` | `[]` | Ausschlussbegriffe (z. B. unerwünschte Frameworks oder Arbeitsmodelle) |
| `remote_only` | `bool` | `true` | Beschränkung auf reine Remote-Stellen |

Beim Laden über `load_profile()` werden Leerzeichen bereinigt, leere Einträge entfernt, Groß-/Kleinschreibungs-Duplikate dedupliziert und unbekannte Schlüssel in der YAML-Datei als Validierungsfehler gemeldet.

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
| `--category` | `software-dev` | Kategorie-Slug für die Remotive-API |
| `--limit` | *(keins)* | Optionale Obergrenze für abgerufene Stellen |

Beispiel mit eigenen Pfaden:

```bash
python main.py --profile config/custom_profile.yaml --db data/custom.db --category software-dev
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

Starte Remotive-Scraper (Kategorie: 'software-dev') ...
Abgerufene Stellenanzeigen: 15
Neu hinzugefügte Jobs:      15
Übersprungene Duplikate:    0
Gesamtbestand in Datenbank: 15 (.../data/jobs.db)
```

Bei einem erneuten Lauf werden bereits gespeicherte URLs automatisch übersprungen (`Neu hinzugefügte Jobs: 0`).

---

## Datenbank & Deduplizierung

Die abgerufenen Stellenanzeigen werden über SQLAlchemy in der lokalen SQLite-Datenbank `data/jobs.db` (Tabelle `jobs`) gespeichert:

- **Kernfelder**: `id`, `url` (`UNIQUE`, indiziert), `title`, `company`, `description` (HTML-bereinigter Klartext), `tags` (`JSON`-Liste), `published_at`.
- **Optionale Metadaten**: `source`, `location`, `salary`, `category`, `job_type`, `created_at`.
- **Duplikatsschutz**: Mehrfach vorkommende Job-URLs werden sowohl innerhalb eines Scraper-Durchlaufs als auch gegen den vorhandenen Datenbankbestand per `INSERT ... ON CONFLICT (url) DO NOTHING` ignoriert.

Da `data/*.db` in `.gitignore` steht, bleibt die lokale Datenbank aus dem Git-Repository ausgeschlossen.

---

## Erweiterbarkeit

Neue Job-Quellen lassen sich modular anbinden, indem eine Klasse von `BaseScraper` (`src/scraper/base.py`) erbt und `fetch_jobs() -> list[JobListing]` implementiert:

```python
from src.models import JobListing
from src.scraper.base import BaseScraper, clean_html


class CustomBoardScraper(BaseScraper):
    source_name = "custom-board"

    def fetch_jobs(self) -> list[JobListing]:
        # API oder HTML abrufen, Beschreibung mit clean_html() bereinigen
        # und als Liste von JobListing-Objekten zurückgeben
        return []
```

Alle Scraper liefern einheitliche `JobListing`-Objekte (`src/models.py`), sodass Datenbank, Scoring und UI unabhängig von der jeweiligen Datenquelle arbeiten.

---

## Tests ausführen

Die Unit-Tests nutzen das Python-Standardmodul `unittest` (ohne zusätzliche Test-Abhängigkeiten) und prüfen Profil-Loader, HTML-Bereinigung, Remotive-Scraper-Parsing, URL-Deduplizierung und CLI-Ausführung:

```bash
python -m unittest discover -s tests -v
```

---

## Hinweis zur Remotive-API

Der integrierte `RemotiveScraper` nutzt die öffentliche Remotive-API (`https://remotive.com/api/remote-jobs?category=software-dev`). Bitte beachte die [Remotive API-Dokumentation](https://remotive.com/api-documentation):

- Stellenanzeigen sollten bei einer Darstellung in der UI auf die Original-URL bei **Remotive** verlinken und Remotive als Quelle nennen.
- Die API sollte nicht übermäßig häufig abgefragt werden (Remotive empfiehlt maximal wenige Abrufe pro Tag).