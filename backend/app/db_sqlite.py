"""SQLite database engine, WAL/FK pragmas, session management, and hot backup utilities."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA busy_timeout=5000;")
    cursor.execute("PRAGMA cache_size=-16000;")
    cursor.close()


settings.data_root.mkdir(parents=True, exist_ok=True)
engine = create_engine(
    settings.sqlite_url,
    connect_args={"check_same_thread": False},
    future=True,
)
event.listen(engine, "connect", _configure_sqlite_connection)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_sqlite_db() -> None:
    """Create tables if they do not exist (Alembic manages schema migrations)."""
    import app.models  # noqa: F401
    Base.metadata.create_all(bind=engine)


def backup_sqlite_database() -> Path:
    """Create a transactionally consistent online backup using SQLite VACUUM INTO."""
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = settings.backups_dir / f"lankaweather_{ts}.db"
    conn = sqlite3.connect(str(settings.sqlite_path))
    try:
        conn.execute(f"VACUUM INTO '{backup_path.as_posix()}'")
    finally:
        conn.close()
    return backup_path
