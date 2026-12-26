# SkillMirror Production Deployment Guide

This guide documents how to run SkillMirror safely in production using **Gunicorn** (Linux/cloud) or **Waitress** (Windows). **Do not use `python app.py` (Werkzeug dev server) in production.**

## 1. Required Production Environment Variables

Configure these in your hosting platform's secret manager or server environment (do **not** commit `.env`):

```env
FLASK_ENV=production
FLASK_DEBUG=False
SECRET_KEY=<64-char random hex secret>

# HTTPS & Secure Cookies (ProductionConfig defaults these ON automatically)
SESSION_COOKIE_SECURE=True
FORCE_HTTPS=True
PREFERRED_URL_SCHEME=https
APP_BASE_URL=https://your-domain.com

# Enable ONLY behind a trusted reverse proxy (Nginx, Caddy, Cloudflare, Render, Railway)
TRUST_PROXY_HEADERS=True
TRUSTED_PROXY_COUNT=1

# Database (keep SQLite for single-node; use PostgreSQL for multi-instance production)
DATABASE_PATH=database/skillmirror.db

# Server-side integrations
SARVAM_API_KEY=<your key>
SMTP_HOST=<smtp host>
SMTP_PORT=587
SMTP_USERNAME=<smtp user>
SMTP_PASSWORD=<smtp password / 16-char app password>
SMTP_USE_TLS=True
MAIL_FROM=<sender address>
```

> **Generate a strong `SECRET_KEY`:** `python -c "import secrets; print(secrets.token_hex(32))"`

## 2. Running with Gunicorn (Linux / Docker / PaaS)

```bash
pip install -r requirements.txt
gunicorn wsgi:app --workers 2 --threads 4 --timeout 120 --bind 0.0.0.0:8000
```

A ready-to-use `Procfile` is included for platforms such as Render, Railway, or Heroku.

## 3. Running with Waitress (Windows Server)

```powershell
.\venv\Scripts\pip.exe install waitress
.\venv\Scripts\waitress-serve.exe --listen=0.0.0.0:8000 wsgi:app
```

## 4. HTTPS & Reverse Proxy (`ProxyFix`) Considerations

- Terminate TLS/HTTPS at a trusted reverse proxy (Nginx, Caddy, ALB, or PaaS edge).
- Forward `X-Forwarded-For`, `X-Forwarded-Proto`, and `X-Forwarded-Host` from the proxy, and set `TRUST_PROXY_HEADERS=True` with `TRUSTED_PROXY_COUNT=<exact number of trusted proxy hops>`.
- **Never** set `TRUST_PROXY_HEADERS=True` if the app is directly exposed to the public internet, or clients can spoof IP/HTTPS headers.
- When HTTPS is active:
  - `ProductionConfig` sets `__Host-skillmirror_session` with `Secure`, `HttpOnly`, and `SameSite=Lax`.
  - `app.py` emits `Strict-Transport-Security: max-age=31536000; includeSubDomains`.
  - `FORCE_HTTPS=True` issues `301` redirects from `http://` to `https://` (exempting `/health` for load-balancer probes).

## 5. Backups & Database Notes

- Create a verified snapshot before every release:
  ```powershell
  .\venv\Scripts\python.exe scripts/backup_db.py backup --label pre_deploy
  ```
- SQLite runs in `WAL` mode with `foreign_keys=ON` and versioned migrations (`schema_migrations`, `PRAGMA user_version = 1`).
- **Using Neon PostgreSQL:**
  1. Set `DATABASE_URL` to your Neon pooled connection string:
     ```env
     DATABASE_URL=postgresql://<user>:<password>@<endpoint>-pooler.<region>.aws.neon.tech/<dbname>?sslmode=require
     ```
  2. Migrate existing SQLite records safely (source SQLite stays untouched):
     ```powershell
     .\venv\Scripts\python.exe scripts/migrate_sqlite_to_postgres.py
     ```
  3. Restart the app — `db.py` automatically switches to Neon PostgreSQL (`prepare_threshold=None`, TLS `sslmode=require`) and `GET /health` reports `"database_backend": "postgresql"`.
- Store `database/` (if using SQLite) and `static/audio/` on a persistent volume (not ephemeral container storage).

## 6. Remaining Operational Recommendations

- Verify real SMTP password-reset delivery in production (note: Gmail requires a 16-character App Password with 2FA enabled).
- For multi-worker deployments, move auth rate limiting from the in-memory limiter (`auth.py`) to Redis (`Flask-Limiter`) or reverse-proxy rules (`limit_req`).
- Set up automated off-site daily backups and uptime monitoring on `GET /health`.
