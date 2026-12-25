"""Centralized database connection, WAL configuration, and error handling for SkillMirror.

Supports local SQLite (default) and prepares configuration via `DATABASE_URL`
for future PostgreSQL migration without replacing SQLite yet.
"""

from contextlib import contextmanager
import logging
import os
from pathlib import Path
import sqlite3
from urllib.parse import unquote, urlparse

from flask import current_app, g

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_BUSY_TIMEOUT_MS = 5000


class DatabaseConfigError(RuntimeError):
    """Raised when DATABASE_URL is invalid or uses an unsupported backend."""


def resolve_database_settings(base_dir: Path, env_database_url: str = "", env_database_path: str = "database/skillmirror.db"):
    """Parse DATABASE_URL (if set) or fall back to DATABASE_PATH (SQLite).

    Returns a dict:
        {
            "backend": "sqlite" | "postgresql",
            "database_url": str,
            "sqlite_path": str | None,
        }
    """
    raw_url = (env_database_url or "").strip()
    if not raw_url:
        rel_path = (env_database_path or "database/skillmirror.db").strip()
        abs_path = str((base_dir / rel_path).resolve())
        return {
            "backend": "sqlite",
            "database_url": f"sqlite:///{abs_path.replace(os.sep, '/')}",
            "sqlite_path": abs_path,
        }

    parsed = urlparse(raw_url)
    scheme = (parsed.scheme or "").lower()

    if scheme == "sqlite":
        if raw_url.startswith("sqlite:////"):
            # Absolute POSIX path: sqlite:////abs/path.db
            path_part = unquote(raw_url[len("sqlite:///"):])
            abs_path = str(Path(path_part).resolve())
        elif raw_url.startswith("sqlite:///"):
            # Relative path or Windows drive path: sqlite:///database/skillmirror.db or sqlite:///C:/...
            path_part = unquote(raw_url[len("sqlite:///"):])
            candidate = Path(path_part)
            abs_path = str(candidate.resolve() if candidate.is_absolute() else (base_dir / candidate).resolve())
        else:
            raise DatabaseConfigError(
                "Invalid sqlite DATABASE_URL format. Use sqlite:///database/skillmirror.db."
            )
        return {
            "backend": "sqlite",
            "database_url": raw_url,
            "sqlite_path": abs_path,
        }

    if scheme in ("postgresql", "postgres"):
        return {
            "backend": "postgresql",
            "database_url": raw_url,
            "sqlite_path": None,
        }

    raise DatabaseConfigError(
        f"Unsupported DATABASE_URL scheme '{scheme}'. Expected 'sqlite' or 'postgresql'."
    )


def connect_sqlite(db_path: str, *, enable_fk: bool = True, enable_wal: bool = True, readonly: bool = False) -> sqlite3.Connection:
    """Open a configured SQLite connection with consistent timeout, busy_timeout, FK, and WAL."""
    if readonly:
        uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=DEFAULT_TIMEOUT_SECONDS)
    else:
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=DEFAULT_TIMEOUT_SECONDS)

    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {DEFAULT_BUSY_TIMEOUT_MS};")
    if enable_fk:
        conn.execute("PRAGMA foreign_keys = ON;")
    if enable_wal and not readonly:
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.Error as exc:
            logger.warning("Could not enable WAL mode on %s: %s", os.path.basename(db_path), exc)
    return conn


def get_db() -> sqlite3.Connection:
    """Return the single request-scoped database connection stored on `flask.g`."""
    if "db" not in g:
        backend = current_app.config.get("DATABASE_BACKEND", "sqlite")
        if backend != "sqlite":
            raise DatabaseConfigError(
                f"Runtime backend '{backend}' is prepared for migration, "
                "but SQLite remains active. Run scripts/pg_migrate_export.py when ready to cut over."
            )
        db_path = current_app.config["DATABASE_PATH"]
        g.db = connect_sqlite(db_path, enable_fk=True, enable_wal=True)
    return g.db


def close_db(exception=None):
    """Safely roll back on unhandled exception and close the request-scoped DB connection."""
    db = g.pop("db", None)
    if db is not None:
        if exception is not None:
            try:
                db.rollback()
            except sqlite3.Error as exc:
                logger.error("Database rollback failed during teardown: %s", exc)
        try:
            db.close()
        except sqlite3.Error as exc:
            logger.error("Database close failed during teardown: %s", exc)


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Execute a block atomically, committing on success and rolling back on error."""
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error as rb_exc:
            logger.error("Rollback failed after database error: %s", rb_exc)
        raise
