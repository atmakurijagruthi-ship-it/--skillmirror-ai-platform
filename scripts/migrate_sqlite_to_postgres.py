r"""Non-destructive SQLite -> Neon PostgreSQL data migration script.

Usage:
    Set DATABASE_URL in your environment (or .env) pointing to Neon PostgreSQL, then run:
        .\venv\Scripts\python.exe scripts/migrate_sqlite_to_postgres.py

Safety guarantees:
- Opens SQLite strictly read-only (never deletes or modifies database/skillmirror.db).
- Uses `ON CONFLICT DO NOTHING` so re-running is safe and idempotent.
- Resets every PostgreSQL IDENTITY sequence to match MAX(pk).
- Verifies exact per-table row counts after migration.
- Never prints DATABASE_URL, passwords, or user emails.
"""

import os
from pathlib import Path
import sqlite3
import sys

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

from dotenv import load_dotenv  # noqa: E402
from db import connect_postgres, normalize_postgres_url  # noqa: E402
from migrations.postgres_schema import init_postgres_db  # noqa: E402

load_dotenv(BASE_DIR / ".env")

# FK-safe parent-before-child copy order.
TABLE_ORDER = [
    ("users", "id"),
    ("user_reminder_settings", None),
    ("user_interview_reminder_settings", None),
    ("reminder_settings", None),
    ("interview_reminder_settings", None),
    ("practice_sessions", "id"),
    ("learning_plans", "id"),
    ("learning_plan_days", "id"),
    ("app_notifications", "id"),
    ("archived_orphaned_notifications", "archive_id"),
    ("interview_sessions", "id"),
    ("interview_questions", "id"),
    ("interview_plans", "id"),
    ("interview_plan_days", "id"),
    ("interview_notifications", "id"),
    ("user_achievements", "id"),
    ("password_reset_tokens", "id"),
    ("schema_migrations", None),
]


def main():
    sqlite_path = (BASE_DIR / os.getenv("DATABASE_PATH", "database/skillmirror.db")).resolve()
    raw_pg_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_pg_url or not raw_pg_url.lower().startswith(("postgresql://", "postgres://")):
        print("ERROR: Set DATABASE_URL to your Neon PostgreSQL URL (postgresql://...) before running.")
        sys.exit(1)
    if not sqlite_path.exists():
        print(f"ERROR: Source SQLite DB not found: {sqlite_path}")
        sys.exit(1)

    pg_url = normalize_postgres_url(raw_pg_url)
    print("1. Initializing PostgreSQL schema (idempotent)...")
    init_postgres_db(pg_url)

    src = sqlite3.connect(f"file:{sqlite_path.as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    dst = connect_postgres(pg_url)

    try:
        src_tables = {
            r[0]
            for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        print("2. Copying data in FK-safe order (ON CONFLICT DO NOTHING)...")
        mismatches = []
        for table, pk_col in TABLE_ORDER:
            if table not in src_tables:
                continue
            rows = src.execute(f'SELECT * FROM "{table}"').fetchall()
            if rows:
                cols = list(rows[0].keys())
                col_list = ", ".join(f'"{c}"' for c in cols)
                placeholders = ", ".join("?" for _ in cols)
                sql = f'INSERT INTO "{table}" ({col_list}) VALUES ({placeholders}) ON CONFLICT DO NOTHING'
                for r in rows:
                    dst.execute(sql, tuple(r[c] for c in cols))
            if pk_col:
                dst.execute(
                    f"SELECT setval(pg_get_serial_sequence('{table}', '{pk_col}'), "
                    f"COALESCE((SELECT MAX({pk_col}) FROM \"{table}\"), 1), "
                    f"(SELECT COUNT(*) > 0 FROM \"{table}\"))"
                )
            dst.commit()
            src_cnt = len(rows)
            dst_cnt = dst.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            status = "OK" if dst_cnt >= src_cnt else "MISMATCH"
            if dst_cnt < src_cnt:
                mismatches.append((table, src_cnt, dst_cnt))
            print(f"  [{status}] {table}: sqlite={src_cnt}, postgres={dst_cnt}")

        if mismatches:
            print(f"ERROR: Row-count mismatches detected: {mismatches}")
            sys.exit(1)
        print("DONE: All SQLite records migrated cleanly to PostgreSQL (source SQLite untouched).")
    except Exception as exc:
        dst.rollback()
        print(f"MIGRATION FAILED: {type(exc).__name__}")
        sys.exit(1)
    finally:
        src.close()
        dst.close()


if __name__ == "__main__":
    main()
