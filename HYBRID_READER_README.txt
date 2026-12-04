Hybrid reader v21 — based on the supplied original main ZIP.
Extract the full project into a separate folder first. For an existing Git checkout,
copy app.py, static/identity.js, templates/_identity_flow.html and tests/test_hybrid_reader.py
plus this README, preserving .git, .env and existing database. Review git diff before commit.
No new dependencies. Run python -m pip install -r requirements.txt, then
python tests/test_hybrid_reader.py, then python app.py. Open the URL printed by Flask.
The modal should display hybrid-reader-v21. Use HTTPS for camera on remote devices.
QR is optional, supported structured JSON only; unknown formats fall back to OCR.
Printed OCR still runs to cross-check and check specimen text. QR is not authenticated.
Optional back image is used for QR only. Face matching still uses the front image.
Missing/conflicting fields require guest review; manual values are not independently verified.
Tests use synthetic text and mocked route dependencies, not real IDs or browsers.
No database migration. Actual camera, OCR speed and cross-device behavior need testing.
