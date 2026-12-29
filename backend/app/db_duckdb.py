"""DuckDB analytical database helper for Parquet-backed queries and aggregations."""
from __future__ import annotations

from contextlib import contextmanager
import time
from typing import Any, Generator
import duckdb

from app.config import settings


@contextmanager
def get_duckdb(read_only: bool = False) -> Generator[duckdb.DuckDBPyConnection, None, None]:
    """Open a DuckDB connection to the persistent analytical database with retry on Windows lock contention."""
    settings.analytics_dir.mkdir(parents=True, exist_ok=True)
    conn = None
    last_err: Exception | None = None
    for attempt in range(8):
        try:
            conn = duckdb.connect(str(settings.duckdb_path), read_only=read_only)
            break
        except duckdb.IOException as exc:
            last_err = exc
            time.sleep(0.2 * (attempt + 1))
    if conn is None:
        raise last_err  # type: ignore[misc]
    try:
        yield conn
    finally:
        conn.close()


def query_dicts(sql: str, params: list[Any] | None = None, read_only: bool = True) -> list[dict[str, Any]]:
    """Execute an analytical SQL query and return list of dicts."""
    if not settings.duckdb_path.exists():
        return []
    with get_duckdb(read_only=read_only) as conn:
        rel = conn.execute(sql, params or [])
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, row)) for row in rel.fetchall()]
