"""Production WSGI entrypoint.

Use this instead of pointing a server directly at ``app.py``:

    gunicorn wsgi:app --bind 0.0.0.0:$PORT
    waitress-serve --host=127.0.0.1 --port=5000 wsgi:app

Set TRUST_PROXY=1 only when the app is behind a reverse proxy you control.
Environment variables must be exported before starting the server because
``app.py`` reads them (and initializes the database) at import time.
"""

import os

from werkzeug.middleware.proxy_fix import ProxyFix

from app import app as _app

if os.environ.get("TRUST_PROXY", "0") == "1":
    _app.wsgi_app = ProxyFix(
        _app.wsgi_app,
        x_for=1,
        x_proto=1,
        x_host=1,
        x_port=1,
    )

app = _app
