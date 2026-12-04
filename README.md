# Lazaro Private Resort

Flask and SQLite management, booking and business analytics system. Guests can browse accommodations, book and track reservations without an account. Owner and staff accounts manage bookings, payments, guests, maintenance, inventory and analytics. Identity verification uses browser-based OCR and face matching.

## Setup (Python 3.11 recommended)

1. Create a virtual environment: `python -m venv .venv`
2. Activate it: Windows `.venv\Scripts\activate`; macOS/Linux `source .venv/bin/activate`.
3. Install dependencies: `python -m pip install -r requirements.txt`.
4. Copy `.env.example` to `.env` and configure email and security settings as needed. Use SQLite (`DB_BACKEND=sqlite`).
5. Run `python app.py`, then open http://127.0.0.1:5000.

The application initializes a fresh SQLite database automatically. The original database is deliberately excluded from the submission because it contains private records. The initial local owner account is `owner@lazaro.local` with password `Owner123!`; immediately change it using `python tools/reset_owner_password.py`. Never expose the default account publicly. Configure HTTPS for camera access outside localhost and secure cookies in production.

## Structure

- `identity_ocr.py`: ID parsing, OCR consensus, field validation and face descriptor utilities.
- `app.py`: application entry point, feature registration and compatibility exports.
- `config.py`, `database.py`: settings, schema, migrations and transactions.
- `auth.py`: authentication, permissions, CSRF and password reset.
- `guest.py`, `reservations.py`: guest portal, booking rules and reservation management.
- `identity_routes.py`: identity verification endpoints and session workflow.
- `payments.py`, `analytics.py`, `maintenance.py`: operational features.
- `admin.py`: accommodations, staff, profile, settings and notification views.
- `notifications.py`, `web_helpers.py`, `errors.py`: email, alerts, template helpers and error pages.
- `lazaro_enhancements.py`, `lazaro_rooms.py`: supporting business logic and accommodation definitions.
- `templates/`: Jinja HTML views.
- `static/`: CSS, JavaScript, public images and local OCR/face libraries.
- `tests/`, `test_v*.py`, `test_v29_order.js`: existing verification scripts.
- `tools/`, `scripts/`: maintenance and deployment helpers.
- `wsgi.py`, `render.yaml`, `Procfile`: deployment entry points.

CSS is grouped into shared base (`style.css`), shared design layers (`lazaro.css`), remaining cascade layers and page-specific styles. Original cascade order is retained.

## Testing

Start the app once to create the local database before running tests that copy it. Run `python tests/run_checks.py` and other scripts in `tests/` from the project root. Use a disposable database and disable external email during tests. Never use real guest records in a submission or test fixture.

The feature modules register their existing routes on the shared Flask application; endpoint names are unchanged. Local imports resolve cross-feature dependencies and preserve existing test hooks. The legacy MySQL export check is explicitly skipped when the optional export is absent. The current offline OCR checks are `python -m unittest test_v24 test_v30_adaptive` and `node test_v29_order.js`.

Verification of this refactor: 176/176 main checks passed, 9/9 current offline OCR checks passed, sequential recognition passed, and all 67 route signatures and fresh SQLite schema definitions matched the preceding version. Six additional historical suites did not fully pass on either version with the same synthetic fixture. Live camera, email delivery and browser visual comparison remain unverified.

See `PRIVACY.md` and the deployment and migration guides for operational details. Some historical guides describe earlier versions; the current source and this README take precedence.
