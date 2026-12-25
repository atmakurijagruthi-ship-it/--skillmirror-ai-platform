"""Before-and-After Performance Comparison engine for SkillMirror.

Strictly separates English Speaking Practice and Interview Preparation,
filters every query by `user_id`, computes genuine improvement percentages
from actual SQLite evaluations, and handles insufficient history gracefully
without ever inventing fake scores.
"""

from datetime import datetime, timedelta, timezone
import json

ALLOWED_PERIODS = (
    ("all", "All Time"),
    ("7", "Last 7 Days"),
    ("30", "Last 30 Days"),
    ("90", "Last 90 Days"),
)
ALLOWED_PERIOD_KEYS = {k for k, _ in ALLOWED_PERIODS}

ENGLISH_SKILLS = (
    ("grammar", "Grammar"),
    ("vocabulary", "Vocabulary"),
    ("clarity", "Fluency"),
    ("sentence_structure", "Sentence formation"),
    ("communication_skills", "Confidence indicators"),
)

INTERVIEW_METRICS = (
    ("technical_correctness", "Technical performance"),
    ("communication", "Communication skills"),
    ("problem_solving", "Problem-solving performance"),
)


def _normalize_period(period):
    val = str(period or "all").strip().lower()
    return val if val in ALLOWED_PERIOD_KEYS else "all"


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


def _cutoff_date(period):
    if period == "all":
        return None
    return datetime.now().astimezone() - timedelta(days=int(period))


def _calc_change(before, after):
    if before is None or after is None:
        return None, None, "neutral"
    delta = round(after - before, 1)
    pct = round(((after - before) / before) * 100, 1) if before > 0 else None
    if delta > 0:
        trend = "up"
    elif delta < 0:
        trend = "down"
    else:
        trend = "flat"
    return delta, pct, trend


def _build_highlights(metrics):
    improved = [m for m in metrics if m["delta"] is not None and m["delta"] > 0]
    biggest = max(improved, key=lambda m: (m["delta"], m["pct"] if m["pct"] is not None else -999)) if improved else None

    needs_attention = [
        m
        for m in metrics
        if m["after"] is not None and ((m["delta"] is not None and m["delta"] < 0) or m["after"] < 6.0)
    ]
    needs_attention.sort(key=lambda m: (m["delta"] if m["delta"] is not None else 0, m["after"]))
    return biggest, needs_attention[:3]


# ---------------------------------------------------------------------------
# English Speaking Before-and-After Comparison
# ---------------------------------------------------------------------------

def build_english_comparison(db, user_id, period="all"):
    """Compare this user's first and latest evaluated English Speaking sessions."""
    period = _normalize_period(period)
    cutoff = _cutoff_date(period)

    rows = db.execute(
        """
        SELECT id, skill_name, ai_feedback_json, created_at
        FROM practice_sessions
        WHERE user_id = ? AND ai_feedback_json IS NOT NULL
        ORDER BY id ASC
        """,
        (user_id,),
    ).fetchall()

    evaluated = []
    for row in rows:
        dt = _parse_ts(row["created_at"])
        if cutoff is not None and dt is not None and dt < cutoff:
            continue
        try:
            fb = json.loads(row["ai_feedback_json"])
            cats = fb.get("categories", {}) if isinstance(fb, dict) else {}
        except json.JSONDecodeError:
            continue

        scores = {}
        valid_vals = []
        for key, _ in ENGLISH_SKILLS:
            entry = cats.get(key)
            sc = entry.get("score") if isinstance(entry, dict) else None
            if isinstance(sc, (int, float)) and not isinstance(sc, bool):
                scores[key] = round(float(sc), 1)
                valid_vals.append(float(sc))
            else:
                scores[key] = None
        if not valid_vals:
            continue
        evaluated.append(
            {
                "id": row["id"],
                "date_label": dt.strftime("%b %d, %Y") if dt else f"#{row['id']}",
                "overall": round(sum(valid_vals) / len(valid_vals), 1),
                "scores": scores,
            }
        )

    period_label = dict(ALLOWED_PERIODS)[period]
    if len(evaluated) < 2:
        return {
            "has_comparison": False,
            "period": period,
            "period_label": period_label,
            "session_count": len(evaluated),
            "message": (
                f"Need at least 2 evaluated English Speaking sessions ({period_label}) to compare progress. "
                f"Currently found {len(evaluated)}."
            ),
            "first": evaluated[0] if evaluated else None,
            "latest": None,
            "overall": None,
            "metrics": [],
            "biggest_improvement": None,
            "needs_attention": [],
        }

    first = evaluated[0]
    latest = evaluated[-1]
    ov_delta, ov_pct, ov_trend = _calc_change(first["overall"], latest["overall"])

    metrics = []
    for key, label in ENGLISH_SKILLS:
        before = first["scores"].get(key)
        after = latest["scores"].get(key)
        delta, pct, trend = _calc_change(before, after)
        metrics.append(
            {
                "key": key,
                "label": label,
                "before": before,
                "after": after,
                "delta": delta,
                "pct": pct,
                "trend": trend,
            }
        )

    biggest, needs_attention = _build_highlights(metrics)
    return {
        "has_comparison": True,
        "period": period,
        "period_label": period_label,
        "session_count": len(evaluated),
        "message": "",
        "first": {"id": first["id"], "date_label": first["date_label"], "overall": first["overall"]},
        "latest": {"id": latest["id"], "date_label": latest["date_label"], "overall": latest["overall"]},
        "overall": {"before": first["overall"], "after": latest["overall"], "delta": ov_delta, "pct": ov_pct, "trend": ov_trend},
        "metrics": metrics,
        "biggest_improvement": biggest,
        "needs_attention": needs_attention,
    }


# ---------------------------------------------------------------------------
# Interview Preparation Before-and-After Comparison
# ---------------------------------------------------------------------------

def build_interview_comparison(db, user_id, period="all"):
    """Compare this user's first and latest scored mock interviews."""
    period = _normalize_period(period)
    cutoff = _cutoff_date(period)

    sessions = db.execute(
        """
        SELECT id, job_role, interview_type, overall_score, created_at
        FROM interview_sessions
        WHERE user_id = ? AND overall_score IS NOT NULL
        ORDER BY id ASC
        """,
        (user_id,),
    ).fetchall()

    evaluated = []
    for sess in sessions:
        dt = _parse_ts(sess["created_at"])
        if cutoff is not None and dt is not None and dt < cutoff:
            continue

        qrows = db.execute(
            "SELECT evaluation_json FROM interview_questions WHERE session_id = ? AND evaluation_json IS NOT NULL",
            (sess["id"],),
        ).fetchall()
        buckets = {k: [] for k, _ in INTERVIEW_METRICS}
        for qr in qrows:
            try:
                ev = json.loads(qr["evaluation_json"])
                smap = ev.get("scores_map", {}) if isinstance(ev, dict) else {}
                for k, _ in INTERVIEW_METRICS:
                    v = smap.get(k)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        buckets[k].append(float(v))
            except json.JSONDecodeError:
                continue

        metric_scores = {
            k: round(sum(vals) / len(vals), 1) if vals else None
            for k, vals in buckets.items()
        }
        evaluated.append(
            {
                "id": sess["id"],
                "date_label": dt.strftime("%b %d, %Y") if dt else f"#{sess['id']}",
                "label": f"{sess['job_role']} ({sess['interview_type']})",
                "overall": round(float(sess["overall_score"]), 1),
                "scores": metric_scores,
            }
        )

    period_label = dict(ALLOWED_PERIODS)[period]
    if len(evaluated) < 2:
        return {
            "has_comparison": False,
            "period": period,
            "period_label": period_label,
            "session_count": len(evaluated),
            "message": (
                f"Need at least 2 scored mock interviews ({period_label}) to compare Before vs. After. "
                f"Currently found {len(evaluated)}."
            ),
            "first": evaluated[0] if evaluated else None,
            "latest": None,
            "overall": None,
            "metrics": [],
            "biggest_improvement": None,
            "needs_attention": [],
        }

    first = evaluated[0]
    latest = evaluated[-1]
    ov_delta, ov_pct, ov_trend = _calc_change(first["overall"], latest["overall"])

    metrics = []
    for key, label in INTERVIEW_METRICS:
        before = first["scores"].get(key)
        after = latest["scores"].get(key)
        delta, pct, trend = _calc_change(before, after)
        metrics.append(
            {
                "key": key,
                "label": label,
                "before": before,
                "after": after,
                "delta": delta,
                "pct": pct,
                "trend": trend,
            }
        )

    biggest, needs_attention = _build_highlights(metrics)
    return {
        "has_comparison": True,
        "period": period,
        "period_label": period_label,
        "session_count": len(evaluated),
        "message": "",
        "first": {"id": first["id"], "date_label": first["date_label"], "label": first["label"], "overall": first["overall"]},
        "latest": {"id": latest["id"], "date_label": latest["date_label"], "label": latest["label"], "overall": latest["overall"]},
        "overall": {"before": first["overall"], "after": latest["overall"], "delta": ov_delta, "pct": ov_pct, "trend": ov_trend},
        "metrics": metrics,
        "biggest_improvement": biggest,
        "needs_attention": needs_attention,
    }
