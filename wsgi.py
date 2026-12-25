"""Production WSGI entry point for SkillMirror (Gunicorn / Waitress).

Examples:
    Linux / Docker (Gunicorn):
        gunicorn wsgi:app --workers 2 --threads 4 --timeout 120 --bind 0.0.0.0:8000

    Windows (Waitress):
        waitress-serve --listen=0.0.0.0:8000 wsgi:app
"""

from app import app  # noqa: F401
