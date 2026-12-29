"""SQLAlchemy engine and session management.

Supports PostgreSQL (recommended for Docker Compose and AWS EKS) and SQLite
(convenient for zero-setup unit tests).
"""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


def _build_engine(database_url: str | None = None):
    settings = get_settings()
    url = database_url or settings.database_url
    connect_args = {}
    engine_kwargs = {"pool_pre_ping": True}

    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        engine_kwargs.pop("pool_pre_ping", None)

    return create_engine(url, connect_args=connect_args, **engine_kwargs)


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def reconfigure_engine(database_url: str) -> None:
    """Rebind engine and SessionLocal (used by isolated API integration tests)."""
    global engine
    engine.dispose()
    engine = _build_engine(database_url)
    SessionLocal.configure(bind=engine)


def init_db() -> None:
    """Apply Alembic migrations to head (single source of schema truth)."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    app_dir = Path(__file__).resolve().parent.parent  # backend/app (or /app/app)
    ini_path = app_dir.parent / "alembic.ini"
    migrations_dir = app_dir.parent.parent / "database" / "migrations"
    if not migrations_dir.exists():
        migrations_dir = Path("/database/migrations")

    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("script_location", str(migrations_dir))
    alembic_cfg.set_main_option("sqlalchemy.url", get_settings().database_url)
    command.upgrade(alembic_cfg, "head")


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
