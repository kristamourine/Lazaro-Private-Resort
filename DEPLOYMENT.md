# Deployment - self-hosted

This is the current recommended shape for Lazaro Private Resort. No cloud
account or paid API is required for identity verification: OCR and face
matching run locally in the browser.

## Current runtime

- Flask app served by **Waitress** on `127.0.0.1:5000`.
- A reverse proxy (Caddy or Nginx) terminates HTTPS and forwards to Waitress.
- Tailscale Funnel is also supported for a private HTTPS URL
  (`scripts/start_lazaro_tailscale.ps1`) if no public reverse proxy is available.
- Database: **SQLite file** at `LAZARO_DB`. Backups and the generated secret key
  live next to that file.

## Environment

Copy `.env.example` to `.env` and fill in real values. Never commit `.env`.

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Session/reset-link signing. Generate with `python -c "import secrets; print(secrets.token_hex(32))"`. |
| `LAZARO_DB` | Absolute path to the SQLite file on persistent storage. |
| `COOKIE_SECURE` | `1` when HTTPS is always used. |
| `TRUST_PROXY` | `1` only behind a proxy you control; enables `X-Forwarded-*` handling in `wsgi.py`. |
| `PREFERRED_URL_SCHEME` | `https` behind HTTPS termination. |
| `PENDING_HOLD_HOURS` | Pending reservation hold window (default 24). |
| `IDENTITY_DEMO_MODE` | `0` in production. Sample identity records are admin/dev-only. |
| `EMAIL_PROVIDER`, `MAIL_*` / `RESEND_*` | Booking email delivery. Leave unset to log-only locally. |

## Start

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # Windows PowerShell
.venv\Scripts\python -m waitress --host=127.0.0.1 --port=5000 wsgi:app
```

On macOS/Linux use `source .venv/bin/activate` and
`waitress-serve --host=127.0.0.1 --port=5000 wsgi:app`.

Check `https://<your-host>/healthz` for `{"ok":true}`.

## Reverse proxy notes

Forward `Host`, `X-Forwarded-Proto`, and `X-Forwarded-For`. Set
`TRUST_PROXY=1`, `COOKIE_SECURE=1`, and `PREFERRED_URL_SCHEME=https` together.
Do not expose port 5000 directly to the internet.

Security headers (CSP, HSTS on HTTPS, `Permissions-Policy`, nosniff,
same-origin framing) are added in `app.py`. The CSP allows the app's own assets,
the local OCR/face workers, Google Fonts, and the Chart.js CDN used by
analytics.

## MySQL target

`lazaro_resort_mysql.sql` is a generated reference schema for MySQL 8. The
current Python runtime still uses SQLite; `DB_BACKEND` and `DATABASE_URL` in
`.env.example` are placeholders for that migration. Until the adapter is
wired, keep `DB_BACKEND=sqlite` and put the SQLite file on persistent storage.
Do not point production at MySQL without a tested adapter and migration.

## Backups

- SQLite: copy the database only while the app is stopped, or use the app's
  backup endpoint/helper which calls SQLite's online backup API.
- MySQL: use `mysqldump` with a dedicated read-only backup user.
- Keep at least one backup outside the app directory, and test restore.

## Verification privacy

The app stores extracted identity fields and numeric face descriptors only.
Recognized OCR text is sent transiently for server-side parsing and is discarded;
raw ID and selfie images stay in the browser and are discarded after processing.
There is no image-based manual review. See `PRIVACY.md`.
