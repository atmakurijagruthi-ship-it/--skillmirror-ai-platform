"""Migration 001: Archive orphaned app_notifications & harden 6+1 tables with FKs, UNIQUE, CHECK.

Safeguards:
- Runs inside an explicit atomic transaction with `PRAGMA foreign_keys = OFF` during rebuild
  so child tables (`learning_plan_days`, `interview_plan_days`, `interview_questions`) are never
  cascaded/deleted.
- Archives orphaned `app_notifications` rows (`user_id` missing from `users`, e.g., `id=66, 67`)
  verbatim into `archived_orphaned_notifications` BEFORE rebuilding `app_notifications`.
- Preserves ALL legacy `user_id = NULL` records (`11` `practice_sessions`, `1` `learning_plans`,
  `3` `app_notifications`, `1` `interview_notifications`) untouched via `ON DELETE SET NULL`.
- Verifies exact row-count parity for every rebuilt table before committing.
"""

import sqlite3

VERSION = 1
NAME = "harden_schema_and_archive_orphans"


def _count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def _rebuild_table(
    conn: sqlite3.Connection,
    table: str,
    create_new_sql: str,
    columns: list[str],
    indexes_sql: list[str],
):
    tmp = f"{table}__mig001_new"
    before = _count(conn, table)
    col_list = ", ".join(f'"{c}"' for c in columns)

    conn.execute(f'DROP TABLE IF EXISTS "{tmp}";')
    conn.execute(create_new_sql.format(table=tmp))
    conn.execute(f'INSERT INTO "{tmp}" ({col_list}) SELECT {col_list} FROM "{table}";')

    copied = _count(conn, tmp)
    if copied != before:
        raise RuntimeError(f"Row-count mismatch rebuilding {table}: before={before}, copied={copied}")

    conn.execute(f'DROP TABLE "{table}";')
    conn.execute(f'ALTER TABLE "{tmp}" RENAME TO "{table}";')
    for idx_sql in indexes_sql:
        conn.execute(idx_sql)


def upgrade(conn: sqlite3.Connection):
    """Apply migration 001 safely using `isolation_level=None` manual transaction."""
    conn.execute("PRAGMA foreign_keys = OFF;")
    conn.execute("PRAGMA legacy_alter_table = ON;")  # Keep child FK references pointing at table names!

    child_counts_before = {
        "learning_plan_days": _count(conn, "learning_plan_days"),
        "interview_plan_days": _count(conn, "interview_plan_days"),
        "users": _count(conn, "users"),
    }

    conn.execute("BEGIN;")
    try:
        # 1. Create archive table (no FK on user_id so original user_id=11 is preserved verbatim).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS archived_orphaned_notifications (
                archive_id INTEGER PRIMARY KEY AUTOINCREMENT,
                original_id INTEGER NOT NULL,
                notif_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                dedupe_key TEXT,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP,
                user_id INTEGER,
                archive_reason TEXT NOT NULL,
                archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(original_id)
            );
            """
        )

        # Archive orphaned app_notifications (non-NULL user_id with no matching users.id).
        orphan_rows = conn.execute(
            """
            SELECT id, notif_type, title, message, dedupe_key, is_read, created_at, user_id
            FROM app_notifications
            WHERE user_id IS NOT NULL AND user_id NOT IN (SELECT id FROM users)
            ORDER BY id
            """
        ).fetchall()

        if orphan_rows:
            for r in orphan_rows:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO archived_orphaned_notifications
                    (original_id, notif_type, title, message, dedupe_key, is_read, created_at, user_id, archive_reason)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["id"],
                        r["notif_type"],
                        r["title"],
                        r["message"],
                        r["dedupe_key"],
                        r["is_read"],
                        r["created_at"],
                        r["user_id"],
                        f"Orphaned user_id={r['user_id']} not found in users during migration 001",
                    ),
                )
            archived_ids = [r["id"] for r in orphan_rows]
            ph = ",".join("?" for _ in archived_ids)
            verified_archived = conn.execute(
                f"SELECT COUNT(*) FROM archived_orphaned_notifications WHERE original_id IN ({ph})",
                archived_ids,
            ).fetchone()[0]
            if verified_archived != len(archived_ids):
                raise RuntimeError(
                    f"Archive verification failed: expected={len(archived_ids)}, found={verified_archived}"
                )
            # Remove archived copies from active table only after archive verification succeeds.
            conn.execute(f"DELETE FROM app_notifications WHERE id IN ({ph})", archived_ids)

        # 2. Rebuild practice_sessions (add FK user_id -> users.id ON DELETE SET NULL + CHECK)
        _rebuild_table(
            conn,
            "practice_sessions",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                skill_name TEXT NOT NULL,
                notes TEXT,
                audio_filename TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                question TEXT,
                ai_feedback_json TEXT,
                ai_model TEXT,
                evaluation_error TEXT,
                duration_seconds REAL CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
                user_id INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """,
            [
                "id", "skill_name", "notes", "audio_filename", "created_at",
                "question", "ai_feedback_json", "ai_model", "evaluation_error",
                "duration_seconds", "user_id",
            ],
            [
                "CREATE INDEX IF NOT EXISTS idx_practice_user_created ON practice_sessions(user_id, created_at);",
            ],
        )

        # 3. Rebuild learning_plans (add FK + CHECK + partial unique active plan per user)
        _rebuild_table(
            conn,
            "learning_plans",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                summary TEXT,
                focus_areas_json TEXT,
                baseline_avg_score REAL,
                ai_model TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                user_id INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """,
            [
                "id", "title", "summary", "focus_areas_json", "baseline_avg_score",
                "ai_model", "is_active", "created_at", "user_id",
            ],
            [
                "CREATE INDEX IF NOT EXISTS idx_learning_plans_user_active ON learning_plans(user_id, is_active);",
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_learning_plans_active_user ON learning_plans(user_id) WHERE is_active = 1 AND user_id IS NOT NULL;",
            ],
        )

        # 4. Rebuild app_notifications (add FK + UNIQUE(user_id, dedupe_key) + CHECK)
        _rebuild_table(
            conn,
            "app_notifications",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notif_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                dedupe_key TEXT,
                is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                user_id INTEGER,
                UNIQUE(user_id, dedupe_key),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """,
            ["id", "notif_type", "title", "message", "dedupe_key", "is_read", "created_at", "user_id"],
            [
                "CREATE INDEX IF NOT EXISTS idx_app_notifs_user_read ON app_notifications(user_id, is_read, created_at);",
            ],
        )

        # 5. Rebuild interview_sessions (add FK + CHECK status & score bounds)
        _rebuild_table(
            conn,
            "interview_sessions",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_role TEXT NOT NULL,
                company_name TEXT,
                experience_level TEXT NOT NULL,
                interview_type TEXT NOT NULL,
                difficulty TEXT NOT NULL,
                total_questions INTEGER NOT NULL DEFAULT 5 CHECK (total_questions >= 1),
                status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'completed')),
                overall_score REAL CHECK (overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 10)),
                readiness_label TEXT,
                completion_summary TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP,
                user_id INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """,
            [
                "id", "job_role", "company_name", "experience_level", "interview_type",
                "difficulty", "total_questions", "status", "overall_score",
                "readiness_label", "completion_summary", "created_at", "completed_at", "user_id",
            ],
            [
                "CREATE INDEX IF NOT EXISTS idx_int_sessions_user_status ON interview_sessions(user_id, status, created_at);",
            ],
        )

        # 6. Rebuild interview_questions (add UNIQUE(session_id, question_order) + CHECK score/duration)
        _rebuild_table(
            conn,
            "interview_questions",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                question_order INTEGER NOT NULL,
                question_text TEXT NOT NULL,
                category TEXT,
                topic_tag TEXT,
                source_type TEXT NOT NULL DEFAULT 'ai_generated',
                source_label TEXT,
                source_url TEXT,
                source_date TEXT,
                student_answer TEXT,
                audio_filename TEXT,
                duration_seconds REAL CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
                evaluation_json TEXT,
                overall_score REAL CHECK (overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 10)),
                ai_model TEXT,
                evaluation_error TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                answered_at TIMESTAMP,
                UNIQUE(session_id, question_order),
                FOREIGN KEY (session_id) REFERENCES interview_sessions(id) ON DELETE CASCADE
            );
            """,
            [
                "id", "session_id", "question_order", "question_text", "category",
                "topic_tag", "source_type", "source_label", "source_url", "source_date",
                "student_answer", "audio_filename", "duration_seconds", "evaluation_json",
                "overall_score", "ai_model", "evaluation_error", "created_at", "answered_at",
            ],
            [
                "CREATE INDEX IF NOT EXISTS idx_int_questions_session ON interview_questions(session_id, question_order);",
            ],
        )

        # 7. Rebuild interview_plans (add FK + CHECK + partial unique active plan per user)
        _rebuild_table(
            conn,
            "interview_plans",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_role TEXT NOT NULL,
                experience_level TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT,
                focus_topics_json TEXT,
                baseline_score REAL CHECK (baseline_score IS NULL OR (baseline_score >= 0 AND baseline_score <= 10)),
                ai_model TEXT,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                user_id INTEGER,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """,
            [
                "id", "job_role", "experience_level", "title", "summary",
                "focus_topics_json", "baseline_score", "ai_model", "is_active", "created_at", "user_id",
            ],
            [
                "CREATE INDEX IF NOT EXISTS idx_int_plans_user_active ON interview_plans(user_id, is_active);",
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_interview_plans_active_user ON interview_plans(user_id) WHERE is_active = 1 AND user_id IS NOT NULL;",
            ],
        )

        # 8. Rebuild interview_notifications (add FK + UNIQUE(user_id, dedupe_key) + CHECK)
        _rebuild_table(
            conn,
            "interview_notifications",
            """
            CREATE TABLE "{table}" (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notif_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                dedupe_key TEXT,
                is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                user_id INTEGER,
                UNIQUE(user_id, dedupe_key),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            """,
            ["id", "notif_type", "title", "message", "dedupe_key", "is_read", "created_at", "user_id"],
            [
                "CREATE INDEX IF NOT EXISTS idx_int_notifs_user_read ON interview_notifications(user_id, is_read, created_at);",
            ],
        )

        # 9. Drop redundant duplicate indexes that already have identical UNIQUE autoindexes.
        conn.execute("DROP INDEX IF EXISTS idx_learning_plan_days_plan;")
        conn.execute("DROP INDEX IF EXISTS idx_int_plan_days_plan;")
        conn.execute("DROP INDEX IF EXISTS idx_reset_tokens_hash;")

        # 10. Confirm child tables were untouched (zero accidental cascades).
        for tbl, before in child_counts_before.items():
            after = _count(conn, tbl)
            if after != before:
                raise RuntimeError(f"Child table {tbl} count changed unexpectedly: {before} -> {after}")

        # 11. Run foreign_key_check BEFORE committing.
        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_violations:
            raise RuntimeError(f"FK violations after rebuild: {[dict(r) for r in fk_violations[:10]]}")

        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF;")
        conn.execute("PRAGMA foreign_keys = ON;")
