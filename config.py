"""Environment-separated configuration for the SkillMirror Flask application.

Separates `DevelopmentConfig` and `ProductionConfig` cleanly:
- Sensitive values (`SECRET_KEY`, `SARVAM_API_KEY`, `SMTP_*`, `DATABASE_URL`)
  are loaded strictly from environment variables / `.env` and never exposed
  to frontend templates or JavaScript.
- Production mode disables Flask debug mode unconditionally, enforces strong
  `SECRET_KEY`, defaults to secure HTTPS session cookies, and supports safe
  `ProxyFix` activation behind a trusted reverse proxy.
"""

from datetime import timedelta
import os
from pathlib import Path
import secrets
from dotenv import load_dotenv

from db import resolve_database_settings

# Resolve the absolute path of the project root directory.
BASE_DIR = Path(__file__).resolve().parent

# Load environment variables from `.env` if the file exists (does not override OS env).
load_dotenv(BASE_DIR / ".env")

_DEFAULT_WEAK_KEYS = {"", "dev-secret-key-change-in-production", "secret", "changeme", "change-me"}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("true", "1", "yes", "on")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


class BaseConfig:
    """Shared settings inherited by all environments."""

    ENV = "base"
    DEBUG = False
    TESTING = False

    # Server bind defaults (used only when running app.py directly).
    HOST = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
    PORT = _env_int("PORT", 5000, minimum=1)

    # Database configuration: DATABASE_URL takes precedence (PostgreSQL-ready);
    # falls back to SQLite DATABASE_PATH for local development.
    _db_settings = resolve_database_settings(
        BASE_DIR,
        env_database_url=os.getenv("DATABASE_URL", ""),
        env_database_path=os.getenv("DATABASE_PATH", "database/skillmirror.db"),
    )
    DATABASE_BACKEND = _db_settings["backend"]
    DATABASE_URL = _db_settings["database_url"]
    DATABASE_PATH = _db_settings["sqlite_path"] or str((BASE_DIR / "database/skillmirror.db").resolve())

    # Directory where private student audio recordings are stored (served via owner-checked route).
    AUDIO_UPLOAD_FOLDER = str((BASE_DIR / "static" / "audio").resolve())

    # Server-side-only Sarvam AI configuration loaded from `.env`.
    SARVAM_API_KEY = os.getenv("SARVAM_API_KEY", "").strip()
    SARVAM_MODEL = os.getenv("SARVAM_MODEL", "sarvam-105b").strip() or "sarvam-105b"
    SARVAM_STT_MODEL = os.getenv("SARVAM_STT_MODEL", "saaras:v4").strip() or "saaras:v4"
    SARVAM_TTS_MODEL = os.getenv("SARVAM_TTS_MODEL", "bulbul:v4-flash").strip() or "bulbul:v4-flash"
    SARVAM_TTS_SPEAKER = os.getenv("SARVAM_TTS_SPEAKER", "dev_en_conversational").strip() or "dev_en_conversational"

    # Limit incoming upload size to 16 MB for audio recordings.
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024

    # Baseline secure session cookie configuration.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)

    # Reverse proxy / HTTPS settings (OFF by default — enable ONLY behind a trusted proxy).
    TRUST_PROXY_HEADERS = _env_bool("TRUST_PROXY_HEADERS", False)
    TRUSTED_PROXY_COUNT = _env_int("TRUSTED_PROXY_COUNT", 1, minimum=1)
    FORCE_HTTPS = _env_bool("FORCE_HTTPS", False)
    PREFERRED_URL_SCHEME = (os.getenv("PREFERRED_URL_SCHEME", "http").strip().lower() or "http")

    # Password Reset Email Configuration (strictly loaded from env; never hardcoded).
    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = _env_int("SMTP_PORT", 587, minimum=1)
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "").strip()
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_USE_TLS = _env_bool("SMTP_USE_TLS", True)
    MAIL_FROM = os.getenv("MAIL_FROM", "").strip()
    APP_BASE_URL = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    PASSWORD_RESET_EXPIRY_MINUTES = _env_int("PASSWORD_RESET_EXPIRY_MINUTES", 15, minimum=5)

    @classmethod
    def validate(cls):
        """Override in subclasses to enforce environment-specific safety invariants."""
        return None


class DevelopmentConfig(BaseConfig):
    """Local development settings."""

    ENV = "development"
    SECRET_KEY = os.getenv("SECRET_KEY", "").strip() or secrets.token_hex(32)
    DEBUG = _env_bool("FLASK_DEBUG", True)
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)
    FORCE_HTTPS = _env_bool("FORCE_HTTPS", False)
    PREFERRED_URL_SCHEME = os.getenv("PREFERRED_URL_SCHEME", "http").strip().lower() or "http"


class ProductionConfig(BaseConfig):
    """Hardened production settings (DEBUG forced OFF, HTTPS cookies ON by default)."""

    ENV = "production"
    DEBUG = False
    TESTING = False

    SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", True)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_NAME = "__Host-skillmirror_session" if SESSION_COOKIE_SECURE else "skillmirror_session"
    REMEMBER_COOKIE_SECURE = True
    REMEMBER_COOKIE_HTTPONLY = True

    FORCE_HTTPS = _env_bool("FORCE_HTTPS", True)
    PREFERRED_URL_SCHEME = os.getenv("PREFERRED_URL_SCHEME", "https").strip().lower() or "https"

    @classmethod
    def validate(cls):
        raw_key = (cls.SECRET_KEY or "").strip()
        if raw_key.lower() in _DEFAULT_WEAK_KEYS or len(raw_key) < 32:
            raise RuntimeError(
                "Refusing to start in production with a missing, default, or short SECRET_KEY (<32 chars). "
                "Set a strong random SECRET_KEY in environment variables."
            )
        if cls.DEBUG:
            raise RuntimeError("Flask debug mode must be disabled in production.")


CONFIG_MAP = {
    "development": DevelopmentConfig,
    "dev": DevelopmentConfig,
    "production": ProductionConfig,
    "prod": ProductionConfig,
}


def get_config(env_name: str | None = None):
    """Return and validate the configuration class for `env_name` (or `FLASK_ENV`)."""
    selected = (env_name if env_name is not None else os.getenv("FLASK_ENV", "development")).strip().lower()
    cfg_cls = CONFIG_MAP.get(selected, DevelopmentConfig)
    cfg_cls.validate()
    return cfg_cls


# Backwards-compatible alias resolved from current FLASK_ENV.
Config = get_config()
