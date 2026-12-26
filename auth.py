"""Secure session-based authentication, CSRF protection, Forgot Password, and profiles.

Provides:
- `users` SQLite table with salted password hashing (`scrypt` via Werkzeug).
- `password_reset_tokens` table storing ONLY SHA-256 hashes of CSPRNG tokens
  (single-use, 15-minute expiry, invalidated immediately after use).
- Safe non-destructive database indexes for multi-student data isolation.
- CSRF token generation and verification for forms & AJAX POST requests.
- Registration, login, logout, forgot/reset password, and profile editing.
- `login_required` and `api_login_required` decorators.
- Safe local `next` redirect validation to prevent open redirects.
- Zero exposure of passwords, hashes, reset tokens, SMTP creds, or API keys.
"""

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps
import hashlib
import hmac
import html
import os
import re
import secrets
import smtplib
import sqlite3
import threading
import time
from urllib.parse import urlparse

from db import get_db as db_get_db, insert_returning_id

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

auth_bp = Blueprint("auth", __name__)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
EXPERIENCE_CHOICES = ("Fresher", "Experienced")

# Lightweight thread-safe sliding-window rate limiter (per-process).
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS = {}


def _is_rate_limited(bucket, key, limit, window_seconds=900):
    """Return True if `key` exceeded `limit` requests within `window_seconds`."""
    if current_app.config.get("TESTING_DISABLE_RATE_LIMIT"):
        return False
    now = time.monotonic()
    cutoff = now - window_seconds
    full_key = f"{bucket}:{key}"
    with _RATE_LOCK:
        hits = [t for t in _RATE_BUCKETS.get(full_key, ()) if t >= cutoff]
        if len(hits) >= limit:
            _RATE_BUCKETS[full_key] = hits
            return True
        hits.append(now)
        _RATE_BUCKETS[full_key] = hits
        # Opportunistic bounded cleanup so memory stays small.
        if len(_RATE_BUCKETS) > 5000:
            stale = [k for k, v in _RATE_BUCKETS.items() if not v or v[-1] < cutoff]
            for k in stale:
                _RATE_BUCKETS.pop(k, None)
    return False


def _client_ip():
    return (request.remote_addr or "unknown").strip()


# ---------------------------------------------------------------------------
# Database Schema, Reset Tokens & Isolation Indexes
# ---------------------------------------------------------------------------

def init_auth_db(db_path):
    """Create `users`, per-user reminders, `password_reset_tokens`, and safe indexes."""
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                target_role TEXT DEFAULT '',
                experience_level TEXT DEFAULT 'Fresher',
                bio TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_reminder_settings (
                user_id INTEGER PRIMARY KEY,
                reminder_time TEXT NOT NULL DEFAULT '19:00',
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_interview_reminder_settings (
                user_id INTEGER PRIMARY KEY,
                reminder_time TEXT NOT NULL DEFAULT '20:00',
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at TEXT NOT NULL,
                used_at TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_reset_tokens_user ON password_reset_tokens(user_id, used_at);"
        )
        conn.commit()


def ensure_isolation_indexes(db_path):
    """Add non-destructive indexes on user_id and lookup columns (skips redundant unique-autoindex copies)."""
    index_sqls = (
        ("practice_sessions", "CREATE INDEX IF NOT EXISTS idx_practice_user_created ON practice_sessions(user_id, created_at);"),
        ("learning_plans", "CREATE INDEX IF NOT EXISTS idx_learning_plans_user_active ON learning_plans(user_id, is_active);"),
        ("app_notifications", "CREATE INDEX IF NOT EXISTS idx_app_notifs_user_read ON app_notifications(user_id, is_read, created_at);"),
        ("interview_sessions", "CREATE INDEX IF NOT EXISTS idx_int_sessions_user_status ON interview_sessions(user_id, status, created_at);"),
        ("interview_questions", "CREATE INDEX IF NOT EXISTS idx_int_questions_session ON interview_questions(session_id, question_order);"),
        ("interview_plans", "CREATE INDEX IF NOT EXISTS idx_int_plans_user_active ON interview_plans(user_id, is_active);"),
        ("interview_notifications", "CREATE INDEX IF NOT EXISTS idx_int_notifs_user_read ON interview_notifications(user_id, is_read, created_at);"),
        ("user_achievements", "CREATE INDEX IF NOT EXISTS idx_user_achievements_user ON user_achievements(user_id);"),
    )
    with sqlite3.connect(db_path) as conn:
        existing_tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        for table_name, sql in index_sqls:
            if table_name in existing_tables:
                conn.execute(sql)
        conn.commit()


def _get_db():
    return db_get_db()


# ---------------------------------------------------------------------------
# CSRF Protection Helpers
# ---------------------------------------------------------------------------

def get_csrf_token():
    """Return a per-session cryptographically strong CSRF token."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


def is_valid_csrf_request():
    """Validate CSRF token submitted via form field or `X-CSRFToken` header."""
    expected = session.get("_csrf_token")
    if not expected:
        return False
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRFToken") or ""
    if not provided:
        return False
    return hmac.compare_digest(str(expected), str(provided))


# ---------------------------------------------------------------------------
# User & Password Validation Helpers
# ---------------------------------------------------------------------------

def get_current_user():
    """Return safe current user dict (never includes `password_hash`), or None."""
    uid = session.get("user_id")
    if not isinstance(uid, int):
        return None
    db = _get_db()
    row = db.execute(
        """
        SELECT id, full_name, email, target_role, experience_level, bio, created_at
        FROM users
        WHERE id = ?
        """,
        (uid,),
    ).fetchone()
    return dict(row) if row is not None else None


def is_safe_next_url(target):
    """Allow only relative local redirect targets to block open redirects."""
    if not target or not isinstance(target, str):
        return False
    if "\\" in target or any(ord(ch) < 32 for ch in target):
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/") and not target.startswith("//")


def validate_password_strength(password):
    """Validate password strength and return an error message or None."""
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", password):
        return "Password must include at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return "Password must include at least one lowercase letter."
    if not re.search(r"\d", password):
        return "Password must include at least one number."
    if not re.search(r"[^A-Za-z0-9]", password):
        return "Password must include at least one special character (e.g. !@#$%)."
    return None


def login_required(view_func):
    """Redirect unauthenticated visitors to the login page."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if getattr(g, "current_user", None) is None:
            next_target = request.full_path if request.query_string else request.path
            return redirect(url_for("auth.login", next=next_target))
        return view_func(*args, **kwargs)
    return wrapped


def api_login_required(view_func):
    """Return HTTP 401 JSON for unauthenticated API requests."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if getattr(g, "current_user", None) is None:
            return jsonify({"error": "Authentication required. Please log in."}), 401
        return view_func(*args, **kwargs)
    return wrapped


def _seed_user_reminders(db, user_id):
    db.execute(
        "INSERT OR IGNORE INTO user_reminder_settings (user_id, reminder_time, enabled) VALUES (?, '19:00', 1)",
        (user_id,),
    )
    db.execute(
        "INSERT OR IGNORE INTO user_interview_reminder_settings (user_id, reminder_time, enabled) VALUES (?, '20:00', 1)",
        (user_id,),
    )


# ---------------------------------------------------------------------------
# Password Reset Token & Email Helpers
# ---------------------------------------------------------------------------

def _hash_token(raw_token):
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_password_reset_token(db, user_id, expiry_minutes=None):
    """Generate a CSPRNG single-use token, storing ONLY its SHA-256 hash in SQLite."""
    if expiry_minutes is None:
        expiry_minutes = current_app.config.get("PASSWORD_RESET_EXPIRY_MINUTES", 15)

    # Invalidate any prior unused tokens for this user.
    now_iso = datetime.now(timezone.utc).isoformat()
    db.execute(
        "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
        (now_iso, user_id),
    )

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=expiry_minutes)).isoformat()

    db.execute(
        """
        INSERT INTO password_reset_tokens (user_id, token_hash, expires_at)
        VALUES (?, ?, ?)
        """,
        (user_id, token_hash, expires_at),
    )
    db.commit()
    return raw_token


def _lookup_valid_reset_token(db, raw_token):
    """Return the token row only if it exists, is unused, and has not expired."""
    if not raw_token or len(raw_token) < 20:
        return None
    token_hash = _hash_token(raw_token)
    row = db.execute(
        """
        SELECT id, user_id, expires_at, used_at
        FROM password_reset_tokens
        WHERE token_hash = ?
        """,
        (token_hash,),
    ).fetchone()
    if row is None or row["used_at"] is not None:
        return None
    try:
        expires_dt = datetime.fromisoformat(row["expires_at"])
        if expires_dt.tzinfo is None:
            expires_dt = expires_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if datetime.now(timezone.utc) >= expires_dt:
        return None
    return row


def _send_password_reset_email(recipient_email, recipient_name, reset_url, expiry_minutes=15):
    """Send password reset link using SMTP credentials from `.env`.

    Supports both STARTTLS (port 587) and implicit SMTP_SSL (port 465).
    Never logs the reset URL, raw token, or SMTP credentials.
    Returns True if delivered, False if SMTP is not configured or fails.
    """
    host = current_app.config.get("SMTP_HOST", "")
    port = int(current_app.config.get("SMTP_PORT", 587) or 587)
    username = current_app.config.get("SMTP_USERNAME", "")
    password = current_app.config.get("SMTP_PASSWORD", "")
    use_tls = current_app.config.get("SMTP_USE_TLS", True)
    mail_from = current_app.config.get("MAIL_FROM", "") or username

    if not (host and username and password and mail_from):
        current_app.logger.warning(
            "Password reset requested, but SMTP environment variables are not configured."
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = "Reset your SkillMirror password"
    msg["From"] = mail_from
    msg["To"] = recipient_email
    msg.set_content(
        f"Hi {recipient_name},\n\n"
        "We received a request to reset your SkillMirror password.\n"
        f"Use the secure single-use link below (expires in {expiry_minutes} minutes):\n\n"
        f"{reset_url}\n\n"
        "If you did not request a password reset, you can safely ignore this email.\n"
    )
    safe_name = html.escape(recipient_name or "there")
    safe_url = html.escape(reset_url, quote=True)
    msg.add_alternative(
        f"""
        <html><body style="font-family:Inter,Arial,sans-serif;color:#1e293b;line-height:1.6;">
          <h2 style="color:#4f46e5;margin-bottom:8px;">Reset your SkillMirror password</h2>
          <p>Hi {safe_name},</p>
          <p>We received a request to reset your password. This single-use link expires in <strong>{expiry_minutes} minutes</strong>.</p>
          <p style="margin:24px 0;">
            <a href="{safe_url}" style="background:#4f46e5;color:#ffffff;padding:12px 22px;border-radius:8px;text-decoration:none;font-weight:600;">
              Reset Password
            </a>
          </p>
          <p style="font-size:13px;color:#64748b;">If you did not request this, you can safely ignore this email.</p>
        </body></html>
        """,
        subtype="html",
    )

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                server.ehlo()
                server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(username, password)
                server.send_message(msg)
        return True
    except Exception as exc:
        # Log only exception class — never leak email contents, token, or SMTP password.
        current_app.logger.error("Failed to send password reset email: %s", type(exc).__name__)
        return False


# ---------------------------------------------------------------------------
# Routes: Register, Login, Logout, Forgot/Reset Password, Profile
# ---------------------------------------------------------------------------

@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Create a new student account with a securely hashed password."""
    if getattr(g, "current_user", None) is not None:
        return redirect(url_for("dashboard"))

    error = None
    full_name = ""
    email = ""
    next_url = request.args.get("next", "")

    if request.method == "POST":
        ip = _client_ip()
        if _is_rate_limited("register_ip", ip, limit=10, window_seconds=900):
            return (
                render_template(
                    "register.html",
                    error="Too many registration attempts. Please wait a few minutes and try again.",
                    full_name=full_name,
                    email=email,
                    next_url=next_url if is_safe_next_url(next_url) else "",
                ),
                429,
            )
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        next_url = request.form.get("next", "").strip()

        if len(full_name) < 2 or len(full_name) > 80:
            error = "Please enter your full name (2 to 80 characters)."
        elif not EMAIL_REGEX.match(email):
            error = "Please enter a valid email address."
        elif len(password) < 8:
            error = "Password must be at least 8 characters long."
        elif password != confirm_password:
            error = "Passwords do not match."
        else:
            db = _get_db()
            existing = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if existing is not None:
                error = "An account with this email already exists. Please log in instead."
            else:
                pw_hash = generate_password_hash(password, method="scrypt")
                new_uid = insert_returning_id(
                    db,
                    """
                    INSERT INTO users (full_name, email, password_hash)
                    VALUES (?, ?, ?)
                    """,
                    (full_name, email, pw_hash),
                )
                _seed_user_reminders(db, new_uid)
                db.commit()

                session.clear()
                session.permanent = True
                session["user_id"] = new_uid
                get_csrf_token()
                return redirect(next_url if is_safe_next_url(next_url) else url_for("dashboard"))

    return render_template(
        "register.html",
        error=error,
        full_name=full_name,
        email=email,
        next_url=next_url if is_safe_next_url(next_url) else "",
    )


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate an existing student account using salted password verification."""
    if getattr(g, "current_user", None) is not None:
        return redirect(url_for("dashboard"))

    error = None
    email = ""
    next_url = request.args.get("next", "")

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        next_url = request.form.get("next", "").strip()
        ip = _client_ip()
        if _is_rate_limited("login_ip", ip, limit=30, window_seconds=900) or (
            email and _is_rate_limited("login_acct", f"{ip}:{email}", limit=12, window_seconds=900)
        ):
            return (
                render_template(
                    "login.html",
                    error="Too many login attempts. Please wait 15 minutes and try again.",
                    email=email,
                    next_url=next_url if is_safe_next_url(next_url) else "",
                    notice=request.args.get("notice", ""),
                ),
                429,
            )

        if not email or not password:
            error = "Please enter both your email and password."
        else:
            db = _get_db()
            user = db.execute(
                "SELECT id, password_hash FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            if user is None or not check_password_hash(user["password_hash"], password):
                error = "Invalid email or password."
            else:
                _seed_user_reminders(db, user["id"])
                db.commit()
                session.clear()
                session.permanent = True
                session["user_id"] = user["id"]
                get_csrf_token()
                return redirect(next_url if is_safe_next_url(next_url) else url_for("dashboard"))

    return render_template(
        "login.html",
        error=error,
        email=email,
        notice=request.args.get("notice", ""),
        next_url=next_url if is_safe_next_url(next_url) else "",
    )


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """Request a single-use 15-minute password reset link without email enumeration."""
    if getattr(g, "current_user", None) is not None:
        return redirect(url_for("auth.profile"))

    error = None
    notice = None
    email = ""
    expiry_minutes = int(current_app.config.get("PASSWORD_RESET_EXPIRY_MINUTES", 15) or 15)
    neutral_msg = (
        "If an account matches that email address, a password reset link has been sent. "
        f"The link expires in {expiry_minutes} minutes."
    )

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        ip = _client_ip()
        if _is_rate_limited("fp_ip", ip, limit=15, window_seconds=900) or (
            email and _is_rate_limited("fp_acct", f"{ip}:{email}", limit=6, window_seconds=900)
        ):
            return (
                render_template(
                    "forgot_password.html",
                    error="Too many reset requests. Please wait 15 minutes before trying again.",
                    notice=None,
                    email="",
                ),
                429,
            )
        if not EMAIL_REGEX.match(email):
            error = "Please enter a valid email address."
        else:
            db = _get_db()
            user = db.execute(
                "SELECT id, full_name, email FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            if user is not None:
                raw_token = create_password_reset_token(db, user["id"], expiry_minutes=expiry_minutes)
                base_url = current_app.config.get("APP_BASE_URL") or request.url_root.rstrip("/")
                reset_path = url_for("auth.reset_password", token=raw_token)
                _send_password_reset_email(
                    user["email"],
                    user["full_name"],
                    f"{base_url}{reset_path}",
                    expiry_minutes=expiry_minutes,
                )
            # Always display the exact same message to prevent account enumeration.
            notice = neutral_msg
            email = ""

    return render_template("forgot_password.html", error=error, notice=notice, email=email)


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    """Validate single-use expiring token and securely update the user's password."""
    from flask import make_response

    def _no_referrer(html_body, status=200):
        resp = make_response(html_body, status)
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    db = _get_db()
    token_row = _lookup_valid_reset_token(db, token)
    if token_row is None:
        return _no_referrer(
            render_template(
                "reset_password.html",
                token_valid=False,
                error="This password reset link is invalid, expired, or has already been used.",
            ),
            400,
        )

    error = None
    if request.method == "POST":
        if _is_rate_limited("rp_ip", _client_ip(), limit=10, window_seconds=900):
            return _no_referrer(
                render_template(
                    "reset_password.html",
                    token_valid=True,
                    token=token,
                    error="Too many password reset attempts. Please wait a few minutes and try again.",
                ),
                429,
            )
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        strength_err = validate_password_strength(new_password)
        if strength_err:
            error = strength_err
        elif new_password != confirm_password:
            error = "Passwords do not match."
        else:
            now_iso = datetime.now(timezone.utc).isoformat()
            new_hash = generate_password_hash(new_password, method="scrypt")
            # Atomically update password and invalidate ALL open tokens for this user.
            db.execute(
                "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (new_hash, token_row["user_id"]),
            )
            db.execute(
                "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                (now_iso, token_row["user_id"]),
            )
            db.commit()
            session.clear()
            return redirect(
                url_for("auth.login", notice="Your password has been reset successfully. Please log in with your new password.")
            )

    return _no_referrer(render_template("reset_password.html", token_valid=True, token=token, error=error), 200)


@auth_bp.route("/logout", methods=["GET", "POST"])
def logout():
    """Clear the authenticated user session safely."""
    session.clear()
    return redirect(url_for("auth.login", notice="You have been logged out securely."))


@auth_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    """View and edit individual student profile & password."""
    db = _get_db()
    uid = g.current_user["id"]
    error = None
    notice = None

    if request.method == "POST":
        action = request.form.get("action", "profile").strip()

        if action == "password":
            current_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            confirm_pw = request.form.get("confirm_password", "")
            row = db.execute("SELECT password_hash FROM users WHERE id = ?", (uid,)).fetchone()
            if row is None or not check_password_hash(row["password_hash"], current_pw):
                error = "Current password is incorrect."
            elif validate_password_strength(new_pw):
                error = validate_password_strength(new_pw)
            elif new_pw != confirm_pw:
                error = "New passwords do not match."
            else:
                new_hash = generate_password_hash(new_pw, method="scrypt")
                db.execute(
                    "UPDATE users SET password_hash = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (new_hash, uid),
                )
                db.commit()
                notice = "Your password has been updated securely."
        else:
            full_name = request.form.get("full_name", "").strip()
            target_role = request.form.get("target_role", "").strip()[:80]
            experience_level = request.form.get("experience_level", "Fresher").strip()
            if experience_level not in EXPERIENCE_CHOICES:
                experience_level = "Fresher"
            bio = request.form.get("bio", "").strip()[:300]

            if len(full_name) < 2 or len(full_name) > 80:
                error = "Full name must be between 2 and 80 characters."
            else:
                db.execute(
                    """
                    UPDATE users
                    SET full_name = ?, target_role = ?, experience_level = ?,
                        bio = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (full_name, target_role, experience_level, bio, uid),
                )
                db.commit()
                g.current_user = get_current_user()
                notice = "Your profile has been saved."

    eng_count = db.execute(
        "SELECT COUNT(*) FROM practice_sessions WHERE user_id = ?", (uid,)
    ).fetchone()[0]
    int_count = db.execute(
        "SELECT COUNT(*) FROM interview_sessions WHERE user_id = ?", (uid,)
    ).fetchone()[0]
    eng_plan_count = db.execute(
        "SELECT COUNT(*) FROM learning_plans WHERE user_id = ? AND is_active = 1", (uid,)
    ).fetchone()[0]
    int_plan_count = db.execute(
        "SELECT COUNT(*) FROM interview_plans WHERE user_id = ? AND is_active = 1", (uid,)
    ).fetchone()[0]

    return render_template(
        "profile.html",
        user=g.current_user,
        experience_choices=EXPERIENCE_CHOICES,
        stats={
            "english_sessions": eng_count,
            "interview_sessions": int_count,
            "english_plan_active": bool(eng_plan_count),
            "interview_plan_active": bool(int_plan_count),
        },
        error=error,
        notice=notice,
    )
