"""Idempotent, versioned SQLite migration runner for SkillMirror.

Tracks applied versions in `schema_migrations` AND updates `PRAGMA user_version`.
Always creates a verified backup before executing pending migrations against a real DB.
"""

import logging
from pathlib import Path
import sqlite3

from migrations import m001_harden_schema_and_archive_orphans

logger = logging.getLogger(__name__)

MIGRATIONS = [
    m001_harden_schema_and_archive_orphans,
]


def ensure_migrations_table(conn: sqlite3.Connection):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.commit()


def applied_versions(conn: sqlite3.Connection) -> set[int]:
    ensure_migrations_table(conn)
    return {
        row[0]
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }


def run_pending_migrations(db_path: str, *, auto_backup: bool = True) -> list[str]:
    """Apply all pending versioned migrations in order; returns list of applied names."""
    path = Path(db_path).resolve()
    conn = sqlite3.connect(str(path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000;")
    applied_now: list[str] = []

    try:
        done = applied_versions(conn)
        pending = [m for m in MIGRATIONS if m.VERSION not in done]
        if not pending:
            # Ensure WAL mode is active on steady-state startups.
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
            except sqlite3.Error:
                pass
            return []

        conn.close()
        conn = None

        if auto_backup:
            from scripts.backup_db import create_backup

            bpath = create_backup(path, label="auto_pre_migrate")
            logger.info("Created verified pre-migration backup: %s", bpath.name)

        # Re-open cleanly for migration execution (manual transaction control).
        conn = sqlite3.connect(str(path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000;")

        for mod in pending:
            logger.info("Applying migration %03d: %s", mod.VERSION, mod.NAME)
            mod.upgrade(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                (mod.VERSION, mod.NAME),
            )
            conn.execute(f"PRAGMA user_version = {int(mod.VERSION)};")
            applied_now.append(f"{mod.VERSION:03d}_{mod.NAME}")

        # Verify database integrity and foreign keys right after migrating.
        conn.execute("PRAGMA foreign_keys = ON;")
        ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ic != "ok":
            raise RuntimeError(f"Post-migration integrity_check failed: {ic}")
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"Post-migration foreign_key_check failed: {[dict(r) for r in fk_errors[:10]]}")
        conn.execute("PRAGMA journal_mode = WAL;")
        return applied_now
    finally:
        if conn is not None:
            conn.close()
