"""SQLite persistence layer using SQLAlchemy with URL deduplication and scoring support."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Integer,
    JSON,
    String,
    Text,
    create_engine,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from src.models import JobPosting, ScoredJob, VALID_JOB_STATUSES

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "jobs.db"

_LEGACY_MIGRATION_COLUMNS: dict[str, str] = {
    "external_id": "VARCHAR(256)",
    "is_remote": "BOOLEAN NOT NULL DEFAULT 1",
    "salary_min": "FLOAT",
    "salary_max": "FLOAT",
    "salary_currency": "VARCHAR(16)",
    "rule_score": "FLOAT",
    "llm_score": "FLOAT",
    "final_score": "FLOAT",
    "matched_skills": "JSON",
    "llm_summary": "TEXT",
    "llm_pros": "JSON",
    "llm_cons": "JSON",
    "workation_friendly": "BOOLEAN",
    "disqualified": "BOOLEAN DEFAULT 0",
    "disqualification_reason": "TEXT",
    "scored_at": "DATETIME",
    "status": "VARCHAR(32) NOT NULL DEFAULT 'new'",
}


def _utc_now_naive() -> datetime:
    """Return current UTC timestamp without tzinfo for consistent SQLite storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _normalize_datetime(value: datetime | None) -> datetime | None:
    """Convert timezone-aware datetimes to naive UTC for consistent SQLite storage."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for jobsearch database models."""


class JobRecord(Base):
    """ORM representation of a persisted multi-source job posting with scores."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    external_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    url: Mapped[str] = mapped_column(String(2048), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    company: Mapped[str] = mapped_column(String(256), nullable=False)
    location: Mapped[str | None] = mapped_column(String(256), nullable=True)
    is_remote: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    salary_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    salary_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    salary_currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=_utc_now_naive,
    )

    # Phase 1 & Phase 2 scoring fields
    rule_score: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    llm_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    final_score: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    matched_skills: Mapped[dict[str, list[str]] | None] = mapped_column(JSON, nullable=True)
    llm_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_pros: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    llm_cons: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    workation_friendly: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    disqualified: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    disqualification_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    scored_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)

    # Workflow status: new | saved | applied | rejected
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="new", index=True)

    def to_job_posting(self) -> JobPosting:
        """Convert this ORM row back into a Pydantic JobPosting."""
        return JobPosting(
            source=self.source,
            external_id=self.external_id,
            title=self.title,
            company=self.company,
            location=self.location,
            is_remote=bool(self.is_remote),
            url=self.url,
            description=self.description,
            tags=list(self.tags or []),
            salary_min=self.salary_min,
            salary_max=self.salary_max,
            salary_currency=self.salary_currency,
            published_at=self.published_at,
        )

    def to_scored_job(self) -> ScoredJob:
        """Convert this ORM row into a ScoredJob including scoring outputs and status."""
        return ScoredJob(
            id=self.id,
            source=self.source,
            external_id=self.external_id,
            title=self.title,
            company=self.company,
            location=self.location,
            is_remote=bool(self.is_remote),
            url=self.url,
            description=self.description,
            tags=list(self.tags or []),
            salary_min=self.salary_min,
            salary_max=self.salary_max,
            salary_currency=self.salary_currency,
            published_at=self.published_at,
            rule_score=self.rule_score,
            llm_score=self.llm_score,
            final_score=self.final_score,
            matched_skills=dict(self.matched_skills or {}),
            llm_summary=self.llm_summary,
            llm_pros=list(self.llm_pros or []),
            llm_cons=list(self.llm_cons or []),
            workation_friendly=self.workation_friendly,
            disqualified=bool(self.disqualified),
            disqualification_reason=self.disqualification_reason,
            scored_at=self.scored_at,
            status=self.status or "new",
        )

    # Backwards-compatible alias
    to_job_listing = to_job_posting


class JobDatabase:
    """Manages SQLite storage, schema migration, scoring updates, and ranked queries."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        if str(db_path) == ":memory:":
            self.db_path: Path | None = None
            connection_url = "sqlite:///:memory:"
        else:
            resolved_path = Path(db_path)
            resolved_path.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = resolved_path
            connection_url = f"sqlite:///{resolved_path}"

        self.engine = create_engine(connection_url, future=True)
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def init_db(self) -> None:
        """Create tables if missing and migrate legacy SQLite columns if needed."""
        Base.metadata.create_all(self.engine)
        self._migrate_legacy_columns()

    def _migrate_legacy_columns(self) -> None:
        """Ensure older SQLite databases receive newly added columns automatically."""
        inspector = inspect(self.engine)
        if not inspector.has_table(JobRecord.__tablename__):
            return

        existing_columns = {
            col["name"] for col in inspector.get_columns(JobRecord.__tablename__)
        }
        missing = [
            (col_name, col_ddl)
            for col_name, col_ddl in _LEGACY_MIGRATION_COLUMNS.items()
            if col_name not in existing_columns
        ]
        if not missing:
            return

        with self.engine.begin() as conn:
            for col_name, col_ddl in missing:
                conn.execute(
                    text(
                        f"ALTER TABLE {JobRecord.__tablename__} "
                        f"ADD COLUMN {col_name} {col_ddl}"
                    )
                )

    def save_jobs(self, jobs: Iterable[JobPosting]) -> int:
        """Persist job postings while skipping duplicates based on job URL."""
        rows_by_url: dict[str, dict[str, Any]] = {}
        now = _utc_now_naive()

        for job in jobs:
            url_str = str(job.url)
            if url_str in rows_by_url:
                continue
            rows_by_url[url_str] = {
                "source": job.source,
                "external_id": job.external_id,
                "url": url_str,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "is_remote": bool(job.is_remote),
                "description": job.description,
                "tags": list(job.tags),
                "salary_min": job.salary_min,
                "salary_max": job.salary_max,
                "salary_currency": job.salary_currency,
                "published_at": _normalize_datetime(job.published_at),
                "created_at": now,
                "status": "new",
            }

        if not rows_by_url:
            return 0

        stmt = (
            sqlite_insert(JobRecord)
            .values(list(rows_by_url.values()))
            .on_conflict_do_nothing(index_elements=["url"])
        )

        with self._session_factory() as session:
            result = session.execute(stmt)
            session.commit()
            return int(result.rowcount or 0)

    def get_all_jobs(self, source: str | None = None) -> list[JobPosting]:
        """Return persisted job postings ordered by publication date descending."""
        stmt = select(JobRecord)
        if source is not None:
            stmt = stmt.where(JobRecord.source == source.strip().lower())
        stmt = stmt.order_by(
            JobRecord.published_at.desc().nullslast(),
            JobRecord.id.desc(),
        )
        with self._session_factory() as session:
            records = session.scalars(stmt).all()
            return [record.to_job_posting() for record in records]

    def get_jobs_for_scoring(self, *, rescore: bool = False) -> list[tuple[int, JobPosting]]:
        """Load (id, JobPosting) pairs that need scoring (or all rows if rescore=True)."""
        stmt = select(JobRecord)
        if not rescore:
            stmt = stmt.where(JobRecord.scored_at.is_(None))
        stmt = stmt.order_by(
            JobRecord.published_at.desc().nullslast(),
            JobRecord.id.desc(),
        )
        with self._session_factory() as session:
            records = session.scalars(stmt).all()
            return [(record.id, record.to_job_posting()) for record in records]

    def update_job_scores(self, updates: Sequence[dict[str, Any]]) -> int:
        """Persist a batch of scoring updates in a single SQLite transaction."""
        if not updates:
            return 0

        updated_count = 0
        with self._session_factory() as session:
            for item in updates:
                record = session.get(JobRecord, item["job_id"])
                if record is None:
                    continue
                record.rule_score = item["rule_score"]
                record.llm_score = item["llm_score"]
                record.final_score = item["final_score"]
                record.matched_skills = item["matched_skills"]
                record.llm_summary = item["llm_summary"]
                record.llm_pros = item["llm_pros"]
                record.llm_cons = item["llm_cons"]
                record.workation_friendly = item["workation_friendly"]
                record.disqualified = bool(item["disqualified"])
                record.disqualification_reason = item["disqualification_reason"]
                record.scored_at = _normalize_datetime(item.get("scored_at")) or _utc_now_naive()
                updated_count += 1
            session.commit()
        return updated_count

    def update_job_score(
        self,
        job_id: int,
        *,
        rule_score: float,
        final_score: float,
        matched_skills: dict[str, list[str]],
        disqualified: bool,
        disqualification_reason: str | None = None,
        llm_score: float | None = None,
        llm_summary: str | None = None,
        llm_pros: list[str] | None = None,
        llm_cons: list[str] | None = None,
        workation_friendly: bool | None = None,
        scored_at: datetime | None = None,
    ) -> bool:
        """Persist scoring fields for a single job row."""
        count = self.update_job_scores(
            [
                {
                    "job_id": job_id,
                    "rule_score": rule_score,
                    "llm_score": llm_score,
                    "final_score": final_score,
                    "matched_skills": matched_skills,
                    "llm_summary": llm_summary,
                    "llm_pros": llm_pros,
                    "llm_cons": llm_cons,
                    "workation_friendly": workation_friendly,
                    "disqualified": disqualified,
                    "disqualification_reason": disqualification_reason,
                    "scored_at": scored_at,
                }
            ]
        )
        return count == 1

    def update_job_status(self, job_id: int, status: str) -> bool:
        """Update workflow status ('new', 'saved', 'applied', 'rejected') for a job."""
        normalized = status.strip().lower()
        if normalized not in VALID_JOB_STATUSES:
            valid = ", ".join(VALID_JOB_STATUSES)
            raise ValueError(f"Invalid job status '{status}'. Allowed: {valid}")

        with self._session_factory() as session:
            record = session.get(JobRecord, job_id)
            if record is None:
                return False
            record.status = normalized
            session.commit()
            return True

    def get_top_jobs(
        self,
        *,
        limit: int = 10,
        include_disqualified: bool = False,
        min_score: float | None = None,
    ) -> list[ScoredJob]:
        """Return the highest-ranked scored jobs ordered by final_score descending."""
        stmt = select(JobRecord).where(JobRecord.scored_at.is_not(None))
        if not include_disqualified:
            stmt = stmt.where(
                (JobRecord.disqualified.is_(False)) | (JobRecord.disqualified.is_(None))
            )
        if min_score is not None:
            stmt = stmt.where(JobRecord.final_score >= min_score)

        stmt = (
            stmt.order_by(
                JobRecord.final_score.desc().nullslast(),
                JobRecord.rule_score.desc().nullslast(),
                JobRecord.published_at.desc().nullslast(),
                JobRecord.id.desc(),
            )
            .limit(max(1, limit))
        )
        with self._session_factory() as session:
            records = session.scalars(stmt).all()
            return [record.to_scored_job() for record in records]

    def get_scored_jobs(self, *, include_disqualified: bool = True) -> list[ScoredJob]:
        """Return all persisted jobs as ScoredJob objects ordered by score descending."""
        stmt = select(JobRecord)
        if not include_disqualified:
            stmt = stmt.where(
                (JobRecord.disqualified.is_(False)) | (JobRecord.disqualified.is_(None))
            )
        stmt = stmt.order_by(
            JobRecord.final_score.desc().nullslast(),
            JobRecord.rule_score.desc().nullslast(),
            JobRecord.published_at.desc().nullslast(),
            JobRecord.id.desc(),
        )
        with self._session_factory() as session:
            records = session.scalars(stmt).all()
            return [record.to_scored_job() for record in records]

    def get_last_updated(self) -> datetime | None:
        """Return the latest scrape or scoring timestamp stored in the database."""
        stmt = select(func.max(JobRecord.created_at), func.max(JobRecord.scored_at))
        with self._session_factory() as session:
            row = session.execute(stmt).first()
            if not row:
                return None
            timestamps = [ts for ts in (row[0], row[1]) if ts is not None]
            return max(timestamps) if timestamps else None

    def count_jobs(self) -> int:
        """Return the total number of stored jobs."""
        stmt = select(func.count()).select_from(JobRecord)
        with self._session_factory() as session:
            return int(session.scalar(stmt) or 0)

    def count_jobs_by_source(self) -> dict[str, int]:
        """Return a mapping of source identifier -> stored job count."""
        stmt = (
            select(JobRecord.source, func.count())
            .group_by(JobRecord.source)
            .order_by(JobRecord.source)
        )
        with self._session_factory() as session:
            return {str(source): int(count) for source, count in session.execute(stmt).all()}

    def close(self) -> None:
        """Dispose of the underlying SQLAlchemy engine."""
        self.engine.dispose()

    def __enter__(self) -> JobDatabase:
        self.init_db()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
