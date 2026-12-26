"""Centralized dual-backend database adapter for SkillMirror (SQLite + Neon PostgreSQL).

- Uses SQLite by default for local development (`DATABASE_PATH` or `sqlite:///...`).
- Switches seamlessly to PostgreSQL (including Neon Serverless `-pooler` endpoints)
  whenever `DATABASE_URL` uses `postgresql://` or `postgres://`.
- Never logs connection URLs, database passwords, or credentials.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

from flask import current_app, g

try:
    import psycopg
    from psycopg.rows import dict_row
    DB_ERRORS = (sqlite3.Error, psycopg.Error)
except ImportError:  # Allows running SQLite-only if psycopg isn't installed.
    psycopg = None
    dict_row = None
    DB_ERRORS = (sqlite3.Error,)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_BUSY_TIMEOUT_MS = 5000

_INSERT_OR_IGNORE_RE = re.compile(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_RETURNING_RE = re.compile(r"\bRETURNING\b", re.IGNORECASE)


class DatabaseConfigError(RuntimeError):
    """Raised when DATABASE_URL is invalid or a required driver is missing."""


def normalize_postgres_url(raw_url: str) -> str:
    """Normalize PostgreSQL URLs for Neon compatibility (`postgresql://`, `sslmode=require`)."""
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))

    # Neon and most managed cloud PostgreSQL providers require TLS.
    if host not in ("localhost", "127.0.0.1", "::1") and "sslmode" not in query_items:
        query_items["sslmode"] = "require"

    # Keep connections snappy without hanging WSGI workers.
    query_items.setdefault("connect_timeout", str(int(DEFAULT_TIMEOUT_SECONDS)))

    new_query = urlencode(query_items)
    return urlunparse(parsed._replace(query=new_query))


def translate_sqlite_sql_to_postgres(sql: str) -> str:
    """Translate SkillMirror SQLite SQL syntax cleanly for psycopg3 execution.

    - Rewrites `INSERT OR IGNORE INTO ...` -> `INSERT INTO ... ON CONFLICT DO NOTHING`.
    - Escapes literal `%` outside placeholders to `%%`.
    - Replaces `?` parameter placeholders with `%s` (ignoring single-quoted string literals).
    """
    is_insert_or_ignore = bool(_INSERT_OR_IGNORE_RE.match(sql))
    if is_insert_or_ignore:
        sql = _INSERT_OR_IGNORE_RE.sub("INSERT INTO", sql, count=1)

    out = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            # Handle doubled single quotes '' inside string literals.
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "%":
            out.append("%%")
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1

    translated = "".join(out)
    if is_insert_or_ignore and not re.search(r"\bON\s+CONFLICT\b", translated, re.IGNORECASE):
        stripped = translated.rstrip()
        if stripped.endswith(";"):
            translated = stripped[:-1].rstrip() + " ON CONFLICT DO NOTHING;"
        else:
            translated = stripped + " ON CONFLICT DO NOTHING"
    return translated


def _normalize_row_value(val):
    """Format PostgreSQL datetime values to SQLite-compatible UTC strings."""
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            val = val.astimezone(timezone.utc)
        return val.strftime("%Y-%m-%d %H:%M:%S")
    return val


class CompatRow(dict):
    """Row object matching `sqlite3.Row`: supports `row['col']`, `row[0]`, `dict(row)`, and `.keys()`."""

    def __init__(self, mapping):
        normalized = {k: _normalize_row_value(v) for k, v in mapping.items()}
        super().__init__(normalized)
        self._values = list(normalized.values())

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class PostgresCursorWrapper:
    """Thin cursor wrapper returning `CompatRow` instances compatible with `sqlite3.Row`."""

    def __init__(self, cursor):
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def fetchone(self):
        row = self._cursor.fetchone()
        return CompatRow(row) if isinstance(row, dict) else row

    def fetchall(self):
        return [CompatRow(r) if isinstance(r, dict) else r for r in self._cursor.fetchall()]

    def fetchmany(self, size=None):
        rows = self._cursor.fetchmany(size) if size is not None else self._cursor.fetchmany()
        return [CompatRow(r) if isinstance(r, dict) else r for r in rows]

    def __iter__(self):
        for row in self._cursor:
            yield CompatRow(row) if isinstance(row, dict) else row


class PostgresConnectionWrapper:
    """DB connection wrapper giving psycopg3 a clean SQLite-compatible call interface."""

    backend = "postgresql"

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql: str, params=()):
        pg_sql = translate_sqlite_sql_to_postgres(sql)
        cur = self._conn.cursor()
        if params:
            cur.execute(pg_sql, tuple(params))
        else:
            cur.execute(pg_sql)
        return PostgresCursorWrapper(cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def is_postgres(conn) -> bool:
    return getattr(conn, "backend", "sqlite") == "postgresql"


def insert_returning_id(db, sql: str, params=(), id_col: str = "id") -> int:
    """Execute an INSERT and return the new primary key portably across SQLite and PostgreSQL."""
    if is_postgres(db):
        cleaned = sql.rstrip()
        has_semi = cleaned.endswith(";")
        if has_semi:
            cleaned = cleaned[:-1].rstrip()
        if not _RETURNING_RE.search(cleaned):
            cleaned = f"{cleaned} RETURNING {id_col}"
        if has_semi:
            cleaned = f"{cleaned};"
        cur = db.execute(cleaned, params)
        row = cur.fetchone()
        if row is None:
            raise RuntimeError(f"INSERT RETURNING {id_col} returned no row.")
        return int(row[id_col])
    cur = db.execute(sql, params)
    return int(cur.lastrowid)


def resolve_database_settings(base_dir: Path, env_database_url: str = "", env_database_path: str = "database/skillmirror.db"):
    """Parse DATABASE_URL (if set) or fall back to DATABASE_PATH (SQLite)."""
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
            path_part = unquote(raw_url[len("sqlite:///"):])
            abs_path = str(Path(path_part).resolve())
        elif raw_url.startswith("sqlite:///"):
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
            "database_url": normalize_postgres_url(raw_url),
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


def connect_postgres(database_url: str, *, autocommit: bool = False) -> PostgresConnectionWrapper:
    """Open a Neon-compatible PostgreSQL connection via psycopg3 (`prepare_threshold=None`)."""
    if psycopg is None:
        raise DatabaseConfigError(
            "PostgreSQL driver missing. Install with: pip install 'psycopg[binary]>=3.2.0'"
        )
    norm_url = normalize_postgres_url(database_url)
    # `prepare_threshold=None` prevents prepared-statement errors on Neon PgBouncer poolers.
    raw_conn = psycopg.connect(
        norm_url,
        row_factory=dict_row,
        prepare_threshold=None,
        autocommit=autocommit,
    )
    return PostgresConnectionWrapper(raw_conn)


def get_db():
    """Return the single request-scoped database connection stored on `flask.g`."""
    if "db" not in g:
        backend = current_app.config.get("DATABASE_BACKEND", "sqlite")
        if backend == "postgresql":
            g.db = connect_postgres(current_app.config["DATABASE_URL"])
        else:
            g.db = connect_sqlite(current_app.config["DATABASE_PATH"], enable_fk=True, enable_wal=True)
    return g.db


def close_db(exception=None):
    """Safely roll back on unhandled exception and close the request-scoped DB connection."""
    db = g.pop("db", None)
    if db is not None:
        if exception is not None:
            try:
                db.rollback()
            except DB_ERRORS as exc:
                logger.error("Database rollback failed during teardown: %s", type(exc).__name__)
        try:
            db.close()
        except DB_ERRORS as exc:
            logger.error("Database close failed during teardown: %s", type(exc).__name__)


@contextmanager
def transaction(conn):
    """Execute a block atomically, committing on success and rolling back on error."""
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except DB_ERRORS as rb_exc:
            logger.error("Rollback failed after database error: %s", type(rb_exc).__name__)
        raise
