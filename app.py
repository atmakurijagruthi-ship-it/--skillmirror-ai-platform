"""SkillMirror – AI-Powered Personal Skill Development Coach.

Flask backend providing:
- Landing page, practice selection, practice submission, and result views.
- SQLite database initialization, non-destructive migration, and persistence.
- Genuine answer evaluation powered by Sarvam AI (`sarvam-105b` via v2 Chat Completions).
- A lightweight health check endpoint verifying server and database status.

Security note:
`SARVAM_API_KEY` is loaded from `.env` strictly on the Python backend and is
never passed to templates, API responses, or frontend JavaScript.
"""

from datetime import date, datetime, timedelta, timezone
import io
import json
import os
import re
import sqlite3
import uuid

import httpx
from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, send_from_directory, url_for
from sarvamai import SarvamAI
from sarvamai.core.api_error import ApiError
from sarvamai.errors import (
    BadGatewayError,
    BadRequestError,
    ForbiddenError,
    GatewayTimeoutError,
    InternalServerError,
    PaymentRequiredError,
    RequestTimeoutError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnauthorizedError,
    UnprocessableEntityError,
)

from werkzeug.middleware.proxy_fix import ProxyFix

from config import get_config
from db import DB_ERRORS, close_db as db_close_db, get_db as db_get_db, insert_returning_id, is_postgres
from migrations.runner import run_pending_migrations
from auth import (
    api_login_required,
    auth_bp,
    ensure_isolation_indexes,
    get_csrf_token,
    get_current_user,
    init_auth_db,
    is_valid_csrf_request,
    login_required,
)

# Initialize the Flask application with environment-separated settings.
app = Flask(__name__)
_active_config = get_config()
app.config.from_object(_active_config)

# Enable ProxyFix ONLY when explicitly deployed behind a trusted reverse proxy.
if app.config.get("TRUST_PROXY_HEADERS"):
    hops = int(app.config.get("TRUSTED_PROXY_COUNT", 1) or 1)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops, x_prefix=hops)

app.register_blueprint(auth_bp)


@app.before_request
def load_logged_in_user():
    """Enforce HTTPS (when enabled), block direct static audio, load user, and check CSRF."""
    # Optional HTTPS redirect in production (skip /health so load-balancer probes succeed).
    if app.config.get("FORCE_HTTPS") and not request.is_secure and request.path != "/health":
        target = request.url.replace("http://", "https://", 1)
        return redirect(target, code=301)

    # Block direct unauthenticated/unscoped static access to private student audio clips.
    if request.path.startswith("/static/audio/"):
        abort(404)

    g.current_user = get_current_user()
    # Ensure a CSRF token exists in the session and enforce it on state-changing requests.
    get_csrf_token()
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not app.config.get("TESTING_DISABLE_CSRF"):
        if not is_valid_csrf_request():
            if request.path.startswith("/api/") or request.path.startswith("/interview/api/") or request.is_json:
                return jsonify({"error": "Invalid or missing CSRF token. Please refresh the page."}), 403
            abort(403, description="Invalid or missing CSRF token. Please go back, refresh, and try again.")


@app.after_request
def apply_security_headers(response):
    """Apply baseline HTTP security headers across all responses."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), geolocation=(), microphone=(self)")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "media-src 'self' blob:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none';",
    )
    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


def _render_error_response(status_code, title, message):
    wants_json = (
        request.path.startswith("/api/")
        or request.path.startswith("/interview/api/")
        or request.path.startswith("/achievements/api")
        or request.is_json
    )
    if wants_json:
        return jsonify({"error": message}), status_code
    return (
        render_template(
            "error.html",
            status_code=status_code,
            error_title=title,
            error_message=message,
        ),
        status_code,
    )


@app.errorhandler(403)
def handle_403(exc):
    return _render_error_response(403, "Access Denied", "Your request could not be verified or you do not have permission. Please refresh and try again.")


@app.errorhandler(404)
def handle_404(exc):
    return _render_error_response(404, "Page Not Found", "The requested resource could not be found.")


@app.errorhandler(413)
def handle_413(exc):
    return _render_error_response(413, "File Too Large", "The uploaded file exceeds the 16 MB limit.")


@app.errorhandler(429)
def handle_429(exc):
    return _render_error_response(429, "Too Many Requests", "Please wait a few minutes and try again.")


@app.errorhandler(500)
def handle_500(exc):
    app.logger.error("Unhandled server error: %s", type(exc).__name__)
    return _render_error_response(500, "Something Went Wrong", "An unexpected server error occurred. Please try again later.")


@app.context_processor
def inject_current_user():
    """Expose `current_user` and `csrf_token` (never password hashes or API keys) to templates."""
    return {
        "current_user": getattr(g, "current_user", None),
        "csrf_token": get_csrf_token,
    }

# Practice tracks available on the selection page.
PRACTICE_TRACKS = {
    "english-speaking": {
        "slug": "english-speaking",
        "title": "English Speaking Practice",
        "tag": "Communication",
        "description": (
            "Practice expressing ideas clearly, structuring spoken responses, "
            "and building everyday fluency across real-world topics."
        ),
        "sample_question": (
            "Describe a memorable project, hobby, or achievement you are proud of. "
            "Explain what you did, what challenges came up, and what you learned from it."
        ),
        "placeholder": "Type your response here as if you were speaking aloud...",
        "accent": "indigo",
    },
    "interview-preparation": {
        "slug": "interview-preparation",
        "title": "Interview Preparation",
        "tag": "Career Readiness",
        "description": (
            "Rehearse structured answers for behavioral and technical interviews "
            "so you can respond clearly and confidently under pressure."
        ),
        "sample_question": (
            "Tell me about a time you faced a difficult problem or tight deadline. "
            "How did you approach it, what actions did you take, and what was the outcome?"
        ),
        "placeholder": "Draft your structured answer here (for example: situation, task, action, result)...",
        "accent": "cyan",
    },
}

# Expected evaluation criteria keys and display labels.
EVALUATION_CRITERIA = (
    ("grammar", "Grammar"),
    ("vocabulary", "Vocabulary"),
    ("clarity", "Clarity"),
    ("sentence_structure", "Sentence Structure"),
    ("communication_skills", "Communication Skills"),
)


class SarvamEvaluationError(Exception):
    """Raised when Sarvam AI evaluation cannot be completed cleanly."""


# ---------------------------------------------------------------------------
# Database Connectivity Helpers (SQLite)
# ---------------------------------------------------------------------------

def get_db():
    """Return the centralized request-scoped database connection (WAL, FK, busy_timeout)."""
    return db_get_db()


@app.teardown_appcontext
def close_db(exception=None):
    """Automatically roll back on error and close the database connection."""
    db_close_db(exception)


def init_db():
    """Ensure required directories, table schema, and new columns exist."""
    os.makedirs(os.path.dirname(app.config["DATABASE_PATH"]), exist_ok=True)
    os.makedirs(app.config["AUDIO_UPLOAD_FOLDER"], exist_ok=True)

    with sqlite3.connect(app.config["DATABASE_PATH"]) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS practice_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                skill_name TEXT NOT NULL,
                notes TEXT,
                audio_filename TEXT,
                question TEXT,
                ai_feedback_json TEXT,
                ai_model TEXT,
                evaluation_error TEXT,
                duration_seconds REAL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        # Non-destructive migration for databases created in earlier stages.
        existing_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(practice_sessions)").fetchall()
        }
        migrations = {
            "question": "TEXT",
            "ai_feedback_json": "TEXT",
            "ai_model": "TEXT",
            "evaluation_error": "TEXT",
            "duration_seconds": "REAL",
        }
        for col_name, col_type in migrations.items():
            if col_name not in existing_columns:
                conn.execute(
                    f"ALTER TABLE practice_sessions ADD COLUMN {col_name} {col_type};"
                )

        # Growth Journey tables (additive, non-destructive).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS learning_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                summary TEXT,
                focus_areas_json TEXT,
                baseline_avg_score REAL,
                ai_model TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS learning_plan_days (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER NOT NULL,
                day_number INTEGER NOT NULL,
                title TEXT NOT NULL,
                focus_skill TEXT,
                goal TEXT NOT NULL,
                instructions TEXT NOT NULL,
                practice_prompt TEXT,
                track_slug TEXT NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0,
                completed_at TIMESTAMP,
                UNIQUE(plan_id, day_number),
                FOREIGN KEY (plan_id) REFERENCES learning_plans(id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reminder_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                reminder_time TEXT NOT NULL DEFAULT '19:00',
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                notif_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                dedupe_key TEXT UNIQUE,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO reminder_settings (id, reminder_time, enabled)
            VALUES (1, '19:00', 1);
            """
        )

        # Non-destructive user_id ownership migrations (preserving all legacy rows intact).
        for tbl in ("practice_sessions", "learning_plans", "app_notifications"):
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "user_id" not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN user_id INTEGER;")

        conn.commit()


# ---------------------------------------------------------------------------
# Sarvam AI Evaluation Helper (Server-Side Only)
# ---------------------------------------------------------------------------

def _strip_json_fences(raw_text):
    """Remove optional Markdown code fences around a JSON model output."""
    cleaned = raw_text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else cleaned


def _clean_text(value):
    """Return a trimmed non-empty string, or an empty string without inventing text."""
    return value.strip() if isinstance(value, str) else ""


def _clean_string_list(value):
    """Safely normalize a JSON list (or single string) into a list of real strings.

    Never raises for missing/null/empty fields and never invents fake entries.
    """
    if isinstance(value, list):
        return [item.strip() for item in value if isinstance(item, str) and item.strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text or text.lower() in {"none", "n/a", "nil", "no strengths", "no mistakes"}:
            return []
        return [text]
    return []


def _clean_score(value):
    """Accept only genuine numeric scores between 1 and 10; otherwise return None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        score_int = int(round(value))
        if 1 <= score_int <= 10:
            return score_int
    return None


def _normalize_whitespace(text):
    """Collapse consecutive whitespace for reliable verbatim quote verification."""
    return re.sub(r"\s+", " ", text).strip()


def _phrase_exists_in_answer(phrase, student_answer):
    """Return True only when `phrase` genuinely appears in `student_answer`."""
    if not phrase or not student_answer:
        return False
    norm_phrase = _normalize_whitespace(phrase).lower()
    norm_answer = _normalize_whitespace(student_answer).lower()
    if norm_phrase in norm_answer:
        return True
    # Also tolerate outer quotation marks or trailing punctuation around a quoted word.
    stripped_phrase = norm_phrase.strip(".,!?;:\"'`()[]")
    return bool(stripped_phrase) and stripped_phrase in norm_answer


def _clean_mistakes(value, student_answer=None):
    """Safely parse mistakes and drop any structured mistake citing nonexistent text.

    Accepts both:
    - Structured objects: {exact_phrase, issue, correction} (verified against student_answer)
    - Legacy plain strings: kept intact when reading older database rows.
    """
    if not isinstance(value, list):
        return _clean_string_list(value)

    cleaned = []
    for item in value:
        if isinstance(item, dict):
            phrase = _clean_text(item.get("exact_phrase"))
            issue = _clean_text(item.get("issue"))
            correction = _clean_text(item.get("correction"))

            if not phrase or not issue:
                continue
            if student_answer is not None and not _phrase_exists_in_answer(phrase, student_answer):
                # Drop hallucinated mistakes that do not quote the student's actual text.
                app.logger.info("Dropped ungrounded mistake quote not found in answer.")
                continue
            if correction and correction.strip() == phrase.strip():
                # Skip no-op "corrections" where nothing actually changed.
                continue

            if correction:
                cleaned.append(f'"{phrase}" → "{correction}": {issue}')
            else:
                cleaned.append(f'"{phrase}": {issue}')
        elif isinstance(item, str) and item.strip():
            cleaned.append(item.strip())

    return cleaned


def _clean_vocabulary_improvements(value, student_answer=None):
    """Safely parse vocabulary improvements, dropping ungrounded `original` words."""
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value:
        if isinstance(item, dict):
            original = _clean_text(item.get("original"))
            improved = _clean_text(item.get("improved"))
            reason = _clean_text(item.get("reason"))
            if not (original or improved or reason):
                continue
            if student_answer is not None:
                # Require `original` to genuinely appear in the student's actual answer.
                if not original or not _phrase_exists_in_answer(original, student_answer):
                    app.logger.info("Dropped ungrounded vocabulary upgrade not found in answer.")
                    continue
                if improved and original.lower().strip() == improved.lower().strip():
                    continue
            cleaned.append(
                {
                    "original": original,
                    "improved": improved,
                    "reason": reason,
                }
            )
        elif isinstance(item, str) and item.strip() and student_answer is None:
            cleaned.append(
                {
                    "original": "",
                    "improved": item.strip(),
                    "reason": "",
                }
            )
    return cleaned


def _validate_evaluation_payload(payload, student_answer=None):
    """Safely parse and normalize Sarvam AI evaluation JSON without inventing feedback.

    Consistently exposes the required fields:
    - strengths
    - grammar_feedback
    - vocabulary_feedback
    - clarity_feedback
    - improvement_suggestions
    - overall_feedback

    Also preserves optional sentence_structure_feedback, communication_skills_feedback,
    mistakes, and genuine numeric scores when returned by the model.
    """
    if not isinstance(payload, dict):
        raise SarvamEvaluationError(
            "Sarvam AI returned an unexpected response format. Please try again."
        )

    # Support legacy nested `categories` objects cleanly when reading older responses.
    nested_categories = payload.get("categories") if isinstance(payload.get("categories"), dict) else {}
    scores_obj = payload.get("scores") if isinstance(payload.get("scores"), dict) else {}

    def _extract_category_feedback(flat_key, nested_key):
        text = _clean_text(payload.get(flat_key))
        if not text:
            nested_item = nested_categories.get(nested_key)
            if isinstance(nested_item, dict):
                text = _clean_text(nested_item.get("feedback"))
        return text

    def _extract_category_score(nested_key):
        score = _clean_score(scores_obj.get(nested_key))
        if score is None:
            nested_item = nested_categories.get(nested_key)
            if isinstance(nested_item, dict):
                score = _clean_score(nested_item.get("score"))
        return score

    overall_feedback = _clean_text(payload.get("overall_feedback"))
    grammar_feedback = _extract_category_feedback("grammar_feedback", "grammar")
    vocabulary_feedback = _extract_category_feedback("vocabulary_feedback", "vocabulary")
    clarity_feedback = _extract_category_feedback("clarity_feedback", "clarity")
    sentence_structure_feedback = _extract_category_feedback(
        "sentence_structure_feedback", "sentence_structure"
    )
    communication_skills_feedback = _extract_category_feedback(
        "communication_skills_feedback", "communication_skills"
    )

    strengths = _clean_string_list(payload.get("strengths"))
    mistakes = _clean_mistakes(payload.get("mistakes"), student_answer=student_answer)
    suggestions_raw = payload.get("improvement_suggestions")
    if suggestions_raw is None:
        suggestions_raw = payload.get("suggestions")
    improvement_suggestions = _clean_string_list(suggestions_raw)

    # New "Your Improved Answer" coaching fields (safe defaults for older DB rows).
    corrected_answer = _clean_text(payload.get("corrected_answer"))
    correction_explanations = _clean_string_list(payload.get("correction_explanations"))
    better_sample_answer = _clean_text(payload.get("better_sample_answer"))
    vocabulary_improvements = _clean_vocabulary_improvements(
        payload.get("vocabulary_improvements"),
        student_answer=student_answer,
    )
    practice_task = _clean_text(payload.get("practice_task"))

    # Reject only if the model returned zero usable evaluation content at all.
    has_content = any(
        (
            overall_feedback,
            grammar_feedback,
            vocabulary_feedback,
            clarity_feedback,
            sentence_structure_feedback,
            communication_skills_feedback,
            strengths,
            mistakes,
            improvement_suggestions,
            corrected_answer,
            correction_explanations,
            better_sample_answer,
            vocabulary_improvements,
            practice_task,
        )
    )
    if not has_content:
        raise SarvamEvaluationError(
            "Sarvam AI returned an empty evaluation. Please try again."
        )

    categories = {
        "grammar": {
            "label": "Grammar",
            "score": _extract_category_score("grammar"),
            "feedback": grammar_feedback,
        },
        "vocabulary": {
            "label": "Vocabulary",
            "score": _extract_category_score("vocabulary"),
            "feedback": vocabulary_feedback,
        },
        "clarity": {
            "label": "Clarity",
            "score": _extract_category_score("clarity"),
            "feedback": clarity_feedback,
        },
        "sentence_structure": {
            "label": "Sentence Structure",
            "score": _extract_category_score("sentence_structure"),
            "feedback": sentence_structure_feedback,
        },
        "communication_skills": {
            "label": "Communication Skills",
            "score": _extract_category_score("communication_skills"),
            "feedback": communication_skills_feedback,
        },
    }

    return {
        "overall_feedback": overall_feedback,
        "grammar_feedback": grammar_feedback,
        "vocabulary_feedback": vocabulary_feedback,
        "clarity_feedback": clarity_feedback,
        "sentence_structure_feedback": sentence_structure_feedback,
        "communication_skills_feedback": communication_skills_feedback,
        "strengths": strengths,
        "mistakes": mistakes,
        "improvement_suggestions": improvement_suggestions,
        "corrected_answer": corrected_answer,
        "correction_explanations": correction_explanations,
        "better_sample_answer": better_sample_answer,
        "vocabulary_improvements": vocabulary_improvements,
        "practice_task": practice_task,
        "categories": categories,
    }


def evaluate_answer_with_sarvam(skill_title, question, student_answer):
    """Send a student's answer to Sarvam AI (`v2/chat/completions`) for real evaluation.

    Returns a tuple: (validated_feedback_dict, model_name_used).
    Raises SarvamEvaluationError with a clear user-facing message on any failure.
    """
    api_key = app.config.get("SARVAM_API_KEY", "").strip()
    model_name = app.config.get("SARVAM_MODEL", "sarvam-105b").strip() or "sarvam-105b"

    if not api_key:
        raise SarvamEvaluationError(
            "Sarvam AI API key is missing. Add SARVAM_API_KEY to your .env file and restart the server."
        )

    word_count = len(student_answer.split())
    length_note = (
        "This answer is short. First, check EVERY word letter-by-letter for REAL spelling, "
        "capitalization, grammar, and punctuation errors (such as doubled/missing letters, "
        "lowercase 'i', verb tense, or missing ending punctuation) and fix those real errors in `corrected_answer`. "
        "Then clearly explain that more detail is needed to answer the full question—do NOT invent "
        "errors or story details that are not in the text."
        if word_count < 15
        else "Check every word carefully for real errors and quote exact phrases verbatim."
    )

    system_prompt = (
        "You are SkillMirror, an encouraging, honest, and beginner-friendly personal skill development coach. "
        "Write in clear, simple English suited to the selected practice track.\n\n"
        "STRICT ACCURACY & GROUNDING RULES (MUST FOLLOW):\n"
        "1. Evaluate ONLY the exact text inside <student_answer> against <question> and <practice_track>.\n"
        "2. NEVER invent spelling mistakes, grammar errors, essay topics, projects, challenges, or achievements "
        "that do not actually appear in <student_answer>.\n"
        "3. Check every word's spelling, capitalization, and punctuation carefully BEFORE answering. "
        "Flag real typos, capitalization mistakes, grammar errors, and punctuation issues, and NEVER flag correctly spelled words.\n"
        "4. Every object in `mistakes` MUST copy `exact_phrase` character-for-character from <student_answer>. "
        "If there are truly no errors in <student_answer>, return `mistakes: []`.\n"
        "5. Every object in `vocabulary_improvements` MUST copy `original` verbatim from <student_answer>. "
        "If the answer has no weak words to upgrade, return `vocabulary_improvements: []`.\n"
        "6. If <student_answer> is short, explain honestly that more detail is needed to answer <question>, "
        "while still catching any real spelling/grammar errors present.\n"
        "7. Score each skill honestly from 1 to 10: a complete, error-free sentence deserves a solid grammar score "
        "(reflect brevity in `clarity` and `communication_skills`), while a single-word or off-topic answer should get low "
        "scores across categories because there is not enough evidence to evaluate high skill.\n"
        "8. In `corrected_answer`, fix ONLY real spelling, grammar, capitalization, and punctuation errors in <student_answer> "
        "while preserving the student's exact facts and meaning—never add invented achievements, topics, or challenges.\n"
        "9. In `better_sample_answer`, write an illustrative 4-6 sentence example answer directly addressing <question> "
        "and tailored to <practice_track> (do not claim the student personally experienced those example details).\n"
        "10. Return ONLY valid JSON matching the exact keys below. Use single quotes (e.g. 'word') instead of double quotes "
        "inside string values. Never use placeholder text like '...'.\n\n"
        "REQUIRED JSON FORMAT:\n"
        "{\n"
        '  "overall_feedback": "2-3 sentence encouraging, honest summary",\n'
        '  "grammar_feedback": "simple specific grammar feedback",\n'
        '  "vocabulary_feedback": "simple specific vocabulary feedback",\n'
        '  "clarity_feedback": "simple specific clarity and relevance feedback",\n'
        '  "sentence_structure_feedback": "simple specific sentence structure feedback",\n'
        '  "communication_skills_feedback": "simple specific communication skills feedback",\n'
        '  "scores": {"grammar": 1, "vocabulary": 1, "clarity": 1, "sentence_structure": 1, "communication_skills": 1},\n'
        '  "strengths": ["genuine strength or [] if none"],\n'
        '  "mistakes": [{"exact_phrase": "exact text from student_answer", "issue": "what is wrong", "correction": "fixed phrase"}],\n'
        '  "improvement_suggestions": ["concrete actionable suggestion"],\n'
        '  "corrected_answer": "corrected version of ONLY student_answer",\n'
        '  "correction_explanations": ["simple explanation of each change or [] if none"],\n'
        '  "better_sample_answer": "illustrative 4-6 sentence sample answer for the original question",\n'
        '  "vocabulary_improvements": [{"original": "exact word from student_answer", "improved": "better word", "reason": "why"}],\n'
        '  "practice_task": "one short friendly practice task targeting the main weakness"\n'
        "}"
    )

    user_prompt = (
        f"<practice_track>{skill_title}</practice_track>\n"
        f"<question>{question}</question>\n"
        f"<word_count>{word_count}</word_count>\n"
        f"<evaluation_note>{length_note}</evaluation_note>\n\n"
        f"<student_answer>\n{student_answer}\n</student_answer>"
    )

    try:
        client = SarvamAI(api_subscription_key=api_key, timeout=45.0)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = client.chat.completions_v2(
            model=model_name,
            messages=messages,
            response_format={"type": "json_object"},
            reasoning_effort="low",
            temperature=0.2,
            max_tokens=3000,
        )
    except UnauthorizedError as exc:
        app.logger.warning("Sarvam AI unauthorized error: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI authentication failed. Please verify SARVAM_API_KEY in your .env file."
        ) from exc
    except ForbiddenError as exc:
        app.logger.warning("Sarvam AI forbidden error: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Access to the configured Sarvam AI model was denied. Check your API key permissions."
        ) from exc
    except PaymentRequiredError as exc:
        app.logger.warning("Sarvam AI payment required: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Your Sarvam AI account has insufficient credits or requires active billing."
        ) from exc
    except TooManyRequestsError as exc:
        app.logger.warning("Sarvam AI rate limit reached: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI rate limit reached. Please wait a moment and try again."
        ) from exc
    except (BadRequestError, UnprocessableEntityError) as exc:
        app.logger.warning("Sarvam AI rejected request (%s)", exc.status_code)
        raise SarvamEvaluationError(
            f"Sarvam AI rejected the evaluation request (model: {model_name}). Please check your configuration."
        ) from exc
    except (RequestTimeoutError, GatewayTimeoutError, httpx.TimeoutException) as exc:
        app.logger.warning("Sarvam AI request timed out: %s", exc)
        raise SarvamEvaluationError(
            "The Sarvam AI evaluation request timed out. Please try again."
        ) from exc
    except (BadGatewayError, ServiceUnavailableError, InternalServerError) as exc:
        app.logger.warning("Sarvam AI service error (%s)", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI is temporarily unavailable. Please try again in a moment."
        ) from exc
    except httpx.RequestError as exc:
        app.logger.warning("Sarvam AI network error: %s", type(exc).__name__)
        raise SarvamEvaluationError(
            "Could not connect to Sarvam AI. Please check your internet connection and try again."
        ) from exc
    except ApiError as exc:
        app.logger.error("Sarvam AI API error (status=%s)", exc.status_code)
        raise SarvamEvaluationError(
            f"Sarvam AI returned an error (HTTP {exc.status_code}). Please try again later."
        ) from exc

    if not getattr(response, "choices", None):
        raise SarvamEvaluationError(
            "Sarvam AI returned an empty response. Please try submitting again."
        )

    raw_content = getattr(response.choices[0].message, "content", None)
    if not isinstance(raw_content, str) or not raw_content.strip():
        raise SarvamEvaluationError(
            "Sarvam AI returned an empty evaluation message. Please try again."
        )

    try:
        parsed_json = json.loads(_strip_json_fences(raw_content))
    except json.JSONDecodeError:
        # One clean retry with strict JSON-object mode if the first reply had a syntax glitch.
        app.logger.warning("Sarvam AI returned malformed JSON; retrying once with json_object mode.")
        try:
            retry_response = client.chat.completions_v2(
                model=model_name,
                messages=messages,
                response_format={"type": "json_object"},
                reasoning_effort="low",
                temperature=0.2,
                max_tokens=3000,
            )
            retry_content = getattr(retry_response.choices[0].message, "content", None)
            if not isinstance(retry_content, str) or not retry_content.strip():
                raise SarvamEvaluationError(
                    "Sarvam AI returned an empty evaluation message. Please try again."
                )
            parsed_json = json.loads(_strip_json_fences(retry_content))
            response = retry_response
        except SarvamEvaluationError:
            raise
        except (json.JSONDecodeError, ApiError, httpx.RequestError) as exc:
            app.logger.warning("Sarvam AI retry failed: %s", type(exc).__name__)
            raise SarvamEvaluationError(
                "Sarvam AI returned an invalid JSON response. Please retry evaluation."
            ) from exc

    validated = _validate_evaluation_payload(parsed_json, student_answer=student_answer)
    actual_model = getattr(response, "model", None) or model_name
    return validated, actual_model


# ---------------------------------------------------------------------------
# Sarvam AI Question Generation Helper (Server-Side Only)
# ---------------------------------------------------------------------------

def generate_question_with_sarvam(skill_title, previous_questions=None):
    """Generate a fresh, relevant practice question for the selected track via Sarvam AI.

    Avoids repeating questions in `previous_questions`. Never falls back to fake AI text.
    """
    api_key = app.config.get("SARVAM_API_KEY", "").strip()
    model_name = app.config.get("SARVAM_MODEL", "sarvam-105b").strip() or "sarvam-105b"

    if not api_key:
        raise SarvamEvaluationError(
            "Sarvam AI API key is missing. Add SARVAM_API_KEY to your .env file."
        )

    avoid_list = []
    if isinstance(previous_questions, list):
        for q in previous_questions[-12:]:
            if isinstance(q, str) and q.strip():
                avoid_list.append(q.strip())

    track_guidance = (
        "Ask an engaging everyday English speaking prompt about real-life experiences, "
        "opinions, hobbies, travel, learning, community, books/movies, or personal goals. "
        "Vary the topic every time so it feels fresh and approachable for learners."
        if "english" in skill_title.lower()
        else "Ask a realistic behavioral, situational, teamwork, leadership, problem-solving, "
        "communication, or career-readiness interview question. Vary the competency every time."
    )

    avoid_block = ""
    if avoid_list:
        numbered = "\n".join(f"- {item}" for item in avoid_list)
        avoid_block = (
            "\n\nDo NOT repeat or closely paraphrase any of these previously asked questions:\n"
            f"{numbered}"
        )

    system_prompt = (
        "You are SkillMirror, a personal skill development coach. "
        "Generate ONE fresh, clear, beginner-friendly practice question for the specified track. "
        "Return ONLY valid JSON: {\"question\": \"<single clear question>\"} with no extra text."
    )

    user_prompt = (
        f"Practice Track: {skill_title}\n"
        f"Guidance: {track_guidance}"
        f"{avoid_block}\n\n"
        "Generate one new, distinct question (1 to 2 sentences)."
    )

    try:
        client = SarvamAI(api_subscription_key=api_key, timeout=30.0)
        response = client.chat.completions_v2(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            reasoning_effort="low",
            temperature=0.85,
            max_tokens=300,
        )
    except UnauthorizedError as exc:
        app.logger.warning("Sarvam AI unauthorized error during question generation: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI authentication failed. Please verify SARVAM_API_KEY in your .env file."
        ) from exc
    except ForbiddenError as exc:
        app.logger.warning("Sarvam AI forbidden error during question generation: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Access to the configured Sarvam AI model was denied."
        ) from exc
    except TooManyRequestsError as exc:
        app.logger.warning("Sarvam AI rate limit during question generation: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI rate limit reached. Please wait a moment and try again."
        ) from exc
    except (RequestTimeoutError, GatewayTimeoutError, httpx.TimeoutException) as exc:
        app.logger.warning("Sarvam AI question generation timed out: %s", exc)
        raise SarvamEvaluationError(
            "Question generation timed out. Please try again."
        ) from exc
    except (BadGatewayError, ServiceUnavailableError, InternalServerError, ApiError, httpx.RequestError) as exc:
        app.logger.warning("Sarvam AI question generation failed: %s", type(exc).__name__)
        raise SarvamEvaluationError(
            "Could not generate a new question right now. Please try again."
        ) from exc

    if not getattr(response, "choices", None):
        raise SarvamEvaluationError(
            "Sarvam AI returned an empty response while generating a question."
        )

    raw_content = getattr(response.choices[0].message, "content", None)
    if not isinstance(raw_content, str) or not raw_content.strip():
        raise SarvamEvaluationError(
            "Sarvam AI returned an empty question. Please try again."
        )

    try:
        parsed = json.loads(_strip_json_fences(raw_content))
    except json.JSONDecodeError as exc:
        raise SarvamEvaluationError(
            "Sarvam AI returned an unexpected question format. Please try again."
        ) from exc

    new_question = _clean_text(parsed.get("question")) if isinstance(parsed, dict) else ""
    if not new_question:
        raise SarvamEvaluationError(
            "Sarvam AI did not return a question. Please try again."
        )

    return new_question


# Allowed recorded audio formats for Sarvam AI Saaras Speech-to-Text.
ALLOWED_AUDIO_EXTENSIONS = {
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
}

MIME_TO_EXTENSION = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
}


# ---------------------------------------------------------------------------
# Sarvam AI Speech-to-Text Helper (Saaras, Server-Side Only)
# ---------------------------------------------------------------------------

def _is_valid_audio_signature(audio_bytes, ext):
    """Verify basic file magic bytes match an allowed audio container format."""
    if not audio_bytes or len(audio_bytes) < 12:
        return False
    head = audio_bytes[:16]
    if ext == ".webm":
        return head.startswith(b"\x1a\x45\xdf\xa3")
    if ext in (".ogg", ".opus"):
        return head.startswith(b"OggS")
    if ext == ".wav":
        return head.startswith(b"RIFF") and head[8:12] == b"WAVE"
    if ext == ".flac":
        return head.startswith(b"fLaC")
    if ext == ".mp3":
        return head.startswith(b"ID3") or (head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    if ext in (".m4a", ".mp4"):
        return head[4:8] == b"ftyp"
    if ext == ".aac":
        return (head[0] == 0xFF and (head[1] & 0xF6) == 0xF0) or head[4:8] == b"ftyp"
    return False


def _resolve_audio_format(filename, mime_type):
    """Determine a safe file extension and MIME type for uploaded voice audio."""
    ext = os.path.splitext(filename or "")[1].lower()
    base_mime = (mime_type or "").split(";")[0].strip().lower()

    if ext in ALLOWED_AUDIO_EXTENSIONS:
        return ext, base_mime or ALLOWED_AUDIO_EXTENSIONS[ext]
    if base_mime in MIME_TO_EXTENSION:
        resolved_ext = MIME_TO_EXTENSION[base_mime]
        return resolved_ext, ALLOWED_AUDIO_EXTENSIONS[resolved_ext]
    return None, None


def transcribe_audio_with_sarvam(audio_bytes, upload_filename, mime_type):
    """Transcribe recorded English speech using Sarvam AI Saaras Speech-to-Text.

    Returns a tuple: (transcript_text, stt_model_used).
    Raises SarvamEvaluationError with a clear user-facing message on any failure.
    """
    api_key = app.config.get("SARVAM_API_KEY", "").strip()
    stt_model = app.config.get("SARVAM_STT_MODEL", "saaras:v4").strip() or "saaras:v4"

    if not api_key:
        raise SarvamEvaluationError(
            "Sarvam AI API key is missing. Add SARVAM_API_KEY to your .env file and restart the server."
        )

    if not audio_bytes:
        raise SarvamEvaluationError(
            "The recorded audio file is empty. Please record your answer again."
        )

    try:
        client = SarvamAI(api_subscription_key=api_key, timeout=45.0)
        response = client.speech_to_text.transcribe(
            file=(upload_filename, io.BytesIO(audio_bytes), mime_type),
            model=stt_model,
            mode="transcribe",
            language_code="en-IN",
        )
    except UnauthorizedError as exc:
        app.logger.warning("Sarvam AI STT unauthorized error: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI authentication failed. Please verify SARVAM_API_KEY in your .env file."
        ) from exc
    except ForbiddenError as exc:
        app.logger.warning("Sarvam AI STT forbidden error: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Access to Sarvam AI Speech-to-Text was denied. Check your API key permissions."
        ) from exc
    except PaymentRequiredError as exc:
        app.logger.warning("Sarvam AI STT payment required: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Your Sarvam AI account has insufficient credits or requires active billing."
        ) from exc
    except TooManyRequestsError as exc:
        app.logger.warning("Sarvam AI STT rate limit reached: %s", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI rate limit reached. Please wait a moment and try again."
        ) from exc
    except (BadRequestError, UnprocessableEntityError) as exc:
        app.logger.warning("Sarvam AI STT rejected audio (%s)", exc.status_code)
        raise SarvamEvaluationError(
            "Could not process this audio clip. Keep recordings under 30 seconds and try again."
        ) from exc
    except (RequestTimeoutError, GatewayTimeoutError, httpx.TimeoutException) as exc:
        app.logger.warning("Sarvam AI STT request timed out: %s", exc)
        raise SarvamEvaluationError(
            "Speech transcription timed out. Please try recording again."
        ) from exc
    except (BadGatewayError, ServiceUnavailableError, InternalServerError) as exc:
        app.logger.warning("Sarvam AI STT service error (%s)", exc.status_code)
        raise SarvamEvaluationError(
            "Sarvam AI Speech-to-Text is temporarily unavailable. Please try again shortly."
        ) from exc
    except httpx.RequestError as exc:
        app.logger.warning("Sarvam AI STT network error: %s", type(exc).__name__)
        raise SarvamEvaluationError(
            "Could not connect to Sarvam AI. Please check your internet connection."
        ) from exc
    except ApiError as exc:
        app.logger.error("Sarvam AI STT API error (status=%s)", exc.status_code)
        raise SarvamEvaluationError(
            f"Sarvam AI transcription failed (HTTP {exc.status_code}). Please try again."
        ) from exc

    transcript = _clean_text(getattr(response, "transcript", ""))
    if not transcript:
        raise SarvamEvaluationError(
            "No clear speech was detected in your recording. Please speak closer to your microphone and try again."
        )

    return transcript, stt_model


# ---------------------------------------------------------------------------
# Page Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """Render the SkillMirror landing page."""
    return render_template("index.html")


@app.route("/dashboard")
@login_required
def dashboard():
    """Render the practice selection page with available SkillMirror tracks."""
    return render_template("dashboard.html", tracks=list(PRACTICE_TRACKS.values()))


@app.route("/practice")
@login_required
def practice_default():
    """Redirect bare /practice requests to the practice selection page."""
    return redirect(url_for("dashboard"))


@app.route("/api/practice/<category>/next-question", methods=["POST"])
@api_login_required
def next_question(category):
    """Generate a new practice question for the selected track without caching."""
    track = PRACTICE_TRACKS.get(category)
    if track is None:
        return jsonify({"error": "Invalid practice track."}), 404

    payload = request.get_json(silent=True) or {}
    previous_questions = payload.get("previous_questions", [])
    if not isinstance(previous_questions, list):
        previous_questions = []

    # Always include the initial default sample question so it is not repeated immediately.
    if track["sample_question"] not in previous_questions:
        previous_questions = [track["sample_question"], *previous_questions]

    try:
        question_text = generate_question_with_sarvam(
            skill_title=track["title"],
            previous_questions=previous_questions,
        )
    except SarvamEvaluationError as exc:
        resp = jsonify({"error": str(exc)})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 503

    resp = jsonify({"question": question_text, "category": category})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/api/practice/transcribe", methods=["POST"])
@api_login_required
def transcribe_audio():
    """Accept a recorded voice clip, transcribe via Sarvam Saaras, and save safely."""
    audio_file = request.files.get("audio")
    if audio_file is None or not audio_file.filename:
        resp = jsonify({"error": "No audio recording was received. Please try again."})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 400

    ext, mime_type = _resolve_audio_format(audio_file.filename, audio_file.mimetype)
    if not ext:
        resp = jsonify({"error": "Unsupported audio format. Please record using your browser microphone."})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 400

    audio_bytes = audio_file.read()
    if not audio_bytes:
        resp = jsonify({"error": "The recorded audio clip is empty. Please try again."})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 400
    if not _is_valid_audio_signature(audio_bytes, ext):
        resp = jsonify({"error": "The uploaded file does not appear to be a valid audio recording."})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 400

    safe_filename = f"{uuid.uuid4().hex}{ext}"

    try:
        transcript, stt_model = transcribe_audio_with_sarvam(
            audio_bytes=audio_bytes,
            upload_filename=safe_filename,
            mime_type=mime_type,
        )
    except SarvamEvaluationError as exc:
        resp = jsonify({"error": str(exc)})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 503

    # Persist the verified recording under static/audio/ using the UUID filename.
    os.makedirs(app.config["AUDIO_UPLOAD_FOLDER"], exist_ok=True)
    audio_path = os.path.join(app.config["AUDIO_UPLOAD_FOLDER"], safe_filename)
    with open(audio_path, "wb") as out_file:
        out_file.write(audio_bytes)

    resp = jsonify(
        {
            "transcript": transcript,
            "audio_filename": safe_filename,
            "stt_model": stt_model,
        }
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/practice/<category>", methods=["GET", "POST"])
@login_required
def practice(category):
    """Display a practice question, save the answer, and evaluate it with Sarvam AI."""
    uid = g.current_user["id"]
    track = PRACTICE_TRACKS.get(category)
    if track is None:
        return redirect(url_for("dashboard"))

    error = None
    answer_text = ""
    current_question = track["sample_question"]
    audio_filename = None
    duration_seconds = None
    journey_day_id = None

    # Allow My Growth Journey "Start Practice" links to pre-load a tailored prompt & day ID.
    if request.method == "GET":
        custom_prompt = request.args.get("prompt", "").strip()
        if custom_prompt:
            current_question = custom_prompt[:600]
        raw_day = request.args.get("journey_day", "").strip()
        if raw_day.isdigit():
            journey_day_id = int(raw_day)

    if request.method == "POST":
        answer_text = request.form.get("answer", "").strip()
        submitted_question = request.form.get("question", "").strip()
        if submitted_question:
            current_question = submitted_question
        raw_day_post = request.form.get("journey_day_id", "").strip()
        if raw_day_post.isdigit():
            journey_day_id = int(raw_day_post)

        # Accept only a valid basename inside static/audio/ not owned by another student.
        raw_audio_name = os.path.basename(request.form.get("audio_filename", "").strip())
        if raw_audio_name:
            candidate_path = os.path.join(app.config["AUDIO_UPLOAD_FOLDER"], raw_audio_name)
            if os.path.isfile(candidate_path):
                db_chk = get_db()
                taken = db_chk.execute(
                    "SELECT user_id FROM practice_sessions WHERE audio_filename = ? AND user_id IS NOT NULL AND user_id != ? LIMIT 1",
                    (raw_audio_name, uid),
                ).fetchone()
                if taken is None:
                    audio_filename = raw_audio_name

        # Record real elapsed voice duration only when a voice file is attached.
        if audio_filename:
            raw_duration = request.form.get("duration_seconds", "").strip()
            if raw_duration:
                try:
                    parsed_duration = float(raw_duration)
                    if 0 < parsed_duration <= 300:
                        duration_seconds = round(parsed_duration, 1)
                except ValueError:
                    duration_seconds = None

        if not answer_text:
            error = "Please enter your answer before submitting."
        else:
            ai_feedback_json = None
            ai_model = None
            evaluation_error = None

            try:
                feedback, actual_model = evaluate_answer_with_sarvam(
                    skill_title=track["title"],
                    question=current_question,
                    student_answer=answer_text,
                )
                ai_feedback_json = json.dumps(feedback)
                ai_model = actual_model
            except SarvamEvaluationError as exc:
                evaluation_error = str(exc)

            # Always preserve the student's real answer, question, and optional audio in DB.
            db = get_db()
            new_session_id = insert_returning_id(
                db,
                """
                INSERT INTO practice_sessions (
                    user_id, skill_name, notes, audio_filename, question,
                    ai_feedback_json, ai_model, evaluation_error, duration_seconds
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    track["title"],
                    answer_text,
                    audio_filename,
                    current_question,
                    ai_feedback_json,
                    ai_model,
                    evaluation_error,
                    duration_seconds,
                ),
            )

            # Mark day complete only if it belongs to the signed-in user's plan.
            if journey_day_id is not None:
                db.execute(
                    """
                    UPDATE learning_plan_days
                    SET completed = 1, completed_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                      AND plan_id IN (SELECT id FROM learning_plans WHERE user_id = ?)
                    """,
                    (journey_day_id, uid),
                )

            # Create a duplicate-proof daily congratulations notification for this user.
            today_iso = datetime.now().astimezone().date().isoformat()
            _insert_notification(
                db,
                notif_type="congrats",
                title="Daily Practice Complete!",
                message=(
                    f"Great job completing a {track['title']} session today. "
                    "Your consistency is building real confidence!"
                ),
                dedupe_key=f"u{uid}:congrats:{today_iso}",
                user_id=uid,
            )
            db.commit()
            try:
                sync_user_achievements(db, uid)
            except Exception:
                pass
            return redirect(url_for("result", session_id=new_session_id))

    return render_template(
        "practice.html",
        track=track,
        current_question=current_question,
        audio_filename=audio_filename or "",
        duration_seconds="" if duration_seconds is None else duration_seconds,
        journey_day_id="" if journey_day_id is None else journey_day_id,
        error=error,
        answer_text=answer_text,
    )


@app.route("/result")
@app.route("/result/<int:session_id>")
@login_required
def result(session_id=None):
    """Display a saved practice submission owned by the logged-in user."""
    db = get_db()
    uid = g.current_user["id"]
    session_row = None

    if session_id is not None:
        session_row = db.execute(
            """
            SELECT id, skill_name, notes, audio_filename, question, ai_feedback_json,
                   ai_model, evaluation_error, created_at
            FROM practice_sessions
            WHERE id = ? AND user_id = ?
            """,
            (session_id, uid),
        ).fetchone()
    else:
        session_row = db.execute(
            """
            SELECT id, skill_name, notes, audio_filename, question, ai_feedback_json,
                   ai_model, evaluation_error, created_at
            FROM practice_sessions
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (uid,),
        ).fetchone()

    track_slug = None
    ai_feedback = None
    evaluation_error = None
    category_list = []
    audio_url = None

    if session_row is not None:
        evaluation_error = session_row["evaluation_error"]
        for slug, info in PRACTICE_TRACKS.items():
            if info["title"] == session_row["skill_name"]:
                track_slug = slug
                break

        saved_audio = os.path.basename(session_row["audio_filename"] or "")
        if saved_audio:
            saved_audio_path = os.path.join(app.config["AUDIO_UPLOAD_FOLDER"], saved_audio)
            if os.path.isfile(saved_audio_path):
                audio_url = url_for("serve_protected_audio", filename=saved_audio)

        raw_feedback = session_row["ai_feedback_json"]
        if raw_feedback:
            try:
                ai_feedback = json.loads(raw_feedback)
                if isinstance(ai_feedback, dict):
                    ai_feedback = _validate_evaluation_payload(ai_feedback)
                    categories_map = ai_feedback.get("categories", {})
                    for key, label in EVALUATION_CRITERIA:
                        entry = categories_map.get(key)
                        if isinstance(entry, dict) and (
                            entry.get("feedback") or entry.get("score") is not None
                        ):
                            category_list.append(
                                {
                                    "key": key,
                                    "label": entry.get("label", label),
                                    "score": entry.get("score"),
                                    "feedback": entry.get("feedback", ""),
                                }
                            )
                else:
                    ai_feedback = None
                    evaluation_error = (
                        "Saved evaluation data could not be read. Please retry evaluation."
                    )
            except (json.JSONDecodeError, SarvamEvaluationError):
                ai_feedback = None
                evaluation_error = (
                    "Saved evaluation data could not be read. Please retry evaluation."
                )

    status_code = 404 if (session_id is not None and session_row is None) else 200
    return (
        render_template(
            "result.html",
            session=session_row,
            track_slug=track_slug,
            ai_feedback=ai_feedback,
            category_list=category_list,
            evaluation_error=evaluation_error,
            audio_url=audio_url,
        ),
        status_code,
    )


@app.route("/result/<int:session_id>/evaluate", methods=["POST"])
@login_required
def retry_evaluation(session_id):
    """Retry real Sarvam AI evaluation for an answer owned by the logged-in user."""
    db = get_db()
    uid = g.current_user["id"]
    session_row = db.execute(
        """
        SELECT id, skill_name, notes, question
        FROM practice_sessions
        WHERE id = ? AND user_id = ?
        """,
        (session_id, uid),
    ).fetchone()

    if session_row is None:
        return redirect(url_for("dashboard"))

    question = session_row["question"]
    if not question:
        for info in PRACTICE_TRACKS.values():
            if info["title"] == session_row["skill_name"]:
                question = info["sample_question"]
                break
        question = question or "General skill practice prompt"

    try:
        feedback, actual_model = evaluate_answer_with_sarvam(
            skill_title=session_row["skill_name"],
            question=question,
            student_answer=session_row["notes"] or "",
        )
        db.execute(
            """
            UPDATE practice_sessions
            SET ai_feedback_json = ?, ai_model = ?, evaluation_error = NULL
            WHERE id = ? AND user_id = ?
            """,
            (json.dumps(feedback), actual_model, session_id, uid),
        )
    except SarvamEvaluationError as exc:
        db.execute(
            """
            UPDATE practice_sessions
            SET evaluation_error = ?
            WHERE id = ? AND user_id = ?
            """,
            (str(exc), session_id, uid),
        )

    db.commit()
    return redirect(url_for("result", session_id=session_id))


# ---------------------------------------------------------------------------
# Progress Dashboard Analytics Helpers (Real SQLite Data Only)
# ---------------------------------------------------------------------------

# Maps Skill Analysis display labels to the real score keys stored by Sarvam AI.
SKILL_ANALYSIS_MAP = (
    ("grammar", "Grammar", "Grammar evaluation"),
    ("vocabulary", "Vocabulary", "Vocabulary evaluation"),
    ("clarity", "Fluency", "Clarity & flow evaluation"),
    ("sentence_structure", "Sentence formation", "Sentence structure evaluation"),
    ("communication_skills", "Confidence", "Communication effectiveness"),
)


def _parse_sqlite_timestamp(raw_ts):
    """Parse a SQLite CURRENT_TIMESTAMP (UTC) string into a local datetime."""
    if not raw_ts:
        return None
    text = str(raw_ts).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            dt_utc = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return dt_utc.astimezone()
        except ValueError:
            continue
    return None


def _format_duration(total_seconds):
    """Format seconds as a readable compact duration (e.g. `1m 24s`)."""
    secs = max(0, int(round(total_seconds)))
    hours, rem = divmod(secs, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _compute_streak(session_dates):
    """Compute current consecutive-day practice streak ending today or yesterday."""
    if not session_dates:
        return 0
    unique_days = set(session_dates)
    today = datetime.now().astimezone().date()
    if today in unique_days:
        cursor = today
    elif (today - timedelta(days=1)) in unique_days:
        cursor = today - timedelta(days=1)
    else:
        return 0

    streak = 0
    while cursor in unique_days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _skill_status_label(score):
    """Classify an actual skill average score without fabricating data."""
    if score is None:
        return "No data", "neutral"
    if score >= 7.5:
        return "Strong", "strong"
    if score >= 4.5:
        return "Developing", "developing"
    return "Focus Area", "focus"


def build_progress_analytics(db, user_id=None):
    """Aggregate real practice sessions, skill scores, trends, and suggestions from SQLite."""
    if user_id is None and getattr(g, "current_user", None):
        user_id = g.current_user["id"]

    if user_id is not None:
        rows = db.execute(
            """
            SELECT id, skill_name, notes, audio_filename, question,
                   ai_feedback_json, ai_model, evaluation_error,
                   duration_seconds, created_at
            FROM practice_sessions
            WHERE user_id = ?
            ORDER BY id ASC
            """,
            (user_id,),
        ).fetchall()
    else:
        rows = []

    total_sessions = len(rows)
    distinct_questions = set()
    all_session_scores = []
    skill_buckets = {key: [] for key, _, _ in SKILL_ANALYSIS_MAP}
    score_over_time = []
    typing_scores = []
    voice_scores = []
    typing_count = 0
    voice_count = 0
    total_speaking_seconds = 0.0
    voice_missing_duration = 0
    practice_dates = []
    track_counts = {slug: 0 for slug in PRACTICE_TRACKS}
    track_scores = {slug: [] for slug in PRACTICE_TRACKS}
    history_items = []
    recent_ai_suggestions = []
    recent_practice_tasks = []

    today = datetime.now().astimezone().date()
    last_7_days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    weekly_buckets = {d: {"sessions": 0, "scores": []} for d in last_7_days}

    for row in rows:
        local_dt = _parse_sqlite_timestamp(row["created_at"])
        if local_dt is not None:
            practice_dates.append(local_dt.date())
            date_label = local_dt.strftime("%b %d")
            datetime_label = local_dt.strftime("%b %d, %Y · %I:%M %p")
        else:
            date_label = f"#{row['id']}"
            datetime_label = str(row["created_at"] or "")

        skill_name = row["skill_name"] or ""
        track_slug = None
        for slug, info in PRACTICE_TRACKS.items():
            if info["title"] == skill_name:
                track_slug = slug
                track_counts[slug] += 1
                break

        raw_question = _clean_text(row["question"])
        if raw_question:
            distinct_questions.add(_normalize_whitespace(raw_question).lower())

        has_audio = bool((row["audio_filename"] or "").strip())
        if has_audio:
            voice_count += 1
            dur = row["duration_seconds"]
            if isinstance(dur, (int, float)) and dur > 0:
                total_speaking_seconds += float(dur)
            else:
                voice_missing_duration += 1
        else:
            typing_count += 1

        session_avg = None
        overall_feedback = ""
        evaluated = False
        raw_feedback = row["ai_feedback_json"]
        if raw_feedback:
            try:
                parsed = json.loads(raw_feedback)
                if isinstance(parsed, dict):
                    normalized = _validate_evaluation_payload(parsed)
                    evaluated = True
                    overall_feedback = normalized.get("overall_feedback", "")
                    session_scores = []
                    categories_map = normalized.get("categories", {})
                    for key, _, _ in SKILL_ANALYSIS_MAP:
                        entry = categories_map.get(key)
                        score = entry.get("score") if isinstance(entry, dict) else None
                        if isinstance(score, (int, float)):
                            skill_buckets[key].append(float(score))
                            session_scores.append(float(score))
                    if session_scores:
                        session_avg = round(sum(session_scores) / len(session_scores), 1)
                        all_session_scores.append(session_avg)
                        if track_slug is not None:
                            track_scores[track_slug].append(session_avg)
                        if has_audio:
                            voice_scores.append(session_avg)
                        else:
                            typing_scores.append(session_avg)
                        score_over_time.append(
                            {
                                "id": row["id"],
                                "label": f"#{row['id']} ({date_label})",
                                "date": date_label,
                                "score": session_avg,
                                "mode": "Voice" if has_audio else "Typing",
                                "track": skill_name,
                            }
                        )
                    # Collect genuine suggestions/tasks from newest sessions later.
                    for sug in normalized.get("improvement_suggestions", []):
                        recent_ai_suggestions.append((row["id"], skill_name, sug))
                    task_text = normalized.get("practice_task", "")
                    if task_text:
                        recent_practice_tasks.append((row["id"], skill_name, task_text))
            except (json.JSONDecodeError, SarvamEvaluationError):
                evaluated = False

        if local_dt is not None and local_dt.date() in weekly_buckets:
            weekly_buckets[local_dt.date()]["sessions"] += 1
            if session_avg is not None:
                weekly_buckets[local_dt.date()]["scores"].append(session_avg)

        answer_text = _clean_text(row["notes"])
        answer_preview = (answer_text[:95] + "…") if len(answer_text) > 95 else answer_text
        question_display = raw_question or "Initial practice prompt"
        feedback_preview = (
            (overall_feedback[:120] + "…") if len(overall_feedback) > 120 else overall_feedback
        )

        history_items.append(
            {
                "id": row["id"],
                "skill_name": skill_name,
                "track_slug": track_slug,
                "mode": "voice" if has_audio else "typing",
                "mode_label": "Voice" if has_audio else "Typing",
                "question": question_display,
                "answer_preview": answer_preview,
                "feedback_preview": feedback_preview,
                "avg_score": session_avg,
                "created_label": datetime_label,
                "date_label": date_label,
                "evaluated": evaluated,
                "has_error": bool(row["evaluation_error"]),
            }
        )

    # Newest first for the Practice History table.
    history_items.reverse()

    # Skill analysis breakdown
    skills = []
    for key, label, source_label in SKILL_ANALYSIS_MAP:
        vals = skill_buckets[key]
        avg_val = round(sum(vals) / len(vals), 1) if vals else None
        status_text, status_kind = _skill_status_label(avg_val)
        skills.append(
            {
                "key": key,
                "label": label,
                "source_label": source_label,
                "avg_score": avg_val,
                "pct": round(avg_val * 10) if avg_val is not None else 0,
                "count": len(vals),
                "status": status_text,
                "status_kind": status_kind,
            }
        )

    scored_skills = [s for s in skills if s["avg_score"] is not None]
    weakest_skills = sorted(scored_skills, key=lambda s: s["avg_score"])[:2]

    # Build deduplicated recent AI improvement suggestions (newest first)
    unique_suggestions = []
    seen_sugs = set()
    for _, skill_name, text in reversed(recent_ai_suggestions):
        norm = text.lower().strip()
        if norm and norm not in seen_sugs:
            seen_sugs.add(norm)
            unique_suggestions.append({"track": skill_name, "text": text})
        if len(unique_suggestions) >= 4:
            break

    latest_task = None
    if recent_practice_tasks:
        _, task_track, task_text = recent_practice_tasks[-1]
        latest_task = {"track": task_track, "text": task_text}

    # Recommend what to practice next based strictly on real DB state.
    next_recommendation = None
    if total_sessions == 0:
        next_recommendation = {
            "title": "Start with English Speaking Practice",
            "reason": "Complete your first voice or typing session to unlock real skill analytics.",
            "track_slug": "english-speaking",
            "cta": "Start First Practice",
        }
    elif track_counts.get("interview-preparation", 0) == 0 and weakest_skills:
        next_recommendation = {
            "title": f"Strengthen {weakest_skills[0]['label']} & try Interview Prep",
            "reason": (
                f"Your lowest average skill right now is {weakest_skills[0]['label']} "
                f"({weakest_skills[0]['avg_score']}/10). You also have not tried Interview Preparation yet."
            ),
            "track_slug": "english-speaking",
            "cta": "Practice English Speaking",
        }
    elif weakest_skills:
        weak_names = " and ".join(f"{s['label']} ({s['avg_score']}/10)" for s in weakest_skills)
        # Pick whichever track has lower average score, defaulting to English Speaking.
        rec_slug = "english-speaking"
        eng_avg = (
            sum(track_scores["english-speaking"]) / len(track_scores["english-speaking"])
            if track_scores["english-speaking"]
            else None
        )
        int_avg = (
            sum(track_scores["interview-preparation"]) / len(track_scores["interview-preparation"])
            if track_scores["interview-preparation"]
            else None
        )
        if int_avg is not None and eng_avg is not None and int_avg < eng_avg:
            rec_slug = "interview-preparation"
        next_recommendation = {
            "title": f"Focus next on {weakest_skills[0]['label']}",
            "reason": f"Based on your saved evaluations, your weakest area is {weak_names}.",
            "track_slug": rec_slug,
            "cta": f"Practice {PRACTICE_TRACKS[rec_slug]['title']}",
        }
    else:
        next_recommendation = {
            "title": "Submit an evaluated session",
            "reason": "You have saved practice responses, and evaluating one will unlock personalized skill charts.",
            "track_slug": "english-speaking",
            "cta": "Start Practice",
        }

    # Weekly chart series (last 7 days)
    weekly_performance = []
    for d in last_7_days:
        bucket = weekly_buckets[d]
        w_scores = bucket["scores"]
        weekly_performance.append(
            {
                "date": d.isoformat(),
                "label": d.strftime("%a"),
                "full_label": d.strftime("%b %d"),
                "sessions": bucket["sessions"],
                "avg_score": round(sum(w_scores) / len(w_scores), 1) if w_scores else None,
            }
        )

    typing_avg = round(sum(typing_scores) / len(typing_scores), 1) if typing_scores else None
    voice_avg = round(sum(voice_scores) / len(voice_scores), 1) if voice_scores else None
    overall_avg = (
        round(sum(all_session_scores) / len(all_session_scores), 1)
        if all_session_scores
        else None
    )

    return {
        "total_sessions": total_sessions,
        "total_questions_attempted": len(distinct_questions) if distinct_questions else total_sessions,
        "evaluated_sessions": len(all_session_scores),
        "avg_score": overall_avg,
        "total_speaking_seconds": round(total_speaking_seconds, 1),
        "total_speaking_formatted": _format_duration(total_speaking_seconds),
        "voice_missing_duration": voice_missing_duration,
        "current_streak": _compute_streak(practice_dates),
        "score_over_time": score_over_time,
        "mode_comparison": {
            "typing": {"count": typing_count, "avg_score": typing_avg},
            "voice": {"count": voice_count, "avg_score": voice_avg},
        },
        "weekly_performance": weekly_performance,
        "skills": skills,
        "weakest_skills": weakest_skills,
        "suggestions": unique_suggestions,
        "latest_task": latest_task,
        "next_recommendation": next_recommendation,
        "history": history_items,
    }


@app.route("/progress")
@login_required
def progress_dashboard():
    """Render the SkillMirror Progress Dashboard using real per-user SQLite analytics."""
    from comparison import ALLOWED_PERIODS, build_english_comparison

    db = get_db()
    uid = g.current_user["id"]
    analytics = build_progress_analytics(db, user_id=uid)
    period = request.args.get("period", "all")
    comparison = build_english_comparison(db, uid, period=period)
    return render_template(
        "progress.html",
        data=analytics,
        comparison=comparison,
        period_options=ALLOWED_PERIODS,
    )


@app.route("/api/comparison")
@api_login_required
def english_comparison_api():
    """Return real per-user English Speaking Before-and-After comparison JSON."""
    from comparison import build_english_comparison

    period = request.args.get("period", "all")
    resp = jsonify(build_english_comparison(get_db(), g.current_user["id"], period=period))
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/api/progress")
@api_login_required
def progress_api():
    """Expose real per-user SQLite progress analytics as JSON without caching."""
    resp = jsonify(build_progress_analytics(get_db(), user_id=g.current_user["id"]))
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/progress/report.pdf")
@login_required
def download_pdf_report():
    """Generate and download a personalized PDF Performance Report for the logged-in user."""
    from achievements import build_achievements_context
    from interview import build_interview_analytics
    from pdf_report import generate_student_pdf_report

    db = get_db()
    user = g.current_user
    uid = user["id"]

    english_data = build_progress_analytics(db, user_id=uid)
    english_journey = build_growth_journey_context(db, uid)
    interview_data = build_interview_analytics(db, uid)
    achievements_data = build_achievements_context(db, uid)

    pdf_bytes = generate_student_pdf_report(
        user=user,
        english_data=english_data,
        english_journey=english_journey,
        interview_data=interview_data,
        achievements_data=achievements_data,
    )

    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", user.get("full_name", "Student")).strip("_") or "Student"
    date_stamp = datetime.now().astimezone().strftime("%Y-%m-%d")
    filename = f"SkillMirror_Report_{safe_name}_{date_stamp}.pdf"

    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# My Growth Journey: 7-Day Plan, Daily Reminders & Notifications
# ---------------------------------------------------------------------------

DAILY_MOTIVATIONAL_MESSAGES = (
    "Small daily practice creates lasting fluency. Show up for yourself today!",
    "Every sentence you speak builds clarity and confidence—progress beats perfection.",
    "Mistakes are proof that you are stretching your skills. Keep practicing!",
    "Five focused minutes today keeps your English momentum strong tomorrow.",
    "Speak slowly, breathe, and trust your voice—your future self will thank you.",
    "Consistency turns nervous answers into natural conversations.",
    "Celebrate showing up today. Every session moves you closer to mastery!",
)


def _insert_notification(db, notif_type, title, message, dedupe_key, user_id=None):
    """Insert an in-app notification safely for a specific user without duplicates."""
    db.execute(
        """
        INSERT OR IGNORE INTO app_notifications (user_id, notif_type, title, message, dedupe_key)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, notif_type, title, message, dedupe_key),
    )


def _get_daily_motivation(local_date):
    """Return a deterministic encouraging message for the given calendar day."""
    return DAILY_MOTIVATIONAL_MESSAGES[local_date.toordinal() % len(DAILY_MOTIVATIONAL_MESSAGES)]


def _practiced_today(db, local_today, user_id):
    """Return True if this user logged a practice session or completed a plan day today."""
    session_rows = db.execute(
        "SELECT created_at FROM practice_sessions WHERE user_id = ?", (user_id,)
    ).fetchall()
    for row in session_rows:
        dt = _parse_sqlite_timestamp(row["created_at"])
        if dt is not None and dt.date() == local_today:
            return True

    day_rows = db.execute(
        """
        SELECT d.completed_at
        FROM learning_plan_days d
        JOIN learning_plans p ON p.id = d.plan_id
        WHERE p.user_id = ? AND d.completed = 1 AND d.completed_at IS NOT NULL
        """,
        (user_id,),
    ).fetchall()
    for row in day_rows:
        dt = _parse_sqlite_timestamp(row["completed_at"])
        if dt is not None and dt.date() == local_today:
            return True

    return False


def get_reminder_settings(db, user_id):
    """Load this user's daily reminder settings row from SQLite."""
    row = db.execute(
        "SELECT reminder_time, enabled FROM user_reminder_settings WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        return {"reminder_time": "19:00", "enabled": True}
    return {
        "reminder_time": row["reminder_time"] or "19:00",
        "enabled": bool(row["enabled"]),
    }


def sync_daily_notifications(db, user_id):
    """Ensure daily motivation, reminder, or congratulations exist per user without duplicates."""
    now_local = datetime.now().astimezone()
    today = now_local.date()
    today_iso = today.isoformat()
    settings = get_reminder_settings(db, user_id)
    done_today = _practiced_today(db, today, user_id)

    _insert_notification(
        db,
        notif_type="motivation",
        title="Daily Motivation",
        message=_get_daily_motivation(today),
        dedupe_key=f"u{user_id}:motivation:{today_iso}",
        user_id=user_id,
    )

    if done_today:
        _insert_notification(
            db,
            notif_type="congrats",
            title="Daily Practice Complete!",
            message="Congratulations on finishing your practice today. Your streak is going strong!",
            dedupe_key=f"u{user_id}:congrats:{today_iso}",
            user_id=user_id,
        )
    elif settings["enabled"]:
        try:
            rem_h, rem_m = (int(p) for p in settings["reminder_time"].split(":"))
            now_minutes = now_local.hour * 60 + now_local.minute
            rem_minutes = rem_h * 60 + rem_m
            if now_minutes >= rem_minutes:
                _insert_notification(
                    db,
                    notif_type="reminder",
                    title="Time for Today's Practice",
                    message=(
                        f"Your daily reminder ({settings['reminder_time']}) is here. "
                        "Complete a short session today to protect your streak!"
                    ),
                    dedupe_key=f"u{user_id}:reminder:{today_iso}",
                    user_id=user_id,
                )
        except ValueError:
            pass

    db.commit()
    return done_today, settings


def _extract_recent_weakness_snapshot(db, analytics, user_id):
    """Collect this user's real recent mistakes and skill averages for Sarvam plan generation."""
    rows = db.execute(
        """
        SELECT skill_name, ai_feedback_json
        FROM practice_sessions
        WHERE user_id = ? AND ai_feedback_json IS NOT NULL
        ORDER BY id DESC
        LIMIT 6
        """,
        (user_id,),
    ).fetchall()

    recent_mistakes = []
    recent_suggestions = []
    for row in rows:
        try:
            parsed = json.loads(row["ai_feedback_json"])
            if not isinstance(parsed, dict):
                continue
            for m in parsed.get("mistakes", [])[:2]:
                if isinstance(m, str) and m.strip():
                    recent_mistakes.append(m.strip())
            for s in parsed.get("improvement_suggestions", [])[:2]:
                if isinstance(s, str) and s.strip():
                    recent_suggestions.append(s.strip())
        except json.JSONDecodeError:
            continue

    skills_summary = [
        {
            "skill": s["label"],
            "average_score": s["avg_score"],
            "evaluations": s["count"],
        }
        for s in analytics["skills"]
    ]
    return {
        "total_sessions": analytics["total_sessions"],
        "evaluated_sessions": analytics["evaluated_sessions"],
        "overall_average": analytics["avg_score"],
        "current_streak": analytics["current_streak"],
        "skills": skills_summary,
        "weakest_skills": [w["label"] for w in analytics["weakest_skills"]],
        "recent_mistakes": recent_mistakes[:6],
        "recent_suggestions": recent_suggestions[:5],
    }


def generate_7day_plan_with_sarvam(profile):
    """Generate a personalized 7-day English growth plan using Sarvam AI.

    Strictly grounded in the user's real analytics profile (or honest starter profile
    when they have zero history). Never fabricates user scores.
    """
    api_key = app.config.get("SARVAM_API_KEY", "").strip()
    # Use sarvam-105b-conversations for fast, clean 7-day structured JSON without reasoning truncation.
    model_name = "sarvam-105b-conversations"

    if not api_key:
        raise SarvamEvaluationError(
            "Sarvam AI API key is missing. Add SARVAM_API_KEY to your .env file."
        )

    is_new_user = profile["total_sessions"] == 0 or profile["evaluated_sessions"] == 0
    history_note = (
        "This learner has NO evaluated practice history yet. Build an encouraging, "
        "beginner-friendly starter 7-day English plan progressing from self-introduction "
        "to daily conversation, grammar, vocabulary, topic speaking, interview prep, and "
        "final assessment. Do NOT mention fake scores or past mistakes."
        if is_new_user
        else "Personalize all 7 days to directly target the learner's real weakest skills "
        "and recent mistakes below. Be warm, realistic, and motivating."
    )

    system_prompt = (
        "You are SkillMirror, an encouraging English & communication coach. "
        "Create a personalized 7-day learning plan in clear, simple English.\n"
        "Return ONLY valid JSON with keys `title`, `summary`, and `days` (an array of EXACTLY 7 complete objects "
        "for Day 1, Day 2, Day 3, Day 4, Day 5, Day 6, and Day 7).\n"
        "EVERY single day object MUST contain all 7 keys:\n"
        "- `day_number`: integer 1 through 7\n"
        "- `title`: short daily theme title\n"
        "- `focus_skill`: one of Grammar, Vocabulary, Fluency, Sentence formation, Confidence\n"
        "- `goal`: one clear measurable goal for that day (keep concise: 1 sentence)\n"
        "- `instructions`: concise practical instructions (1-2 sentences)\n"
        "- `practice_prompt`: one specific speaking or interview question for that day\n"
        "- `track_slug`: strictly 'english-speaking' or 'interview-preparation'\n\n"
        "Suggested progression (adapt to the learner's real weaknesses):\n"
        "Day 1: Self-introduction and basic speaking | "
        "Day 2: Daily conversations | "
        "Day 3: Grammar improvement | "
        "Day 4: Vocabulary development | "
        "Day 5: Topic-based speaking | "
        "Day 6: Interview preparation (track_slug: interview-preparation) | "
        "Day 7: Final speaking assessment.\n"
        "Never abbreviate, never omit days 4-7, never invent fake past scores or nonexistent mistakes. "
        "Use single quotes inside string values to keep JSON valid."
    )

    user_prompt = (
        f"Learner Context: {history_note}\n\n"
        f"Actual Performance Profile:\n{json.dumps(profile, indent=2)}"
    )

    try:
        client = SarvamAI(api_subscription_key=api_key, timeout=45.0)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        parsed = None
        actual_model = model_name
        last_error = None

        for attempt in range(2):
            response = client.chat.completions_v2(
                model=model_name,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.35 if attempt == 0 else 0.2,
                max_tokens=3000,
            )
            if not getattr(response, "choices", None):
                last_error = "Sarvam AI returned an empty learning plan response."
                continue
            raw_content = getattr(response.choices[0].message, "content", None)
            if not isinstance(raw_content, str) or not raw_content.strip():
                last_error = "Sarvam AI returned an empty learning plan."
                continue
            try:
                candidate = json.loads(_strip_json_fences(raw_content))
            except json.JSONDecodeError:
                last_error = "Sarvam AI returned an invalid plan format. Please try generating again."
                continue

            raw_days = candidate.get("days") if isinstance(candidate, dict) else None
            if not isinstance(raw_days, list) or len(raw_days) < 7:
                last_error = "Sarvam AI returned fewer than 7 days for your plan. Please try again."
                continue

            cleaned_days = []
            valid = True
            for idx in range(7):
                entry = raw_days[idx]
                if not isinstance(entry, dict):
                    valid = False
                    break
                title = _clean_text(entry.get("title") or entry.get("theme") or entry.get("topic"))
                goal = _clean_text(entry.get("goal") or entry.get("objective"))
                instructions = _clean_text(entry.get("instructions") or entry.get("activity") or entry.get("tasks"))
                if not (title and goal and instructions):
                    valid = False
                    break
                slug = _clean_text(entry.get("track_slug")).lower()
                if slug not in PRACTICE_TRACKS:
                    slug = "interview-preparation" if idx == 5 else "english-speaking"
                prompt_text = (
                    _clean_text(entry.get("practice_prompt") or entry.get("prompt") or entry.get("question"))
                    or PRACTICE_TRACKS[slug]["sample_question"]
                )
                cleaned_days.append(
                    {
                        "day_number": idx + 1,
                        "title": title,
                        "focus_skill": _clean_text(entry.get("focus_skill") or entry.get("skill")) or "Confidence",
                        "goal": goal,
                        "instructions": instructions,
                        "practice_prompt": prompt_text,
                        "track_slug": slug,
                    }
                )

            if valid and len(cleaned_days) == 7:
                parsed = candidate
                actual_model = getattr(response, "model", None) or model_name
                break
            last_error = "Sarvam AI returned an incomplete 7-day plan. Please try again."

        if parsed is None:
            raise SarvamEvaluationError(last_error or "Could not generate a complete 7-day plan.")

    except SarvamEvaluationError:
        raise
    except UnauthorizedError as exc:
        raise SarvamEvaluationError(
            "Sarvam AI authentication failed. Please verify SARVAM_API_KEY in your .env file."
        ) from exc
    except ForbiddenError as exc:
        raise SarvamEvaluationError(
            "Access to the configured Sarvam AI model was denied."
        ) from exc
    except TooManyRequestsError as exc:
        raise SarvamEvaluationError(
            "Sarvam AI rate limit reached. Please wait a moment and try again."
        ) from exc
    except (RequestTimeoutError, GatewayTimeoutError, httpx.TimeoutException) as exc:
        raise SarvamEvaluationError(
            "Plan generation timed out. Please try again."
        ) from exc
    except (BadGatewayError, ServiceUnavailableError, InternalServerError, ApiError, httpx.RequestError) as exc:
        app.logger.warning("Sarvam AI plan generation failed: %s", type(exc).__name__)
        raise SarvamEvaluationError(
            "Could not generate your 7-day plan right now. Please try again shortly."
        ) from exc

    plan_title = _clean_text(parsed.get("title")) or "Your 7-Day SkillMirror Growth Plan"
    plan_summary = _clean_text(parsed.get("summary"))
    return {
        "title": plan_title,
        "summary": plan_summary,
        "days": cleaned_days,
        "model": actual_model,
    }


def build_growth_journey_context(db, user_id):
    """Assemble full real state for the signed-in user's My Growth Journey page."""
    done_today, reminder_settings = sync_daily_notifications(db, user_id)
    analytics = build_progress_analytics(db, user_id=user_id)

    plan_row = db.execute(
        """
        SELECT id, title, summary, focus_areas_json, baseline_avg_score, ai_model, created_at
        FROM learning_plans
        WHERE user_id = ? AND is_active = 1
        ORDER BY id DESC
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()

    active_plan = None
    days = []
    today_activity = None
    completed_count = 0
    completion_pct = 0
    improvement_delta = None

    if plan_row is not None:
        focus_areas = []
        if plan_row["focus_areas_json"]:
            try:
                loaded = json.loads(plan_row["focus_areas_json"])
                if isinstance(loaded, list):
                    focus_areas = [str(x) for x in loaded if isinstance(x, str)]
            except json.JSONDecodeError:
                focus_areas = []

        day_rows = db.execute(
            """
            SELECT id, day_number, title, focus_skill, goal, instructions,
                   practice_prompt, track_slug, completed, completed_at
            FROM learning_plan_days
            WHERE plan_id = ?
            ORDER BY day_number ASC
            """,
            (plan_row["id"],),
        ).fetchall()

        for dr in day_rows:
            is_done = bool(dr["completed"])
            if is_done:
                completed_count += 1
            comp_dt = _parse_sqlite_timestamp(dr["completed_at"])
            day_item = {
                "id": dr["id"],
                "day_number": dr["day_number"],
                "title": dr["title"],
                "focus_skill": dr["focus_skill"],
                "goal": dr["goal"],
                "instructions": dr["instructions"],
                "practice_prompt": dr["practice_prompt"],
                "track_slug": dr["track_slug"],
                "track_title": PRACTICE_TRACKS.get(dr["track_slug"], PRACTICE_TRACKS["english-speaking"])["title"],
                "completed": is_done,
                "completed_label": comp_dt.strftime("%b %d") if comp_dt else None,
            }
            days.append(day_item)
            if today_activity is None and not is_done:
                today_activity = day_item

        if today_activity is None and days:
            today_activity = days[-1]

        completion_pct = round((completed_count / len(days)) * 100) if days else 0

        # Compute real overall improvement since plan baseline (never fabricated).
        baseline = plan_row["baseline_avg_score"]
        plan_created_dt = _parse_sqlite_timestamp(plan_row["created_at"])
        if baseline is not None and plan_created_dt is not None:
            post_scores = []
            session_rows = db.execute(
                "SELECT ai_feedback_json, created_at FROM practice_sessions WHERE user_id = ? AND ai_feedback_json IS NOT NULL",
                (user_id,),
            ).fetchall()
            for sr in session_rows:
                s_dt = _parse_sqlite_timestamp(sr["created_at"])
                if s_dt is None or s_dt < plan_created_dt:
                    continue
                try:
                    parsed = json.loads(sr["ai_feedback_json"])
                    norm = _validate_evaluation_payload(parsed)
                    vals = [
                        v["score"]
                        for v in norm.get("categories", {}).values()
                        if isinstance(v, dict) and isinstance(v.get("score"), (int, float))
                    ]
                    if vals:
                        post_scores.append(sum(vals) / len(vals))
                except (json.JSONDecodeError, SarvamEvaluationError):
                    continue
            if post_scores:
                post_avg = sum(post_scores) / len(post_scores)
                improvement_delta = round(post_avg - float(baseline), 1)

        plan_dt = _parse_sqlite_timestamp(plan_row["created_at"])
        active_plan = {
            "id": plan_row["id"],
            "title": plan_row["title"],
            "summary": plan_row["summary"],
            "focus_areas": focus_areas,
            "baseline_avg_score": baseline,
            "ai_model": plan_row["ai_model"],
            "created_label": plan_dt.strftime("%b %d, %Y") if plan_dt else str(plan_row["created_at"] or ""),
        }

    # Fetch notifications for this user only (newest first)
    notif_rows = db.execute(
        """
        SELECT id, notif_type, title, message, is_read, created_at
        FROM app_notifications
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT 12
        """,
        (user_id,),
    ).fetchall()
    notifications = []
    unread_count = 0
    for nr in notif_rows:
        is_read = bool(nr["is_read"])
        if not is_read:
            unread_count += 1
        n_dt = _parse_sqlite_timestamp(nr["created_at"])
        notifications.append(
            {
                "id": nr["id"],
                "type": nr["notif_type"],
                "title": nr["title"],
                "message": nr["message"],
                "is_read": is_read,
                "time_label": n_dt.strftime("%b %d · %I:%M %p") if n_dt else "",
            }
        )

    today_local = datetime.now().astimezone().date()
    return {
        "active_plan": active_plan,
        "days": days,
        "today_activity": today_activity,
        "completed_count": completed_count,
        "total_days": len(days),
        "completion_pct": completion_pct,
        "improvement_delta": improvement_delta,
        "current_streak": analytics["current_streak"],
        "avg_score": analytics["avg_score"],
        "total_sessions": analytics["total_sessions"],
        "evaluated_sessions": analytics["evaluated_sessions"],
        "weakest_skills": analytics["weakest_skills"],
        "done_today": done_today,
        "daily_motivation": _get_daily_motivation(today_local),
        "reminder_settings": reminder_settings,
        "notifications": notifications,
        "unread_count": unread_count,
    }


@app.route("/journey")
@login_required
def growth_journey():
    """Render the My Growth Journey page with per-user 7-day plan, reminders, and notifications."""
    ctx = build_growth_journey_context(get_db(), g.current_user["id"])
    return render_template(
        "journey.html",
        journey=ctx,
        plan_error=request.args.get("error", ""),
        plan_notice=request.args.get("notice", ""),
    )


@app.route("/journey/generate", methods=["POST"])
@login_required
def generate_journey_plan():
    """Generate and save a new personalized 7-day learning plan for the signed-in user."""
    db = get_db()
    uid = g.current_user["id"]
    analytics = build_progress_analytics(db, user_id=uid)
    profile = _extract_recent_weakness_snapshot(db, analytics, uid)

    try:
        generated = generate_7day_plan_with_sarvam(profile)
    except SarvamEvaluationError as exc:
        return redirect(url_for("growth_journey", error=str(exc)))

    focus_areas = [w["label"] for w in analytics["weakest_skills"]]
    baseline = analytics["avg_score"]

    # Deactivate prior plans for THIS user only.
    db.execute("UPDATE learning_plans SET is_active = 0 WHERE user_id = ? AND is_active = 1", (uid,))
    plan_id = insert_returning_id(
        db,
        """
        INSERT INTO learning_plans (user_id, title, summary, focus_areas_json, baseline_avg_score, ai_model, is_active)
        VALUES (?, ?, ?, ?, ?, ?, 1)
        """,
        (
            uid,
            generated["title"],
            generated["summary"],
            json.dumps(focus_areas),
            baseline,
            generated["model"],
        ),
    )

    for day in generated["days"]:
        db.execute(
            """
            INSERT INTO learning_plan_days (
                plan_id, day_number, title, focus_skill, goal,
                instructions, practice_prompt, track_slug, completed
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                plan_id,
                day["day_number"],
                day["title"],
                day["focus_skill"],
                day["goal"],
                day["instructions"],
                day["practice_prompt"],
                day["track_slug"],
            ),
        )

    _insert_notification(
        db,
        notif_type="plan",
        title="New 7-Day Growth Plan Ready",
        message=f"'{generated['title']}' has been created and saved. Start Day 1 whenever you are ready!",
        dedupe_key=f"u{uid}:plan_created:{plan_id}",
        user_id=uid,
    )
    db.commit()
    return redirect(url_for("growth_journey", notice="Your personalized 7-day learning plan is ready!"))


@app.route("/journey/day/<int:day_id>/toggle", methods=["POST"])
@login_required
def toggle_journey_day(day_id):
    """Toggle a day's completed status persistently only if owned by the signed-in user."""
    db = get_db()
    uid = g.current_user["id"]
    row = db.execute(
        """
        SELECT d.id, d.plan_id, d.day_number, d.title, d.completed
        FROM learning_plan_days d
        JOIN learning_plans p ON p.id = d.plan_id
        WHERE d.id = ? AND p.user_id = ?
        """,
        (day_id, uid),
    ).fetchone()
    if row is None:
        if request.is_json:
            return jsonify({"error": "Not found."}), 404
        return redirect(url_for("growth_journey"))

    new_completed = 0 if row["completed"] else 1
    db.execute(
        """
        UPDATE learning_plan_days
        SET completed = ?, completed_at = CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE NULL END
        WHERE id = ?
        """,
        (new_completed, new_completed, day_id),
    )

    if new_completed == 1:
        today_iso = datetime.now().astimezone().date().isoformat()
        _insert_notification(
            db,
            notif_type="congrats",
            title="Daily Practice Complete!",
            message=f"Congratulations on completing Day {row['day_number']}: {row['title']}!",
            dedupe_key=f"u{uid}:congrats:{today_iso}",
            user_id=uid,
        )

    db.commit()
    if new_completed == 1:
        try:
            sync_user_achievements(db, uid)
        except Exception:
            pass
    if request.is_json:
        ctx = build_growth_journey_context(db, uid)
        return jsonify(
            {
                "completed": bool(new_completed),
                "completed_count": ctx["completed_count"],
                "completion_pct": ctx["completion_pct"],
            }
        )
    return redirect(url_for("growth_journey"))


@app.route("/journey/reminders", methods=["POST"])
@login_required
def update_journey_reminders():
    """Save customizable daily practice reminder time for the signed-in user."""
    raw_time = request.form.get("reminder_time", "19:00").strip()
    if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", raw_time):
        return redirect(url_for("growth_journey", error="Please enter a valid time (HH:MM)."))

    enabled = 1 if request.form.get("enabled") == "on" else 0
    db = get_db()
    uid = g.current_user["id"]
    db.execute(
        """
        INSERT INTO user_reminder_settings (user_id, reminder_time, enabled, updated_at)
        VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(user_id) DO UPDATE SET
            reminder_time = excluded.reminder_time,
            enabled = excluded.enabled,
            updated_at = CURRENT_TIMESTAMP
        """,
        (uid, raw_time, enabled),
    )
    db.commit()
    msg = (
        f"Daily reminder saved for {raw_time}."
        if enabled
        else "Daily reminders paused."
    )
    return redirect(url_for("growth_journey", notice=msg))


@app.route("/api/notifications")
@api_login_required
def get_notifications_api():
    """Sync and return this user's in-app notifications without creating duplicates."""
    db = get_db()
    uid = g.current_user["id"]
    done_today, settings = sync_daily_notifications(db, uid)
    rows = db.execute(
        """
        SELECT id, notif_type, title, message, is_read, created_at
        FROM app_notifications
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT 12
        """,
        (uid,),
    ).fetchall()
    items = []
    unread = 0
    for nr in rows:
        is_read = bool(nr["is_read"])
        if not is_read:
            unread += 1
        dt = _parse_sqlite_timestamp(nr["created_at"])
        items.append(
            {
                "id": nr["id"],
                "type": nr["notif_type"],
                "title": nr["title"],
                "message": nr["message"],
                "is_read": is_read,
                "time_label": dt.strftime("%b %d · %I:%M %p") if dt else "",
            }
        )
    resp = jsonify(
        {
            "notifications": items,
            "unread_count": unread,
            "done_today": done_today,
            "reminder_settings": settings,
        }
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@app.route("/api/notifications/<int:notif_id>/read", methods=["POST"])
@api_login_required
def mark_notification_read(notif_id):
    """Mark a single notification owned by this user as read."""
    db = get_db()
    db.execute(
        "UPDATE app_notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
        (notif_id, g.current_user["id"]),
    )
    db.commit()
    return jsonify({"status": "ok"}), 200


@app.route("/api/notifications/read-all", methods=["POST"])
@api_login_required
def mark_all_notifications_read():
    """Mark all of this user's in-app notifications as read."""
    db = get_db()
    db.execute(
        "UPDATE app_notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0",
        (g.current_user["id"],),
    )
    db.commit()
    return jsonify({"status": "ok"}), 200


# ---------------------------------------------------------------------------
# Health Check Route
# ---------------------------------------------------------------------------

@app.route("/health")
def health_check():
    """Verify server and database health without exposing secret values or paths."""
    try:
        db = get_db()
        db.execute("SELECT 1").fetchone()
        if is_postgres(db):
            journal_mode = "mvcc"
            fk_enabled = True
            row = db.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations;").fetchone()
            schema_version = int(row[0]) if row else 0
        else:
            journal_mode = db.execute("PRAGMA journal_mode;").fetchone()[0]
            fk_enabled = bool(db.execute("PRAGMA foreign_keys;").fetchone()[0])
            schema_version = db.execute("PRAGMA user_version;").fetchone()[0]
        return (
            jsonify(
                {
                    "status": "ok",
                    "database": "connected",
                    "database_backend": app.config.get("DATABASE_BACKEND", "sqlite"),
                    "journal_mode": journal_mode,
                    "foreign_keys": fk_enabled,
                    "schema_version": schema_version,
                    "sarvam_configured": bool(app.config.get("SARVAM_API_KEY")),
                }
            ),
            200,
        )
    except DB_ERRORS as exc:
        app.logger.error("Database health check failed: %s", type(exc).__name__)
        return jsonify({"status": "error", "database": "disconnected"}), 500


@app.route("/audio/<filename>")
@login_required
def serve_protected_audio(filename):
    """Serve voice recordings strictly to the authenticated student who owns them."""
    safe_name = os.path.basename(filename or "")
    if not safe_name or safe_name != filename or safe_name.startswith("."):
        abort(404)

    db = get_db()
    uid = g.current_user["id"]
    owns_english = db.execute(
        "SELECT 1 FROM practice_sessions WHERE audio_filename = ? AND user_id = ? LIMIT 1",
        (safe_name, uid),
    ).fetchone()
    owns_interview = db.execute(
        """
        SELECT 1
        FROM interview_questions q
        JOIN interview_sessions s ON s.id = q.session_id
        WHERE q.audio_filename = ? AND s.user_id = ?
        LIMIT 1
        """,
        (safe_name, uid),
    ).fetchone()

    if not (owns_english or owns_interview):
        abort(404)

    resp = send_from_directory(app.config["AUDIO_UPLOAD_FOLDER"], safe_name)
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


from interview import init_interview_db, interview_bp
from achievements import achievements_bp, init_achievements_db, sync_user_achievements

app.register_blueprint(interview_bp)
app.register_blueprint(achievements_bp)

# Initialize database schema according to active backend (PostgreSQL / Neon vs SQLite dev).
os.makedirs(app.config["AUDIO_UPLOAD_FOLDER"], exist_ok=True)
if app.config.get("DATABASE_BACKEND") == "postgresql":
    from migrations.postgres_schema import init_postgres_db
    init_postgres_db(app.config["DATABASE_URL"])
else:
    init_auth_db(app.config["DATABASE_PATH"])
    init_db()
    init_interview_db(app.config["DATABASE_PATH"])
    init_achievements_db(app.config["DATABASE_PATH"])
    run_pending_migrations(app.config["DATABASE_PATH"], auto_backup=True)
    ensure_isolation_indexes(app.config["DATABASE_PATH"])


if __name__ == "__main__":
    app.run(
        host=app.config.get("HOST", "127.0.0.1"),
        port=int(app.config.get("PORT", 5000)),
        debug=bool(app.config.get("DEBUG", False)),
    )
