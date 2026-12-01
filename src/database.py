"""SQLite persistence layer using SQLAlchemy with URL-based deduplication."""

from __future__ import annotations

from collections.abc import Iterable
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

from src.models import JobPosting

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "jobs.db"

_LEGACY_MIGRATION_COLUMNS: dict[str, str] = {
    "external_id": "VARCHAR(256)",
    "is_remote": "BOOLEAN NOT NULL DEFAULT 1",
    "salary_min": "FLOAT",
    "salary_max": "FLOAT",
    "salary_currency": "VARCHAR(16)",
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
    """ORM representation of a persisted multi-source job posting."""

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

    # Backwards-compatible alias
    to_job_listing = to_job_posting


class JobDatabase:
    """Manages SQLite storage and URL-deduplicated persistence of scraped jobs."""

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
        """Ensure older SQLite databases receive newly added JobPosting columns."""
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
                    text(f"ALTER TABLE {JobRecord.__tablename__} ADD COLUMN {col_name} {col_ddl}")
                )

    def save_jobs(self, jobs: Iterable[JobPosting]) -> int:
        """Persist job postings while skipping duplicates based on job URL.

        Args:
            jobs: Iterable of validated ``JobPosting`` objects.

        Returns:
            Number of newly inserted jobs.
        """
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
