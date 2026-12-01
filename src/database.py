"""SQLite persistence layer using SQLAlchemy with URL-based deduplication."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, Integer, JSON, String, Text, create_engine, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from src.models import JobListing

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "jobs.db"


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
    """ORM representation of a stored job listing."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(2048), unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    company: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="remotive")
    location: Mapped[str | None] = mapped_column(String(256), nullable=True)
    salary: Mapped[str | None] = mapped_column(String(256), nullable=True)
    category: Mapped[str | None] = mapped_column(String(128), nullable=True)
    job_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=_utc_now_naive,
    )

    def to_job_listing(self) -> JobListing:
        """Convert this ORM row back into a Pydantic JobListing."""
        return JobListing(
            title=self.title,
            company=self.company,
            url=self.url,
            description=self.description,
            tags=list(self.tags or []),
            published_at=self.published_at,
            source=self.source,
            location=self.location,
            salary=self.salary,
            category=self.category,
            job_type=self.job_type,
        )


class JobDatabase:
    """Manages SQLite storage and deduplicated persistence of scraped jobs."""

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
        """Create all database tables if they do not exist yet."""
        Base.metadata.create_all(self.engine)

    def save_jobs(self, jobs: Iterable[JobListing]) -> int:
        """Persist job listings while skipping duplicates based on job URL.

        Args:
            jobs: Iterable of validated ``JobListing`` objects.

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
                "url": url_str,
                "title": job.title,
                "company": job.company,
                "description": job.description,
                "tags": list(job.tags),
                "published_at": _normalize_datetime(job.published_at),
                "source": job.source,
                "location": job.location,
                "salary": job.salary,
                "category": job.category,
                "job_type": job.job_type,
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

    def get_all_jobs(self) -> list[JobListing]:
        """Return all persisted job listings ordered by publication date descending."""
        stmt = select(JobRecord).order_by(
            JobRecord.published_at.desc().nullslast(),
            JobRecord.id.desc(),
        )
        with self._session_factory() as session:
            records = session.scalars(stmt).all()
            return [record.to_job_listing() for record in records]

    def count_jobs(self) -> int:
        """Return the total number of stored jobs."""
        stmt = select(func.count()).select_from(JobRecord)
        with self._session_factory() as session:
            return int(session.scalar(stmt) or 0)

    def close(self) -> None:
        """Dispose of the underlying SQLAlchemy engine."""
        self.engine.dispose()

    def __enter__(self) -> JobDatabase:
        self.init_db()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
