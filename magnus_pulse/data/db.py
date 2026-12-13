"""Database connections.

Two kinds of connection:

* a normal (read-write) engine, used by the seed script, the importer and
  the forms on the Data page;
* a read-only engine, used to run SQL that the LLM writes. Even if a bad
  query slipped past the SQL guard (Step 2), the database itself would
  refuse to change anything. That is "defence in depth": two independent
  locks instead of one.

An "engine" is SQLAlchemy's object that knows how to open connections to
one database. We create each engine once and reuse it (`lru_cache`).

Also here: `run_select()` (runs a query with a time limit) and
`log_question()` (writes to the audit_log table).
"""

from __future__ import annotations

import time
from functools import lru_cache
from pathlib import Path

import pandas as pd
from sqlalchemy import Engine, create_engine, event, func, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from magnus_pulse.config import QUERY_TIMEOUT_SECONDS, get_database_url
from magnus_pulse.data.models import AuditLog, Base


def get_engine(url: str | None = None, read_only: bool = False) -> Engine:
    """Return a (cached) engine for `url`, or for the configured database if None."""
    return _build_engine(url or get_database_url(), read_only)


# No size limit: the app only ever uses 2 engines (read-write and read-only).
# A limit would silently drop engines without closing their connections.
@lru_cache(maxsize=None)
def _build_engine(url: str, read_only: bool) -> Engine:
    parsed = make_url(url)

    if parsed.get_backend_name() == "sqlite":
        return _sqlite_engine(parsed.database, read_only)

    if parsed.get_backend_name() == "postgresql":
        # PostgreSQL: ask the server to make every transaction read-only.
        connect_args = {"options": "-c default_transaction_read_only=on"} if read_only else {}
        return create_engine(url, connect_args=connect_args)

    raise ValueError(f"Unsupported database: {parsed.get_backend_name()}")


def _sqlite_engine(db_path: str | None, read_only: bool) -> Engine:
    if not db_path or db_path == ":memory:":
        raise ValueError("Please use a SQLite *file* path, not an in-memory database.")

    path = Path(db_path).resolve()

    if read_only:
        if not path.exists():
            raise FileNotFoundError(
                f"Database not found at {path}. "
                "Create it first with: python -m magnus_pulse.data.seed_synthetic"
            )
        # `mode=ro` opens the file read-only at the operating-system level.
        engine = create_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(f"sqlite:///{path.as_posix()}")

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):  # runs for every new connection
        cursor = dbapi_connection.cursor()
        # SQLite ignores foreign keys unless you switch them on per connection.
        cursor.execute("PRAGMA foreign_keys = ON")
        if read_only:
            # Second lock: SQLite itself refuses INSERT/UPDATE/DELETE/DROP.
            cursor.execute("PRAGMA query_only = ON")
        cursor.close()

    return engine


class QueryTimeout(Exception):
    """Raised when a query runs longer than the allowed time."""


def run_select(sql: str, engine: Engine, timeout_s: float = QUERY_TIMEOUT_SECONDS) -> pd.DataFrame:
    """Run a (guard-checked) SELECT and return the rows as a DataFrame.

    Stops the query if it runs longer than `timeout_s`, so one heavy
    question can't freeze the app for everyone.
    """
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            # SQLite calls this function every few thousand steps of work;
            # returning 1 tells it to stop ("interrupt") the query.
            deadline = time.monotonic() + timeout_s
            raw = conn.connection.driver_connection
            raw.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
            try:
                return _fetch_dataframe(conn, sql)
            except OperationalError as e:
                if "interrupted" in str(e).lower():
                    raise QueryTimeout(f"The query took longer than {timeout_s:g} seconds.") from e
                raise
            finally:
                raw.set_progress_handler(None, 0)

        if engine.dialect.name == "postgresql":
            conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}"))
        return _fetch_dataframe(conn, sql)


def _fetch_dataframe(conn, sql: str) -> pd.DataFrame:
    result = conn.execute(text(sql))
    return pd.DataFrame(result.fetchall(), columns=list(result.keys()))


def log_question(
    engine: Engine,
    question: str,
    status: str,
    generated_sql: str | None = None,
    error_message: str | None = None,
    row_count: int | None = None,
    duration_ms: int | None = None,
    session_id: str | None = None,
) -> None:
    """Write one row to audit_log (uses the normal read-write engine)."""
    with engine.begin() as conn:
        conn.execute(
            insert(AuditLog).values(
                question=question,
                status=status,
                generated_sql=generated_sql,
                error_message=error_message,
                row_count=row_count,
                duration_ms=duration_ms,
                session_id=session_id,
            )
        )


def init_db(engine: Engine) -> None:
    """Create all tables that don't exist yet (safe to run many times)."""
    Base.metadata.create_all(engine)


def reset_db(engine: Engine) -> None:
    """Delete all tables and create them again, empty."""
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def table_row_counts(engine: Engine) -> dict[str, int]:
    """Return {table_name: number_of_rows} for every table. Handy for quick checks."""
    counts: dict[str, int] = {}
    with engine.connect() as conn:
        for name, table in Base.metadata.tables.items():
            counts[name] = conn.execute(select(func.count()).select_from(table)).scalar_one()
    return counts
