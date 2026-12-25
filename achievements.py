"""Achievement and Rewards System for SkillMirror.

Tracks real, per-user achievements across BOTH:
- English Speaking Practice (`practice_sessions`, `learning_plans`, `learning_plan_days`)
- Interview Preparation (`interview_sessions`, `interview_questions`, `interview_plans`, `interview_plan_days`)

Automatically unlocks badges when real SQLite requirements are met, records
the earned timestamp, calculates live progress for locked badges, awards XP,
and creates a duplicate-proof in-app notification on every new unlock.
"""

from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3

from flask import Blueprint, current_app, g, jsonify, render_template

from auth import api_login_required, login_required
from db import get_db as db_get_db

achievements_bp = Blueprint("achievements", __name__, url_prefix="/achievements")

# Badge definitions (strictly real requirements evaluated against SQLite).
BADGE_DEFINITIONS = (
    # English Speaking
    {
        "key": "first_english",
        "title": "First Words",
        "description": "Complete your first English Speaking practice session.",
        "category": "English Speaking",
        "cat_slug": "english",
        "accent": "indigo",
        "xp": 100,
        "target": 1,
        "unit": "session",
        "icon": "spark",
    },
    {
        "key": "voice_speaker",
        "title": "Voice Unlocked",
        "description": "Submit a voice-recorded answer using Sarvam Saaras.",
        "category": "English Speaking",
        "cat_slug": "english",
        "accent": "cyan",
        "xp": 150,
        "target": 1,
        "unit": "voice session",
        "icon": "mic",
    },
    {
        "key": "english_explorer",
        "title": "Conversation Builder",
        "description": "Complete 5 English Speaking practice sessions.",
        "category": "English Speaking",
        "cat_slug": "english",
        "accent": "indigo",
        "xp": 250,
        "target": 5,
        "unit": "sessions",
        "icon": "chat",
    },
    {
        "key": "english_score_7",
        "title": "Clear Communicator",
        "description": "Achieve an average evaluation score of 7.0+ in English Speaking.",
        "category": "English Speaking",
        "cat_slug": "english",
        "accent": "emerald",
        "xp": 250,
        "target": 7,
        "unit": "score",
        "icon": "award",
    },
    {
        "key": "english_plan_done",
        "title": "7-Day English Finisher",
        "description": "Complete all 7 days of an English Growth Journey plan.",
        "category": "English Speaking",
        "cat_slug": "english",
        "accent": "violet",
        "xp": 350,
        "target": 7,
        "unit": "days",
        "icon": "calendar",
    },
    # Interview Preparation
    {
        "key": "first_interview",
        "title": "First Mock Step",
        "description": "Answer your first question in the AI Interview Studio.",
        "category": "Interview Prep",
        "cat_slug": "interview",
        "accent": "cyan",
        "xp": 100,
        "target": 1,
        "unit": "answer",
        "icon": "briefcase",
    },
    {
        "key": "interview_finisher",
        "title": "Mock Interview Pro",
        "description": "Finish a complete mock interview session from start to report.",
        "category": "Interview Prep",
        "cat_slug": "interview",
        "accent": "indigo",
        "xp": 250,
        "target": 1,
        "unit": "mock interview",
        "icon": "check",
    },
    {
        "key": "tech_sharp",
        "title": "Tech Ready",
        "description": "Score 7.0+ on a Technical or Coding interview answer.",
        "category": "Interview Prep",
        "cat_slug": "interview",
        "accent": "emerald",
        "xp": 300,
        "target": 7,
        "unit": "score",
        "icon": "code",
    },
    {
        "key": "placement_plan_done",
        "title": "Placement Ready",
        "description": "Complete all 7 days of a 7-Day Placement Preparation Plan.",
        "category": "Interview Prep",
        "cat_slug": "interview",
        "accent": "violet",
        "xp": 350,
        "target": 7,
        "unit": "days",
        "icon": "rocket",
    },
    # Consistency & Overall Mastery
    {
        "key": "all_rounder",
        "title": "Dual-Track Learner",
        "description": "Practice in both English Speaking and Interview Preparation.",
        "category": "Consistency",
        "cat_slug": "consistency",
        "accent": "amber",
        "xp": 200,
        "target": 2,
        "unit": "tracks",
        "icon": "compass",
    },
    {
        "key": "streak_3",
        "title": "3-Day Momentum",
        "description": "Maintain a 3-day practice streak in English or Interview Prep.",
        "category": "Consistency",
        "cat_slug": "consistency",
        "accent": "amber",
        "xp": 250,
        "target": 3,
        "unit": "days",
        "icon": "flame",
    },
    {
        "key": "high_scorer",
        "title": "SkillMirror Star",
        "description": "Score 8.5+ on any English Speaking or Interview evaluation.",
        "category": "Consistency",
        "cat_slug": "consistency",
        "accent": "emerald",
        "xp": 400,
        "target": 8.5,
        "unit": "score",
        "icon": "star",
    },
)

LEVEL_TIERS = (
    (0, "Level 1", "Starter"),
    (250, "Level 2", "Rising Speaker"),
    (600, "Level 3", "Confident Communicator"),
    (1100, "Level 4", "Interview Contender"),
    (1700, "Level 5", "SkillMirror Champion"),
)


# ---------------------------------------------------------------------------
# Database Setup & Helpers
# ---------------------------------------------------------------------------

def init_achievements_db(db_path):
    """Create the per-user achievements table safely."""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_achievements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                badge_key TEXT NOT NULL,
                unlocked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, badge_key),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )
        conn.commit()


def _get_db():
    return db_get_db()


def _parse_ts(raw_ts):
    if not raw_ts:
        return None
    text = str(raw_ts).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).astimezone()
        except ValueError:
            continue
    return None


def _compute_streak(dates):
    if not dates:
        return 0
    unique = set(dates)
    today = datetime.now().astimezone().date()
    if today in unique:
        cursor = today
    elif (today - timedelta(days=1)) in unique:
        cursor = today - timedelta(days=1)
    else:
        return 0
    streak = 0
    while cursor in unique:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _level_from_xp(xp):
    current_idx = 0
    for idx, (threshold, _, _) in enumerate(LEVEL_TIERS):
        if xp >= threshold:
            current_idx = idx
    cur_floor, cur_num, cur_name = LEVEL_TIERS[current_idx]
    if current_idx + 1 < len(LEVEL_TIERS):
        next_floor = LEVEL_TIERS[current_idx + 1][0]
        span = max(1, next_floor - cur_floor)
        pct = min(100, round(((xp - cur_floor) / span) * 100))
        to_next = max(0, next_floor - xp)
    else:
        next_floor = None
        pct = 100
        to_next = 0
    return {
        "number": cur_num,
        "name": cur_name,
        "xp": xp,
        "next_threshold": next_floor,
        "to_next": to_next,
        "progress_pct": pct,
    }


def _collect_user_metrics(db, user_id):
    """Gather strictly this user's real progress across English & Interview tables."""
    # English Speaking metrics
    eng_rows = db.execute(
        """
        SELECT audio_filename, ai_feedback_json, created_at
        FROM practice_sessions
        WHERE user_id = ?
        """,
        (user_id,),
    ).fetchall()

    eng_total = len(eng_rows)
    eng_voice = 0
    eng_best_score = 0.0
    eng_dates = []

    for r in eng_rows:
        if (r["audio_filename"] or "").strip():
            eng_voice += 1
        dt = _parse_ts(r["created_at"])
        if dt:
            eng_dates.append(dt.date())
        if r["ai_feedback_json"]:
            try:
                fb = json.loads(r["ai_feedback_json"])
                cats = fb.get("categories", {}) if isinstance(fb, dict) else {}
                scores = [
                    float(v["score"])
                    for v in cats.values()
                    if isinstance(v, dict) and isinstance(v.get("score"), (int, float))
                ]
                if scores:
                    eng_best_score = max(eng_best_score, sum(scores) / len(scores))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue

    # Best completed English 7-day plan days
    eng_plan_rows = db.execute(
        """
        SELECT p.id, SUM(CASE WHEN d.completed = 1 THEN 1 ELSE 0 END) AS done_cnt
        FROM learning_plans p
        LEFT JOIN learning_plan_days d ON d.plan_id = p.id
        WHERE p.user_id = ?
        GROUP BY p.id
        """,
        (user_id,),
    ).fetchall()
    eng_best_plan_days = max((int(r["done_cnt"] or 0) for r in eng_plan_rows), default=0)

    # Interview Preparation metrics
    int_sessions = db.execute(
        """
        SELECT id, interview_type, status, overall_score
        FROM interview_sessions
        WHERE user_id = ?
        """,
        (user_id,),
    ).fetchall()
    int_completed_sessions = sum(1 for s in int_sessions if s["status"] == "completed")

    int_q_rows = db.execute(
        """
        SELECT q.overall_score, q.answered_at, q.category, s.interview_type
        FROM interview_questions q
        JOIN interview_sessions s ON s.id = q.session_id
        WHERE s.user_id = ? AND q.answered_at IS NOT NULL
        """,
        (user_id,),
    ).fetchall()
    int_answered = len(int_q_rows)
    int_best_score = 0.0
    int_best_tech_score = 0.0
    int_dates = []

    for q in int_q_rows:
        dt = _parse_ts(q["answered_at"])
        if dt:
            int_dates.append(dt.date())
        if isinstance(q["overall_score"], (int, float)):
            sc = float(q["overall_score"])
            int_best_score = max(int_best_score, sc)
            cat_l = (q["category"] or "").lower()
            type_l = (q["interview_type"] or "").lower()
            if cat_l in ("technical", "coding", "dsa") or type_l in ("technical", "coding"):
                int_best_tech_score = max(int_best_tech_score, sc)

    int_plan_rows = db.execute(
        """
        SELECT p.id, SUM(CASE WHEN d.completed = 1 THEN 1 ELSE 0 END) AS done_cnt
        FROM interview_plans p
        LEFT JOIN interview_plan_days d ON d.plan_id = p.id
        WHERE p.user_id = ?
        GROUP BY p.id
        """,
        (user_id,),
    ).fetchall()
    int_best_plan_days = max((int(r["done_cnt"] or 0) for r in int_plan_rows), default=0)

    tracks_used = (1 if eng_total > 0 else 0) + (1 if int_answered > 0 else 0)
    max_streak = max(_compute_streak(eng_dates), _compute_streak(int_dates))
    overall_best_score = max(eng_best_score, int_best_score)

    return {
        "first_english": eng_total,
        "voice_speaker": eng_voice,
        "english_explorer": eng_total,
        "english_score_7": round(eng_best_score, 1),
        "english_plan_done": eng_best_plan_days,
        "first_interview": int_answered,
        "interview_finisher": int_completed_sessions,
        "tech_sharp": round(int_best_tech_score, 1),
        "placement_plan_done": int_best_plan_days,
        "all_rounder": tracks_used,
        "streak_3": max_streak,
        "high_scorer": round(overall_best_score, 1),
    }


def sync_user_achievements(db, user_id):
    """Evaluate real progress, auto-unlock newly earned badges, and send notifications.

    Returns a list of newly unlocked badge dicts (empty list if none newly earned).
    """
    if not user_id:
        return []

    metrics = _collect_user_metrics(db, user_id)
    existing_rows = db.execute(
        "SELECT badge_key FROM user_achievements WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    already_unlocked = {r["badge_key"] for r in existing_rows}

    newly_unlocked = []
    for badge in BADGE_DEFINITIONS:
        key = badge["key"]
        if key in already_unlocked:
            continue
        current_val = metrics.get(key, 0)
        if current_val >= badge["target"]:
            cur = db.execute(
                """
                INSERT OR IGNORE INTO user_achievements (user_id, badge_key)
                VALUES (?, ?)
                """,
                (user_id, key),
            )
            if cur.rowcount > 0:
                newly_unlocked.append(badge)
                notif_title = f"Badge Unlocked: {badge['title']}!"
                notif_msg = f"{badge['description']} (+{badge['xp']} XP earned)"
                dedupe_key = f"u{user_id}:badge:{key}"
                if badge["cat_slug"] == "interview":
                    db.execute(
                        """
                        INSERT OR IGNORE INTO interview_notifications
                            (user_id, notif_type, title, message, dedupe_key)
                        VALUES (?, 'achievement', ?, ?, ?)
                        """,
                        (user_id, notif_title, notif_msg, dedupe_key),
                    )
                else:
                    db.execute(
                        """
                        INSERT OR IGNORE INTO app_notifications
                            (user_id, notif_type, title, message, dedupe_key)
                        VALUES (?, 'achievement', ?, ?, ?)
                        """,
                        (user_id, notif_title, notif_msg, dedupe_key),
                    )

    if newly_unlocked:
        db.commit()
    return newly_unlocked


def build_achievements_context(db, user_id):
    """Sync and build the complete Achievements dashboard view model for one user."""
    newly_unlocked = sync_user_achievements(db, user_id)
    metrics = _collect_user_metrics(db, user_id)

    rows = db.execute(
        "SELECT badge_key, unlocked_at FROM user_achievements WHERE user_id = ?",
        (user_id,),
    ).fetchall()
    unlocked_map = {}
    for r in rows:
        dt = _parse_ts(r["unlocked_at"])
        unlocked_map[r["badge_key"]] = dt.strftime("%b %d, %Y") if dt else str(r["unlocked_at"] or "")

    badges = []
    earned_xp = 0
    unlocked_count = 0

    for b in BADGE_DEFINITIONS:
        key = b["key"]
        is_unlocked = key in unlocked_map
        cur_val = metrics.get(key, 0)
        target = b["target"]
        pct = 100 if is_unlocked else min(99, round((cur_val / target) * 100)) if target > 0 else 0
        if is_unlocked:
            earned_xp += b["xp"]
            unlocked_count += 1

        if b["unit"] == "score":
            progress_label = f"Best: {cur_val:g} / {target:g}"
        else:
            capped = min(int(cur_val), int(target))
            progress_label = f"{capped} / {int(target)} {b['unit']}"

        badges.append(
            {
                **b,
                "unlocked": is_unlocked,
                "earned_date": unlocked_map.get(key),
                "current_value": cur_val,
                "progress_pct": pct,
                "progress_label": progress_label,
            }
        )

    total_badges = len(badges)
    completion_pct = round((unlocked_count / total_badges) * 100) if total_badges else 0
    level_info = _level_from_xp(earned_xp)

    return {
        "badges": badges,
        "unlocked_count": unlocked_count,
        "locked_count": total_badges - unlocked_count,
        "total_badges": total_badges,
        "completion_pct": completion_pct,
        "earned_xp": earned_xp,
        "level": level_info,
        "newly_unlocked": newly_unlocked,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@achievements_bp.route("/")
@login_required
def achievements_page():
    """Render the dedicated Achievements & Rewards page for the signed-in user."""
    ctx = build_achievements_context(_get_db(), g.current_user["id"])
    return render_template("achievements.html", data=ctx)


@achievements_bp.route("/api")
@api_login_required
def achievements_api():
    """Return this user's live achievement state as JSON without caching."""
    ctx = build_achievements_context(_get_db(), g.current_user["id"])
    resp = jsonify(ctx)
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200
