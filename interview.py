"""Independent AI-Powered Interview Preparation Module for SkillMirror.

Logically isolated from English Speaking Practice:
- Uses dedicated SQLite tables (`interview_sessions`, `interview_questions`,
  `interview_plans`, `interview_plan_days`, `interview_reminder_settings`,
  `interview_notifications`).
- Separate mock interview audio experience (Sarvam Bulbul v4 Flash TTS +
  Sarvam Saaras v4 STT with editable transcript).
- Separate 7-dimension technical + behavioral AI evaluation (never evaluates
  technical correctness using grammar/fluency alone).
- Separate 7-day placement growth journey, progress dashboard, streaks,
  and daily reminder notifications.

Security note:
`SARVAM_API_KEY` is read strictly from `current_app.config` on the backend.
"""

import base64
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
import re
import sqlite3
import uuid

import httpx
from db import get_db as db_get_db, insert_returning_id
from flask import (
    Blueprint,
    Response,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from auth import api_login_required, login_required
from achievements import sync_user_achievements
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

interview_bp = Blueprint("interview", __name__, url_prefix="/interview")

INTERVIEW_TYPES = ("HR", "Technical", "Coding", "Managerial")
DIFFICULTY_LEVELS = ("Beginner", "Intermediate", "Advanced")
EXPERIENCE_LEVELS = ("Fresher", "Experienced")

SUGGESTED_ROLES = (
    "Software Engineer",
    "Full-Stack Developer",
    "Python Developer",
    "Frontend Developer",
    "Data Analyst",
    "Machine Learning Engineer",
)

INTERVIEW_CRITERIA = (
    ("technical_correctness", "Technical Correctness"),
    ("answer_relevance", "Answer Relevance"),
    ("communication", "Communication"),
    ("grammar", "Grammar"),
    ("confidence", "Confidence Indicators"),
    ("problem_solving", "Problem-Solving Approach"),
    ("answer_structure", "Answer Structure"),
)

INTERVIEW_MOTIVATION = (
    "Every mock answer sharpens your structure and technical clarity. Keep practicing!",
    "Strong interviews come from thinking out loud clearly—practice one scenario today.",
    "Break tough questions into assumptions, trade-offs, and outcomes.",
    "Reviewing missed points today turns them into winning answers tomorrow.",
    "Confidence grows with honest technical reps—stay consistent!",
    "Explain your projects like a story: problem, your decisions, and measurable result.",
)

ALLOWED_AUDIO_EXT = {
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

MIME_TO_EXT = {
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


class InterviewAIError(Exception):
    """Raised when an Interview Preparation AI/TTS/STT call fails cleanly."""


# ---------------------------------------------------------------------------
# Independent Database Setup & Helpers
# ---------------------------------------------------------------------------

def init_interview_db(db_path):
    """Create independent Interview Preparation tables inside the existing SQLite DB."""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_role TEXT NOT NULL,
                company_name TEXT,
                experience_level TEXT NOT NULL,
                interview_type TEXT NOT NULL,
                difficulty TEXT NOT NULL,
                total_questions INTEGER NOT NULL DEFAULT 5,
                status TEXT NOT NULL DEFAULT 'in_progress',
                overall_score REAL,
                readiness_label TEXT,
                completion_summary TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_questions (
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
                duration_seconds REAL,
                evaluation_json TEXT,
                overall_score REAL,
                ai_model TEXT,
                evaluation_error TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                answered_at TIMESTAMP,
                FOREIGN KEY (session_id) REFERENCES interview_sessions(id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_role TEXT NOT NULL,
                experience_level TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT,
                focus_topics_json TEXT,
                baseline_score REAL,
                ai_model TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_plan_days (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER NOT NULL,
                day_number INTEGER NOT NULL,
                title TEXT NOT NULL,
                focus_area TEXT,
                interview_type TEXT NOT NULL DEFAULT 'Technical',
                goal TEXT NOT NULL,
                instructions TEXT NOT NULL,
                practice_prompt TEXT,
                completed INTEGER NOT NULL DEFAULT 0,
                completed_at TIMESTAMP,
                UNIQUE(plan_id, day_number),
                FOREIGN KEY (plan_id) REFERENCES interview_plans(id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_reminder_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                reminder_time TEXT NOT NULL DEFAULT '20:00',
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interview_notifications (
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
            INSERT OR IGNORE INTO interview_reminder_settings (id, reminder_time, enabled)
            VALUES (1, '20:00', 1);
            """
        )
        # Non-destructive user_id ownership migrations for independent Interview tables.
        for tbl in ("interview_sessions", "interview_plans", "interview_notifications"):
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "user_id" not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN user_id INTEGER;")
        conn.commit()


def _get_db():
    """Reuse the centralized request-scoped database connection (WAL, FK, busy_timeout)."""
    return db_get_db()


def _clean_text(val):
    return val.strip() if isinstance(val, str) else ""


def _clean_score(val):
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        s = int(round(val))
        if 1 <= s <= 10:
            return s
    return None


def _clean_list(val):
    if isinstance(val, list):
        return [x.strip() for x in val if isinstance(x, str) and x.strip()]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def _strip_json_fences(raw):
    cleaned = raw.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else cleaned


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


def _get_client(timeout=45.0):
    api_key = current_app.config.get("SARVAM_API_KEY", "").strip()
    if not api_key:
        raise InterviewAIError(
            "Sarvam AI API key is missing. Add SARVAM_API_KEY to your .env file."
        )
    return SarvamAI(api_subscription_key=api_key, timeout=timeout)


def _map_sarvam_error(exc, context="request"):
    if isinstance(exc, UnauthorizedError):
        return f"Sarvam AI authentication failed during {context}. Verify SARVAM_API_KEY in .env."
    if isinstance(exc, ForbiddenError):
        return f"Access to the Sarvam AI service was denied during {context}."
    if isinstance(exc, PaymentRequiredError):
        return "Your Sarvam AI account has insufficient credits or requires active billing."
    if isinstance(exc, TooManyRequestsError):
        return "Sarvam AI rate limit reached. Please wait a moment and try again."
    if isinstance(exc, (RequestTimeoutError, GatewayTimeoutError, httpx.TimeoutException)):
        return f"Sarvam AI timed out during {context}. Please try again."
    if isinstance(exc, (BadGatewayError, ServiceUnavailableError, InternalServerError)):
        return "Sarvam AI is temporarily unavailable. Please try again shortly."
    if isinstance(exc, (BadRequestError, UnprocessableEntityError)):
        return f"Sarvam AI rejected the {context} payload. Please try again."
    if isinstance(exc, httpx.RequestError):
        return "Could not connect to Sarvam AI. Please check your internet connection."
    if isinstance(exc, ApiError):
        return f"Sarvam AI returned an error (HTTP {exc.status_code}). Please try again."
    return f"Sarvam AI {context} failed. Please try again."


def _readiness_from_score(score):
    if score is None:
        return "Not Assessed Yet", "neutral"
    if score >= 8.0:
        return "Strong / Interview Ready", "strong"
    if score >= 6.5:
        return "Ready with Minor Polish", "developing"
    if score >= 4.5:
        return "Developing", "developing"
    return "Needs Focused Prep", "focus"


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
    count = 0
    while cursor in unique:
        count += 1
        cursor -= timedelta(days=1)
    return count


# ---------------------------------------------------------------------------
# Notifications Engine (Completely Separate from English Speaking!)
# ---------------------------------------------------------------------------

def _insert_interview_notification(db, notif_type, title, message, dedupe_key, user_id=None):
    db.execute(
        """
        INSERT OR IGNORE INTO interview_notifications (user_id, notif_type, title, message, dedupe_key)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, notif_type, title, message, dedupe_key),
    )


def _interview_practiced_today(db, today, user_id):
    for row in db.execute(
        """
        SELECT q.answered_at
        FROM interview_questions q
        JOIN interview_sessions s ON s.id = q.session_id
        WHERE s.user_id = ? AND q.answered_at IS NOT NULL
        """,
        (user_id,),
    ).fetchall():
        dt = _parse_ts(row["answered_at"])
        if dt and dt.date() == today:
            return True
    for row in db.execute(
        """
        SELECT d.completed_at
        FROM interview_plan_days d
        JOIN interview_plans p ON p.id = d.plan_id
        WHERE p.user_id = ? AND d.completed = 1 AND d.completed_at IS NOT NULL
        """,
        (user_id,),
    ).fetchall():
        dt = _parse_ts(row["completed_at"])
        if dt and dt.date() == today:
            return True
    return False


def get_interview_reminder_settings(db, user_id):
    row = db.execute(
        "SELECT reminder_time, enabled FROM user_interview_reminder_settings WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        return {"reminder_time": "20:00", "enabled": True}
    return {"reminder_time": row["reminder_time"] or "20:00", "enabled": bool(row["enabled"])}


def sync_interview_notifications(db, user_id):
    now_local = datetime.now().astimezone()
    today = now_local.date()
    today_iso = today.isoformat()
    settings = get_interview_reminder_settings(db, user_id)
    done_today = _interview_practiced_today(db, today, user_id)

    _insert_interview_notification(
        db,
        "motivation",
        "Daily Interview Tip",
        INTERVIEW_MOTIVATION[today.toordinal() % len(INTERVIEW_MOTIVATION)],
        f"u{user_id}:int_motivation:{today_iso}",
        user_id=user_id,
    )

    if done_today:
        _insert_interview_notification(
            db,
            "congrats",
            "Interview Prep Complete Today!",
            "Great work completing Interview Preparation today. Your interview streak is active!",
            f"u{user_id}:int_congrats:{today_iso}",
            user_id=user_id,
        )
    elif settings["enabled"]:
        try:
            rh, rm = (int(x) for x in settings["reminder_time"].split(":"))
            if now_local.hour * 60 + now_local.minute >= rh * 60 + rm:
                _insert_interview_notification(
                    db,
                    "reminder",
                    "Interview Practice Reminder",
                    (
                        f"Your interview reminder ({settings['reminder_time']}) is here. "
                        "Run a quick mock question to stay placement-ready!"
                    ),
                    f"u{user_id}:int_reminder:{today_iso}",
                    user_id=user_id,
                )
        except ValueError:
            pass
    db.commit()
    return done_today, settings


# ---------------------------------------------------------------------------
# Sarvam AI Engines: Questions, TTS, STT, Technical Evaluation, 7-Day Plan
# ---------------------------------------------------------------------------

def generate_interview_questions_with_sarvam(
    job_role, company_name, experience_level, interview_type, difficulty, count=5
):
    """Generate role-specific AI practice questions with honest sourcing labels.

    NOTE: Live external company-interview scraping is not configured in this
    runtime, so every generated question is explicitly marked `ai_generated`
    and never misrepresented as a verified real company interview question.
    """
    client = _get_client(timeout=45.0)
    today_str = date.today().isoformat()
    company_ctx = (
        f"Target company context (style/domain only — do NOT claim questions were literally asked there): {company_name}."
        if company_name
        else "No specific company provided; target current industry hiring expectations."
    )
    type_guidance = {
        "HR": "Include HR, motivation, culture-fit, behavioural (STAR), and career-goal questions.",
        "Technical": "Include core technical concepts, architecture/design, current tools/technologies, debugging, and project deep-dive questions.",
        "Coding": "Include practical coding challenges, DSA (arrays/trees/graphs/hashing/DP/complexity), and algorithmic problem-solving questions.",
        "Managerial": "Include leadership, stakeholder conflict, prioritization, project ownership, mentoring, and situational questions.",
    }.get(interview_type, "Mix technical, project, situational, and behavioural interview questions.")

    system_prompt = (
        "You are a senior technical interviewer designing realistic mock interview questions "
        "reflecting modern hiring expectations and current technologies.\n"
        "Return ONLY valid JSON: {\"questions\": [{\"question_text\": \"...\", "
        "\"category\": \"HR|Technical|Coding|DSA|Project|Situational|Behavioural\", "
        "\"topic_tag\": \"short 2-4 word topic like SQL Indexing or STAR Conflict\"}]}.\n"
        f"Produce EXACTLY {count} distinct, crisp, practical questions. "
        "NEVER claim a question was leaked from or actually asked at any company. "
        "Use single quotes inside string values."
    )
    user_prompt = (
        f"Job Role: {job_role}\n"
        f"Experience Level: {experience_level}\n"
        f"Interview Type: {interview_type}\n"
        f"Difficulty: {difficulty}\n"
        f"{company_ctx}\n"
        f"Guidance: {type_guidance}\n"
        f"Question Count: {count}"
    )

    try:
        resp = client.chat.completions_v2(
            model="sarvam-105b-conversations",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.55,
            max_tokens=2200,
        )
    except Exception as exc:
        if isinstance(exc, InterviewAIError):
            raise
        raise InterviewAIError(_map_sarvam_error(exc, "question generation")) from exc

    if not getattr(resp, "choices", None):
        raise InterviewAIError("Sarvam AI returned an empty question list. Please try again.")
    raw = getattr(resp.choices[0].message, "content", "") or ""
    try:
        parsed = json.loads(_strip_json_fences(raw))
    except json.JSONDecodeError as exc:
        raise InterviewAIError("Sarvam AI returned an invalid question format. Please try again.") from exc

    items = parsed.get("questions") if isinstance(parsed, dict) else None
    if not isinstance(items, list) or not items:
        raise InterviewAIError("Sarvam AI did not return any interview questions. Please try again.")

    results = []
    label_suffix = f" ({company_name} style)" if company_name else ""
    for item in items[:count]:
        if not isinstance(item, dict):
            continue
        q_text = _clean_text(item.get("question_text") or item.get("question"))
        if not q_text:
            continue
        category = _clean_text(item.get("category")) or interview_type
        topic_tag = _clean_text(item.get("topic_tag") or item.get("topic")) or f"{interview_type} Fundamentals"
        results.append(
            {
                "question_text": q_text,
                "category": category,
                "topic_tag": topic_tag[:60],
                "source_type": "ai_generated",
                "source_label": f"AI-generated practice question{label_suffix} — not a verified company report",
                "source_url": None,
                "source_date": today_str,
            }
        )

    if not results:
        raise InterviewAIError("Could not parse valid interview questions. Please try again.")
    return results


def synthesize_question_tts(text):
    """Convert an interview question into MP3 audio via Sarvam Bulbul v4 Flash."""
    clean = _clean_text(text)[:2400]
    if not clean:
        raise InterviewAIError("Question text is empty.")
    client = _get_client(timeout=30.0)
    tts_model = current_app.config.get("SARVAM_TTS_MODEL", "bulbul:v4-flash")
    speaker = current_app.config.get("SARVAM_TTS_SPEAKER", "dev_en_conversational")

    try:
        resp = client.text_to_speech.convert(
            text=clean,
            language_code="en-IN",
            model=tts_model,
            speaker=speaker,
            output_audio_codec="mp3",
            pace=1.0,
        )
    except Exception as exc:
        if isinstance(exc, InterviewAIError):
            raise
        raise InterviewAIError(_map_sarvam_error(exc, "text-to-speech")) from exc

    audios = getattr(resp, "audios", None) or []
    if not audios:
        raise InterviewAIError("Sarvam TTS returned no audio data.")
    return base64.b64decode(audios[0])


def transcribe_interview_audio(audio_bytes, filename, mime_type):
    """Transcribe a recorded mock interview answer using Sarvam Saaras v4."""
    if not audio_bytes:
        raise InterviewAIError("Recorded audio is empty. Please try again.")
    client = _get_client(timeout=45.0)
    stt_model = current_app.config.get("SARVAM_STT_MODEL", "saaras:v4")
    try:
        resp = client.speech_to_text.transcribe(
            file=(filename, io.BytesIO(audio_bytes), mime_type),
            model=stt_model,
            mode="transcribe",
            language_code="en-IN",
        )
    except Exception as exc:
        if isinstance(exc, InterviewAIError):
            raise
        raise InterviewAIError(_map_sarvam_error(exc, "speech transcription")) from exc

    transcript = _clean_text(getattr(resp, "transcript", ""))
    if not transcript:
        raise InterviewAIError(
            "No clear speech was detected. Speak closer to the microphone and try again."
        )
    return transcript, stt_model


def evaluate_interview_answer_with_sarvam(session_info, question_row, answer_text):
    """Evaluate an interview answer on technical correctness + 6 other real criteria.

    Explicitly separates technical accuracy from grammar/fluency.
    """
    client = _get_client(timeout=45.0)
    model_name = current_app.config.get("SARVAM_MODEL", "sarvam-105b").strip() or "sarvam-105b"

    system_prompt = (
        "You are a strict, fair, and constructive senior hiring interviewer evaluating a candidate's answer.\n\n"
        "CRITICAL EVALUATION RULES:\n"
        "1. NEVER evaluate `technical_correctness` using grammar or fluency alone! A grammatically polished "
        "answer with wrong technical facts, missing time complexity, or hand-waving MUST score LOW on "
        "`technical_correctness` and `problem_solving`. Conversely, a technically solid answer with minor "
        "grammar slips should still score HIGH on `technical_correctness`.\n"
        "2. Evaluate strictly what appears inside <candidate_answer>. Never invent mistakes, technologies, "
        "or project claims not in the answer.\n"
        "3. Score all 7 dimensions honestly from 1 to 10 (1 = very weak/wrong/off-topic, 10 = outstanding).\n"
        "4. If the answer is very short or off-topic, score honestly low and explain what key points are missing.\n"
        "5. Provide a strong, role-appropriate `strong_sample_answer` directly answering <question>.\n"
        "6. Return ONLY valid JSON with these exact keys (use single quotes inside text):\n"
        "{\n"
        '  "overall_feedback": "2-3 sentence honest hiring-manager summary",\n'
        '  "scores": {\n'
        '    "technical_correctness": 1,\n'
        '    "answer_relevance": 1,\n'
        '    "communication": 1,\n'
        '    "grammar": 1,\n'
        '    "confidence": 1,\n'
        '    "problem_solving": 1,\n'
        '    "answer_structure": 1\n'
        "  },\n"
        '  "criteria_feedback": {\n'
        '    "technical_correctness": "specific factual/technical accuracy critique",\n'
        '    "answer_relevance": "did it directly answer the question?",\n'
        '    "communication": "clarity and conciseness",\n'
        '    "grammar": "real grammar observations only",\n'
        '    "confidence": "evidence of ownership, decisiveness, or hesitation",\n'
        '    "problem_solving": "reasoning, edge cases, trade-offs, complexity",\n'
        '    "answer_structure": "e.g., STAR flow or logical technical breakdown"\n'
        "  },\n"
        '  "mistakes": ["specific technical or communication mistake citing candidate words"],\n'
        '  "missing_points": ["important concept, metric, or step the candidate omitted"],\n'
        '  "suggested_improvements": ["concrete actionable improvement"],\n'
        '  "strong_sample_answer": "concise, impressive sample answer tailored to the role & level"\n'
        "}"
    )

    user_prompt = (
        f"<job_role>{session_info['job_role']}</job_role>\n"
        f"<experience_level>{session_info['experience_level']}</experience_level>\n"
        f"<interview_type>{session_info['interview_type']}</interview_type>\n"
        f"<difficulty>{session_info['difficulty']}</difficulty>\n"
        f"<question_category>{question_row['category'] or session_info['interview_type']}</question_category>\n"
        f"<topic_tag>{question_row['topic_tag'] or 'General'}</topic_tag>\n"
        f"<question>{question_row['question_text']}</question>\n\n"
        f"<candidate_answer>\n{answer_text}\n</candidate_answer>"
    )

    try:
        resp = client.chat.completions_v2(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            reasoning_effort="low",
            temperature=0.2,
            max_tokens=2800,
        )
    except Exception as exc:
        if isinstance(exc, InterviewAIError):
            raise
        raise InterviewAIError(_map_sarvam_error(exc, "answer evaluation")) from exc

    if not getattr(resp, "choices", None):
        raise InterviewAIError("Sarvam AI returned an empty evaluation response.")
    raw = getattr(resp.choices[0].message, "content", "") or ""
    try:
        parsed = json.loads(_strip_json_fences(raw))
    except json.JSONDecodeError:
        # One clean retry with non-reasoning model if JSON syntax glitched.
        try:
            retry_resp = client.chat.completions_v2(
                model="sarvam-105b-conversations",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=2800,
            )
            parsed = json.loads(_strip_json_fences(retry_resp.choices[0].message.content or ""))
            resp = retry_resp
        except Exception as exc:
            raise InterviewAIError("Sarvam AI returned an invalid evaluation format. Please retry.") from exc

    if not isinstance(parsed, dict):
        raise InterviewAIError("Unexpected evaluation payload from Sarvam AI.")

    scores_raw = parsed.get("scores") if isinstance(parsed.get("scores"), dict) else {}
    fb_raw = parsed.get("criteria_feedback") if isinstance(parsed.get("criteria_feedback"), dict) else {}

    criteria = []
    valid_scores = []
    for key, label in INTERVIEW_CRITERIA:
        s = _clean_score(scores_raw.get(key))
        if s is not None:
            valid_scores.append(s)
        criteria.append(
            {
                "key": key,
                "label": label,
                "score": s,
                "feedback": _clean_text(fb_raw.get(key)),
            }
        )

    overall_score = round(sum(valid_scores) / len(valid_scores), 1) if valid_scores else None
    result = {
        "overall_feedback": _clean_text(parsed.get("overall_feedback")),
        "overall_score": overall_score,
        "criteria": criteria,
        "scores_map": {c["key"]: c["score"] for c in criteria},
        "mistakes": _clean_list(parsed.get("mistakes")),
        "missing_points": _clean_list(parsed.get("missing_points")),
        "suggested_improvements": _clean_list(parsed.get("suggested_improvements")),
        "strong_sample_answer": _clean_text(parsed.get("strong_sample_answer")),
    }
    actual_model = getattr(resp, "model", None) or model_name
    return result, overall_score, actual_model


def generate_interview_plan_with_sarvam(job_role, experience_level, progress_summary):
    """Generate a separate 7-day placement preparation plan via Sarvam AI."""
    client = _get_client(timeout=45.0)
    system_prompt = (
        "You are a senior career & placement coach creating a personalized 7-day interview prep plan.\n"
        "Return ONLY valid JSON with keys `title`, `summary`, and `days` (array of EXACTLY 7 objects for day_number 1..7).\n"
        "Each day object MUST contain: day_number, title, focus_area, interview_type "
        "('HR'|'Technical'|'Coding'|'Managerial'), goal, instructions, practice_prompt.\n"
        "Progression across 7 days:\n"
        "Day 1: HR preparation | Day 2: Technical preparation | Day 3: Coding practice | "
        "Day 4: DSA | Day 5: Project explanation | Day 6: Full mock interview | Day 7: Final assessment.\n"
        "Adapt strictly to the selected job role and real performance summary. Never invent fake scores. "
        "Keep fields concise (1 sentence each) and use single quotes inside text."
    )
    user_prompt = (
        f"Job Role: {job_role}\n"
        f"Experience Level: {experience_level}\n"
        f"Actual Interview Progress Summary:\n{json.dumps(progress_summary)}"
    )

    try:
        resp = client.chat.completions_v2(
            model="sarvam-105b-conversations",
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.35,
            max_tokens=3000,
        )
    except Exception as exc:
        if isinstance(exc, InterviewAIError):
            raise
        raise InterviewAIError(_map_sarvam_error(exc, "placement plan generation")) from exc

    raw = getattr(resp.choices[0].message, "content", "") or ""
    try:
        parsed = json.loads(_strip_json_fences(raw))
    except json.JSONDecodeError as exc:
        raise InterviewAIError("Could not parse placement plan JSON. Please try again.") from exc

    raw_days = parsed.get("days") if isinstance(parsed, dict) else None
    if not isinstance(raw_days, list) or len(raw_days) < 7:
        raise InterviewAIError("Sarvam AI returned fewer than 7 days. Please try again.")

    cleaned_days = []
    for idx in range(7):
        entry = raw_days[idx]
        if not isinstance(entry, dict):
            raise InterviewAIError("Incomplete day entry in placement plan.")
        itype = _clean_text(entry.get("interview_type"))
        if itype not in INTERVIEW_TYPES:
            itype = ("HR", "Technical", "Coding", "Coding", "Technical", "Technical", "Technical")[idx]
        cleaned_days.append(
            {
                "day_number": idx + 1,
                "title": _clean_text(entry.get("title")) or f"Day {idx + 1} Preparation",
                "focus_area": _clean_text(entry.get("focus_area")) or itype,
                "interview_type": itype,
                "goal": _clean_text(entry.get("goal")) or "Complete today's focused mock question.",
                "instructions": _clean_text(entry.get("instructions")) or "Record and review your answer carefully.",
                "practice_prompt": _clean_text(entry.get("practice_prompt")) or f"Practice a {itype} question for {job_role}.",
            }
        )

    return {
        "title": _clean_text(parsed.get("title")) or f"7-Day {job_role} Placement Plan",
        "summary": _clean_text(parsed.get("summary")),
        "days": cleaned_days,
        "model": getattr(resp, "model", None) or "sarvam-105b-conversations",
    }


# ---------------------------------------------------------------------------
# Independent Analytics Builder
# ---------------------------------------------------------------------------

def build_interview_analytics(db, user_id):
    sessions = db.execute(
        """
        SELECT id, job_role, company_name, experience_level, interview_type,
               difficulty, total_questions, status, overall_score, readiness_label,
               created_at, completed_at
        FROM interview_sessions
        WHERE user_id = ?
        ORDER BY id ASC
        """,
        (user_id,),
    ).fetchall()

    questions = db.execute(
        """
        SELECT q.id, q.session_id, q.category, q.topic_tag, q.overall_score,
               q.evaluation_json, q.answered_at, q.duration_seconds, s.interview_type
        FROM interview_questions q
        JOIN interview_sessions s ON s.id = q.session_id
        WHERE s.user_id = ?
        ORDER BY q.id ASC
        """,
        (user_id,),
    ).fetchall()

    total_interviews = len(sessions)
    completed_interviews = sum(1 for s in sessions if s["status"] == "completed")
    type_scores = {t: [] for t in INTERVIEW_TYPES}
    topic_scores = {}
    criteria_buckets = {k: [] for k, _ in INTERVIEW_CRITERIA}
    score_trend = []
    activity_dates = []
    total_speaking_seconds = 0.0

    for s in sessions:
        dt = _parse_ts(s["created_at"])
        if s["overall_score"] is not None:
            label_dt = dt.strftime("%b %d") if dt else f"#{s['id']}"
            score_trend.append(
                {
                    "id": s["id"],
                    "label": f"#{s['id']} ({label_dt})",
                    "score": round(float(s["overall_score"]), 1),
                    "role": s["job_role"],
                    "type": s["interview_type"],
                }
            )
            if s["interview_type"] in type_scores:
                type_scores[s["interview_type"]].append(float(s["overall_score"]))

    for q in questions:
        if q["answered_at"]:
            dt = _parse_ts(q["answered_at"])
            if dt:
                activity_dates.append(dt.date())
        if isinstance(q["duration_seconds"], (int, float)) and q["duration_seconds"] > 0:
            total_speaking_seconds += float(q["duration_seconds"])
        if q["overall_score"] is not None:
            topic = (q["topic_tag"] or q["category"] or "General").strip()
            topic_scores.setdefault(topic, []).append(float(q["overall_score"]))
        if q["evaluation_json"]:
            try:
                ev = json.loads(q["evaluation_json"])
                smap = ev.get("scores_map", {}) if isinstance(ev, dict) else {}
                for k, _ in INTERVIEW_CRITERIA:
                    val = smap.get(k)
                    if isinstance(val, (int, float)):
                        criteria_buckets[k].append(float(val))
            except json.JSONDecodeError:
                continue

    def _avg(vals):
        return round(sum(vals) / len(vals), 1) if vals else None

    all_scored_sessions = [float(s["overall_score"]) for s in sessions if s["overall_score"] is not None]
    overall_avg = _avg(all_scored_sessions)
    readiness_label, readiness_kind = _readiness_from_score(overall_avg)
    readiness_pct = round(overall_avg * 10) if overall_avg is not None else 0

    weak_topics = sorted(
        [
            {"topic": t, "avg_score": _avg(vals), "count": len(vals)}
            for t, vals in topic_scores.items()
        ],
        key=lambda x: x["avg_score"],
    )[:5]

    criteria_summary = [
        {
            "key": k,
            "label": label,
            "avg_score": _avg(criteria_buckets[k]),
            "pct": round(_avg(criteria_buckets[k]) * 10) if _avg(criteria_buckets[k]) is not None else 0,
            "count": len(criteria_buckets[k]),
        }
        for k, label in INTERVIEW_CRITERIA
    ]

    # Active 7-day placement plan completion for THIS user
    plan_row = db.execute(
        "SELECT id, title, job_role FROM interview_plans WHERE user_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    plan_completion_pct = 0
    plan_completed = 0
    plan_total = 0
    if plan_row:
        drows = db.execute(
            "SELECT completed FROM interview_plan_days WHERE plan_id = ?", (plan_row["id"],)
        ).fetchall()
        plan_total = len(drows)
        plan_completed = sum(1 for d in drows if d["completed"])
        plan_completion_pct = round((plan_completed / plan_total) * 100) if plan_total else 0

    history = []
    for s in reversed(sessions):
        dt = _parse_ts(s["created_at"])
        history.append(
            {
                "id": s["id"],
                "job_role": s["job_role"],
                "company_name": s["company_name"] or "",
                "experience_level": s["experience_level"],
                "interview_type": s["interview_type"],
                "difficulty": s["difficulty"],
                "total_questions": s["total_questions"],
                "status": s["status"],
                "overall_score": round(float(s["overall_score"]), 1) if s["overall_score"] is not None else None,
                "readiness_label": s["readiness_label"] or "",
                "date_label": dt.strftime("%b %d, %Y") if dt else str(s["created_at"] or ""),
            }
        )

    return {
        "total_interviews": total_interviews,
        "completed_interviews": completed_interviews,
        "overall_avg": overall_avg,
        "readiness_label": readiness_label,
        "readiness_kind": readiness_kind,
        "readiness_pct": readiness_pct,
        "technical_avg": _avg(type_scores["Technical"]),
        "hr_avg": _avg(type_scores["HR"]),
        "coding_avg": _avg(type_scores["Coding"]),
        "managerial_avg": _avg(type_scores["Managerial"]),
        "type_counts": {t: len(type_scores[t]) for t in INTERVIEW_TYPES},
        "weak_topics": weak_topics,
        "criteria_summary": criteria_summary,
        "score_trend": score_trend,
        "streak": _compute_streak(activity_dates),
        "speaking_seconds": round(total_speaking_seconds, 1),
        "plan_completion_pct": plan_completion_pct,
        "plan_completed": plan_completed,
        "plan_total": plan_total,
        "active_plan_title": plan_row["title"] if plan_row else None,
        "history": history,
    }


def _recalculate_session_summary(db, session_id, user_id=None):
    qrows = db.execute(
        "SELECT overall_score, evaluation_json, answered_at FROM interview_questions WHERE session_id = ? ORDER BY question_order",
        (session_id,),
    ).fetchall()
    scored = [float(q["overall_score"]) for q in qrows if q["overall_score"] is not None]
    answered_count = sum(1 for q in qrows if q["answered_at"] is not None)
    overall = round(sum(scored) / len(scored), 1) if scored else None
    r_label, _ = _readiness_from_score(overall)
    status = "completed" if qrows and answered_count >= len(qrows) else "in_progress"
    completed_at_sql = "CURRENT_TIMESTAMP" if status == "completed" else "NULL"

    summary = ""
    if status == "completed" and overall is not None:
        summary = (
            f"Completed {len(qrows)} interview question(s) with an overall average of {overall}/10 "
            f"({r_label})."
        )
    if user_id is not None:
        db.execute(
            f"""
            UPDATE interview_sessions
            SET overall_score = ?, readiness_label = ?, status = ?,
                completion_summary = ?, completed_at = {completed_at_sql}
            WHERE id = ? AND user_id = ?
            """,
            (overall, r_label, status, summary, session_id, user_id),
        )
    else:
        db.execute(
            f"""
            UPDATE interview_sessions
            SET overall_score = ?, readiness_label = ?, status = ?,
                completion_summary = ?, completed_at = {completed_at_sql}
            WHERE id = ?
            """,
            (overall, r_label, status, summary, session_id),
        )


def _fetch_notifications(db, user_id):
    rows = db.execute(
        """
        SELECT id, notif_type, title, message, is_read, created_at
        FROM interview_notifications
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT 12
        """,
        (user_id,),
    ).fetchall()
    items = []
    unread = 0
    for r in rows:
        is_read = bool(r["is_read"])
        if not is_read:
            unread += 1
        dt = _parse_ts(r["created_at"])
        items.append(
            {
                "id": r["id"],
                "type": r["notif_type"],
                "title": r["title"],
                "message": r["message"],
                "is_read": is_read,
                "time_label": dt.strftime("%b %d · %I:%M %p") if dt else "",
            }
        )
    return items, unread


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@interview_bp.route("/")
@login_required
def dashboard():
    """Dedicated Interview Preparation setup & overview dashboard."""
    db = _get_db()
    uid = g.current_user["id"]
    done_today, reminder_settings = sync_interview_notifications(db, uid)
    analytics = build_interview_analytics(db, uid)
    notifications, unread_count = _fetch_notifications(db, uid)
    return render_template(
        "interview_dashboard.html",
        analytics=analytics,
        suggested_roles=SUGGESTED_ROLES,
        interview_types=INTERVIEW_TYPES,
        difficulty_levels=DIFFICULTY_LEVELS,
        experience_levels=EXPERIENCE_LEVELS,
        done_today=done_today,
        reminder_settings=reminder_settings,
        notifications=notifications,
        unread_count=unread_count,
        error=request.args.get("error", ""),
        notice=request.args.get("notice", ""),
    )


@interview_bp.route("/start", methods=["POST"])
@login_required
def start_mock_interview():
    """Generate role-specific questions and launch a new mock interview session."""
    uid = g.current_user["id"]
    job_role = _clean_text(request.form.get("job_role"))
    if not job_role:
        return redirect(url_for("interview.dashboard", error="Please enter or select a job role."))

    company_name = _clean_text(request.form.get("company_name"))
    experience_level = _clean_text(request.form.get("experience_level"))
    if experience_level not in EXPERIENCE_LEVELS:
        experience_level = "Fresher"
    interview_type = _clean_text(request.form.get("interview_type"))
    if interview_type not in INTERVIEW_TYPES:
        interview_type = "Technical"
    difficulty = _clean_text(request.form.get("difficulty"))
    if difficulty not in DIFFICULTY_LEVELS:
        difficulty = "Intermediate"
    try:
        q_count = int(request.form.get("question_count", "5"))
    except ValueError:
        q_count = 5
    q_count = 3 if q_count <= 3 else 5

    try:
        questions = generate_interview_questions_with_sarvam(
            job_role=job_role,
            company_name=company_name,
            experience_level=experience_level,
            interview_type=interview_type,
            difficulty=difficulty,
            count=q_count,
        )
    except InterviewAIError as exc:
        return redirect(url_for("interview.dashboard", error=str(exc)))

    db = _get_db()
    session_id = insert_returning_id(
        db,
        """
        INSERT INTO interview_sessions (
            user_id, job_role, company_name, experience_level, interview_type,
            difficulty, total_questions, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'in_progress')
        """,
        (uid, job_role, company_name or None, experience_level, interview_type, difficulty, len(questions)),
    )

    for idx, q in enumerate(questions, start=1):
        db.execute(
            """
            INSERT INTO interview_questions (
                session_id, question_order, question_text, category, topic_tag,
                source_type, source_label, source_url, source_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                idx,
                q["question_text"],
                q["category"],
                q["topic_tag"],
                q["source_type"],
                q["source_label"],
                q["source_url"],
                q["source_date"],
            ),
        )
    db.commit()
    return redirect(url_for("interview.session_view", session_id=session_id, q=1))


@interview_bp.route("/session/<int:session_id>")
@login_required
def session_view(session_id):
    """Independent mock interview audio & answer room (strictly owner-scoped)."""
    db = _get_db()
    uid = g.current_user["id"]
    sess = db.execute(
        "SELECT * FROM interview_sessions WHERE id = ? AND user_id = ?",
        (session_id, uid),
    ).fetchone()
    if sess is None:
        return redirect(url_for("interview.dashboard"))

    qrows = db.execute(
        "SELECT * FROM interview_questions WHERE session_id = ? ORDER BY question_order ASC",
        (session_id,),
    ).fetchall()
    if not qrows:
        return redirect(url_for("interview.dashboard"))

    q_num = request.args.get("q", type=int)
    if q_num is None:
        # Jump to first unanswered question; if all answered, open last question.
        first_unanswered = next((q["question_order"] for q in qrows if not q["answered_at"]), None)
        q_num = first_unanswered or qrows[-1]["question_order"]
    q_num = max(1, min(len(qrows), q_num))
    current_q = qrows[q_num - 1]

    evaluation = None
    if current_q["evaluation_json"]:
        try:
            evaluation = json.loads(current_q["evaluation_json"])
        except json.JSONDecodeError:
            evaluation = None

    audio_url = None
    saved_audio = os.path.basename(current_q["audio_filename"] or "")
    if saved_audio and os.path.isfile(os.path.join(current_app.config["AUDIO_UPLOAD_FOLDER"], saved_audio)):
        audio_url = url_for("serve_protected_audio", filename=saved_audio)

    answered_count = sum(1 for q in qrows if q["answered_at"] is not None)
    return render_template(
        "interview_session.html",
        session=sess,
        questions=qrows,
        current_q=current_q,
        q_num=q_num,
        total_q=len(qrows),
        answered_count=answered_count,
        evaluation=evaluation,
        audio_url=audio_url,
        error=request.args.get("error", ""),
    )


@interview_bp.route("/session/<int:session_id>/answer/<int:question_id>", methods=["POST"])
@login_required
def submit_answer(session_id, question_id):
    """Evaluate a mock interview answer on technical + behavioral criteria (owner-scoped)."""
    db = _get_db()
    uid = g.current_user["id"]
    sess = db.execute(
        "SELECT * FROM interview_sessions WHERE id = ? AND user_id = ?",
        (session_id, uid),
    ).fetchone()
    qrow = db.execute(
        "SELECT * FROM interview_questions WHERE id = ? AND session_id = ?",
        (question_id, session_id),
    ).fetchone()
    if sess is None or qrow is None:
        return redirect(url_for("interview.dashboard"))

    answer_text = _clean_text(request.form.get("answer"))
    if not answer_text:
        return redirect(
            url_for("interview.session_view", session_id=session_id, q=qrow["question_order"], error="Please record or type your answer before submitting.")
        )

    audio_filename = qrow["audio_filename"]
    raw_audio = os.path.basename(_clean_text(request.form.get("audio_filename")))
    if raw_audio and os.path.isfile(os.path.join(current_app.config["AUDIO_UPLOAD_FOLDER"], raw_audio)):
        taken = db.execute(
            """
            SELECT s.user_id
            FROM interview_questions q
            JOIN interview_sessions s ON s.id = q.session_id
            WHERE q.audio_filename = ? AND s.user_id != ?
            LIMIT 1
            """,
            (raw_audio, uid),
        ).fetchone()
        if taken is None:
            audio_filename = raw_audio

    duration_seconds = qrow["duration_seconds"]
    raw_dur = _clean_text(request.form.get("duration_seconds"))
    if raw_dur and raw_audio:
        try:
            d = float(raw_dur)
            if 0 < d <= 300:
                duration_seconds = round(d, 1)
        except ValueError:
            pass

    eval_json = None
    overall_score = None
    ai_model = None
    eval_error = None

    try:
        ev, overall_score, ai_model = evaluate_interview_answer_with_sarvam(sess, qrow, answer_text)
        eval_json = json.dumps(ev)
    except InterviewAIError as exc:
        eval_error = str(exc)

    db.execute(
        """
        UPDATE interview_questions
        SET student_answer = ?, audio_filename = ?, duration_seconds = ?,
            evaluation_json = ?, overall_score = ?, ai_model = ?,
            evaluation_error = ?, answered_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (answer_text, audio_filename, duration_seconds, eval_json, overall_score, ai_model, eval_error, question_id),
    )
    _recalculate_session_summary(db, session_id, user_id=g.current_user["id"])

    today_iso = datetime.now().astimezone().date().isoformat()
    _insert_interview_notification(
        db,
        "congrats",
        "Interview Answer Completed!",
        f"You completed Question {qrow['question_order']} in your {sess['job_role']} ({sess['interview_type']}) mock interview.",
        f"u{uid}:int_congrats:{today_iso}",
        user_id=uid,
    )
    db.commit()
    try:
        sync_user_achievements(db, uid)
    except Exception:
        pass
    return redirect(url_for("interview.session_view", session_id=session_id, q=qrow["question_order"]))


@interview_bp.route("/session/<int:session_id>/report")
@login_required
def session_report(session_id):
    """Mock interview completion report with full question-by-question review (owner-scoped)."""
    db = _get_db()
    uid = g.current_user["id"]
    sess = db.execute(
        "SELECT * FROM interview_sessions WHERE id = ? AND user_id = ?",
        (session_id, uid),
    ).fetchone()
    if sess is None:
        return redirect(url_for("interview.dashboard"))

    qrows = db.execute(
        "SELECT * FROM interview_questions WHERE session_id = ? ORDER BY question_order ASC",
        (session_id,),
    ).fetchall()

    criteria_totals = {k: [] for k, _ in INTERVIEW_CRITERIA}
    items = []
    for q in qrows:
        ev = None
        if q["evaluation_json"]:
            try:
                ev = json.loads(q["evaluation_json"])
                for k, _ in INTERVIEW_CRITERIA:
                    v = (ev.get("scores_map") or {}).get(k)
                    if isinstance(v, (int, float)):
                        criteria_totals[k].append(float(v))
            except json.JSONDecodeError:
                ev = None
        audio_url = None
        saved_audio = os.path.basename(q["audio_filename"] or "")
        if saved_audio and os.path.isfile(os.path.join(current_app.config["AUDIO_UPLOAD_FOLDER"], saved_audio)):
            audio_url = url_for("serve_protected_audio", filename=saved_audio)
        items.append({"row": q, "evaluation": ev, "audio_url": audio_url})

    criteria_avgs = []
    for k, label in INTERVIEW_CRITERIA:
        vals = criteria_totals[k]
        avg_v = round(sum(vals) / len(vals), 1) if vals else None
        criteria_avgs.append(
            {"label": label, "avg": avg_v, "pct": round(avg_v * 10) if avg_v is not None else 0}
        )

    r_label, r_kind = _readiness_from_score(sess["overall_score"])
    return render_template(
        "interview_report.html",
        session=sess,
        items=items,
        criteria_avgs=criteria_avgs,
        readiness_label=r_label,
        readiness_kind=r_kind,
    )


@interview_bp.route("/api/tts", methods=["POST"])
@api_login_required
def api_tts():
    """Synthesize interview question audio via Sarvam Bulbul v4 Flash."""
    payload = request.get_json(silent=True) or {}
    text = _clean_text(payload.get("text"))
    if not text:
        return jsonify({"error": "Question text is required."}), 400
    try:
        audio_bytes = synthesize_question_tts(text)
    except InterviewAIError as exc:
        return jsonify({"error": str(exc)}), 503
    return Response(
        audio_bytes,
        mimetype="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )


@interview_bp.route("/api/transcribe", methods=["POST"])
@api_login_required
def api_transcribe():
    """Independent STT endpoint for Interview Preparation answers (Sarvam Saaras v4)."""
    audio_file = request.files.get("audio")
    if audio_file is None or not audio_file.filename:
        return jsonify({"error": "No audio recording received."}), 400

    ext = os.path.splitext(audio_file.filename)[1].lower()
    base_mime = (audio_file.mimetype or "").split(";")[0].strip().lower()
    if ext not in ALLOWED_AUDIO_EXT:
        ext = MIME_TO_EXT.get(base_mime, "")
    if not ext:
        return jsonify({"error": "Unsupported audio format."}), 400
    mime_type = base_mime or ALLOWED_AUDIO_EXT[ext]

    raw_bytes = audio_file.read()
    if not raw_bytes:
        return jsonify({"error": "The recorded audio clip is empty."}), 400
    from app import _is_valid_audio_signature
    if not _is_valid_audio_signature(raw_bytes, ext):
        return jsonify({"error": "The uploaded file does not appear to be a valid audio recording."}), 400
    safe_name = f"interview_{uuid.uuid4().hex}{ext}"
    try:
        transcript, stt_model = transcribe_interview_audio(raw_bytes, safe_name, mime_type)
    except InterviewAIError as exc:
        return jsonify({"error": str(exc)}), 503

    os.makedirs(current_app.config["AUDIO_UPLOAD_FOLDER"], exist_ok=True)
    with open(os.path.join(current_app.config["AUDIO_UPLOAD_FOLDER"], safe_name), "wb") as f:
        f.write(raw_bytes)

    resp = jsonify({"transcript": transcript, "audio_filename": safe_name, "stt_model": stt_model})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@interview_bp.route("/progress")
@login_required
def progress():
    """Dedicated Interview Preparation Progress Dashboard (owner-scoped)."""
    from comparison import ALLOWED_PERIODS, build_interview_comparison

    db = _get_db()
    uid = g.current_user["id"]
    analytics = build_interview_analytics(db, uid)
    period = request.args.get("period", "all")
    comparison = build_interview_comparison(db, uid, period=period)
    return render_template(
        "interview_progress.html",
        data=analytics,
        comparison=comparison,
        period_options=ALLOWED_PERIODS,
    )


@interview_bp.route("/api/comparison")
@api_login_required
def api_comparison():
    """Return real per-user Interview Preparation Before-and-After comparison JSON."""
    from comparison import build_interview_comparison

    period = request.args.get("period", "all")
    resp = jsonify(build_interview_comparison(_get_db(), g.current_user["id"], period=period))
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@interview_bp.route("/api/progress")
@api_login_required
def api_progress():
    resp = jsonify(build_interview_analytics(_get_db(), g.current_user["id"]))
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@interview_bp.route("/journey")
@login_required
def journey():
    """Separate 7-Day Interview / Placement Preparation Growth Journey (owner-scoped)."""
    db = _get_db()
    uid = g.current_user["id"]
    done_today, reminder_settings = sync_interview_notifications(db, uid)
    analytics = build_interview_analytics(db, uid)
    notifications, unread_count = _fetch_notifications(db, uid)

    plan_row = db.execute(
        "SELECT * FROM interview_plans WHERE user_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
        (uid,),
    ).fetchone()
    active_plan = None
    days = []
    today_activity = None
    completed_count = 0
    completion_pct = 0

    if plan_row:
        focus_topics = []
        if plan_row["focus_topics_json"]:
            try:
                focus_topics = json.loads(plan_row["focus_topics_json"])
            except json.JSONDecodeError:
                focus_topics = []
        drows = db.execute(
            "SELECT * FROM interview_plan_days WHERE plan_id = ? ORDER BY day_number ASC",
            (plan_row["id"],),
        ).fetchall()
        for d in drows:
            done = bool(d["completed"])
            if done:
                completed_count += 1
            comp_dt = _parse_ts(d["completed_at"])
            item = {
                "id": d["id"],
                "day_number": d["day_number"],
                "title": d["title"],
                "focus_area": d["focus_area"],
                "interview_type": d["interview_type"],
                "goal": d["goal"],
                "instructions": d["instructions"],
                "practice_prompt": d["practice_prompt"],
                "completed": done,
                "completed_label": comp_dt.strftime("%b %d") if comp_dt else None,
            }
            days.append(item)
            if today_activity is None and not done:
                today_activity = item
        if today_activity is None and days:
            today_activity = days[-1]
        completion_pct = round((completed_count / len(days)) * 100) if days else 0
        pdt = _parse_ts(plan_row["created_at"])
        active_plan = {
            "id": plan_row["id"],
            "job_role": plan_row["job_role"],
            "experience_level": plan_row["experience_level"],
            "title": plan_row["title"],
            "summary": plan_row["summary"],
            "focus_topics": focus_topics,
            "baseline_score": plan_row["baseline_score"],
            "ai_model": plan_row["ai_model"],
            "created_label": pdt.strftime("%b %d, %Y") if pdt else "",
        }

    return render_template(
        "interview_journey.html",
        analytics=analytics,
        active_plan=active_plan,
        days=days,
        today_activity=today_activity,
        completed_count=completed_count,
        completion_pct=completion_pct,
        done_today=done_today,
        reminder_settings=reminder_settings,
        notifications=notifications,
        unread_count=unread_count,
        suggested_roles=SUGGESTED_ROLES,
        experience_levels=EXPERIENCE_LEVELS,
        error=request.args.get("error", ""),
        notice=request.args.get("notice", ""),
    )


@interview_bp.route("/journey/generate", methods=["POST"])
@login_required
def generate_journey():
    db = _get_db()
    uid = g.current_user["id"]
    job_role = _clean_text(request.form.get("job_role")) or "Software Engineer"
    experience_level = _clean_text(request.form.get("experience_level"))
    if experience_level not in EXPERIENCE_LEVELS:
        experience_level = "Fresher"

    analytics = build_interview_analytics(db, uid)
    summary_payload = {
        "total_interviews": analytics["total_interviews"],
        "overall_average": analytics["overall_avg"],
        "technical_avg": analytics["technical_avg"],
        "hr_avg": analytics["hr_avg"],
        "coding_avg": analytics["coding_avg"],
        "weak_topics": analytics["weak_topics"],
        "criteria_averages": {c["label"]: c["avg_score"] for c in analytics["criteria_summary"]},
    }

    try:
        generated = generate_interview_plan_with_sarvam(job_role, experience_level, summary_payload)
    except InterviewAIError as exc:
        return redirect(url_for("interview.journey", error=str(exc)))

    focus_topics = [w["topic"] for w in analytics["weak_topics"][:3]]
    db.execute("UPDATE interview_plans SET is_active = 0 WHERE user_id = ? AND is_active = 1", (uid,))
    plan_id = insert_returning_id(
        db,
        """
        INSERT INTO interview_plans (user_id, job_role, experience_level, title, summary, focus_topics_json, baseline_score, ai_model, is_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (uid, job_role, experience_level, generated["title"], generated["summary"], json.dumps(focus_topics), analytics["overall_avg"], generated["model"]),
    )
    for d in generated["days"]:
        db.execute(
            """
            INSERT INTO interview_plan_days (plan_id, day_number, title, focus_area, interview_type, goal, instructions, practice_prompt, completed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (plan_id, d["day_number"], d["title"], d["focus_area"], d["interview_type"], d["goal"], d["instructions"], d["practice_prompt"]),
        )
    _insert_interview_notification(
        db,
        "plan",
        "New 7-Day Placement Plan Ready",
        f"'{generated['title']}' is ready for your {job_role} ({experience_level}) preparation.",
        f"u{uid}:int_plan:{plan_id}",
        user_id=uid,
    )
    db.commit()
    return redirect(url_for("interview.journey", notice="Your 7-day placement preparation plan is ready!"))


@interview_bp.route("/journey/day/<int:day_id>/toggle", methods=["POST"])
@login_required
def toggle_journey_day(day_id):
    db = _get_db()
    uid = g.current_user["id"]
    row = db.execute(
        """
        SELECT d.id, d.plan_id, d.day_number, d.title, d.completed
        FROM interview_plan_days d
        JOIN interview_plans p ON p.id = d.plan_id
        WHERE d.id = ? AND p.user_id = ?
        """,
        (day_id, uid),
    ).fetchone()
    if row is None:
        if request.is_json:
            return jsonify({"error": "Not found."}), 404
        return redirect(url_for("interview.journey"))
    new_val = 0 if row["completed"] else 1
    db.execute(
        """
        UPDATE interview_plan_days
        SET completed = ?, completed_at = CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE NULL END
        WHERE id = ?
        """,
        (new_val, new_val, day_id),
    )
    if new_val == 1:
        today_iso = datetime.now().astimezone().date().isoformat()
        _insert_interview_notification(
            db,
            "congrats",
            "Placement Plan Day Complete!",
            f"Nice work completing Day {row['day_number']}: {row['title']}!",
            f"u{uid}:int_congrats:{today_iso}",
            user_id=uid,
        )
    db.commit()
    if new_val == 1:
        try:
            sync_user_achievements(db, uid)
        except Exception:
            pass
    if request.is_json:
        drows = db.execute(
            "SELECT completed FROM interview_plan_days WHERE plan_id = ?",
            (row["plan_id"],),
        ).fetchall()
        done_c = sum(1 for d in drows if d["completed"])
        pct = round((done_c / len(drows)) * 100) if drows else 0
        return jsonify({"completed": bool(new_val), "completed_count": done_c, "completion_pct": pct})
    return redirect(url_for("interview.journey"))


@interview_bp.route("/reminders", methods=["POST"])
@login_required
def update_reminders():
    raw_time = _clean_text(request.form.get("reminder_time")) or "20:00"
    if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", raw_time):
        return redirect(url_for("interview.journey", error="Please enter a valid time (HH:MM)."))
    enabled = 1 if request.form.get("enabled") == "on" else 0
    db = _get_db()
    uid = g.current_user["id"]
    db.execute(
        """
        INSERT INTO user_interview_reminder_settings (user_id, reminder_time, enabled, updated_at)
        VALUES (?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(user_id) DO UPDATE SET
            reminder_time = excluded.reminder_time,
            enabled = excluded.enabled,
            updated_at = CURRENT_TIMESTAMP
        """,
        (uid, raw_time, enabled),
    )
    db.commit()
    msg = f"Interview reminder saved for {raw_time}." if enabled else "Interview reminders paused."
    return redirect(url_for("interview.journey", notice=msg))


@interview_bp.route("/api/notifications")
@api_login_required
def api_notifications():
    db = _get_db()
    uid = g.current_user["id"]
    done_today, settings = sync_interview_notifications(db, uid)
    items, unread = _fetch_notifications(db, uid)
    resp = jsonify({"notifications": items, "unread_count": unread, "done_today": done_today, "reminder_settings": settings})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200


@interview_bp.route("/api/notifications/<int:notif_id>/read", methods=["POST"])
@api_login_required
def mark_read(notif_id):
    db = _get_db()
    db.execute(
        "UPDATE interview_notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
        (notif_id, g.current_user["id"]),
    )
    db.commit()
    return jsonify({"status": "ok"}), 200


@interview_bp.route("/api/notifications/read-all", methods=["POST"])
@api_login_required
def mark_all_read():
    db = _get_db()
    db.execute(
        "UPDATE interview_notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0",
        (g.current_user["id"],),
    )
    db.commit()
    return jsonify({"status": "ok"}), 200
