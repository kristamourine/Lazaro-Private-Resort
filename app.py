"""Lazaro Private Resort - Management, Booking and Business Analytics System.

Flask + SQLite. Guests book without an account; Staff and Owner use the
operations dashboard (Calendar & Bookings, Analytics, Maintenance).
"""
import calendar
import csv
import hashlib
import io
import json
import math
import os
import re
import secrets
import smtplib
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from functools import wraps
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import lazaro_enhancements as enhance
import lazaro_rooms as rooms
import mysql_adapter as mysql_db
import ocr_engine as ocr_srv
from identity_ocr import (
    FIELD_KEYS,
    NAME_KEYS,
    consensus_identity_fields,
    crop_fields,
    hybrid_identity_fields,
    merge_scan_fields,
    separate_qr_names,
    structured_fields,
)

from flask import (Flask, Response, abort, flash, g, has_request_context, jsonify, redirect,
                   render_template, request, send_from_directory, session, url_for)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
_MAIL_ENV_KEYS = set()  # keys that came from .env; safe to refresh on edits
_ENV_FILE_SIGNATURE = None
_LAST_MAIL_ERROR = ''

# Real resort contact details. These are the guest-facing fallbacks when the
# Profile -> Resort information fields are blank, and the destination for
# automatic booking / update / report emails.
RESORT_EMAIL = 'lazaroprivresort@gmail.com'
RESORT_PHONE = '09228141255'
RESORT_FACEBOOK = 'https://www.facebook.com/share/1Ci8Sp4JdK/'


def _load_env_file(path, refresh=False, remember=False):
    """Populate os.environ from a KEY=VALUE .env file. Existing variables win.

    refresh=True re-applies keys that came from .env only when the file itself
    changed, so edited credentials take effect without restarting Flask while
    runtime environment overrides (and test stubs) are left alone.
    """
    global _ENV_FILE_SIGNATURE
    if not os.path.exists(path):
        return
    try:
        with open(path, encoding='utf-8') as fh:
            lines = fh.readlines()
    except OSError:
        return
    signature = hash(tuple(lines))
    if refresh and signature == _ENV_FILE_SIGNATURE:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and (key not in os.environ or (refresh and key in _MAIL_ENV_KEYS)):
            os.environ[key] = value
            if remember:
                _MAIL_ENV_KEYS.add(key)
    _ENV_FILE_SIGNATURE = signature


_load_env_file(os.path.join(BASE_DIR, '.env'), remember=True)
DB_PATH = os.environ.get('LAZARO_DB') or os.path.join(BASE_DIR, 'lazaro_resort.db')
DATA_DIR = os.path.dirname(os.path.abspath(DB_PATH))
BACKUP_DIR = os.path.join(DATA_DIR, 'backups')
INSTANCE_DIR = os.path.join(DATA_DIR, 'instance')
UPLOAD_DIR = os.path.join(BASE_DIR, 'static', 'uploads')
# Payment proofs are private; they are never placed in the public static tree.
PAYMENT_UPLOAD_DIR = os.path.join(DATA_DIR, 'payment_uploads')
for _d in (BACKUP_DIR, INSTANCE_DIR, UPLOAD_DIR, PAYMENT_UPLOAD_DIR):
    os.makedirs(_d, exist_ok=True)
for _legacy in os.listdir(UPLOAD_DIR):
    if _legacy.startswith('ref-') and os.path.isfile(os.path.join(UPLOAD_DIR, _legacy)):
        _target = os.path.join(PAYMENT_UPLOAD_DIR, _legacy)
        if not os.path.exists(_target):
            os.replace(os.path.join(UPLOAD_DIR, _legacy), _target)


DB_BACKEND = (os.environ.get('DB_BACKEND') or 'sqlite').strip().lower()
DATABASE_URL = (os.environ.get('DATABASE_URL') or '').strip()
DB_ERROR = (sqlite3.Error, mysql_db.MYSQL_ERROR)
DB_INTEGRITY_ERROR = (sqlite3.IntegrityError, mysql_db.MYSQL_INTEGRITY_ERROR)
DB_OPERATIONAL_ERROR = (sqlite3.OperationalError, mysql_db.MYSQL_OPERATIONAL_ERROR)


def connect_db():
    """Return a SQLite or MySQL connection depending on DB_BACKEND + DATABASE_URL."""
    if DB_BACKEND == 'mysql':
        if not DATABASE_URL:
            raise RuntimeError('DB_BACKEND=mysql requires DATABASE_URL in .env')
        return mysql_db.MySQLConnectionWrapper(DATABASE_URL)
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def _load_secret_key():
    env = os.environ.get('SECRET_KEY')
    if env:
        return env
    path = os.path.join(INSTANCE_DIR, 'secret_key')
    if os.path.exists(path):
        with open(path) as fh:
            return fh.read().strip()
    key = secrets.token_hex(32)
    with open(path, 'w') as fh:
        fh.write(key)
    return key


app = Flask(__name__)
app.secret_key = _load_secret_key()
app.config.update(
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    # Pick up template edits without needing a process restart. Static assets
    # already carry an mtime cache-buster via static_v(), so a short browser
    # cache is safe and saves a repeat download on phones.
    TEMPLATES_AUTO_RELOAD=True,
    SEND_FILE_MAX_AGE_DEFAULT=3600,
    # Secure cookies are opt-in so local HTTP development still works.
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE', '0') == '1',
)
if os.environ.get('PREFERRED_URL_SCHEME'):
    app.config['PREFERRED_URL_SCHEME'] = os.environ['PREFERRED_URL_SCHEME'].strip().lower()
try:
    PENDING_HOLD_HOURS = max(1.0, float(os.environ.get('PENDING_HOLD_HOURS', '24') or 24))
except (TypeError, ValueError):
    PENDING_HOLD_HOURS = 24.0
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp'}
STAY_TIMER_HOURS = 16
EXTENSION_HOUR_RATE = 700.0
MAX_EXTENSION_HOURS = 24

SCHEMA_VERSION = 7
try:
    APP_TZ = ZoneInfo('Asia/Manila')
except ZoneInfoNotFoundError:
    # Windows has no system tz database; tzdata is optional in requirements.
    # Asia/Manila is a fixed UTC+8 zone, so this is an exact equivalent.
    APP_TZ = timezone(timedelta(hours=8))
STATUSES = ['Pending', 'Confirmed', 'Declined', 'Cancelled', 'Checked-in', 'Checked-out']
RESERVATION_PREVIEW_LIMIT = 5   # compact table by default; "Show all" reveals the rest
MAINTENANCE_PREVIEW_LIMIT = 5
BLOCKING = ('Confirmed', 'Checked-in')               # block the calendar
LIVE = ('Pending', 'Confirmed', 'Checked-in')         # still active requests / stays
REVENUE_STATUSES = ('Confirmed', 'Checked-in', 'Checked-out')
PRICE_UNITS = ['per booking', 'per night', 'per person', 'per person per night']
MAINT_STATUSES = ['Pending', 'In Progress', 'Completed']
PRIORITIES = ['Low', 'Normal', 'High', 'Urgent']
MAINT_CATEGORIES = ['Room/Cottage', 'Facility', 'Pool', 'Equipment', 'Electrical', 'Plumbing', 'Other']
ACC_KINDS = ['Whole Resort', 'Floor', 'Room', 'Cottage', 'Villa', 'Package', 'Other']
GUEST_STAY_TYPES = ['Whole Resort', 'Ground floor', '2nd floor']
PHOTO_CATEGORIES = ['Garden', 'Swimming Pool', 'Cottage', 'Facilities', 'Rooms', 'Villas', 'Resort Photos', 'Homepage Banner']
BANNER_CATEGORY = 'Homepage Banner'
MAX_NIGHTS = 30
MAX_GUESTS = 100          # safety ceiling for "no guest limit" requests
RESET_CODE_MINUTES = 5   # an emailed/SMS password-reset code lives this long
RESET_CODE_ATTEMPTS = 5   # wrong guesses allowed before a new code is needed
RESET_RESEND_SECONDS = 60  # strict per-account resend cooldown
RESET_SMS_HOURLY_LIMIT = 3  # anti-SMS-pumping per account/IP
RESET_VERIFIED_MINUTES = 10  # time to choose a new password after the code checks out
PAYMENT_METHODS = ('Cash', 'GCash', 'Maya', 'Bank Transfer', 'E-wallet', 'Other')
IDENTITY_BUILD = 'hybrid-reader-v30-adaptive'
ID_TYPES = ('Philippine National ID', "Driver's License", 'Passport', 'UMID')
# The OCR text must actually look like the ID type the guest selected. These
# are local, heuristic checks - they cannot confirm that a document is genuine.
ID_TYPE_KEYWORDS = {
    'Philippine National ID': ('philippine national id', 'philippine nationa',
                               'philippine identification', 'philsys', 'national id',
                               'ephilid', 'e-philid', 'pambansang pagkakakilanlan',
                               'pambansang pagkakakilanlan', 'pcn'),
    "Driver's License": ("driver's license", 'drivers license', 'driver license',
                         'drivers licence', 'driving licence', 'land transportation office',
                         'lto'),
    'Passport': ('passport', 'pasaporte'),
    'UMID': ('umid', 'unified multi-purpose id', 'unified multipurpose id', 'crn'),
}
ID_TYPE_SCHEMAS = {
    'Philippine National ID': {
        'expiry_required': False, 'address_required': True,
        'id_number_pattern': r'(?:\d{4}-){3}\d{4}|(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{6}',
        'id_number_label': '16-digit PhilSys Card Number or 6-character Digital ID',
        'keywords': ('republika ng pilipinas', 'republic of the philippines',
                     'pambansang pagkakakilanlan', 'philippine national id',
                     'philippine identification', 'apelyido', 'mga pangalan',
                     'tirahan', 'philsys', 'pcn'),
    },
    'UMID': {
        'expiry_required': False, 'address_required': True,
        'id_number_pattern': r'\d{4}-\d{7}-\d',
        'id_number_label': '12-digit CRN (XXXX-XXXXXXX-X)',
        'keywords': ('umid', 'unified multi-purpose id', 'unified multipurpose id', 'umid no'),
    },
    "Driver's License": {
        'expiry_required': True, 'address_required': True,
        'id_number_pattern': r'[A-Z]\d{2}-\d{2}-\d{6}',
        'id_number_label': 'License No. (X00-00-000000)',
        'keywords': ("driver's license", 'drivers license', 'driver license', 'drivers licence', 'driving licence'),
    },
    'Passport': {
        'expiry_required': True, 'address_required': False,
        'id_number_pattern': r'[A-Z0-9]{9}',
        'id_number_label': 'Passport No.',
        'keywords': ('passport',),
    },
}

OCR_FIELD_LABELS = {
    'full_name': ('full name', 'name of holder', 'surname', 'apelyido',
                  'last name', 'first name', 'given names', 'pangalan'),
    'dob': ('date of birth', 'birth date', 'd.o.b', 'dob',
            'petsa ng kapanganakan', 'kapanganakan'),
    'address': ('address', 'adoress', 'tirahan'),
    'id_number': ('id no', 'id number', 'id #', 'license no', 'license #',
                  'dl no', 'passport no', 'passport #', 'umid no', 'crn',
                  'digital id number', 'philsys card number', 'philsys card no',
                  'card number', 'card no', 'pcn', 'psn'),
}
IDENTITY_MONTHS = {
    'january': 1, 'jan': 1, 'february': 2, 'feb': 2, 'march': 3, 'mar': 3,
    'april': 4, 'apr': 4, 'may': 5, 'june': 6, 'jun': 6, 'july': 7, 'jul': 7,
    'august': 8, 'aug': 8, 'september': 9, 'sep': 9, 'october': 10, 'oct': 10,
    'november': 11, 'nov': 11, 'december': 12, 'dec': 12,
    'enero': 1, 'pebrero': 2, 'marso': 3, 'abril': 4, 'mayo': 5, 'hunyo': 6,
    'hulyo': 7, 'agosto': 8, 'septiyembre': 9, 'oktubre': 10, 'nobyembre': 11,
    'disyembre': 12,
}
OCR_LABEL_PATTERNS = {
    'full_name': re.compile(
        r'\b(?:full\s*name|name\s*of\s*holder)\b', re.I),
    'dob': re.compile(
        r'\b(?:date\s*of\s*birth|birth\s*date|birthdate|d\.?\s*o\.?\s*b\.?|'
        r'petsa\s*ng\s*kapanganakan|kapanganakan)\b', re.I),
    'address': re.compile(r'\b(?:address|adoress|tirahan)\b', re.I),
    'id_number': re.compile(
        r'\b(?:digital\s*id\s*number|phil\s*sys\s*(?:card\s*)?(?:no\.?|number|#)|'
        r'card\s*(?:no\.?|number|#)|pcn|psn|id\s*(?:no\.?|number|#)|'
        r'license\s*(?:no\.?|number|#)|dl\s*(?:no\.?|number)|'
        r'passport\s*(?:no\.?|number|#)|umid\s*(?:no\.?|number)|crn)\b', re.I),
    'expiry': re.compile(
        r'\b(?:date\s*of\s*expiry|expiry|expiration|valid\s*until|expires|hanggang)\b', re.I),
}
OCR_NAME_COMPONENTS = re.compile(
    r'\b(?:first\s*name|given\s*names?|mga\s*pangalan|gitnang\s*apelyido|middle\s*name|'
    r'last\s*name|surname|apelyido|pangalan)\b', re.I)
# Server-side stage is the NEXT action the guest must complete. Keeping it in
# the database (not only in the browser) prevents skipping a verification step.
VERIFY_STAGES = ('upload', 'scan', 'face', 'personal', 'verified')
VERIFY_POSES = (
    ('center', 'Look straight at the camera'),
    ('left', 'Turn your head slightly to the left'),
    ('right', 'Turn your head slightly to the right'),
    ('closer', 'Move a little closer'),
    ('farther', 'Move a little farther back'),
)
VERIFY_POSE_KEYS = tuple(key for key, _ in VERIFY_POSES)
VERIFY_FACE_THRESHOLD = 0.55     # Euclidean distance for 128-d face-api descriptors
VERIFY_MAX_ATTEMPTS = 5


def status_label(value):
    """Guest-facing status names. Defined here so core templates are never
    dependent on enhancement blueprint registration order."""
    return enhance.STATUS_LABELS.get(value or '', value or '')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('Owner','Staff')), active INTEGER NOT NULL DEFAULT 1, can_bookings INTEGER DEFAULT 1, can_payments INTEGER DEFAULT 0, can_maintenance INTEGER DEFAULT 1, can_guests INTEGER DEFAULT 1, phone TEXT DEFAULT '', last_login TEXT DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS resort (id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL, description TEXT DEFAULT '', phone TEXT DEFAULT '', email TEXT DEFAULT '', address TEXT DEFAULT '', facebook TEXT DEFAULT '', hours TEXT DEFAULT '', policies TEXT DEFAULT '', cover_image TEXT DEFAULT '', logo TEXT DEFAULT '', payment_instructions TEXT DEFAULT '', bank_name TEXT DEFAULT '', bank_account_number TEXT DEFAULT '', gcash_number TEXT DEFAULT '', payment_qr TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS accommodations (id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, description TEXT DEFAULT '', price REAL NOT NULL DEFAULT 0, price_unit TEXT NOT NULL DEFAULT 'per booking', capacity INTEGER NOT NULL DEFAULT 1, amenities TEXT DEFAULT '', image TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'Available', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS guests (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL, facebook TEXT DEFAULT '', created_at TEXT NOT NULL, dob TEXT DEFAULT '', address TEXT DEFAULT '', id_number TEXT DEFAULT '', id_type TEXT DEFAULT '', id_expiry TEXT DEFAULT '', identity_verified_at TEXT DEFAULT '', identity_verification_id INTEGER, UNIQUE(email, phone));
CREATE TABLE IF NOT EXISTS identity_verifications (id INTEGER PRIMARY KEY, verify_key TEXT UNIQUE NOT NULL, guest_id INTEGER REFERENCES guests(id), status TEXT NOT NULL DEFAULT 'Started', stage TEXT NOT NULL DEFAULT 'upload', id_type TEXT DEFAULT '', full_name TEXT DEFAULT '', dob TEXT DEFAULT '', address TEXT DEFAULT '', id_number TEXT DEFAULT '', expiry TEXT DEFAULT '', age INTEGER DEFAULT 0, id_descriptor TEXT DEFAULT '', selfie_descriptor TEXT DEFAULT '', match_score REAL DEFAULT 0, consent INTEGER DEFAULT 0, is_demo INTEGER DEFAULT 0, scan_attempts INTEGER DEFAULT 0, face_attempts INTEGER DEFAULT 0, failure_reason TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, verified_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS reservations (id INTEGER PRIMARY KEY, reference TEXT UNIQUE NOT NULL, guest_id INTEGER NOT NULL REFERENCES guests(id), accommodation_id INTEGER NOT NULL REFERENCES accommodations(id), checkin TEXT NOT NULL, checkout TEXT DEFAULT '', checkin_time TEXT DEFAULT '', checkout_time TEXT DEFAULT '', extension_hours INTEGER NOT NULL DEFAULT 0, extension_amount REAL NOT NULL DEFAULT 0, actual_checkin_at TEXT DEFAULT '', actual_checkout_at TEXT DEFAULT '', timer_end_at TEXT DEFAULT '', one_hour_warned INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0, booking_type TEXT DEFAULT 'Overnight', guests_count INTEGER NOT NULL, amount REAL NOT NULL DEFAULT 0, down_payment REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'Pending', payment_status TEXT NOT NULL DEFAULT 'Unpaid', message TEXT DEFAULT '', decline_reason TEXT DEFAULT '', internal_note TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS payments (id INTEGER PRIMARY KEY, reservation_id INTEGER NOT NULL REFERENCES reservations(id), amount REAL NOT NULL, method TEXT NOT NULL, reference_note TEXT DEFAULT '', reference_image TEXT DEFAULT '', payment_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Verified', verified_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS maintenance (id INTEGER PRIMARY KEY, reference TEXT UNIQUE NOT NULL, accommodation_id INTEGER REFERENCES accommodations(id), facility TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL, priority TEXT NOT NULL DEFAULT 'Normal', status TEXT NOT NULL DEFAULT 'Pending', reporter_id INTEGER REFERENCES users(id), assigned_to INTEGER REFERENCES users(id), resolution TEXT DEFAULT '', reported_at TEXT NOT NULL, resolved_at TEXT DEFAULT '', updated_by INTEGER REFERENCES users(id), updated_at TEXT DEFAULT '', blocks_accommodation INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY, recipient_id INTEGER REFERENCES users(id), category TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, related_type TEXT DEFAULT '', related_id INTEGER DEFAULT 0, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS favorites (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), target_type TEXT NOT NULL, target_id INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(user_id,target_type,target_id));
CREATE TABLE IF NOT EXISTS activity_logs (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), action TEXT NOT NULL, related_type TEXT DEFAULT '', related_id INTEGER DEFAULT 0, details TEXT DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS resort_photos (id INTEGER PRIMARY KEY, filename TEXT NOT NULL, caption TEXT DEFAULT '', description TEXT DEFAULT '', category TEXT NOT NULL DEFAULT 'Resort Photos', uploaded_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS accommodation_photos (id INTEGER PRIMARY KEY, accommodation_id INTEGER NOT NULL REFERENCES accommodations(id), filename TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS password_reset_codes (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), code_hash TEXT NOT NULL, salt TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT 'email', expires_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_sent_at TEXT NOT NULL DEFAULT '');
'''

INDEXES = '''
CREATE INDEX IF NOT EXISTS idx_res_dates ON reservations(accommodation_id, checkin, checkout, status);
CREATE INDEX IF NOT EXISTS idx_res_status ON reservations(status);
CREATE INDEX IF NOT EXISTS idx_res_created ON reservations(created_at);
CREATE INDEX IF NOT EXISTS idx_pay_res ON payments(reservation_id, status);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(recipient_id, is_read);
CREATE INDEX IF NOT EXISTS idx_maint_status ON maintenance(status);
CREATE INDEX IF NOT EXISTS idx_verify_key ON identity_verifications(verify_key);
CREATE INDEX IF NOT EXISTS idx_verify_guest ON identity_verifications(guest_id);
'''


# --------------------------------------------------------------------------
# Database helpers
# --------------------------------------------------------------------------
def now():
    """Consistent Asia/Manila timestamp for every audit and business record."""
    return datetime.now(APP_TZ).strftime('%Y-%m-%d %H:%M:%S')


def today():
    """Current calendar date in Asia/Manila."""
    return datetime.now(APP_TZ).date()


def backup_db(label='manual'):
    """Copy the live database (SQLite online backup or MySQL logical snapshot)."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if DB_BACKEND == 'mysql':
        name = f"lazaro_mysql_{label}_{datetime.now():%Y%m%d_%H%M%S}.json"
        dest = os.path.join(BACKUP_DIR, name)
        conn = connect_db()
        try:
            tables = [r[0] for r in conn.execute("SHOW TABLES").fetchall()]
            snap = {t: [dict(zip(r.keys(), r)) for r in conn.execute(f"SELECT * FROM `{t}`").fetchall()] for t in tables}
            with open(dest, 'w', encoding='utf-8') as fh:
                json.dump(snap, fh, default=str)
        finally:
            conn.close()
        return name
    name = f"lazaro_resort_{label}_{datetime.now():%Y%m%d_%H%M%S}.db"
    dest = os.path.join(BACKUP_DIR, name)
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return name


def _add_column(conn, table, name, ddl):
    cols = [r[1] for r in conn.execute(f'PRAGMA table_info({table})')]
    if name not in cols:
        conn.execute(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}')


REFERENCE_PREFIX = 'LZR-'
REFERENCE_RE = re.compile(r'^LZR-(\d{5,})$', re.I)


def migrate_booking_references(conn):
    """Convert every reservation reference to sequential LZR-00000 form and keep
    denormalized copies (receipts, notices, audit text) in sync."""
    rows = conn.execute('SELECT id, reference FROM reservations ORDER BY id').fetchall()
    if not rows:
        return
    old_by_id = {r['id']: (r['reference'] or '') for r in rows}
    for r in rows:
        conn.execute('UPDATE reservations SET reference=? WHERE id=?', ('__LZR_MIGRATION_' + str(r['id']), r['id']))
    remap = {}
    for index, r in enumerate(rows, 1):
        old = old_by_id[r['id']]
        new = REFERENCE_PREFIX + str(index).zfill(5)
        conn.execute('UPDATE reservations SET reference=? WHERE id=?', (new, r['id']))
        remap[old] = new
        remap[old.upper()] = new
        remap[old.lower()] = new
    for table, column in (('receipts', 'reference'),):
        try:
            for old, new in remap.items():
                if old:
                    conn.execute('UPDATE ' + table + ' SET ' + column + '=? WHERE ' + column + '=?', (new, old))
        except DB_OPERATIONAL_ERROR:
            pass
    for table, column in (('notifications', 'message'), ('notifications', 'title'),
                          ('activity_logs', 'details'), ('activity_logs', 'action'),
                          ('audit', 'details'), ('audit', 'action')):
        try:
            for old, new in remap.items():
                if old:
                    conn.execute('UPDATE ' + table + ' SET ' + column + '=REPLACE(' + column + ', ?, ?) WHERE ' + column + ' LIKE ?',
                                 (old, new, '%' + old + '%'))
        except DB_OPERATIONAL_ERROR:
            pass
        except DB_INTEGRITY_ERROR:
            # Audit rows are append-only (a trigger rejects every UPDATE), so the
            # old reference stays in their recorded text. Never let that stop the
            # migration: the reservations themselves are already renumbered.
            pass


def init_db():
    """Create the database on first run and upgrade older files in place.

    Existing records are never deleted. A backup copy is made before any
    schema upgrade of an existing database.
    """
    existed = DB_BACKEND == 'mysql' or (os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0)
    conn = connect_db()
    try:
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        has_tables = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        if existed and has_tables and version < SCHEMA_VERSION:
            conn.close()
            backup_db(f'before_upgrade_v{SCHEMA_VERSION}')
            conn = connect_db()
        conn.executescript(SCHEMA)
        # additive migrations for databases created by earlier versions
        _add_column(conn, 'users', 'phone', "TEXT DEFAULT ''")
        _add_column(conn, 'users', 'backup_email', "TEXT DEFAULT ''")
        _add_column(conn, 'users', 'last_login', "TEXT DEFAULT ''")
        _add_column(conn, 'password_reset_codes', 'salt', "TEXT DEFAULT ''")
        _add_column(conn, 'password_reset_codes', 'channel', "TEXT DEFAULT 'email'")
        _add_column(conn, 'password_reset_codes', 'last_sent_at', "TEXT DEFAULT ''")
        _add_column(conn, 'resort', 'logo', "TEXT DEFAULT ''")
        _add_column(conn, 'resort', 'payment_instructions', "TEXT DEFAULT ''")
        _add_column(conn, 'resort', 'bank_name', "TEXT DEFAULT ''")
        _add_column(conn, 'resort', 'bank_account_number', "TEXT DEFAULT ''")
        _add_column(conn, 'resort', 'gcash_number', "TEXT DEFAULT ''")
        _add_column(conn, 'resort', 'payment_qr', "TEXT DEFAULT ''")
        _add_column(conn, 'maintenance', 'updated_by', 'INTEGER')
        _add_column(conn, 'maintenance', 'updated_at', "TEXT DEFAULT ''")
        _add_column(conn, 'maintenance', 'blocks_accommodation', 'INTEGER NOT NULL DEFAULT 0')
        # v7: guest identity data prefilled from the OCR/face verification wizard.
        _add_column(conn, 'guests', 'dob', "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'address', "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'id_number', "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'id_type', "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'id_expiry', "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'identity_verified_at', "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'identity_verification_id', 'INTEGER')
        _add_column(conn, 'reservations', 'checkin_time', "TEXT DEFAULT ''")
        _add_column(conn, 'reservations', 'checkout_time', "TEXT DEFAULT ''")
        _add_column(conn, 'reservations', 'extension_hours', 'INTEGER NOT NULL DEFAULT 0')
        _add_column(conn, 'reservations', 'extension_amount', 'REAL NOT NULL DEFAULT 0')
        _add_column(conn, 'reservations', 'actual_checkin_at', "TEXT DEFAULT ''")
        _add_column(conn, 'reservations', 'actual_checkout_at', "TEXT DEFAULT ''")
        _add_column(conn, 'reservations', 'timer_end_at', "TEXT DEFAULT ''")
        _add_column(conn, 'reservations', 'one_hour_warned', 'INTEGER NOT NULL DEFAULT 0')
        _add_column(conn, 'reservations', 'deleted', 'INTEGER NOT NULL DEFAULT 0')
        _add_column(conn, 'resort_photos', 'description', "TEXT DEFAULT ''")
        _add_column(conn, 'identity_verifications', 'last_name', "TEXT DEFAULT ''")
        _add_column(conn, 'identity_verifications', 'given_name', "TEXT DEFAULT ''")
        _add_column(conn, 'identity_verifications', 'middle_name', "TEXT DEFAULT ''")
        _add_column(conn, 'identity_verifications', 'suffix', "TEXT DEFAULT ''")
        conn.execute("UPDATE maintenance SET status='Pending' WHERE status='Reported'")
        conn.execute("UPDATE maintenance SET status='Completed' WHERE status='Resolved'")
        conn.executescript(INDEXES)
        # Additive v4 structures: audit, receipts, refunds, inventory, idempotency.
        enhance.migrate(conn)
        # Standardize every booking/reservation reference to LZR-00000.
        migrate_booking_references(conn)
        if not conn.execute('SELECT id FROM users LIMIT 1').fetchone():
            conn.execute(
                'INSERT INTO users(name,email,password_hash,role,active,can_bookings,can_payments,can_maintenance,can_guests,created_at) VALUES(?,?,?,?,1,1,1,1,1,?)',
                ('Resort Owner', 'owner@lazaro.local', generate_password_hash('Owner123!'), 'Owner', now()))
        if not conn.execute('SELECT id FROM resort WHERE id=1').fetchone():
            conn.execute('INSERT INTO resort(id,name,description) VALUES(1,?,?)', (
                'Lazaro Private Resort',
                'Welcome to Lazaro Private Resort. Update this description from Account and Resort Profile.'))
        rooms.seed_empty(conn, now())
        conn.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
        conn.commit()
    finally:
        conn.close()


init_db()
enhance.register(app, sys.modules[__name__])


def db():
    if 'db' not in g:
        g.db = connect_db()
    return g.db

@app.teardown_appcontext
def close_db(_=None):
    conn = g.pop('db', None)
    if conn is not None:
        conn.close()


@contextmanager
def tx():
    """Write transaction (locks the DB so availability checks + inserts are atomic)."""
    conn = db()
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield conn
        conn.execute('COMMIT')
    except BaseException:
        conn.execute('ROLLBACK')
        raise


def marks(values):
    return ','.join('?' * len(values))


# --------------------------------------------------------------------------
# Identity verification (guest booking gate)
#
# OCR and face image processing run in the browser. Recognized OCR text is
# transiently sent for server-side parsing; numeric 128-value descriptors are
# retained. Raw ID and selfie images are never uploaded, stored, or served.
# --------------------------------------------------------------------------
def identity_clean(value, limit=180):
    return re.sub(r'\s+', ' ', str(value or '')).strip()[:limit]


def parse_identity_date(value):
    """Normalise common ID date formats, including month names, to YYYY-MM-DD."""
    s = identity_clean(value, 40).replace('–', '-').replace('—', '-')
    s = re.sub(r'\s*[-/.]\s*', '-', s)
    s = re.sub(r'(?<=\d)\s+(?=\d)', '-', s) if re.fullmatch(r'\d{1,4}\s+\d{1,2}\s+\d{1,4}', s) else s
    s = re.sub(r'(?<=[A-Za-z])[-.](?=\s*\d)', ' ', s)
    s = re.sub(r'(?<=\d)-(?=[A-Za-z])', ' ', s)
    s = re.sub(r'(?<=[A-Za-z])-(?=\d)', ' ', s)
    m = re.fullmatch(r'(\d{4})-(\d{1,2})-(\d{1,2})', s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.fullmatch(r'(\d{1,2})-(\d{1,2})-(\d{4})', s)
        if m:
            mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if mo > 12 and d <= 12:
                mo, d = d, mo
        else:
            m = re.fullmatch(r'([A-Za-z]+)\s+(\d{1,2})(?:,)?\s*(\d{4})', s)
            if m and m.group(1).lower() in IDENTITY_MONTHS:
                mo, d, y = IDENTITY_MONTHS[m.group(1).lower()], int(m.group(2)), int(m.group(3))
            else:
                m = re.fullmatch(r'(\d{1,2})\s+([A-Za-z]+)(?:,)?\s*(\d{4})', s)
                if not m or m.group(2).lower() not in IDENTITY_MONTHS:
                    return ''
                d, mo, y = int(m.group(1)), IDENTITY_MONTHS[m.group(2).lower()], int(m.group(3))
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ''


def detect_identity_type(text):
    """Classify a Philippine ID from its printed header, MRZ, or QR field names."""
    raw = str(text or '')
    s = re.sub(r'\s+', ' ', raw).upper()
    if re.search(r"\b(?:LAND TRANSPORTATION OFFICE|DRIVER'?S LICEN[CS]E|DRIVER LICEN[CS]E|LTO)\b", s):
        return "Driver's License"
    if re.search(r'\b(?:UNIFIED MULTI[- ]?PURPOSE ID|UMID|CRN)\b', s):
        return 'UMID'
    national_markers = (
        'PHILIPPINE IDENTIFICATION', 'PHILIPPINE NATIONAL ID', 'PHILSYS',
        'PAMBANSANG PAGKAKAKILANLAN', 'PCN', 'EPHILID', 'E-PHILID',
        'PHILIPPINE NATIONA',
    )
    philsys_structure = ('DIGITAL ID NUMBER' in s and any(
        marker in s for marker in ('APELYIDO', 'TIRAHAN', 'MGA PANGALAN')))
    if any(marker in s for marker in national_markers) or philsys_structure:
        return 'Philippine National ID'
    mrz_lines = [re.sub(r'\s+', '', line).upper() for line in raw.splitlines()]
    has_td3_mrz = any(
        re.match(r'^(?:P<PHL|PPPHL)[A-Z0-9<]{35,}', line) and
        index + 1 < len(mrz_lines) and
        re.match(r'^[A-Z0-9<]{40,}', mrz_lines[index + 1])
        for index, line in enumerate(mrz_lines))
    if has_td3_mrz or re.search(r'\b(?:PASAPORTE|PASSPORT)\b', s):
        return 'Passport'
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict):
        keys = {re.sub(r'[^a-z]', '', str(key).lower()) for key in payload}
        if 'pcn' in keys or {'firstname', 'lastname', 'birthdate'} <= keys:
            return 'Philippine National ID'
    return ''


def parse_mrz_date(raw, expiry=False):
    """Resolve a YYMMDD MRZ date against today, including century rollover."""
    value = re.sub(r'\D', '', str(raw or ''))
    if len(value) != 6:
        return ''
    yy, month, day = int(value[:2]), int(value[2:4]), int(value[4:6])
    year = (today().year // 100) * 100 + yy
    try:
        parsed = date(year, month, day)
    except ValueError:
        return ''
    if not expiry and parsed >= today():
        year -= 100
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ''


OCR_UI_NOISE = re.compile(
    r'^(?:[\[\]()={}<>|\\/_:;,.+\-\s]+|enlarge\s*qr|show\s*back(?:\s*id)?|'
    r'back\s*id|close(?:\s*x)?|view|scan|qr|fi|lp|hx)$', re.I)


def extract_national_number(text, qr_number=''):
    """Extract a PCN or explicitly labeled digital code; reject ambiguous candidates."""
    raw = str(text or '').upper().translate(str.maketrans('–—−‑', '----'))
    qr = re.sub(r'[\s.\-]', '', str(qr_number or '').upper())
    def format_pcn(value):
        return '-'.join(value[i:i+4] for i in range(0, 16, 4))
    if re.fullmatch(r'[0-9]{16}', qr):
        return format_pcn(qr)
    # Permit wrapped groups and spacing within groups, but never join unrelated lines.
    matches = re.findall(r'(?<![A-Z0-9])([0-9]{4}(?:[ \t.\-]*[0-9]{4}){3})(?![A-Z0-9])', raw)
    matches += re.findall(r'(?m)^\s*([0-9]{4}[ \t.\-]+[0-9]{4}[ \t.\-]*\n[ \t]*[0-9]{4}[ \t.\-]+[0-9]{4})[ \t]*$', raw)
    numbers = {re.sub(r'\D', '', value) for value in matches}
    if len(numbers) == 1:
        return format_pcn(numbers.pop())
    if len(numbers) > 1:
        return ''
    label = re.compile(r'\bDIG[I1L]TAL\s*[I1L]D\s*(?:NUMBER|NUM8ER|N0\.?|NO\.?|#)\s*[:./-]*[ \t]*')
    def digital(value):
        value = re.sub(r'[ \t-]', '', value.strip().upper())
        return value if re.fullmatch(r'(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{6}', value) else ''
    codes = set()
    for match in label.finditer(raw):
        tail = raw[match.end():].split('\n')
        for line in tail[:2] if not tail[0].strip() else tail[:1]:
            code = digital(line.strip(' :;,.|'))
            if code:
                codes.add(code)
    if digital(qr):
        codes.add(digital(qr))
    return codes.pop() if len(codes) == 1 else ''


def parse_identity_ocr(text, id_type='', qr_text=''):
    """Conservatively extract labeled ID fields; never invent missing values."""
    raw_text = str(text or '')
    qr_fields = {}
    try:
        qr_payload = json.loads(str(qr_text or ''))
    except (TypeError, ValueError):
        qr_payload = None
    if isinstance(qr_payload, dict):
        for nested_key in ('subject', 'data', 'demographics'):
            nested = qr_payload.get(nested_key)
            if isinstance(nested, dict):
                qr_payload = {**qr_payload, **nested}
        aliases = {
            'surname': ('surname', 'lastname', 'last_name', 'family_name'),
            'given_name': ('givenname', 'given_name', 'firstname', 'first_name', 'given_names'),
            'middle_name': ('middlename', 'middle_name', 'middle_names'),
            'dob': ('dob', 'birthdate', 'birth_date', 'dateofbirth', 'date_of_birth'),
            'address': ('address', 'residentialaddress', 'residential_address'),
            'id_number': ('pcn', 'idnumber', 'id_number', 'digitalidnumber', 'digital_id_number'),
        }
        payload_keys = {re.sub(r'[^a-z0-9]', '', str(key).lower()): value for key, value in qr_payload.items()}
        for field, names in aliases.items():
            for alias in names:
                key = re.sub(r'[^a-z0-9]', '', alias.lower())
                if key in payload_keys and isinstance(payload_keys[key], (str, int)):
                    qr_fields[field] = identity_clean(payload_keys[key], 180)
                    break

    lines = [identity_clean(line, 240) for line in raw_text.splitlines()]
    lines = [line for line in lines if line and not OCR_UI_NOISE.fullmatch(line)]
    mrz = None
    mrz_name = None
    for line in lines:
        if not mrz_name:
            mrz_name = re.search(
                r'\bP<[A-Z0-9<]{3}([A-Z<]+?)<<([A-Z<]+?)<*$', line.upper())
        candidate = line.replace(' ', '').upper()
        mrz = re.search(
            r'^([A-Z0-9<]{9})\d[A-Z]{3}(\d{6})\d([MF<])(\d{6})\d', candidate)
        if mrz:
            break

    def value_after_label(line, pattern):
        match = pattern.search(line)
        value = line[match.end():] if match else line
        for other in OCR_LABEL_PATTERNS.values():
            if other is not pattern:
                value = other.split(value, maxsplit=1)[0]
        value = re.sub(r'\b(?:full\s*name|name\s*of\s*holder|given\s*names?|mga\s*pangalan|'
                       r'first\s*name|gitnang\s*apelyido|middle\s*name|last\s*name|surname|apelyido|pangalan|'
                       r'date\s*of\s*birth|birth\s*date|birthdate|d\.?\s*o\.?\s*b\.?|'
                       r'petsa\s*ng\s*kapanganakan|kapanganakan|address|adoress|tirahan|'
                       r'digital\s*id\s*number|phil\s*sys\s*(?:card\s*)?(?:no\.?|number|#)|'
                       r'card\s*(?:no\.?|number|#)|pcn|psn|id\s*(?:no\.?|number|#)|'
                       r'license\s*(?:no\.?|number|#)|dl\s*(?:no\.?|number)|'
                       r'passport\s*(?:no\.?|number|#)|umid\s*(?:no\.?|number)|'
                       r'crn|date\s*of\s*expiry|'
                       r'expiry|expiration|valid\s*until|expires|hanggang)\b', ' ', value, flags=re.I)
        return re.sub(r'^[\s:/;,.\-]+|[\s:/;,.\-]+$', '', re.sub(r'\s+', ' ', value)).strip()

    def following(key, accept, max_lines=4):
        pattern = OCR_LABEL_PATTERNS[key]
        for index, line in enumerate(lines):
            if not pattern.search(line):
                continue
            inline = value_after_label(line, pattern)
            if inline and accept(inline):
                return inline
            for candidate in lines[index + 1:index + max_lines + 1]:
                if OCR_NAME_COMPONENTS.search(candidate) or any(
                        other.search(candidate) for name, other in OCR_LABEL_PATTERNS.items()
                        if name != key):
                    break
                if OCR_UI_NOISE.fullmatch(candidate):
                    continue
                if accept(candidate):
                    return candidate
        return ''

    def valid_name(value):
        value = re.sub(
            r'\b(?:republic|philippines|pilipinas|national|identity|identification|'
            r'pambansang|pagkakakilanlan|full\s*name|given\s*names?|first\s*name|'
            r'middle\s*name|last\s*name|surname|apelyido|pangalan|address|tirahan|'
            r'date\s*of\s*birth|kapanganakan|id\s*(?:no\.?|number))\b',
            ' ', value, flags=re.I)
        value = re.sub(r'\s+', ' ', value).strip().upper()
        words = value.split()
        return (value if 1 <= len(words) <= 12 and value and value[0].isalpha() and
                all(c.isalpha() or c in " .,'’-" for c in value) else '')

    qr_id_type = detect_identity_type(qr_text)
    ocr_id_type = detect_identity_type(raw_text)
    selected_id_type = (qr_id_type if qr_id_type == 'Philippine National ID' else
                        ocr_id_type or qr_id_type or identity_clean(id_type, 40))
    qr_name = ''
    if qr_fields.get('given_name') and qr_fields.get('surname'):
        qr_name = valid_name(' '.join(filter(None, (
            qr_fields.get('given_name'), qr_fields.get('middle_name'),
            qr_fields.get('surname')))))
    name = qr_name if selected_id_type == 'Philippine National ID' else ''
    if selected_id_type == 'Passport' and mrz_name:
        surname = re.sub(r'<+', ' ', mrz_name.group(1)).strip()
        given_names = re.sub(r'<+', ' ', mrz_name.group(2)).strip()
        name = valid_name(given_names + ' ' + surname)
    if not name:
        name = valid_name(following('full_name', valid_name))
    if not name:
        # Split-name layouts often label each component separately; read each
        # label's immediate value and keep the standard given-middle-family order.
        component_patterns = (
            re.compile(r'\b(?:first\s*name|given\s*names?|mga\s*pangalan|pangalan)\b', re.I),
            re.compile(r'\b(?:middle\s*name|gitnang\s*apelyido)\b', re.I),
            re.compile(r'\b(?:surname|last\s*name|(?<!gitnang )apelyido)\b', re.I),
        )
        parts = []
        for component in component_patterns:
            component_value = ''
            for line_index, line in enumerate(lines):
                if not component.search(line):
                    continue
                if component is component_patterns[2] and component_patterns[1].search(line):
                    continue
                component_value = valid_name(value_after_label(line, component))
                if not component_value:
                    for candidate in lines[line_index + 1:line_index + 4]:
                        if OCR_NAME_COMPONENTS.search(candidate) or any(
                                other.search(candidate) for other in OCR_LABEL_PATTERNS.values()):
                            break
                        component_value = valid_name(candidate)
                        if component_value:
                            break
                if component_value:
                    break
            parts.append(component_value)
        name = ' '.join(filter(None, parts)) if parts[0] and parts[2] else ''
    if not name and selected_id_type == "Driver's License":
        for line in lines:
            match = re.fullmatch(r'\s*([A-Z][A-Z .\'-]+),\s*([A-Z][A-Z .\'-]+)\s*', line, re.I)
            if match:
                name = valid_name(match.group(2) + ' ' + match.group(1))
                if name:
                    break
    if not name and mrz_name:
        surname = re.sub(r'<+', ' ', mrz_name.group(1)).strip()
        given_names = re.sub(r'<+', ' ', mrz_name.group(2)).strip()
        name = valid_name(given_names + ' ' + surname)
    if not name and qr_fields.get('given_name') and qr_fields.get('surname'):
        name = valid_name(' '.join(filter(None, (
            qr_fields.get('given_name'), qr_fields.get('middle_name'),
            qr_fields.get('surname')))))

    def labeled_dob(value):
        # Read a date only from the DOB label or its immediate value, not expiry.
        if OCR_LABEL_PATTERNS['expiry'].search(value):
            value = OCR_LABEL_PATTERNS['expiry'].split(value, maxsplit=1)[0]
        pattern = (r'(?<!\w)(?:\d{4}\s*[-/. ]\s*\d{1,2}\s*[-/. ]\s*\d{1,2}|'
                   r'\d{1,2}\s*[-/. ]\s*\d{1,2}\s*[-/. ]\s*\d{4}|'
                   r'[A-Za-z]+\.?[ -]+\d{1,2}\s*,?\s*[- ]?\s*\d{4}|'
                   r'\d{1,2}[ -]+[A-Za-z]+\.?[ ,.-]+\d{4})(?!\w)')
        dates = {parse_identity_date(m.group()) for m in re.finditer(pattern, value)} - {''}
        return next(iter(dates)) if len(dates) == 1 else ''

    dob_raw = ''
    if selected_id_type == 'Passport' and mrz:
        dob_raw = parse_mrz_date(mrz.group(2), expiry=False)
    if not dob_raw:
        for i, line in enumerate(lines):
            label = OCR_LABEL_PATTERNS['dob'].search(line)
            if not label:
                continue
            tail = line[label.end():]
            dob_raw = labeled_dob(tail)
            if not dob_raw:
                for candidate in lines[i+1:i+4]:
                    if OCR_LABEL_PATTERNS['dob'].search(candidate):
                        dob_raw = labeled_dob(OCR_LABEL_PATTERNS['dob'].split(candidate, maxsplit=1)[-1])
                    elif OCR_NAME_COMPONENTS.search(candidate) or any(p.search(candidate) for k,p in OCR_LABEL_PATTERNS.items() if k != 'dob'):
                        break
                    else:
                        dob_raw = labeled_dob(candidate)
                    if dob_raw:
                        break
            if dob_raw:
                break
    qr_dob = labeled_dob(qr_fields.get('dob', ''))
    if qr_dob and (selected_id_type == 'Philippine National ID' or not dob_raw):
        dob_raw = qr_dob
    if not dob_raw and mrz:
        dob_raw = parse_mrz_date(mrz.group(2), expiry=False)

    address = ''
    address_hints = re.compile(
        r'\b(?:street|st\.?|road|rd\.?|highway|hwy\.?|barangay|brgy\.?|purok|sitio|'
        r'zone|village|subdivision|subd\.?|city|municipality|province|philippines|'
        r'batangas|lipa|calabarzon|block|blk\.?|lot|unit|phase|poblacion)\b', re.I)

    def address_fragment(value):
        value = identity_clean(value, 180)
        value = re.sub(
            r'\b(?:\d{4}(?:[-.\s]?\d{4}){3}|[A-Z]{1,3}\d{4,})\b',
            ' ', value, flags=re.I)
        value = re.sub(r'\s+', ' ', value).strip(' ,;:/-')
        if (len(value) < 3 or not re.search(r'[A-Za-z]', value) or
                OCR_UI_NOISE.fullmatch(value) or parse_identity_date(value) or
                OCR_NAME_COMPONENTS.search(value) or
                any(other.search(value) for name, other in OCR_LABEL_PATTERNS.items()
                    if name != 'address')):
            return ''
        if re.fullmatch(r'[A-Z0-9-]{5,}', value, re.I) and (
                re.search(r'\d', value) or len(value) < 8):
            return ''
        return value

    def looks_like_address(value):
        return bool(address_hints.search(value) or
                    (re.search(r'\d', value) and re.search(r'[A-Za-z]', value)) or
                    (',' in value and len(value.split()) >= 2))

    if selected_id_type == 'Philippine National ID':
        address = address_fragment(qr_fields.get('address', ''))
    for index, line in enumerate(lines):
        if address:
            break
        pattern = OCR_LABEL_PATTERNS['address']
        if not pattern.search(line):
            continue
        fragments = []
        inline = address_fragment(value_after_label(line, pattern))
        if inline and looks_like_address(inline):
            fragments.append(inline)
        interleaved = False
        for candidate in lines[index + 1:index + 9]:
            if OCR_UI_NOISE.fullmatch(candidate) or parse_identity_date(candidate):
                continue
            if pattern.search(candidate):
                if fragments:
                    break
                continue
            other_label = (OCR_NAME_COMPONENTS.search(candidate) or
                           any(other.search(candidate) for name, other in OCR_LABEL_PATTERNS.items()
                               if name != 'address'))
            if other_label:
                if fragments:
                    break
                # Only the digital number label may share the address row/column.
                if not re.search(r'\bdigital\s*id\s*number\b', candidate, re.I):
                    break
                interleaved = True
                continue
            fragment = address_fragment(candidate)
            if fragment and (not interleaved or looks_like_address(fragment)):
                fragments.append(fragment)
            elif fragments:
                break
        if fragments:
            address = ', '.join(fragments)
            break

    if not address and selected_id_type != 'Passport':
        address = address_fragment(qr_fields.get('address', ''))

    id_number = ''
    if selected_id_type == 'Passport' and mrz:
        id_number = mrz.group(1).replace('<', '')
    if not id_number and selected_id_type == "Driver's License":
        license_match = re.search(r'\b([A-Z]\d{2})[ \t.\-–—]*([0-9]{2})[ \t.\-–—]*([0-9]{6})\b', raw_text, re.I)
        if license_match:
            id_number = '-'.join(license_match.groups())
    if not id_number and selected_id_type == 'UMID':
        crn_match = re.search(r'\b(\d{4})[-\s]?(\d{7})[-\s]?(\d)\b', raw_text)
        if crn_match:
            id_number = '-'.join(crn_match.groups())
    if not id_number and selected_id_type == 'Philippine National ID':
        id_number = extract_national_number(raw_text, qr_fields.get('id_number', ''))
    if not id_number and selected_id_type != 'Philippine National ID':
        schema_pattern = ID_TYPE_SCHEMAS.get(selected_id_type, {}).get('id_number_pattern')
        id_number = following('id_number', lambda value: bool(schema_pattern and re.fullmatch(
            schema_pattern, value.upper())), 2)
    if not id_number:
        # Accept explicitly labeled numbers with unusual formatting; never guess from unrelated text.
        id_number = following('id_number', lambda value: bool(
            re.fullmatch(r'[A-Z0-9][A-Z0-9 .–—/\-]{3,39}', value.upper())
            and any(c.isdigit() for c in value) and not parse_identity_date(value)), 2)
    id_number = normalize_identity_number(id_number, selected_id_type)
    expiry_raw = following('expiry', lambda value: bool(parse_identity_date(value)), 4)
    if not expiry_raw and mrz:
        expiry_raw = parse_mrz_date(mrz.group(4), expiry=True)
    if selected_id_type == 'Philippine National ID':
        digits = re.sub(r'[-.\s]', '', id_number)
        if re.fullmatch(r'\d{16}', digits):
            id_number = '-'.join(digits[i:i + 4] for i in range(0, 16, 4))
    elif selected_id_type == 'UMID':
        digits = re.sub(r'[-.\s]', '', id_number)
        if re.fullmatch(r'\d{12}', digits):
            id_number = digits[:4] + '-' + digits[4:11] + '-' + digits[11]

    return {
        'full_name': name.upper()[:80],
        'dob': parse_identity_date(dob_raw),
        'address': address[:180],
        'id_number': id_number[:40],
        'expiry': parse_identity_date(expiry_raw) if ID_TYPE_SCHEMAS.get(selected_id_type, {}).get('expiry_required') else '',
    }


def age_from_dob(dob):
    try:
        born = date.fromisoformat(dob)
        t = today()
        return max(0, t.year - born.year - ((t.month, t.day) < (born.month, born.day)))
    except (TypeError, ValueError):
        return 0


def identity_ocr_problems(text, id_type, id_number='', qr_fields=None):
    """Reject text that does not read like the selected kind of ID."""
    raw = str(text or '')[:4000]
    s = identity_clean(raw, 4000).lower()
    qr_fields = qr_fields or {}
    has_philsys_qr_data = id_type == 'Philippine National ID' and all(
        qr_fields.get(key) for key in ('full_name', 'dob', 'id_number'))
    problems = []
    if len(s) < 30 and not has_philsys_qr_data:
        problems.append('enough readable ID text')
        return problems
    keywords = ID_TYPE_KEYWORDS.get(id_type, ())
    required_labels = ('full_name', 'dob', 'id_number')
    if id_type != 'Passport':
        required_labels += ('address',)
    has_mrz = id_type == 'Passport' and bool(
        re.search(r'(?m)^\s*(?:P<[A-Z0-9<]{3}|PPPHL)', raw, re.I))
    if not any(k in s for k in keywords) and not has_philsys_qr_data and not has_mrz:
        problems.append(f'text matching the selected {id_type}')
    for label in required_labels:
        field_key = 'full_name' if label == 'full_name' else label
        if has_philsys_qr_data and qr_fields.get(field_key):
            continue
        if (label == 'id_number' and id_type == 'Philippine National ID' and
                re.fullmatch(ID_TYPE_SCHEMAS[id_type]['id_number_pattern'],
                             identity_clean(id_number, 40).upper().replace(' ', '-'))):
            continue
        if has_mrz and label in ('full_name', 'dob', 'id_number'):
            continue
        if label == 'dob' and qr_fields.get('dob') and OCR_LABEL_PATTERNS['dob'].search(raw):
            continue
        if not any(term in s for term in OCR_FIELD_LABELS[label]):
            problems.append('a readable ' + label.replace('_', ' '))
    return problems


def normalize_identity_number(value, id_type):
    """Preserve printed characters; normalise common separators, never guess digits."""
    value = identity_clean(value, 40).upper().translate(str.maketrans('–—−‑', '----'))
    compact = re.sub(r'[\s.\-/]+', '', value)
    if id_type == 'Philippine National ID' and re.fullmatch(r'[0-9]{16}', compact):
        return '-'.join(compact[i:i+4] for i in range(0, 16, 4))
    if id_type == 'UMID' and re.fullmatch(r'[0-9]{12}', compact):
        return compact[:4] + '-' + compact[4:11] + '-' + compact[11:]
    return value


def valid_identity_number(value, id_type):
    """Basic plausibility only; this is not an ID authenticity check."""
    compact = re.sub(r'[\s.\-/]+', '', normalize_identity_number(value, id_type))
    return bool(id_type in ID_TYPES and re.fullmatch(r'[A-Z0-9]{3,40}', compact)
                and (any(c.isdigit() for c in compact) or
                     (id_type == 'Philippine National ID' and len(compact) == 6)))


def identity_field_problems(fields, demo=False):
    """Plausibility checks applied to both scan and final verification."""
    problems = []
    name = identity_clean(fields.get('full_name'), 80).upper()
    if (len(name) < 4 or len(name.split()) < 2 or
            not all(c.isalpha() or c in " .,'’-" for c in name)):
        problems.append('a readable first and last name')

    raw_dob = identity_clean(fields.get('dob'), 30)
    dob = parse_identity_date(raw_dob)
    if not dob:
        problems.append('a valid date of birth')
    else:
        born = date.fromisoformat(dob)
        if born > today() or born.year < 1900 or age_from_dob(dob) > 120:
            problems.append('a believable date of birth')

    id_type = identity_clean(fields.get('id_type'), 40)
    schema = ID_TYPE_SCHEMAS.get(id_type, {})
    raw_expiry = identity_clean(fields.get('expiry'), 30)
    expiry = parse_identity_date(raw_expiry)
    # Expiration is NOT universal. PN/UMID never expire; only Driver's License + Passport require it.
    no_expiry_tokens = ('n/a', 'none', 'no expiration', '-', '—', '')
    if raw_expiry and raw_expiry.lower() not in no_expiry_tokens and not expiry:
        problems.append('a valid expiration date')
    elif expiry and expiry < today().isoformat():
        problems.append('an unexpired ID')
    if schema.get('expiry_required') and not expiry:
        problems.append('an expiration date for ' + id_type)

    if not valid_identity_number(fields.get('id_number'), id_type):
        problems.append('ID number as printed on your document')

    if not demo:
        scan_text = (identity_clean(fields.get('full_name'), 80) + ' ' +
                     identity_clean(fields.get('ocr_text'), 4000)).upper()
        if re.search(r'\bSPECIMEN\b', scan_text) or re.search(r'\bSAMPLE\b', name.upper()):
            problems.append('a genuine ID (sample and specimen images are not accepted)')
    return problems


def parse_descriptor(value):
    """Accept a JSON array of 128 finite numbers; return rounded floats or None."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, (list, tuple)) or len(value) != 128:
        return None
    out = []
    for item in value:
        if isinstance(item, bool):
            return None
        try:
            f = float(item)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f):
            return None
        out.append(round(f, 6))
    return out


def descriptor_distance(left, right):
    a, b = parse_descriptor(left), parse_descriptor(right)
    if a is None or b is None:
        return None
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


from identity_ocr import (  # noqa: E402, F811
    OCR_LABEL_PATTERNS,
    OCR_NAME_COMPONENTS,
    age_from_dob,
    descriptor_distance,
    detect_identity_type,
    extract_national_number,
    identity_clean,
    identity_field_problems,
    identity_ocr_problems,
    normalize_identity_number,
    parse_descriptor,
    parse_identity_date,
    parse_identity_ocr,
    parse_mrz_date,
    valid_identity_number,
)


def update_identity_record(vid, **fields):
    fields['updated_at'] = now()
    cols = ','.join(f'{key}=?' for key in fields)
    db().execute(f'UPDATE identity_verifications SET {cols} WHERE id=?', (*fields.values(), vid))


def start_identity_verification(demo=False):
    key = secrets.token_urlsafe(18)
    stamp = now()
    vid = db().execute(
        'INSERT INTO identity_verifications(verify_key,status,stage,is_demo,created_at,updated_at) '
        'VALUES(?,?,?,?,?,?)', (key, 'Started', 'upload', 1 if demo else 0, stamp, stamp)).lastrowid
    session['verify_id'] = int(vid)
    session['verify_key'] = key
    session['verify_stage'] = 'upload'
    return current_verification()


def current_verification():
    vid, key = session.get('verify_id'), session.get('verify_key')
    if not vid or not key:
        return None
    row = db().execute('SELECT * FROM identity_verifications WHERE id=? AND verify_key=?', (vid, key)).fetchone()
    if not row or row['status'] == 'Reset':
        for k in ('verify_id', 'verify_key', 'verify_stage'):
            session.pop(k, None)
        return None
    return row


def booking_verification():
    """Only a consented, fully staged verification may unlock /book."""
    v = current_verification()
    if not v or v['stage'] != 'verified' or not v['consent']:
        return None
    return v


def verification_fields(v):
    keys = set(v.keys()) if hasattr(v, 'keys') else set()
    return {
        'full_name': v['full_name'] or '', 'dob': v['dob'] or '', 'address': v['address'] or '',
        'id_number': v['id_number'] or '', 'expiry': v['expiry'] or '', 'id_type': v['id_type'] or '',
        'age': v['age'] or 0,
        **{k: (v[k] or '') if k in keys else '' for k in NAME_KEYS},
    }


def booking_target_url(values=None, accommodation_id=None):
    """Build the /book URL that follows the plan-your-visit fields."""
    values = values or {}
    allowed = ('accommodation_id', 'booking_type', 'checkin', 'checkout', 'guests')
    args = {k: values.get(k) for k in allowed if values.get(k)}
    if accommodation_id is not None and 'accommodation_id' not in args:
        args['accommodation_id'] = accommodation_id
    return url_for('book', **args)


def demo_identity_allowed():
    """Sample records are dev/admin-only, never a public ?demo=1 switch."""
    if os.environ.get('IDENTITY_DEMO_MODE', '0') == '1':
        return True
    u = current_user()
    return bool(u and u['role'] == 'Owner')


def identity_view_context(next_url, modal=False, auto_open=False, form_selector='', demo=False):
    """Context for the shared verification slides, inline or in a popup."""
    v = current_verification()
    if not v:
        v = start_identity_verification(demo=bool(demo))
    elif demo and not v['is_demo'] and v['stage'] == 'upload':
        update_identity_record(v['id'], is_demo=1)
        v = current_verification()
    return {
        'v': v, 'id_types': ID_TYPES,
        'poses': [{'key': key, 'label': label} for key, label in VERIFY_POSES],
        'max_attempts': VERIFY_MAX_ATTEMPTS, 'next_url': next_url, 'demo': bool(v['is_demo']),
        'identity_build': IDENTITY_BUILD, 'fields': verification_fields(v), 'idv_modal': bool(modal),
        'idv_auto_open': bool(auto_open), 'idv_form': form_selector,
    }


def purge_identity_for_guest(conn, guest_id):
    """Anonymize extracted identity data once a booking is confirmed/completed.

    Contact details used for the reservation stay; verification PII, face
    descriptors and the guest-side identity copies do not. The verification
    row remains as a non-identifying audit record with status 'Purged'.
    """
    if not guest_id:
        return
    stamp = now()
    for row in conn.execute(
            "SELECT id FROM identity_verifications WHERE guest_id=? AND status<>'Purged'", (guest_id,)).fetchall():
        conn.execute(
            "UPDATE identity_verifications SET full_name='', last_name='', given_name='', middle_name='', suffix='', dob='', address='', id_number='', "
            "expiry='', id_type='', age=0, id_descriptor='', selfie_descriptor='', match_score=0, "
            "failure_reason='', consent=0, verified_at='', stage='upload', status='Purged', "
            "updated_at=? WHERE id=?", (stamp, row['id']))
    conn.execute(
        "UPDATE guests SET dob='', address='', id_number='', id_type='', id_expiry='', "
        "identity_verified_at='', identity_verification_id=NULL WHERE id=?", (guest_id,))


def identity_audit(action, detail, related_id=0):
    db().execute(
        'INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) '
        'VALUES(NULL,?,?,?,?,?)', (action, 'identity', related_id, detail, now()))


def identity_notify(title, message, related_id=0):
    conn = db()
    for u in conn.execute('SELECT id FROM users WHERE active=1 AND (role=? OR can_guests=1)', ('Owner',)).fetchall():
        conn.execute(
            'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) '
            'VALUES(?,?,?,?,?,?,?)', (u['id'], 'Verifications', title, message, 'identity', related_id, now()))


def verify_json_error(message, status=422, stage=None, **extra):
    payload = {'ok': False, 'error': message}
    if stage:
        payload['stage'] = stage
    payload.update(extra)
    return jsonify(payload), status


def verification_payload(v):
    """JSON body for an active verification, or None when its key is stale."""
    data = request.get_json(silent=True) or {}
    return data if data.get('verify_key') == v['verify_key'] else None


# --------------------------------------------------------------------------
# Auth, permissions, CSRF, rate limiting
# --------------------------------------------------------------------------
def current_user():
    if not has_request_context():
        return None
    if 'current_user' in g:
        return g.current_user
    u = None
    if session.get('user_id'):
        u = db().execute('SELECT * FROM users WHERE id=? AND active=1', (session['user_id'],)).fetchone()
        if u is None or not secrets.compare_digest(str(session.get('fp') or ''), password_fingerprint(u)):
            session.pop('user_id', None)
            session.pop('fp', None)
            u = None
    g.current_user = u
    return u


def can(perm):
    """Owner can do everything; Staff need the matching permission flag."""
    u = current_user()
    if not u:
        return False
    if u['role'] == 'Owner':
        return True
    return bool(u['can_' + perm])


def login_required(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        if not current_user():
            return redirect(url_for('login', next=request.full_path.rstrip('?')))
        return fn(*a, **kw)
    return wrapped


def owner_required(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        u = current_user()
        if not u:
            return redirect(url_for('login', next=request.full_path.rstrip('?')))
        if u['role'] != 'Owner':
            abort(403)
        return fn(*a, **kw)
    return wrapped


def perm_required(perm):
    def deco(fn):
        @wraps(fn)
        def wrapped(*a, **kw):
            if not current_user():
                return redirect(url_for('login', next=request.full_path.rstrip('?')))
            if not can(perm):
                abort(403)
            return fn(*a, **kw)
        return wrapped
    return deco


def csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_hex(16)
    return session['_csrf']


@app.before_request
def csrf_protect():
    if request.method == 'POST':
        sent = request.form.get('_csrf') or request.headers.get('X-CSRF-Token', '')
        if not sent or not secrets.compare_digest(sent, session.get('_csrf', '')):
            abort(400, 'Your session form expired. Please go back, refresh the page, and try again.')


_ATTEMPTS = {}


def rate_limited(key, limit=8, window=600):
    t = time.time()
    hits = [h for h in _ATTEMPTS.get(key, []) if t - h < window]
    _ATTEMPTS[key] = hits
    return len(hits) >= limit


def rate_hit(key):
    _ATTEMPTS.setdefault(key, []).append(time.time())


def safe_next(default):
    n = request.form.get('next') or request.args.get('next') or ''
    return n if n.startswith('/') and not n.startswith('//') and '\\' not in n else default


@app.after_request
def security_headers(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    resp.headers.setdefault('X-XSS-Protection', '0')
    resp.headers.setdefault('Permissions-Policy', 'camera=(self), microphone=(), geolocation=()')
    resp.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'self'; "
        "form-action 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://cdnjs.cloudflare.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' data: https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; connect-src 'self' data: blob:; "
        "worker-src 'self' blob:; media-src 'self' blob:"
    )
    if request.is_secure:
        resp.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    if request.path == '/verify' or request.path.startswith('/verify/'):
        resp.headers['X-Identity-Build'] = IDENTITY_BUILD
    if request.path.startswith('/verify/reader/') or request.path == '/static/identity.js':
        resp.headers['Cache-Control'] = 'no-store'
    elif request.endpoint not in ('static',):
        resp.headers.setdefault('Cache-Control', 'no-store')
    return resp


# --------------------------------------------------------------------------
# Formatting + template globals
# --------------------------------------------------------------------------
@app.template_filter('peso')
def peso(v):
    try:
        return '\u20b1{:,.2f}'.format(float(v or 0))
    except (TypeError, ValueError):
        return '\u20b10.00'


@app.template_filter('pdate')
def pdate(v):
    try:
        return date.fromisoformat(str(v)[:10]).strftime('%b %d, %Y').replace(' 0', ' ')
    except (TypeError, ValueError):
        return v or ''


@app.template_filter('ago')
def ago(v):
    """'4 min ago', '2 hr ago', 'Yesterday', else 'Nov 5'."""
    try:
        d = datetime.strptime(str(v)[:19], '%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        return v or ''
    sec = (datetime.now() - d).total_seconds()
    if sec < 60:
        return 'Just now'
    if sec < 3600:
        return f'{int(sec // 60)} min ago'
    if sec < 86400:
        return f'{int(sec // 3600)} hr ago'
    days = (today() - d.date()).days
    if days == 1:
        return 'Yesterday'
    if days < 7:
        return f'{days} days ago'
    return d.strftime('%b %d').replace(' 0', ' ')


@app.template_filter('pdt')
def pdt(v):
    try:
        d = datetime.strptime(str(v)[:19], '%Y-%m-%d %H:%M:%S')
        return d.strftime('%b %d, %Y %I:%M %p').replace(' 0', ' ')
    except (TypeError, ValueError):
        return v or ''


@app.template_filter('ptime')
def ptime(v):
    try:
        d = datetime.strptime(str(v).strip()[:5], '%H:%M')
        return d.strftime('%I:%M %p').lstrip('0')
    except (TypeError, ValueError):
        return v or ''


@app.template_filter('pdt_local')
def pdt_local(v):
    """Format YYYY-MM-DD HH:MM:SS as YYYY-MM-DDTHH:MM for datetime-local inputs."""
    s = str(v or '').strip()
    if len(s) >= 16 and s[10] in (' ', 'T'):
        return s[:10] + 'T' + s[11:16]
    return ''


@app.template_filter('timer_iso')
def timer_iso(v):
    """Convert Asia/Manila timestamp YYYY-MM-DD HH:MM:SS into ISO-8601 +08:00."""
    s = str(v or '').strip()
    if len(s) >= 19:
        return s[:10] + 'T' + s[11:19] + '+08:00'
    return ''


@app.template_filter('slug')
def slug(v):
    return re.sub(r'[^a-z0-9]+', '-', str(v).lower()).strip('-')


def mask_phone(p):
    p = p or ''
    return p[:2] + '\u2022' * max(len(p) - 5, 0) + p[-3:] if len(p) > 5 else '\u2022\u2022\u2022'


def tel_href(p):
    """Normalize a phone value to a dialable tel: URI; empty -> ''."""
    p = (p or '').strip()
    if not p:
        return ''
    raw = p
    digits = re.sub(r'[^\d+]', '', p)
    if digits.startswith('+'):
        num = digits
    elif digits.startswith('09') and len(digits) == 11:
        num = '+63' + digits[1:]
    elif digits.startswith('63') and len(digits) >= 12:
        num = '+' + digits
    elif digits.startswith('9') and len(digits) == 10:
        num = '+63' + digits
    else:
        num = digits
    return 'tel:' + num if num else 'tel:' + re.sub(r'\s+', '', raw)


def mailto_href(e):
    """Normalize an email to mailto:; empty -> ''."""
    e = (e or '').strip()
    return 'mailto:' + e if e else ''


def facebook_url(v):
    """Resolve a Facebook profile URL, handle, or page name to a full URL."""
    v = (v or '').strip()
    if not v:
        return ''
    low = v.lower()
    if low in ('not provided', 'not provided.', 'n/a', 'none', 'hidden', 'hidden (no guest-records access)', 'not set', '-', '—', 'not provided'):
        return ''
    if v.startswith('mailto:'):
        return ''
    if v.startswith('http://') or v.startswith('https://'):
        return v
    if v.startswith('//'):
        return 'https:' + v
    h = v.lstrip('@').strip()
    if h.lower().startswith('www.'):
        return 'https://' + h
    if low.startswith('facebook.com') or low.startswith('m.facebook.com') or low.startswith('fb.com') or low.startswith('fb.me'):
        return 'https://' + h
    if h.startswith('/'):
        return 'https://www.facebook.com' + h
    if 'profile.php' in h:
        return 'https://www.facebook.com/' + h.lstrip('/')
    return 'https://www.facebook.com/' + h


def gmail_href(e):
    """Open Gmail web compose directly with this email as recipient; empty -> ''."""
    e = (e or '').strip()
    from urllib.parse import urlencode
    return 'https://mail.google.com/mail/?view=cm&fs=1&' + urlencode({'to': e}) if e else ''


def show_phone(p):
    return p if can('guests') else mask_phone(p)


def show_email(e):
    return e if can('guests') else 'Hidden (no guest-records access)'


# Contact-link helpers available in every template (Owner + Staff + Guest).
app.jinja_env.globals['tel_href'] = tel_href
app.jinja_env.globals['mailto_href'] = mailto_href
app.jinja_env.globals['facebook_url'] = facebook_url
app.jinja_env.globals['gmail_href'] = gmail_href
app.jinja_env.filters['tel_href'] = tel_href
app.jinja_env.filters['mailto_href'] = mailto_href
app.jinja_env.filters['facebook_url'] = facebook_url
app.jinja_env.filters['gmail_href'] = gmail_href


def static_v(filename):
    """Static URL with an mtime cache-buster so edited CSS/JS shows on refresh."""
    path = os.path.join(app.static_folder or '', str(filename))
    try:
        version = int(os.path.getmtime(path))
    except OSError:
        version = 0
    return url_for('static', filename=filename, v=version)


app.jinja_env.globals.update(
    can=can, show_phone=show_phone, show_email=show_email, status_label=status_label,
    capacity_label=rooms.capacity_label, unlimited_capacity=rooms.is_unlimited,
    amenity_list=rooms.amenity_list, static_v=static_v,
    STATUSES=STATUSES, PRICE_UNITS=PRICE_UNITS, MAX_GUESTS=MAX_GUESTS,
    csrf_input=lambda: Markup(f'<input type="hidden" name="_csrf" value="{csrf_token()}">'),
    csrf_token=csrf_token)


def resort_row():
    return db().execute('SELECT * FROM resort WHERE id=1').fetchone()


def payment_options(site=None):
    """Owner-configured ways to pay, shared by templates and booking emails."""
    site = site if site is not None else resort_row()
    get = lambda key: (site[key] if site and site[key] is not None else '') or ''
    bank_name, bank_no = get('bank_name').strip(), get('bank_account_number').strip()
    gcash, qr = get('gcash_number').strip(), get('payment_qr').strip()
    return {'bank_name': bank_name, 'bank_account_number': bank_no,
            'gcash_number': gcash, 'payment_qr': qr,
            'has_configured_details': bool(bank_no or gcash or qr)}


def payment_options_text(site=None):
    """Plain-text version of the pay-through block for automatic emails."""
    o = payment_options(site)
    lines = ['Pay through: Cash - pay at the resort after your booking is confirmed.']
    if o['bank_account_number']:
        bank = f"Bank Transfer - {o['bank_name']}" if o['bank_name'] else 'Bank Transfer'
        lines.append(f"{bank}, account no. {o['bank_account_number']}")
    if o['payment_qr']:
        lines.append('Bank QR code: open your booking confirmation page to scan the QR image.')
    if o['gcash_number']:
        lines.append(f"GCash - {o['gcash_number']}")
    if site and (site['payment_instructions'] or '').strip():
        lines.append(f"Instructions: {site['payment_instructions'].strip()}")
    return '\n'.join(lines)


def deliverable_email(value):
    """Return a usable address or '' (skips local-only / placeholder addresses)."""
    addr = str(value or '').strip()
    if not addr or '@' not in addr:
        return ''
    local, _, domain = addr.partition('@')
    domain = domain.strip().lower().rstrip('.')
    if not local or not domain or '.' not in domain:
        return ''
    if domain.endswith(('.local', '.test', '.invalid', '.example', '.localhost')):
        return ''
    return addr


def resort_inbox():
    """Addresses that receive automatic resort emails (Gmail + active staff)."""
    addrs = [RESORT_EMAIL]
    site = resort_row()
    if site and (site['email'] or '').strip():
        addrs.append(site['email'].strip())
    for u in db().execute(
            "SELECT email FROM users WHERE active=1 AND (role='Owner' OR can_bookings=1)").fetchall():
        if u['email']:
            addrs.append(u['email'].strip())
    seen, out = set(), []
    for addr in addrs:
        addr = deliverable_email(addr)
        if not addr:
            continue
        key = addr.lower()
        if key not in seen:
            seen.add(key)
            out.append(addr)
    return out


def notify_resort_by_email(subject, body):
    """Email the resort inbox about a booking, update, or report."""
    return send_email(resort_inbox(), subject, body)


@app.template_global()
def initials(name):
    parts = [p for p in re.split(r'\s+', (name or '').strip()) if p]
    if not parts:
        return '?'
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else '')).upper()


@app.context_processor
def inject_globals():
    u = current_user()
    site = resort_row()
    # real resort contact details (overridable in Profile -> Resort information)
    contact = {'phone': (site['phone'] or '').strip() or RESORT_PHONE,
               'facebook': (site['facebook'] or '').strip() or RESORT_FACEBOOK,
               'email': (site['email'] or '').strip() or RESORT_EMAIL,
               'address': (site['address'] or '').strip() or 'Lazaro Private Resort'}
    ctx = {'user': u, 'today': today().isoformat(), 'site': site, 'contact': contact,
           'pay_options': payment_options(site),
           'unread_count': 0, 'recent_notifications': []}
    if u:
        conn = db()
        ctx['unread_count'] = conn.execute(
            'SELECT COUNT(*) n FROM notifications WHERE recipient_id=? AND is_read=0', (u['id'],)).fetchone()['n']
        ctx['recent_notifications'] = conn.execute(
            'SELECT * FROM notifications WHERE recipient_id=? ORDER BY created_at DESC, id DESC LIMIT 6', (u['id'],)).fetchall()
    return ctx


# --------------------------------------------------------------------------
# Logging + notifications
# --------------------------------------------------------------------------
def log(action, related_type='', related_id=0, details=''):
    u = current_user()
    if u:
        db().execute(
            'INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) VALUES(?,?,?,?,?,?)',
            (u['id'], action, related_type, related_id, details, now()))


def notify(category, title, message, related_type='', related_id=0, perm=None, skip_ids=None):
    """Notify the Owner plus Staff holding `perm` (or every active user if perm is None).

    ``skip_ids`` prevents a duplicate when a specific person is notified
    separately (for example, the assignee of a maintenance report)."""
    conn = db()
    actor = current_user()
    skip = set(skip_ids or ())
    if actor:
        skip.add(actor['id'])
    for r in conn.execute('SELECT * FROM users WHERE active=1').fetchall():
        if r['id'] in skip:
            continue
        if perm and r['role'] != 'Owner' and not r['can_' + perm]:
            continue
        conn.execute(
            'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
            (r['id'], category, title, message, related_type, related_id, now()))


def notify_target(user_id, category, title, message, related_type='', related_id=0):
    """Save a notification for one explicit recipient, regardless of permissions.

    Assignment notifications must reach the named staff member even when that
    account does not hold the general maintenance permission (or is the actor)."""
    if not user_id:
        return
    db().execute(
        'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
        (user_id, category, title, message, related_type, related_id, now()))


_last_upcoming = 0.0


def ensure_upcoming_notifications():
    """Create arrival/departure reminders (today/tomorrow); throttled and de-duplicated."""
    global _last_upcoming
    if time.time() - _last_upcoming < 300:
        return
    _last_upcoming = time.time()
    conn = db()
    t = today()
    days = (t.isoformat(), (t + timedelta(days=1)).isoformat())
    rows = conn.execute(
        f"""SELECT r.id,r.reference,r.checkin,r.checkout,r.status,g.name guest FROM reservations r JOIN guests g ON g.id=r.guest_id
        WHERE (r.status='Confirmed' AND r.checkin IN ({marks(days)})) OR (r.status='Checked-in' AND r.checkout IN ({marks(days)}))""",
        days + days).fetchall()
    users = conn.execute("SELECT * FROM users WHERE active=1 AND (role='Owner' OR can_bookings=1)").fetchall()
    for r in rows:
        arriving = r['status'] == 'Confirmed'
        day = r['checkin'] if arriving else r['checkout']
        when = 'today' if day == t.isoformat() else 'tomorrow'
        msg = f"{r['guest']} ({r['reference']}) {'arrives' if arriving else 'departs'} {when}, {pdate(day)}."
        for u in users:
            if not conn.execute('SELECT 1 FROM notifications WHERE recipient_id=? AND category=? AND related_id=? AND message=?',
                                (u['id'], 'Arrivals', r['id'], msg)).fetchone():
                conn.execute(
                    'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
                    (u['id'], 'Arrivals', 'Upcoming arrival' if arriving else 'Upcoming departure', msg, 'reservation', r['id'], now()))


_last_timer_sweep = 0.0


def _parse_manila_dt(date_str, time_str=''):
    """Parse YYYY-MM-DD and optional HH:MM (or YYYY-MM-DD HH:MM:SS) in APP_TZ."""
    try:
        if time_str:
            dt = datetime.strptime(f"{date_str[:10]} {time_str.strip()[:5]}", '%Y-%m-%d %H:%M')
        elif len(str(date_str)) >= 19:
            dt = datetime.strptime(str(date_str)[:19], '%Y-%m-%d %H:%M:%S')
        else:
            dt = datetime.strptime(f"{str(date_str)[:10]} 00:00:00", '%Y-%m-%d %H:%M:%S')
        return dt.replace(tzinfo=APP_TZ)
    except (TypeError, ValueError):
        return None


def compute_timer_end(checkin_ts, extension_hours=0):
    """Given an actual check-in timestamp string, return timer_end_at string (+16h + ext)."""
    dt = _parse_manila_dt(checkin_ts)
    if not dt:
        return ''
    ext = max(0, int(extension_hours or 0))
    return (dt + timedelta(hours=STAY_TIMER_HOURS + ext)).strftime('%Y-%m-%d %H:%M:%S')


def process_stay_timers(force=False):
    """Auto-check-in scheduled stays at check-in time and send 1-hour remaining alerts."""
    global _last_timer_sweep
    if not force and time.time() - _last_timer_sweep < 15:
        return
    _last_timer_sweep = time.time()
    now_dt = datetime.now(APP_TZ)
    now_str = now_dt.strftime('%Y-%m-%d %H:%M:%S')
    min_date = (now_dt.date() - timedelta(days=2)).isoformat()
    to_email_checked_in = []
    warnings_to_email = []

    with tx() as c:
        # 1. Auto check-in Confirmed bookings when scheduled check-in time has arrived
        pending_ci = c.execute(
            """SELECT r.*, a.name acc_name, g.name guest_name, g.email guest_email
               FROM reservations r
               JOIN accommodations a ON a.id=r.accommodation_id
               JOIN guests g ON g.id=r.guest_id
               WHERE COALESCE(r.deleted,0)=0 AND r.status='Confirmed'
                 AND r.checkin_time<>'' AND r.checkin>=?""", (min_date,)).fetchall()
        users_to_notify = c.execute(
            "SELECT id FROM users WHERE active=1 AND (role='Owner' OR can_bookings=1)").fetchall()
        for r in pending_ci:
            sched_dt = _parse_manila_dt(r['checkin'], r['checkin_time'])
            if not sched_dt or sched_dt > now_dt:
                continue
            sched_str = sched_dt.strftime('%Y-%m-%d %H:%M:%S')
            end_str = compute_timer_end(sched_str, r['extension_hours'] or 0)
            res = c.execute(
                """UPDATE reservations SET status='Checked-in', actual_checkin_at=?, timer_end_at=?, updated_at=?
                   WHERE id=? AND status='Confirmed'""",
                (sched_str, end_str, now_str, r['id']))
            if res.rowcount == 1:
                enhance.on_status_change(c, r['id'], 'Confirmed', 'Checked-in', 'Auto check-in at scheduled time')
                for u in users_to_notify:
                    c.execute(
                        'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
                        (u['id'], 'Bookings', 'Guest checked in (scheduled)',
                         f"{r['guest_name']} ({r['reference']}) automatically checked in. 16-hour stay timer started.",
                         'reservation', r['id'], now_str))
                to_email_checked_in.append(r['id'])

        # 2. 1-hour remaining alert for active Checked-in stays
        active_stays = c.execute(
            """SELECT r.*, a.name acc_name, g.name guest_name, g.email guest_email
               FROM reservations r
               JOIN accommodations a ON a.id=r.accommodation_id
               JOIN guests g ON g.id=r.guest_id
               WHERE COALESCE(r.deleted,0)=0 AND r.status='Checked-in'
                 AND r.timer_end_at<>'' AND COALESCE(r.one_hour_warned,0)=0""").fetchall()
        for r in active_stays:
            end_dt = _parse_manila_dt(r['timer_end_at'])
            if not end_dt:
                continue
            rem_sec = (end_dt - now_dt).total_seconds()
            if -3600 < rem_sec <= 3600:
                upd = c.execute(
                    'UPDATE reservations SET one_hour_warned=1 WHERE id=? AND COALESCE(one_hour_warned,0)=0',
                    (r['id'],))
                if upd.rowcount == 1:
                    end_label = pdt(r['timer_end_at'])
                    msg = f"{r['guest_name']} ({r['reference']}) has 1 hour remaining before check-out ({end_label})."
                    for u in users_to_notify:
                        c.execute(
                            'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
                            (u['id'], 'Arrivals', '1 hour remaining before check-out', msg,
                             'reservation', r['id'], now_str))
                    c.execute(
                        'INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) VALUES(NULL,?,?,?,?,?)',
                        ('1-hour checkout warning triggered', 'reservation', r['id'], msg, now_str))
                    warnings_to_email.append((dict(r), end_label))

    for rid in to_email_checked_in:
        try:
            enhance.notify_status_email(rid, 'Checked-in')
        except Exception:
            app.logger.exception('Auto check-in email failed for %s', rid)

    if warnings_to_email:
        site = resort_row()
        resort_name = (site['name'] if site else '') or 'Lazaro Private Resort'
        for r, end_label in warnings_to_email:
            guest_email = deliverable_email(r.get('guest_email'))
            if guest_email:
                body = (
                    f"Dear {r['guest_name']},\n\n"
                    f"This is a friendly reminder that you have 1 hour remaining on your stay at {resort_name}.\n\n"
                    f"Booking reference: {r['reference']}\n"
                    f"Accommodation: {r['acc_name']}\n"
                    f"Scheduled check-out: {end_label}\n\n"
                    f"If you wish to request an extension (₱{EXTENSION_HOUR_RATE:,.2f}/hour, subject to availability), "
                    f"please contact the resort staff right away.\n\n"
                    f"- {resort_name}"
                )
                try:
                    send_email(guest_email, f"{resort_name} - 1 hour remaining before check-out ({r['reference']})", body)
                except Exception:
                    app.logger.exception('1-hour warning email failed for %s', r['reference'])


@app.before_request
def housekeeping():
    if request.endpoint not in (None, 'static'):
        try:
            process_stay_timers()
        except DB_ERROR:
            pass
    if request.endpoint not in (None, 'static') and session.get('user_id'):
        try:
            ensure_upcoming_notifications()
        except DB_ERROR:
            pass


_last_pending_sweep = 0.0


@app.before_request
def sweep_expired_holds():
    """Close stale Pending holds on public and staff requests (throttled)."""
    global _last_pending_sweep
    if request.endpoint in (None, 'static') or request.method not in ('GET', 'HEAD', 'POST'):
        return
    if time.time() - _last_pending_sweep < 60:
        return
    _last_pending_sweep = time.time()
    try:
        with tx() as c:
            expire_stale_pending(c)
    except DB_ERROR:
        app.logger.exception('Could not sweep expired pending reservations')


# --------------------------------------------------------------------------
# Email (sent when a client books)
# --------------------------------------------------------------------------
def mail_config():
    _load_env_file(os.path.join(BASE_DIR, '.env'), refresh=True)
    try:
        port = int((os.environ.get('MAIL_PORT') or '587').strip() or 587)
    except ValueError:
        port = 587
    return {
        # 'smtp' is the local/paid default. 'resend' uses HTTPS (port 443),
        # which works on Render's Free plan where SMTP 465/587 is blocked.
        'provider': (os.environ.get('EMAIL_PROVIDER') or 'smtp').strip().lower(),
        'server': (os.environ.get('MAIL_SERVER') or '').strip(),
        'port': port,
        'username': (os.environ.get('MAIL_USERNAME') or '').strip(),
        'password': os.environ.get('MAIL_PASSWORD') or '',
        'use_tls': (os.environ.get('MAIL_USE_TLS') or 'True').strip().lower() in ('1', 'true', 'yes', 'on'),
        'from_name': (os.environ.get('MAIL_FROM_NAME') or '').strip(),
        'api_key': (os.environ.get('RESEND_API_KEY') or '').strip(),
        'from_email': (os.environ.get('RESEND_FROM') or '').strip(),
    }


def mail_configured():
    cfg = mail_config()
    if cfg['provider'] == 'resend':
        return bool(cfg['api_key'] and cfg['from_email'] and 'your' not in cfg['api_key'].lower())
    if not (cfg['server'] and cfg['username'] and cfg['password']):
        return False
    if 'your' in cfg['username'].lower() or 'your' in cfg['password'].lower():
        return False  # placeholder values from .env.example
    return True


def _save_env_keys(updates):
    """Safely update keys in BASE_DIR/.env and refresh in-process mail config."""
    global _ENV_FILE_SIGNATURE
    path = os.path.join(BASE_DIR, '.env')
    existing = []
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as fh:
                existing = fh.read().splitlines()
        except OSError:
            existing = []
    clean_updates = {k: str(v).replace('\r', '').replace('\n', '').strip() for k, v in updates.items()}
    written = set()
    out_lines = []
    for line in existing:
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or '=' not in stripped:
            out_lines.append(line)
            continue
        k = stripped.partition('=')[0].strip()
        if k in clean_updates:
            val = clean_updates[k]
            out_lines.append(f'{k}={val}')
            written.add(k)
        else:
            out_lines.append(line)
    for k, val in clean_updates.items():
        if k not in written:
            out_lines.append(f'{k}={val}')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(out_lines) + '\n')
    for k, val in clean_updates.items():
        os.environ[k] = val
        _MAIL_ENV_KEYS.add(k)
    _ENV_FILE_SIGNATURE = None


def _send_resend(cfg, recipients, subject, body):
    """Send through Resend's REST API over HTTPS (works on Render Free)."""
    global _LAST_MAIL_ERROR
    payload = json.dumps({
        'from': cfg['from_email'],
        'to': recipients,
        'subject': subject,
        'text': body,
    }).encode('utf-8')
    request = urllib.request.Request(
        'https://api.resend.com/emails', data=payload, method='POST',
        headers={'Authorization': f"Bearer {cfg['api_key']}", 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            _LAST_MAIL_ERROR = ''
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        detail = exc.read(400).decode('utf-8', 'replace')
        _LAST_MAIL_ERROR = f'Resend error ({exc.code}): {detail}'
        app.logger.error('Resend rejected email (%s): %s', exc.code, detail)
        return False
    except Exception as exc:
        _LAST_MAIL_ERROR = f'Resend request failed: {exc}'
        app.logger.exception('Could not send email via Resend: %s', subject)
        return False


def send_sms(to_number, body):
    """Send an OTP SMS through configured Twilio or Semaphore; never reveal secrets."""
    to_number = norm_e164(to_number)
    if not to_number:
        return False
    provider = os.environ.get('SMS_PROVIDER', '').strip().lower()
    try:
        if provider == 'twilio':
            sid = os.environ.get('TWILIO_ACCOUNT_SID', '').strip()
            token = os.environ.get('TWILIO_AUTH_TOKEN', '').strip()
            from_num = os.environ.get('TWILIO_FROM', os.environ.get('SMS_FROM', '')).strip()
            if not (sid and token and from_num):
                return False
            data = urlencode({'To': to_number, 'From': from_num, 'Body': body}).encode('utf-8')
            req = urllib.request.Request('https://api.twilio.com/2010-04-01/Accounts/' + sid + '/Messages.json', data=data)
            credentials = __import__('base64').b64encode((sid + ':' + token).encode('utf-8')).decode('ascii')
            req.add_header('Authorization', 'Basic ' + credentials)
            req.add_header('Content-Type', 'application/x-www-form-urlencoded')
            with urllib.request.urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
        if provider == 'semaphore':
            api_key = os.environ.get('SEMAPHORE_API_KEY', '').strip()
            if not api_key:
                return False
            payload = json.dumps({
                'api_key': api_key,
                'number': to_number,
                'message': body,
                'sendername': os.environ.get('SEMAPHORE_SENDER', os.environ.get('SMS_FROM', '')).strip() or None,
            }).encode('utf-8')
            req = urllib.request.Request('https://api.semaphore.co/api/v4/messages', data=payload)
            req.add_header('Content-Type', 'application/json')
            with urllib.request.urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        app.logger.warning('SMS OTP delivery failed')
        return False
    return False


def send_email(to_addrs, subject, body):
    """Send a plain-text email over SMTP or the Resend HTTPS API. Never raises.

    Each address is delivered separately: one invalid or refused recipient can
    no longer stop the guest or the resort from receiving their copy.
    """
    cfg = mail_config()
    recipients = []
    for addr in ([to_addrs] if isinstance(to_addrs, str) else to_addrs):
        addr = deliverable_email(addr)
        if addr and addr.lower() not in [r.lower() for r in recipients]:
            recipients.append(addr)
    if not recipients:
        app.logger.warning('Email skipped: no deliverable recipient for %s', subject)
        return False
    if cfg['provider'] == 'resend':
        if not mail_configured():
            app.logger.warning('Email skipped (EMAIL_PROVIDER=resend needs RESEND_API_KEY and RESEND_FROM): %s', subject)
            return False
        results = [_send_resend(cfg, [addr], subject, body) for addr in recipients]
        return all(results)
    if not mail_configured():
        app.logger.warning('Email skipped (MAIL_* not configured in .env): %s', subject)
        return False
    if cfg['port'] != 465 and not cfg['use_tls']:
        app.logger.warning('Email skipped: SMTP login would be unencrypted (MAIL_USE_TLS=false on port %s): %s',
                           cfg['port'], subject)
        return False
    site = resort_row()
    from_name = cfg['from_name'] or ((site['name'] if site else '') or 'Lazaro Private Resort')

    def deliver(recipient):
        global _LAST_MAIL_ERROR
        msg = EmailMessage()
        msg['From'] = f'{from_name} <{cfg["username"]}>'
        msg['To'] = recipient
        msg['Subject'] = subject
        msg['Date'] = formatdate(localtime=True)
        msg['Message-ID'] = make_msgid()
        msg.set_content(body)
        try:
            if cfg['port'] == 465:
                with smtplib.SMTP_SSL(cfg['server'], cfg['port'], timeout=20) as s:
                    s.login(cfg['username'], cfg['password'])
                    s.send_message(msg)
            else:
                with smtplib.SMTP(cfg['server'], cfg['port'], timeout=20) as s:
                    if cfg['use_tls']:
                        s.starttls()
                    s.login(cfg['username'], cfg['password'])
                    s.send_message(msg)
            _LAST_MAIL_ERROR = ''
            app.logger.info('Email delivered to %s: %s', recipient, subject)
            return True
        except Exception as exc:
            _LAST_MAIL_ERROR = str(exc) or exc.__class__.__name__
            app.logger.exception('Could not send email to %s: %s', recipient, subject)
            return False

    results = [deliver(addr) for addr in recipients]
    return all(results)


def _booking_email_details(r):
    site = resort_row()
    resort_name = (site['name'] if site else '') or 'Lazaro Private Resort'
    ptype = r['booking_type'] or 'Overnight'
    amount = f'\u20b1{float(r["amount"] or 0):,.2f}'
    ci_time = (r['checkin_time'] if 'checkin_time' in r.keys() else '') or ''
    co_time = (r['checkout_time'] if 'checkout_time' in r.keys() else '') or ''
    ext_hrs = int((r['extension_hours'] if 'extension_hours' in r.keys() else 0) or 0)
    if ptype == 'Day-use' or (not r['checkout'] and not ci_time):
        dates = f'Date: {pdate(r["checkin"])}' + (f' at {ptime(ci_time)}' if ci_time else ' (day-use)')
    elif ci_time:
        dates = (f'Check-in:  {pdate(r["checkin"])} at {ptime(ci_time)}\n'
                 f'Check-out: {pdate(r["checkout"])}' + (f' at {ptime(co_time)}' if co_time else '') +
                 f' (16-hour stay' + (f' + {ext_hrs} hr extension' if ext_hrs else '') + ')')
    else:
        nights = max((date.fromisoformat(r['checkout'][:10]) - date.fromisoformat(r['checkin'][:10])).days, 1)
        dates = (f'Check-in:  {pdate(r["checkin"])}\n'
                 f'Check-out: {pdate(r["checkout"])} ({nights} night{"s" if nights != 1 else ""})')
    contact = []
    if site:
        if (site['phone'] or '').strip():
            contact.append(f'Phone: {site["phone"].strip()}')
        if (site['email'] or '').strip():
            contact.append(f'Email: {site["email"].strip()}')
        if (site['facebook'] or '').strip():
            contact.append(f'Facebook: {site["facebook"].strip()}')
        if (site['address'] or '').strip():
            contact.append(site['address'].strip())
    pay = payment_options_text(site)
    return resort_name, ptype, amount, dates, contact, pay


def send_booking_emails(ref):
    """Email the guest a confirmation and the Owner/bookings Staff a new-booking alert."""
    r = booking_view(ref)
    if not r:
        return
    resort_name, ptype, amount, dates, contact, pay = _booking_email_details(r)
    contact_block = ('\n'.join(contact)).strip()

    guest_lines = [
        f'Dear {r["guest_name"]},',
        '',
        f"Thank you for choosing {resort_name}! We've received your booking request and it is now pending confirmation.",
        '',
        f'Booking reference: {r["reference"]}',
        f'Accommodation:     {r["accommodation"]} ({r["kind"]})',
        dates,
        f'Booking type:      {ptype}',
        f'Guests:            {r["guests_count"]}',
        f'Estimated total:   {amount}',
        'Status:            Pending - we will confirm your booking shortly.',
    ]
    if (r['message'] or '').strip():
        guest_lines += ['', f'Special requests: {r["message"].strip()}']
    if pay:
        guest_lines += ['', pay]
    guest_lines += [
        '',
        f'You can track your booking any time on our website: open "Track Booking" and enter your reference ({r["reference"]}) together with the email or phone number you used.',
        '',
        'We look forward to hosting you!',
        '',
        f'- {resort_name}',
    ]
    if contact_block:
        guest_lines += ['', contact_block]
    send_email(r['email'], f'{resort_name} - booking received ({r["reference"]})', '\n'.join(guest_lines))

    staff_lines = [
        'A new booking request was received.',
        '',
        f'Reference:     {r["reference"]}',
        f'Guest:         {r["guest_name"]}',
        f'Email:         {r["email"]}',
        f'Phone:         {r["phone"]}',
        f'Facebook:      {(r["facebook"] or "-").strip()}',
        '',
        f'Accommodation: {r["accommodation"]} ({r["kind"]})',
        dates,
        f'Booking type:  {ptype}',
        f'Guests:        {r["guests_count"]}',
        f'Estimated total: {amount}',
        'Status:        Pending',
    ]
    if (r['message'] or '').strip():
        staff_lines += ['', f'Special requests: {r["message"].strip()}']
    staff_lines += ['', 'Log in to the Lazaro dashboard to confirm or decline this request.']
    # The resort Gmail is always in the loop, together with the Owner/bookings Staff.
    send_email(resort_inbox(), f'New booking request {r["reference"]} - {r["guest_name"]}', '\n'.join(staff_lines))


# --------------------------------------------------------------------------
# Booking rules: dates, pricing, availability
# --------------------------------------------------------------------------
STAY_END_SQL = "COALESCE(NULLIF(r.checkout,''), date(r.checkin,'+1 day'))"


def stay_end(checkin, checkout):
    """Exclusive end date of a stay. Day-use occupies only its visit date."""
    if checkout:
        return checkout
    return (date.fromisoformat(checkin) + timedelta(days=1)).isoformat()


def find_conflicts(conn, acc_id, start, end_excl, statuses, exclude_id=None):
    sql = f"""SELECT r.id,r.reference,r.status,r.checkin,{STAY_END_SQL} AS stay_end FROM reservations r
        WHERE COALESCE(r.deleted,0)=0 AND r.accommodation_id=? AND r.status IN ({marks(statuses)}) AND r.checkin < ? AND {STAY_END_SQL} > ?"""
    args = [acc_id, *statuses, end_excl, start]
    if exclude_id:
        sql += ' AND r.id<>?'
        args.append(exclude_id)
    return conn.execute(sql, args).fetchall()


def find_resort_conflicts(conn, start, end_excl, statuses, exclude_id=None):
    """The resort is single-occupancy: one confirmed stay blocks every option."""
    sql = f"""SELECT r.id,r.reference,r.status,r.checkin,{STAY_END_SQL} AS stay_end,r.accommodation_id FROM reservations r
        WHERE COALESCE(r.deleted,0)=0 AND r.status IN ({marks(statuses)}) AND r.checkin < ? AND {STAY_END_SQL} > ?"""
    args = [*statuses, end_excl, start]
    if exclude_id:
        sql += ' AND r.id<>?'
        args.append(exclude_id)
    return conn.execute(sql + ' ORDER BY r.checkin', args).fetchall()


def expire_stale_pending(conn=None):
    """Decline Pending requests that have outlived their availability hold.

    Pending requests are advisory for guests but still appear as holds to
    staff. After PENDING_HOLD_HOURS they are closed so they stop affecting
    availability, duplicate checks and reports. The transition is audited with
    a PII-free reason and never sends an automatic guest email.
    """
    conn = conn or db()
    cutoff = (datetime.now(APP_TZ) - timedelta(hours=PENDING_HOLD_HOURS)).strftime('%Y-%m-%d %H:%M:%S')
    stale = conn.execute(
        "SELECT id,reference FROM reservations WHERE status='Pending' AND created_at<?", (cutoff,)).fetchall()
    for row in stale:
        conn.execute(
            "UPDATE reservations SET status='Declined', decline_reason=?, updated_at=? "
            "WHERE id=? AND status='Pending'",
            ('Auto-expired pending request', now(), row['id']))
        enhance.on_status_change(conn, row['id'], 'Pending', 'Declined', 'Auto-expired pending request')
    return len(stale)


def parse_time_hhmm(raw):
    s = (raw or '').strip()
    if not s:
        return ''
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', s)
    if not m:
        return ''
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return ''
    return f'{hh:02d}:{mm:02d}'


def parse_extension_hours(raw):
    try:
        hrs = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(MAX_EXTENSION_HOURS, hrs))


def compute_stay_checkout(checkin_date_str, checkin_time_str, extension_hours=0):
    """Auto-calculate check-out date, time, and formatted label from check-in + 16h + extension."""
    t = parse_time_hhmm(checkin_time_str)
    if not checkin_date_str or not t:
        return None
    try:
        ci_dt = datetime.strptime(f'{checkin_date_str} {t}', '%Y-%m-%d %H:%M')
    except ValueError:
        return None
    ext = parse_extension_hours(extension_hours)
    co_dt = ci_dt + timedelta(hours=STAY_TIMER_HOURS + ext)
    return {
        'checkin_dt': ci_dt,
        'checkout_dt': co_dt,
        'checkout_date': co_dt.date().isoformat(),
        'checkout_time': co_dt.strftime('%H:%M'),
        'checkout_display': co_dt.strftime('%b %d, %Y %I:%M %p').replace(' 0', ' '),
    }


def compute_amount(acc, guests, checkin, checkout, booking_type, extension_hours=0, has_timer=False):
    """Total = base accommodation rate + optional extension hours (₱700/hr)."""
    unit = (acc['price_unit'] or 'per booking').lower()
    per_person = any(w in unit for w in ('person', 'head', 'pax', 'guest'))
    per_night = 'night' in unit or unit.strip() in ('per day', 'daily')
    nights = 1
    if not has_timer and booking_type == 'Overnight' and checkout and checkin:
        nights = max((date.fromisoformat(checkout) - date.fromisoformat(checkin)).days, 1)
    mult_n = nights if per_night else 1
    mult_g = guests if per_person else 1
    price = float(acc['price'] or 0)
    base_amount = round(price * mult_n * mult_g, 2)
    ext_hrs = parse_extension_hours(extension_hours)
    ext_amount = round(ext_hrs * EXTENSION_HOUR_RATE, 2)
    total = round(base_amount + ext_amount, 2)
    parts = [peso(price)]
    if per_night and not has_timer:
        parts.append(f"{nights} night{'s' if nights != 1 else ''}")
    if per_person:
        parts.append(f"{guests} guest{'s' if guests != 1 else ''}")
    base_desc = ' x '.join(parts) if len(parts) > 1 else f'{peso(price)} flat rate'
    if ext_hrs > 0:
        breakdown = f"Accommodation: {peso(base_amount)} + Extension ({ext_hrs} hr{'s' if ext_hrs != 1 else ''}): {peso(ext_amount)} = Total: {peso(total)}"
    else:
        breakdown = base_desc
    return {
        'amount': total,
        'base_amount': base_amount,
        'extension_hours': ext_hrs,
        'extension_amount': ext_amount,
        'nights': nights,
        'breakdown': breakdown,
    }


def norm_phone(v):
    d = re.sub(r'[\s\-().]', '', v or '')
    if d.startswith('+63') and len(d) == 13:
        d = '0' + d[3:]
    elif d.startswith('63') and len(d) == 12:
        d = '0' + d[2:]
    return d


def norm_e164(v):
    """Normalize supported Philippine mobile numbers to E.164; empty if invalid."""
    d = norm_phone(v)
    if d.startswith('0') and len(d) == 11:
        d = '63' + d[1:]
    if re.fullmatch(r'639\d{9}', d or ''):
        return '+' + d
    return ''


def parse_guests(raw, default=None):
    """Parse a guest count without letting huge/invalid values reach pricing or SQLite."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def valid_guest_count(value):
    return value is not None and 1 <= value <= MAX_GUESTS


def capacity_limit(acc):
    """Return the per-accommodation maximum, or None when capacity is unlimited."""
    if not acc:
        return None
    return None if rooms.is_unlimited(acc['capacity']) else acc['capacity']


def validate_booking(form):
    """Return (errors{field: message}, cleaned data, accommodation row)."""
    e = {}
    ci_time = parse_time_hhmm(form.get('checkin_time', ''))
    ext_hrs = parse_extension_hours(form.get('extension_hours', 0))
    d = {
        'name': ' '.join(form.get('name', '').split()),
        'email': form.get('email', '').strip().lower(),
        'phone': norm_phone(form.get('phone', '')),
        'facebook': form.get('facebook', '').strip(),
        'booking_type': form.get('booking_type', 'Overnight'),
        'checkin': form.get('checkin', '').strip(),
        'checkin_time': ci_time,
        'checkout': form.get('checkout', '').strip(),
        'checkout_time': '',
        'extension_hours': ext_hrs,
        'extension_amount': round(ext_hrs * EXTENSION_HOUR_RATE, 2),
        'message': form.get('message', '').strip(),
        'dob': parse_identity_date(form.get('dob')),
        'address': identity_clean(form.get('address'), 180),
        'id_number': identity_clean(form.get('id_number'), 40).upper(),
        'id_expiry': parse_identity_date(form.get('id_expiry')),
        'id_type': identity_clean(form.get('id_type'), 40),
        'verification_key': identity_clean(form.get('verification_key'), 80),
    }
    if not d['dob']:
        e['dob'] = 'Please complete identity verification so your date of birth can be prefilled.'
    if len(d['address']) < 4:
        e['address'] = 'Please complete identity verification so your address can be prefilled.'
    if len(d['id_number']) < 5:
        e['id_number'] = 'Please complete identity verification so your ID number can be prefilled.'
    if len(d['name']) < 2 or len(d['name']) > 80:
        e['name'] = 'Please enter your full name (2-80 characters).'
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', d['email']) or len(d['email']) > 120:
        e['email'] = 'Please enter a valid email address, e.g. name@example.com.'
    if not re.fullmatch(r'09\d{9}', d['phone']):
        e['phone'] = 'Contact number must be an 11-digit mobile number starting with 09 (e.g. 09171234567).'
    fb = d['facebook']
    if fb and (len(fb) > 200 or ('://' in fb and not re.match(r'https?://', fb))):
        e['facebook'] = 'Enter a Facebook profile link (https://...) or account name.'
    if d['booking_type'] not in ('Overnight', 'Day-use'):
        d['booking_type'] = 'Overnight'
    if len(d['message']) > 500:
        e['message'] = 'Special requests must be 500 characters or fewer.'
    if not form.get('agree'):
        e['agree'] = 'Please confirm that you understand the booking terms.'

    acc = None
    try:
        acc = db().execute('SELECT * FROM accommodations WHERE id=? AND active=1', (int(form.get('accommodation_id', '')),)).fetchone()
    except (TypeError, ValueError):
        pass
    if not acc:
        e['accommodation_id'] = 'Please select an accommodation.'
    elif acc['status'] != 'Available':
        e['accommodation_id'] = (f"{acc['name']} is under maintenance right now." if acc['status'] == 'Maintenance'
                                 else f"{acc['name']} is currently unavailable for booking.") + ' Please choose another accommodation.'

    n = parse_guests(form.get('guests'), 0)
    d['guests'] = n
    limit = capacity_limit(acc)
    if n < 1:
        e['guests'] = 'Number of guests must be at least 1.'
    elif limit is not None and n > limit:
        e['guests'] = f"{acc['name']} can host up to {limit} guests. Choose a larger accommodation or reduce the number of guests."
    elif n > MAX_GUESTS:
        e['guests'] = f'Please enter {MAX_GUESTS} guests or fewer per request. Contact the resort for larger groups.'

    ci = co = None
    try:
        ci = date.fromisoformat(d['checkin'])
        if ci < today():
            e['checkin'] = 'The visit/check-in date cannot be in the past.'
        elif ci > today() + timedelta(days=730):
            e['checkin'] = 'Please choose a date within the next two years.'
    except ValueError:
        e['checkin'] = 'Please choose a valid check-in / visit date.'

    stay = compute_stay_checkout(d['checkin'], d['checkin_time'], d['extension_hours']) if (ci and 'checkin' not in e and d['checkin_time']) else None
    if stay:
        d['checkout'] = stay['checkout_date']
        d['checkout_time'] = stay['checkout_time']
        co = stay['checkout_dt'].date()
    elif d['booking_type'] == 'Overnight':
        try:
            co = date.fromisoformat(d['checkout'])
            if ci and 'checkin' not in e:
                if co <= ci:
                    e['checkout'] = 'Check-out must be later than check-in for an overnight booking.'
                elif (co - ci).days > MAX_NIGHTS:
                    e['checkout'] = f'Overnight stays are limited to {MAX_NIGHTS} nights per request. Please contact the resort for longer stays.'
        except ValueError:
            e['checkout'] = 'Please choose a valid check-out date.'
    else:
        d['checkout'] = ''

    d['amount'] = 0.0
    if acc and 'checkin' not in e and 'checkout' not in e and n >= 1:
        quote = compute_amount(acc, n, d['checkin'], d['checkout'], d['booking_type'],
                               extension_hours=d['extension_hours'], has_timer=bool(stay))
        d['amount'] = quote['amount']
        d['extension_amount'] = quote['extension_amount']
    return e, d, acc


# Booking/reservation references are always LZR- + 5 random digits, zero-padded to
# five places (LZR-00000 .. LZR-99999). No other format is
# generated anywhere.
def normalize_reference(ref):
    """Return the canonical LZR-00000 form for a user-supplied reference.

    Accepts loose casing, optional prefix, or a bare number so old links and
    hand-typed lookups still resolve. Non-LZR strings are returned unchanged
    (they will simply not match a stored reference).
    """
    s = (ref or '').strip().upper()
    if s.startswith(REFERENCE_PREFIX):
        digits = s[len(REFERENCE_PREFIX):].lstrip('-')
    elif s.startswith('LZR'):
        digits = s[3:].lstrip('-')
    else:
        digits = s
    if digits.isdigit():
        return REFERENCE_PREFIX + digits.zfill(5)
    return s


def reference_number(ref):
    m = REFERENCE_RE.match((ref or '').strip().upper())
    return int(m.group(1)) if m else 0


def new_reference(conn):
    """Random unique reference: LZR- + exactly 5 random digits (LZR-00000..LZR-99999)."""
    used = {((row[0] or '').strip().upper()) for row in conn.execute('SELECT reference FROM reservations').fetchall()}
    for _ in range(200):
        ref = REFERENCE_PREFIX + str(secrets.randbelow(100000)).zfill(5)
        if ref not in used and not conn.execute('SELECT 1 FROM reservations WHERE reference=?', (ref,)).fetchone():
            return ref
    raise RuntimeError('Could not generate a unique LZR-00000 booking reference')


# --------------------------------------------------------------------------
# Calendar
# --------------------------------------------------------------------------
def month_bounds(value):
    try:
        y, m = (int(x) for x in (value or '').split('-'))
        if not 2000 <= y <= 2100:
            raise ValueError
        first = date(y, m, 1)
    except (ValueError, TypeError):
        first = today().replace(day=1)
    return first, date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])


def build_calendar(month_value=None, acc_id=None, staff=False):
    first, last = month_bounds(month_value)
    grid_start = first - timedelta(days=first.weekday())
    # Always six week rows, even for months that only span four or five, so the
    # calendar keeps the same size and the same day-cell height every month.
    grid_end = grid_start + timedelta(days=41)
    if grid_end < last:
        grid_end = last + timedelta(days=6 - last.weekday())
    # On the staff calendar, show at most three days of the next month after the
    # month ends; the rest of the trailing row stays blank so every month keeps
    # the same height. Guests keep the full trailing week so those days stay
    # bookable from the current month's view.
    trailing_limit = last + timedelta(days=3) if staff else grid_end
    # Owner/staff need every booking on the calendar, including rejected and
    # cancelled requests. Guests keep the availability-safe live statuses only.
    statuses = tuple(STATUSES) if staff else LIVE
    sql = f"""SELECT r.id,r.reference,r.checkin,r.checkout,{STAY_END_SQL} stay_end,r.booking_type,r.guests_count,r.status,r.accommodation_id,
        g.name guest_name,g.phone guest_phone,a.name accommodation FROM reservations r
        JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id
        WHERE COALESCE(r.deleted,0)=0 AND r.status IN ({marks(statuses)}) AND r.checkin<=? AND {STAY_END_SQL}>?"""
    args = [*statuses, grid_end.isoformat(), grid_start.isoformat()]
    # Staff may focus on one room; guests always see the whole resort's calendar
    # because a confirmed stay blocks every accommodation.
    if acc_id and staff:
        sql += ' AND r.accommodation_id=?'
        args.append(acc_id)
    rows = db().execute(sql + ' ORDER BY r.checkin', args).fetchall()
    total_acc = 1 if acc_id else db().execute("SELECT COUNT(*) FROM accommodations WHERE active=1 AND status='Available'").fetchone()[0]

    per_day = {}
    for r in rows:
        item = dict(r)
        item['guest_phone'] = show_phone(r['guest_phone']) if staff else ''
        d = max(date.fromisoformat(r['checkin']), grid_start)
        end = min(date.fromisoformat(r['stay_end']), grid_end + timedelta(days=1))
        while d < end:
            per_day.setdefault(d.isoformat(), []).append(item)
            d += timedelta(days=1)

    weeks, cursor, today_d = [], grid_start, today()
    while cursor <= grid_end:
        week = []
        for _ in range(7):
            key = cursor.isoformat()
            if cursor > trailing_limit:
                week.append({'date': key, 'day': cursor.day, 'in_month': False, 'past': cursor < today_d,
                             'today': cursor == today_d, 'state': 'free', 'items': [], 'count': 0,
                             'empty': True})
                cursor += timedelta(days=1)
                continue
            items = per_day.get(key, [])
            booked = {i['accommodation_id'] for i in items if i['status'] in BLOCKING + ('Checked-out',)} if staff else \
                {i['accommodation_id'] for i in items if i['status'] in BLOCKING}
            pending = {i['accommodation_id'] for i in items if i['status'] == 'Pending'} - booked
            if not staff:
                state = 'booked' if booked else ('pending' if pending else 'free')
            elif acc_id:
                state = 'booked' if booked else ('pending' if pending else 'free')
            elif total_acc and len(booked) >= total_acc:
                state = 'booked'
            elif booked:
                state = 'partial'
            elif pending:
                state = 'pending'
            else:
                state = 'free'
            week.append({'date': key, 'day': cursor.day, 'in_month': cursor.month == first.month, 'past': cursor < today_d,
                         'today': cursor == today_d, 'state': state, 'items': items if staff else [], 'count': len(items),
                         'empty': False})
            cursor += timedelta(days=1)
        weeks.append(week)
    return {'month_label': first.strftime('%B %Y'), 'month_value': first.strftime('%Y-%m'),
            'prev_month': (first - timedelta(days=1)).strftime('%Y-%m'),
            'next_month': (last + timedelta(days=1)).strftime('%Y-%m'), 'weeks': weeks,
            'is_current_month': first == today_d.replace(day=1)}


# --------------------------------------------------------------------------
# Guest-facing pages
# --------------------------------------------------------------------------
def active_accommodations(conn, only_available=False):
    sql = 'SELECT * FROM accommodations WHERE active=1'
    if only_available:
        sql += " AND status='Available'"
    return conn.execute(sql + ' ORDER BY kind, name').fetchall()


def split_amenities(rows):
    """Amenities from one or more accommodations, sorted alphabetically."""
    seen, out = set(), []
    for r in rows:
        for a in rooms.amenity_list(r['amenities']):
            if a.lower() not in seen:
                seen.add(a.lower())
                out.append(a)
    return sorted(out, key=str.lower)


@app.route('/healthz')
def healthz():
    """Tiny uptime probe; external monitors can ping it to wake a free service."""
    return jsonify(ok=True)


TOUR_STOPS = [
    ('Infinity & Private Pool', 'Slide into still, sun-warmed water framed by palms and quiet garden air.'),
    ('Billiards & Lounge Area', 'Rack a frame, sink into soft seats, and let the afternoon drift.'),
    ('Al Fresco Dining Pavilion', 'Long lunches and golden-hour dinners beneath an open sky.'),
    ('Family Suites', 'Roomy, restful spaces made for slow mornings together.'),
    ('Garden Courtyard', 'Shaded paths, tropical greens, and room to breathe.'),
    ('Lantern-Lit Evenings', 'Warm light, calm water, and the whole resort to yourselves.'),
    ('The Great Room', 'A relaxed gathering space for stories that run late.'),
    ('Whole-Resort Living', 'Your own private address for a few unhurried days.'),
]


def resort_tour_items(conn, photos, banners):
    """Curated Resort Tour cards, paired with the photos the Owner has uploaded.

    Captions win over the curated titles so owner-managed photos stay in charge;
    when there are no resort photos yet, the Whole Resort album fills the tour.
    """
    files, seen = [], set()

    def add(filename, caption=''):
        filename = (filename or '').strip()
        if filename and filename not in seen:
            seen.add(filename)
            files.append((filename, (caption or '').strip()))

    for row in photos or []:
        add(row['filename'], row['caption'])
    for row in banners or []:
        add(row['filename'], row['caption'])
    if not files:
        whole = conn.execute(
            "SELECT image FROM accommodations WHERE kind='Whole Resort' AND image<>'' ORDER BY active DESC, id LIMIT 1").fetchone()
        if whole:
            add(whole['image'])
        for row in conn.execute('SELECT filename FROM accommodation_photos ORDER BY id'):
            add(row['filename'])
    if not files:
        add('resort-hero.jpg')

    items = []
    for i, (filename, caption) in enumerate(files[:8]):
        title, desc = TOUR_STOPS[i % len(TOUR_STOPS)]
        items.append({'image': filename, 'title': caption or title, 'desc': desc})
    return items


@app.route('/')
def index():
    conn = db()
    accs = active_accommodations(conn)
    photos = conn.execute('SELECT * FROM resort_photos WHERE category<>? ORDER BY created_at DESC LIMIT 12', (BANNER_CATEGORY,)).fetchall()
    banners = conn.execute('SELECT * FROM resort_photos WHERE category=? ORDER BY created_at DESC LIMIT 8', (BANNER_CATEGORY,)).fetchall()
    acc_id = request.args.get('acc', type=int)
    whole_id = next((a['id'] for a in accs if a['kind'] == 'Whole Resort'), None)
    return render_template('guest_home.html', accommodations=[a for a in accs if a['kind'] != 'Package'], banners=banners,
                           packages=[a for a in accs if a['kind'] == 'Package'], photos=photos,
                           amenities=split_amenities(accs), all_accs=accs, acc_filter=acc_id,
                           kinds=GUEST_STAY_TYPES, whole_id=whole_id,
                           tour_items=resort_tour_items(conn, photos, banners),
                           calendar_data=build_calendar(request.args.get('month'), acc_id))


def availability_for(conn, accs, checkin, checkout, guests):
    """Annotate accommodations with availability for a requested stay."""
    out = []
    try:
        ci = date.fromisoformat(checkin) if checkin else None
        co = date.fromisoformat(checkout) if checkout else None
    except ValueError:
        ci = co = None
    for a in accs:
        info = {'acc': a, 'state': 'open', 'note': ''}
        if a['status'] != 'Available':
            info.update(state='unavailable', note='Under maintenance' if a['status'] == 'Maintenance' else 'Currently unavailable')
        elif guests and capacity_limit(a) is not None and guests > capacity_limit(a):
            info.update(state='toosmall', note=f"Fits up to {a['capacity']} guests")
        elif ci and ci >= today():
            end = (co if co and co > ci else ci + timedelta(days=1)).isoformat()
            if find_resort_conflicts(conn, ci.isoformat(), end, BLOCKING):
                info.update(state='booked', note='Booked for your dates')
            elif find_resort_conflicts(conn, ci.isoformat(), end, ('Pending',)):
                info.update(state='pending', note='Pending request on these dates')
            else:
                info.update(note='Available for your dates')
        out.append(info)
    return out


@app.route('/api/day')
def api_day():
    """Public, PII-free list of accommodations for one date (guest calendar)."""
    try:
        d = date.fromisoformat(request.args.get('date', ''))
    except ValueError:
        return jsonify(ok=False, message='Choose a valid date.')
    if d < today():
        return jsonify(ok=False, message='That date has already passed. Choose today or a later date.')
    conn = db()
    accs = active_accommodations(conn)
    acc_id = request.args.get('acc', type=int)
    if acc_id:
        accs = [a for a in accs if a['id'] == acc_id]
    items = []
    for info in availability_for(conn, accs, d.isoformat(), '', None):
        a = info['acc']
        items.append(dict(id=a['id'], name=a['name'], kind=a['kind'], rate=peso(a['price']), unit=a['price_unit'], capacity=a['capacity'],
                          capacity_label=rooms.capacity_label(a['capacity']),
                          state=info['state'], note=info['note'],
                          image=url_for('static', filename='uploads/' + a['image']) if a['image'] else '',
                          book_url=url_for('book', accommodation_id=a['id'], checkin=d.isoformat()),
                          detail_url=url_for('guest_accommodation_detail', aid=a['id'])))
    items.sort(key=lambda i: 0 if i['state'] in ('open', 'pending') else 1)
    return jsonify(ok=True, date=d.isoformat(), items=items, open=sum(1 for i in items if i['state'] in ('open', 'pending')))


@app.route('/rooms')
def guest_accommodations():
    conn = db()
    q = request.args.get('q', '').strip().lower()
    kind = request.args.get('kind', '')
    checkin, checkout = request.args.get('checkin', ''), request.args.get('checkout', '')
    guests = parse_guests(request.args.get('guests'))
    if not valid_guest_count(guests):
        guests = None
    base = active_accommodations(conn)
    if kind in GUEST_STAY_TYPES:
        base = [a for a in base if a['name'] == kind]
    elif kind:
        base = [a for a in base if a['kind'] == kind]
    accs = [a for a in base if not q or q in (a['name'] + ' ' + (a['description'] or '') + ' ' + (a['amenities'] or '')).lower()]
    avail = availability_for(conn, accs, checkin, checkout, guests)
    if request.args.get('only_available'):
        avail = [x for x in avail if x['state'] in ('open', 'pending')]
    return render_template('guest_rooms.html', items=avail, q=q, kind=kind, checkin=checkin, checkout=checkout,
                           guests=guests or '', kinds=GUEST_STAY_TYPES, only_available=bool(request.args.get('only_available')))


@app.route('/rooms/<int:aid>')
def guest_accommodation_detail(aid):
    conn = db()
    acc = conn.execute('SELECT * FROM accommodations WHERE id=? AND active=1', (aid,)).fetchone()
    if not acc:
        abort(404)
    extra = conn.execute('SELECT * FROM accommodation_photos WHERE accommodation_id=? ORDER BY id', (aid,)).fetchall()
    # Main photo first (the house), then uploaded amenity photos.  When no main
    # photo is set, the bundled house image still opens every room slider.
    extras = ['uploads/' + p['filename'] for p in extra]
    if not acc['image'] and not extras:
        gallery = ['resort-hero.jpg', 'lazaro-bg.jpg']
    else:
        gallery = (['uploads/' + acc['image']] if acc['image'] else ['resort-hero.jpg']) + extras
    ctx = {
        'a': acc, 'amenities': split_amenities([acc]), 'gallery': gallery,
    }
    return render_template('guest_room_detail.html', **ctx)


@app.route('/api/availability')
def api_availability():
    """Public, PII-free quote + availability check used by the booking form."""
    conn = db()
    try:
        acc = conn.execute('SELECT * FROM accommodations WHERE id=? AND active=1', (int(request.args.get('accommodation_id', '')),)).fetchone()
    except (TypeError, ValueError):
        acc = None
    if not acc:
        return jsonify(ok=False, message='Select an accommodation to check availability.')
    btype = request.args.get('booking_type', 'Overnight')
    checkin = request.args.get('checkin', '').strip()
    checkin_time = parse_time_hhmm(request.args.get('checkin_time', ''))
    ext_hrs = parse_extension_hours(request.args.get('extension_hours', 0))
    checkout = request.args.get('checkout', '').strip() if btype == 'Overnight' else ''
    guests = parse_guests(request.args.get('guests', '1'), 0)  # missing = 1, malformed = invalid
    res = {'ok': True, 'name': acc['name'], 'rate': peso(acc['price']), 'unit': acc['price_unit'],
           'capacity': acc['capacity'], 'capacity_label': rooms.capacity_label(acc['capacity'])}
    if not valid_guest_count(guests):
        return jsonify(**res, available=False, state='invalid',
                       message=f'Number of guests must be between 1 and {MAX_GUESTS}.')
    limit = capacity_limit(acc)
    if limit is not None and guests > limit:
        return jsonify(**res, available=False, state='capacity',
                       message=f"This accommodation fits up to {limit} guests.")
    if acc['status'] != 'Available':
        return jsonify(**res, available=False, state='unavailable',
                       message=f"{acc['name']} is {'under maintenance' if acc['status'] == 'Maintenance' else 'currently unavailable'}.")
    try:
        ci = date.fromisoformat(checkin)
    except ValueError:
        return jsonify(**res, available=None, state='nodate', message='Choose your dates to check availability.')
    if ci < today():
        return jsonify(**res, available=False, state='invalid', message='The check-in date cannot be in the past.')
    stay = compute_stay_checkout(checkin, checkin_time, ext_hrs) if checkin_time else None
    if stay:
        checkout = stay['checkout_date']
        co = stay['checkout_dt'].date()
        res.update(checkout=stay['checkout_date'], checkout_time=stay['checkout_time'],
                   checkout_display=stay['checkout_display'], timer_hours=STAY_TIMER_HOURS + ext_hrs)
    else:
        try:
            co = date.fromisoformat(checkout) if checkout else None
        except ValueError:
            return jsonify(**res, available=None, state='nodate', message='Choose your dates to check availability.')
        if btype == 'Overnight':
            if not co:
                return jsonify(**res, available=None, state='nodate', message='Choose a check-out date.')
            if co <= ci:
                return jsonify(**res, available=False, state='invalid', message='Check-out must be later than check-in.')
    quote = compute_amount(acc, guests, checkin, checkout, btype, extension_hours=ext_hrs, has_timer=bool(stay))
    end = stay_end(checkin, checkout)
    res.update(nights=quote['nights'], total=peso(quote['amount']), base_amount=peso(quote['base_amount']),
               extension_hours=quote['extension_hours'], extension_amount=peso(quote['extension_amount']),
               breakdown=quote['breakdown'])
    if find_resort_conflicts(conn, checkin, end, BLOCKING):
        return jsonify(**res, available=False, state='booked', message='Already booked for these dates. Please choose other dates or another accommodation.')
    if find_resort_conflicts(conn, checkin, end, ('Pending',)):
        return jsonify(**res, available=True, state='pending',
                       message='Another request for these dates is still waiting for review. You may still submit; the resort will confirm availability.')
    return jsonify(**res, available=True, state='open', message='Available for your dates.')


@app.route('/verify')
def verify_identity():
    """Direct link to the same identity check used during booking."""
    ctx = identity_view_context(safe_next(url_for('book')), demo=demo_identity_allowed())
    return render_template('identity_verify.html', **ctx)


@app.route('/verify/reader/<build>.js')
def verify_reader(build):
    if build != IDENTITY_BUILD:
        abort(404)
    return send_from_directory(app.static_folder, 'identity.js', mimetype='application/javascript', max_age=0)


def scanned_full_name(fields):
    if not (fields.get('last_name') and fields.get('given_name')):
        return ''
    return ' '.join(fields[k] for k in ('given_name', 'last_name') if fields.get(k))


def verification_request(stages, stage_message, check_failed=False):
    v = current_verification()
    if not v:
        return None, None, verify_json_error('Your verification session expired. Please refresh the page.', 401, restart=True)
    if check_failed and v['status'] == 'Failed':
        return v, None, verify_json_error('This verification has reached its retry limit. Start a new verification.',
                                          429, stage=v['stage'], restart=True)
    if v['stage'] not in stages:
        return v, None, verify_json_error(stage_message, 409, stage=v['stage'])
    data = verification_payload(v)
    if data is None:
        return v, None, verify_json_error('The verification token no longer matches this session.', 401, restart=True)
    return v, data, None


@app.route('/verify/ocr', methods=['POST'])
def verify_ocr():
    """Run primary RapidOCR (PP-OCRv4) strictly in RAM; never write uploaded images to disk or DB."""
    v = current_verification()
    if not v:
        return verify_json_error('Your verification session expired. Please refresh the page.', 401, restart=True)
    key = request.form.get('verify_key') or (request.get_json(silent=True) or {}).get('verify_key')
    if key != v['verify_key']:
        return verify_json_error('The verification token no longer matches this session.', 401, restart=True)
    if not ocr_srv.engine_available():
        return jsonify(ok=False, engine='unavailable', fallback='tesseract')
    upload = request.files.get('front')
    if not upload:
        return verify_json_error('Front ID image is missing.', 422, stage=v['stage'])
    raw = upload.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        return verify_json_error('ID image must be under 8 MB.', 422, stage=v['stage'])
    back_upload = request.files.get('back')
    back_raw = back_upload.read(8 * 1024 * 1024) if back_upload and back_upload.filename else None
    hint_type = identity_clean(request.form.get('id_type'), 40)
    res = ocr_srv.scan_id_image_bytes(raw, hint_type, back_raw)
    del raw, back_raw
    return jsonify(**res), (200 if res.get('ok') else 503)


@app.route('/verify/ocr-field', methods=['POST'])
def verify_ocr_field():
    """Run primary RapidOCR strictly in RAM on a single cropped field image."""
    v = current_verification()
    if not v or v['stage'] != 'scan':
        return verify_json_error('Scan the ID first.', 409)
    if request.form.get('verify_key') != v['verify_key']:
        return verify_json_error('The verification token no longer matches this session.', 401, restart=True)
    field_key = request.form.get('field', '')
    if field_key not in FIELD_KEYS:
        return verify_json_error('Invalid field.', 422)
    if not ocr_srv.engine_available():
        return jsonify(ok=False, engine='unavailable', readings=[])
    crop = request.files.get('crop')
    if not crop:
        return jsonify(ok=False, engine='rapidocr', readings=[])
    raw = crop.read(4 * 1024 * 1024)
    res = ocr_srv.scan_field_bytes(raw, field_key, v['id_type'])
    del raw
    return jsonify(**res)


@app.route('/verify/scan', methods=['POST'])
def verify_scan():
    v, data, error = verification_request(('upload',), 'This ID has already been scanned.', check_failed=True)
    if error is not None:
        return error

    reader_build = data.get('reader_build')
    if reader_build and reader_build != IDENTITY_BUILD:
        return verify_json_error('The ID reader is outdated. Reload the page before scanning.', 409, stage='upload')

    ocr_text = str(data.get('ocr_text') or '')[:8000].replace('\x00', '')
    qr_text = str(data.get('qr_text') or '')[:4000].replace('\x00', '')
    submitted_type = identity_clean(data.get('id_type'), 40)
    detected = detect_identity_type(qr_text) or detect_identity_type(ocr_text)
    id_type = detected or submitted_type
    if id_type not in ID_TYPES:
        return verify_json_error('Choose the correct supported ID type.', 422, stage='upload')

    if data.get('preview_only') is True:
        fields = structured_fields(id_type, qr_text)
        fields.update(separate_qr_names(qr_text))
        required = ['last_name', 'given_name', 'dob', 'id_number']
        if ID_TYPE_SCHEMAS[id_type]['address_required']:
            required.append('address')
        if ID_TYPE_SCHEMAS[id_type]['expiry_required']:
            required.append('expiry')
        return jsonify(ok=True, id_type=id_type, missing=[k for k in required if not fields.get(k)])

    raw_readings = data.get('ocr_readings')
    readings = [t[:8000].replace('\x00', '') for t in raw_readings[:3] if isinstance(t, str)] if isinstance(raw_readings, list) else []
    readings = readings or [ocr_text]
    is_demo_sample = bool(v['is_demo']) and not data.get('field_readings') and len(readings) <= 1 and ('SAMPLE' in ocr_text.upper() or not ocr_text.strip())
    if is_demo_sample:
        fields, sources, conflicts = hybrid_identity_fields(ocr_text, id_type, qr_text)
    else:
        fields, sources, conflicts = consensus_identity_fields(readings, id_type, qr_text)
        general_full = fields.get('full_name', '')
        qr = structured_fields(id_type, qr_text)
        qr.update(separate_qr_names(qr_text))
        crops = crop_fields(data.get('field_readings'), id_type)
        fields, sources, conflicts = merge_scan_fields(readings, id_type, qr, crops, fields, sources, conflicts)
        combined = scanned_full_name(fields)
        fields['full_name'] = combined or general_full

    fields['id_type'] = id_type
    fields['id_number'] = normalize_identity_number(fields.get('id_number'), id_type)
    descriptor = parse_descriptor(data.get('id_descriptor'))
    reasons = []
    if descriptor is None:
        reasons.append('the portrait on the ID could not be detected')
    if not v['is_demo'] and (any(re.search(r'\bSPECIMEN\b', t, re.I) for t in readings) or
            re.search(r'\bSAMPLE\b', fields.get('full_name', ''), re.I)):
        reasons.append('sample and specimen IDs are not accepted')

    if fields.get('id_number') and not re.fullmatch(ID_TYPE_SCHEMAS[id_type]['id_number_pattern'], fields['id_number']):
        fields['id_number'] = ''
    if fields.get('dob') and (fields['dob'] > today().isoformat() or age_from_dob(fields['dob']) > 120):
        fields['dob'] = ''
        sources['dob'] = 'Needs input'
    if not ID_TYPE_SCHEMAS[id_type]['expiry_required']:
        fields['expiry'] = ''
    manual_review = bool(
        conflicts
        or identity_field_problems(fields, demo=bool(v['is_demo']))
        or (ID_TYPE_SCHEMAS[id_type]['address_required'] and not fields.get('address'))
    )

    attempts = int(v['scan_attempts'] or 0) + 1
    if reasons:
        failed = attempts >= VERIFY_MAX_ATTEMPTS
        update_identity_record(
            v['id'], scan_attempts=attempts, status='Failed' if failed else v['status'],
            id_type=fields['id_type'],
            failure_reason='Unacceptable ID: ' + ', '.join(reasons))
        return verify_json_error(
            'ID portrait check: ' + '; '.join(reasons) + '. The text fields do not require a rescan.',
            422, stage='upload', missing=reasons, problems=reasons,
            attempts=attempts, limit=VERIFY_MAX_ATTEMPTS, restart=failed)

    update_identity_record(
        v['id'], stage='scan', status='Scanned', scan_attempts=attempts,
        failure_reason='', last_name=fields.get('last_name', ''), given_name=fields.get('given_name', ''),
        full_name=fields.get('full_name', ''), dob=fields.get('dob', ''),
        address=fields.get('address', ''), id_number=fields.get('id_number', ''),
        expiry=fields.get('expiry', ''), id_type=fields['id_type'],
        age=age_from_dob(fields.get('dob', '')), id_descriptor=json.dumps(descriptor))
    return jsonify(ok=True, stage='scan', fields=fields, manual_review=manual_review, sources=sources, conflicts=conflicts,
                   message='Review ID details and complete any missing fields.' if manual_review else 'ID scanned. Review the extracted information.')


@app.route('/verify/rescan-field', methods=['POST'])
def verify_rescan_field():
    v = current_verification()
    if not v or v['stage'] != 'scan':
        return verify_json_error('Scan the ID first.', 409)
    data = verification_payload(v)
    if data is None:
        return verify_json_error('Session expired.', 401, restart=True)
    key = data.get('field')
    if key not in FIELD_KEYS:
        return verify_json_error('Invalid field.', 422)
    if rate_limited('field:' + v['verify_key'] + ':' + key, 5, 900):
        return verify_json_error('Use manual editing or another ID.', 429)
    rate_hit('field:' + v['verify_key'] + ':' + key)
    readings = data.get('readings')
    value = crop_fields({key: readings}, v['id_type']).get(key, '')
    if not value and isinstance(readings, list) and len(readings) == 1:
        # Single clean RapidOCR reading fallback
        from identity_ocr import clean_field_crop
        cand = clean_field_crop(key, readings[0], v['id_type'])
        if cand:
            value = cand
    if not value:
        return verify_json_error('Field readings did not agree. Edit the field directly beside the ID preview or try again.', 422)
    fields = verification_fields(v)
    fields[key] = value
    changes = {key: value}
    if key in NAME_KEYS:
        changes['full_name'] = scanned_full_name(fields)
    if key == 'dob':
        changes['age'] = age_from_dob(value)
    update_identity_record(v['id'], **changes)
    return jsonify(ok=True, field=key, fields=verification_fields(current_verification()))


@app.route('/verify/update-fields', methods=['POST'])
def verify_update_fields():
    v, data, error = verification_request(('scan',), 'Scan a valid ID before editing its fields.', check_failed=False)
    if error is not None:
        return error
    def _pick(key, limit=80):
        return identity_clean(data.get(key) if key in data else v[key], limit)
    last_name = _pick('last_name', 80).upper()
    given_name = _pick('given_name', 80).upper()
    full_name = scanned_full_name({'last_name': last_name, 'given_name': given_name}) or _pick('full_name', 80).upper()
    fields = {
        'last_name': last_name,
        'given_name': given_name,
        'full_name': full_name,
        'dob': parse_identity_date(_pick('dob', 30)),
        'address': _pick('address', 180),
        'id_number': _pick('id_number', 40).upper(),
        'expiry': parse_identity_date(_pick('expiry', 30)),
        'id_type': v['id_type'],
    }
    fields['id_number'] = normalize_identity_number(fields['id_number'], fields['id_type'])
    if not ID_TYPE_SCHEMAS.get(fields['id_type'], {}).get('expiry_required'):
        fields['expiry'] = ''
    missing = [label for key, label in (
        ('last_name', 'Last Name'), ('given_name', 'Given Name(s)'),
        ('dob', 'Date of Birth'), ('id_number', 'ID Number'))
        if not fields[key]]
    if ID_TYPE_SCHEMAS.get(fields['id_type'], {}).get('address_required', True) and not fields['address']:
        missing.append('Address')
    problems = identity_field_problems(fields, demo=bool(v['is_demo']))
    if missing or problems:
        issues = list(dict.fromkeys(missing + [problem for problem in problems if not (
            'ID Number' in missing and problem == 'ID number as printed on your document')]))
        return verify_json_error(
            'Complete or correct these details before continuing: ' + ', '.join(issues) + '.',
            422, stage='scan', missing=issues)
    update_identity_record(
        v['id'], last_name=fields['last_name'], given_name=fields['given_name'],
        full_name=fields['full_name'], dob=fields['dob'],
        address=fields['address'], id_number=fields['id_number'],
        expiry=fields['expiry'], age=age_from_dob(fields['dob']))
    return jsonify(ok=True, stage='scan', fields=fields,
                   message='ID details saved for review.')


@app.route('/verify/register', methods=['POST'])
def verify_register():
    v, data, error = verification_request(('scan', 'face'), 'Scan a valid ID before registering your face.', check_failed=True)
    if error is not None:
        return error

    saved_fields = {key: v[key] for key in ('full_name', 'dob', 'address', 'id_number', 'expiry', 'id_type')}
    address_needed = ID_TYPE_SCHEMAS.get(saved_fields['id_type'], {}).get('address_required', True)
    if ((not v['is_demo'] and not (v['last_name'] and v['given_name']))
            or (address_needed and not saved_fields['address'])
            or identity_field_problems(saved_fields, demo=bool(v['is_demo']))):
        return verify_json_error('Complete and correct your ID details first.', 422, stage='scan')

    descriptor = parse_descriptor(data.get('selfie_descriptor'))
    try:
        frames = int(data.get('frames', 0))
    except (TypeError, ValueError):
        frames = 0
    raw_poses = data.get('poses')
    poses = {str(p).strip().lower() for p in raw_poses} if isinstance(raw_poses, list) else set()
    missing = [key for key in VERIFY_POSE_KEYS if key not in poses]
    if descriptor is None or frames < len(VERIFY_POSE_KEYS) or missing:
        update_identity_record(v['id'], failure_reason='Face capture needs every required pose.')
        return verify_json_error('Complete every face position before continuing.',
                                 422, stage=v['stage'], attempts=int(v['face_attempts'] or 0),
                                 limit=VERIFY_MAX_ATTEMPTS)

    update_identity_record(v['id'], stage='face', status='Face Registered', failure_reason='',
                           selfie_descriptor=json.dumps(descriptor))
    return jsonify(ok=True, stage='face', frames=frames,
                   message='Face registered. Checking it against your ID…')


@app.route('/verify/match', methods=['POST'])
def verify_match():
    v = current_verification()
    if not v:
        return verify_json_error('Your verification session expired. Please refresh the page.', 401, restart=True)
    if v['status'] == 'Failed':
        return verify_json_error('This verification has reached its retry limit. Start a new verification.',
                                 429, stage=v['stage'], restart=True)
    if v['stage'] != 'face':
        return verify_json_error('Register your face before running the match.', 409, stage=v['stage'])
    data = verification_payload(v)
    if data is None:
        return verify_json_error('The verification token no longer matches this session.', 401, restart=True)

    distance = descriptor_distance(v['id_descriptor'], v['selfie_descriptor'])
    attempts = int(v['face_attempts'] or 0) + 1
    if distance is None or distance > VERIFY_FACE_THRESHOLD:
        failed = attempts >= VERIFY_MAX_ATTEMPTS
        update_identity_record(
            v['id'], face_attempts=attempts, match_score=round(distance, 4) if distance is not None else 0,
            status='Failed' if failed else v['status'],
            failure_reason='Face similarity below the required threshold.')
        return verify_json_error(
            'The face did not match the ID.', 422, stage='face',
            attempts=attempts, limit=VERIFY_MAX_ATTEMPTS, restart=failed)

    update_identity_record(v['id'], stage='personal', status='Face Matched', face_attempts=attempts,
                           match_score=round(distance, 4), failure_reason='')
    return jsonify(ok=True, stage='personal', fields=verification_fields(v),
                   message='Face matched. Review your personal information.')


@app.route('/verify/finalize', methods=['POST'])
def verify_finalize():
    v = current_verification()
    if not v:
        return verify_json_error('Your verification session expired. Please refresh the page.', 401, restart=True)
    if v['stage'] != 'personal':
        return verify_json_error('Complete the earlier verification steps first.', 409, stage=v['stage'])
    data = verification_payload(v)
    if data is None:
        return verify_json_error('The verification token no longer matches this session.', 401, restart=True)
    if not bool(data.get('consent')):
        return verify_json_error('Please give consent before final verification.', 422, stage='personal')

    fields = {
        'full_name': identity_clean(data.get('full_name') or v['full_name'], 80).upper(),
        'dob': parse_identity_date(data.get('dob') or v['dob']),
        'address': identity_clean(data.get('address') or v['address'], 180),
        'id_number': identity_clean(data.get('id_number') or v['id_number'], 40).upper(),
        'expiry': parse_identity_date(data.get('expiry') or v['expiry']),
        'id_type': v['id_type'],
    }
    fields['id_number'] = normalize_identity_number(fields['id_number'], fields['id_type'])
    required_fields = [('full_name', 'Full Name'), ('dob', 'Date of Birth'), ('id_number', 'ID Number')]
    if ID_TYPE_SCHEMAS.get(fields['id_type'], {}).get('address_required', True):
        required_fields.append(('address', 'Current address'))
    missing = [label for key, label in required_fields if not fields[key]]
    missing += [problem for problem in identity_field_problems(fields, demo=bool(v['is_demo']))
                if not ('ID Number' in missing and problem == 'ID number as printed on your document')]
    if missing:
        return verify_json_error('Please correct the personal information before final verification: '
                                 + ', '.join(missing), 422, stage='personal', missing=missing)

    age = age_from_dob(fields['dob'])
    stamp = now()
    update_identity_record(v['id'], stage='verified', status='Verified', consent=1, age=age,
                           verified_at=stamp, guest_id=session.get('guest_id'), **fields)
    # Audit/notification details stay PII-free; extracted identity fields are
    # only in the verification record and are purged after booking confirmation.
    identity_audit('Identity verified', f"Record #{v['id']} ({v['verify_key'][:8]})", v['id'])
    identity_notify('Identity verification completed',
                    f"ID + face verification completed (record #{v['id']}).", v['id'])

    nxt = str(data.get('next') or '')
    if not (nxt.startswith('/') and not nxt.startswith('//') and '\\' not in nxt):
        nxt = url_for('book')
    return jsonify(ok=True, stage='verified', verify_id=v['id'], next_url=nxt,
                   id_type=fields['id_type'], verified_at=stamp,
                   message='Verification complete. Your personal information is ready for booking.')


def invalidate_identity_verification(v, reason):
    if not v or v['guest_id']:
        return
    update_identity_record(
        v['id'], status='Reset', stage='upload', consent=0, full_name='', last_name='', given_name='',
        dob='', address='', id_number='', expiry='', id_type='', age=0, id_descriptor='',
        selfie_descriptor='', match_score=0, verified_at='', failure_reason=reason)


@app.route('/verify/reset', methods=['POST'])
def verify_reset():
    session.pop('manual_id_mode', None)
    v = current_verification()
    if not v:
        v = start_identity_verification()
        return jsonify(ok=True, stage='upload', verify_key=v['verify_key'])
    invalidate_identity_verification(v, 'Guest restarted verification')
    fresh = start_identity_verification(demo=bool(v['is_demo']))
    return jsonify(ok=True, stage='upload', verify_key=fresh['verify_key'])


@app.route('/verify/manual', methods=['POST'])
def verify_manual():
    v = current_verification()
    if not v or v['stage'] == 'verified' or verification_payload(v) is None:
        return verify_json_error('No active verification session.', 409)
    session['manual_id_mode'] = True
    return jsonify(ok=True)


def manual_image(field, required=False):
    upload = request.files.get(field)
    if not upload or not upload.filename:
        if required:
            raise ValueError('Upload the front of your ID.')
        return None
    from PIL import Image, ImageOps
    raw = upload.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise ValueError('Each ID image must be under 5 MB.')
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ('JPEG', 'PNG', 'WEBP') or im.width * im.height > 20000000:
                raise ValueError('Unsupported ID image.')
            im = ImageOps.exif_transpose(im).convert('RGB')
            im.thumbnail((2400, 2400))
            out = io.BytesIO()
            im.save(out, format='JPEG', quality=92)
            return out.getvalue()
    except Exception as exc:
        raise ValueError('Upload a readable JPEG, PNG or WebP image.') from exc


@app.route('/book/back')
def leave_booking():
    session.pop('manual_id_mode', None)
    v = current_verification()
    invalidate_identity_verification(v, 'Guest left the booking flow')
    for key in ('verify_id', 'verify_key', 'verify_stage', 'manual_id_mode'):
        session.pop(key, None)
    return redirect(url_for('guest_accommodations'))


def render_book(errors=None, form_data=None, status=200):
    conn = db()
    accs = active_accommodations(conn)
    verify = booking_verification()
    prefill = {}
    if verify:
        prefill = {
            'name': verify['full_name'] or '', 'dob': verify['dob'] or '',
            'address': verify['address'] or '', 'id_number': verify['id_number'] or '',
            'id_expiry': verify['expiry'] or '', 'id_type': verify['id_type'] or '',
            'verification_key': verify['verify_key'],
        }
    data = form_data if form_data is not None else {**prefill, **dict(request.args)}
    ctx = {
        'accommodations': accs, 'errors': errors or {}, 'f': data, 'verify': verify,
        'group_sizes': [10, 15, 20, 30, 50], 'max_guests': MAX_GUESTS, 'show_idv': False,
    }
    ctx['manual_id'] = bool(not verify and session.get('manual_id_mode') and current_verification())
    ctx['manual_types'] = ID_TYPES
    if not verify and not ctx['manual_id']:
        ctx['show_idv'] = True
        ctx.update(identity_view_context(
            booking_target_url(request.args), modal=True, auto_open=True,
            form_selector='#bookingForm', demo=demo_identity_allowed()))
    return render_template('guest_book.html', **ctx), status


@app.route('/book', methods=['GET', 'POST'])
def book():
    verify = booking_verification()
    if request.method == 'GET':
        return render_book()
    manual = bool(not verify and session.get('manual_id_mode') and current_verification())
    if not verify and not manual:
        message = 'Identity verification is required before sending a booking request.'
        flash(message, 'info')
        return render_book({'_form': message}, request.form.to_dict(), 403)
    form = request.form.to_dict()
    if manual:
        verify = current_verification()
        parts = {k: identity_clean(form.get(k), 80) for k in ('last_name', 'given_name')}
        form['name'] = ' '.join(parts[k] for k in ('given_name', 'last_name') if parts[k])
        errors, d, acc = validate_booking(form)
        if not parts['last_name'] or not parts['given_name']:
            errors['name'] = 'Last name and given name are required.'
        if form.get('id_type') not in ID_TYPES or not form.get('manual_consent'):
            errors['_form'] = 'Select an ID type and consent to manual review.'
        try:
            manual_image('manual_front', True)
            manual_image('manual_back')
        except ValueError as exc:
            errors['_form'] = str(exc)
    else:
        if not form.get('verification_key'):
            form['verification_key'] = verify['verify_key']
        if form['verification_key'] != verify['verify_key']:
            message = 'Your verification session changed. Please complete the identity check again.'
            flash(message, 'danger')
            return render_book({'_form': message}, form, 403)
        form.update({
            'name': verify['full_name'], 'dob': verify['dob'], 'address': verify['address'],
            'id_number': verify['id_number'], 'id_expiry': verify['expiry'],
            'id_type': verify['id_type'],
        })
        errors, d, acc = validate_booking(form)
    conn = db()
    if not errors:
        end = stay_end(d['checkin'], d['checkout'])
        if find_resort_conflicts(conn, d['checkin'], end, BLOCKING):
            errors['checkin'] = 'These dates are already booked. Please choose other dates — the resort takes one group at a time.'
    if errors:
        return render_book(errors, form, 422)
    try:
        with tx() as c:
            # re-check inside the write lock so two guests cannot take the same dates
            if find_resort_conflicts(c, d['checkin'], stay_end(d['checkin'], d['checkout']), BLOCKING):
                errors['checkin'] = 'Sorry, those dates were just booked. Please choose other dates.'
                raise ValueError('conflict')
            g_row = c.execute('SELECT id FROM guests WHERE email=? AND phone=?', (d['email'], d['phone'])).fetchone()
            identity = (
                d['dob'], d['address'], d['id_number'], d['id_expiry'] or verify['expiry'],
                d['id_type'] or verify['id_type'], verify['verified_at'] or now(), verify['id'],
            )
            if g_row:
                gid = g_row['id']
                c.execute(
                    'UPDATE guests SET name=?,facebook=?,dob=?,address=?,id_number=?,id_type=?,id_expiry=?,'
                    'identity_verified_at=?,identity_verification_id=? WHERE id=?',
                    (d['name'], d['facebook'], *identity, gid))
                dup = c.execute("""SELECT reference FROM reservations WHERE COALESCE(deleted,0)=0 AND guest_id=? AND accommodation_id=? AND checkin=? AND checkout=?
                    AND status IN ('Pending','Confirmed','Checked-in')""", (gid, acc['id'], d['checkin'], d['checkout'])).fetchone()
                if dup:
                    errors['checkin'] = f"You already have an active request for these dates ({dup['reference']}). Use Track Booking to view it."
                    raise ValueError('duplicate')
            else:
                gid = c.execute(
                    'INSERT INTO guests(name,email,phone,facebook,created_at,dob,address,id_number,id_type,id_expiry,'
                    'identity_verified_at,identity_verification_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (d['name'], d['email'], d['phone'], d['facebook'], now(), *identity)).lastrowid
            if manual:
                c.execute('UPDATE identity_verifications SET guest_id=?, status=?, id_type=?, full_name=?, dob=?, address=?, id_number=?, expiry=? WHERE id=? AND verify_key=?',
                          (gid, 'Manual Review', d['id_type'], d['name'], d['dob'], d['address'], d['id_number'], d['id_expiry'], verify['id'], verify['verify_key']))
            else:
                c.execute('UPDATE identity_verifications SET guest_id=? WHERE id=? AND verify_key=?',
                          (gid, verify['id'], verify['verify_key']))
            ref = new_reference(c)
            rid = c.execute(
                """INSERT INTO reservations(reference,guest_id,accommodation_id,checkin,checkout,checkin_time,checkout_time,extension_hours,extension_amount,booking_type,guests_count,amount,status,payment_status,message,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'Pending','Unpaid',?,?,?)""",
                (ref, gid, acc['id'], d['checkin'], d['checkout'], d['checkin_time'], d['checkout_time'], d['extension_hours'], d['extension_amount'], d['booking_type'], d['guests'], d['amount'], d['message'], now(), now())).lastrowid
            for u in c.execute('SELECT * FROM users WHERE active=1').fetchall():
                if u['role'] == 'Owner' or u['can_bookings']:
                    c.execute('INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
                              (u['id'], 'Bookings', 'New booking request', f"{d['name']} requested {acc['name']} ({ref}) for {pdate(d['checkin'])}.", 'reservation', rid, now()))
    except ValueError:
        return render_book(errors, form, 409)
    except DB_ERROR:
        app.logger.exception('Booking could not be saved')
        errors['_form'] = 'We could not save your booking because of a system problem. Nothing was submitted; please try again in a moment or contact the resort.'
        return render_book(errors, form, 500)
    try:
        send_booking_emails(ref)
    except Exception:
        app.logger.exception('Booking emails failed for %s', ref)
    refs = session.get('guest_refs', [])
    session['guest_refs'] = (refs + [ref])[-10:]
    session['guest_id'] = gid
    for key in ('verify_id', 'verify_key', 'verify_stage', 'manual_id_mode'):
        session.pop(key, None)
    return redirect(url_for('booking_confirmation', ref=ref, new=1))


def booking_view(ref):
    ref = normalize_reference(ref)
    return db().execute(
        """SELECT r.*,g.name guest_name,g.email,g.phone,g.facebook,a.name accommodation,a.kind,a.price,a.price_unit,a.capacity
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id
        WHERE r.reference=? AND COALESCE(r.deleted,0)=0""", (ref,)).fetchone()


@app.route('/booking/<ref>')
def booking_confirmation(ref):
    ref = normalize_reference(ref)
    if ref not in session.get('guest_refs', []) and (ref.lower() not in [x.lower() for x in session.get('guest_refs', [])]):
        flash('For your privacy, please enter your booking reference and contact details to view a booking.', 'info')
        return redirect(url_for('track', ref=ref))
    r = booking_view(ref)
    if not r:
        abort(404)
    paid = db().execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE reservation_id=? AND status='Verified'", (r['id'],)).fetchone()['n']
    pending_conflict = r['status'] == 'Pending' and bool(find_resort_conflicts(
        db(), r['checkin'], stay_end(r['checkin'], r['checkout']), ('Pending',), r['id']))
    return render_template('guest_confirmation.html', r=r, paid=paid, balance=max(0, r['amount'] - paid),
                           just_booked=request.args.get('new') == '1', pending_conflict=pending_conflict)


@app.route('/track', methods=['GET', 'POST'])
def track():
    ref = normalize_reference(request.values.get('ref') or '')
    if request.method == 'POST':
        contact = request.form.get('contact', '').strip()
        key = 'track:' + (request.remote_addr or '')
        if rate_limited(key, 8, 600):
            flash('Too many attempts. Please wait a few minutes and try again.', 'danger')
            return render_template('guest_track.html', ref=ref), 429
        r = booking_view(ref) if ref else None
        ok = bool(r) and (contact.lower() == (r['email'] or '').lower() or (norm_phone(contact) and norm_phone(contact) == r['phone']))
        if ok:
            session['guest_refs'] = (session.get('guest_refs', []) + [ref])[-10:]
            session['guest_id'] = r['guest_id']
            return redirect(url_for('booking_confirmation', ref=ref))
        rate_hit(key)
        flash('We could not find a booking matching that reference and contact detail. Please check both and try again.', 'danger')
    return render_template('guest_track.html', ref=ref)


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user():
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        key = 'login:' + (request.remote_addr or '')
        user_key = 'login-user:' + email
        if rate_limited(key, 8, 600) or rate_limited(user_key, 10, 900):
            enhance.log_login('Login failed', email=email)
            flash('Too many failed attempts. Please wait a few minutes and try again.', 'danger')
            return render_template('login.html'), 429
        u = db().execute('SELECT * FROM users WHERE email=? AND active=1', (email,)).fetchone()
        if u and check_password_hash(u['password_hash'], request.form.get('password', '')):
            session.clear()
            session.permanent = request.form.get('remember_me') == '1'
            session['user_id'] = u['id']
            session['fp'] = password_fingerprint(u)
            g.pop('current_user', None)
            db().execute('UPDATE users SET last_login=? WHERE id=?', (now(), u['id']))
            log('Login')
            enhance.log_login('Login success', u)
            _ATTEMPTS.pop(user_key, None)
            return redirect(safe_next(url_for('dashboard')))
        rate_hit(key)
        rate_hit(user_key)
        enhance.log_login('Login failed', email=email)
        flash('Invalid email or password, or the account is inactive.', 'danger')
    return render_template('login.html')


# --------------------------------------------------------------------------
# Self-service password reset: a six digit code is emailed to the account, then
# the same "new password / confirm" step used by Account Settings finishes it.
# --------------------------------------------------------------------------
def password_fingerprint(user):
    """Invalidate an open reset as soon as the stored password changes."""
    return hashlib.sha256((user['password_hash'] or '').encode('utf-8')).hexdigest()[:16]


def reset_audit(action, user, details=''):
    """Write a reset audit entry even though the visitor is not logged in."""
    db().execute(
        'INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) VALUES(?,?,?,?,?,?)',
        (user['id'] if user else None, action, 'user', user['id'] if user else 0, details, now()))


def reset_code_hash(user_id, code, salt=''):
    return hashlib.sha256(f'{user_id}:{code}:{salt}:{app.secret_key}'.encode('utf-8')).hexdigest()


def reset_expiry(minutes):
    return (datetime.now(APP_TZ) + timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S')


def issue_reset_code(conn, user, channel='email'):
    """Create a fresh six digit hashed OTP; return (stored row id, plaintext once)."""
    code = f'{secrets.randbelow(10 ** 6):06d}'
    salt = secrets.token_hex(16)
    sent = now()
    conn.execute('DELETE FROM password_reset_codes WHERE user_id=?', (user['id'],))
    cur = conn.execute(
        'INSERT INTO password_reset_codes(user_id,code_hash,salt,channel,expires_at,attempts,created_at,last_sent_at) '
        'VALUES(?,?,?,?,?,0,?,?)',
        (user['id'], reset_code_hash(user['id'], code, salt), salt, channel,
         reset_expiry(RESET_CODE_MINUTES), sent, sent))
    return cur.lastrowid, code


def reset_delivery_address(user):
    """(address, account without a mailbox) for the code email.

    A staff account may only have a local address such as owner@lazaro.local;
    those cannot receive mail, so the code goes to the resort inbox instead and
    the email says which account it belongs to.
    """
    own = deliverable_email(user['email'])
    if own:
        return own, ''
    for addr in resort_inbox():
        return addr, user['email']
    return '', ''


def find_reset_user(conn, contact):
    """Find active account by primary email, backup email, or E.164 phone."""
    contact = (contact or '').strip()
    if not contact:
        return None
    u = conn.execute('SELECT * FROM users WHERE lower(email)=lower(?) AND active=1', (contact,)).fetchone()
    if u:
        return u
    u = conn.execute("SELECT * FROM users WHERE lower(COALESCE(backup_email,''))=lower(?) AND active=1", (contact,)).fetchone()
    if u:
        return u
    e164 = norm_e164(contact)
    if not e164:
        return None
    for row in conn.execute("SELECT * FROM users WHERE active=1 AND COALESCE(phone,'')<>''").fetchall():
        if norm_e164(row['phone'] or '') == e164:
            return row
    return None


def code_reset_user(conn, contact, code):
    """Return (user, error) for an emailed reset code."""
    u = find_reset_user(conn, contact)
    if not u:
        return None, 'invalid'
    row = conn.execute(
        'SELECT * FROM password_reset_codes WHERE user_id=? ORDER BY id DESC LIMIT 1',
        (u['id'],)).fetchone()
    if not row or (row['expires_at'] or '') <= now():
        return None, 'expired'
    if (row['attempts'] or 0) >= RESET_CODE_ATTEMPTS:
        return None, 'locked'
    if not secrets.compare_digest(row['code_hash'], reset_code_hash(u['id'], code, row['salt'] or '')):
        conn.execute('UPDATE password_reset_codes SET attempts=attempts+1 WHERE id=?', (row['id'],))
        return None, 'invalid'
    return u, ''


def reset_session_user():
    """The account that verified a code, while the new password form is open."""
    proof = session.get('pwd_reset') or {}
    if not isinstance(proof, dict):
        return None
    if (proof.get('until') or '') <= now():
        session.pop('pwd_reset', None)
        return None
    u = db().execute('SELECT * FROM users WHERE id=? AND active=1', (proof.get('uid'),)).fetchone()
    if not u or not secrets.compare_digest(password_fingerprint(u), str(proof.get('fp', ''))):
        session.pop('pwd_reset', None)
        return None
    return u


def reset_password_strength_error(password):
    """Strong password for the self-service reset: length plus mixed classes."""
    if len(password) < 8:
        return 'The new password must be at least 8 characters.'
    if len(password) < 12:
        return 'Choose a stronger password: at least 12 characters.'
    if not re.search(r'[a-z]', password):
        return 'Include a lowercase letter.'
    if not re.search(r'[A-Z]', password):
        return 'Include an uppercase letter.'
    if not re.search(r'\d', password):
        return 'Include a number.'
    if not re.search(r'[^A-Za-z0-9\s]', password):
        return 'Include a symbol.'
    if re.search(r'\s', password):
        return 'Do not use spaces.'
    return ''


def mask_contact(value, kind):
    value = (value or '').strip()
    if kind == 'phone':
        e = norm_e164(value) or value
        digits = re.sub(r'[-.\s]', '', e)
        return (digits[:3] + '•• ••• ••' + digits[-2:]) if len(digits) >= 5 else 'Registered phone'
    if '@' in value:
        local, _, domain = value.partition('@')
        return (local[:1] + '•••@' + domain) if local else '•••@' + domain
    return 'Registered contact'


def render_reset(step, email, status=200, via='email', timer_started=None, phone_confirmed=None):
    if timer_started is None:
        timer_started = bool(session.get('reset_code_sent'))
    if phone_confirmed is None:
        phone_confirmed = bool(session.get('reset_phone_confirmed'))
    kind = 'phone' if via == 'phone' else 'email'
    return render_template('reset_password.html', step=step, email=email or '',
                           minutes=RESET_CODE_MINUTES, via=via,
                           timer_started=timer_started, phone_confirmed=phone_confirmed,
                           resend_seconds=RESET_RESEND_SECONDS,
                           masked_contact=mask_contact(email, kind)), status


@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if current_user():
        return redirect(url_for('dashboard'))
    nxt = safe_next('')
    neutral = 'If an account matches, we sent a 6-digit code. Use the recovery link you requested.'
    if request.method == 'POST':
        contact = (request.form.get('contact') or request.form.get('email') or '').strip()
        via = request.form.get('via', 'email').strip().lower() or 'email'
        if via == 'backup_email': via = 'backup'
        if via not in ('email', 'phone', 'backup'): via = 'email'
        ip_key = 'forgot:' + (request.remote_addr or '')
        if rate_limited(ip_key, 5, 600):
            flash('Too many reset requests. Please wait a few minutes and try again.', 'danger')
            return render_template('forgot_password.html', next=nxt, minutes=RESET_CODE_MINUTES), 429
        conn = db()
        u = find_reset_user(conn, contact)
        acct_key = 'reset-cooldown:' + str(u['id'] if u else contact).lower()
        is_sms = via == 'phone' or bool(u and u['phone'] and norm_e164(contact) and norm_e164(u['phone']) == norm_e164(contact))
        sms_acct_key = 'sms-otp:acct:' + str(u['id'] if u else contact).lower()
        sms_ip_key = 'sms-otp:ip:' + (request.remote_addr or '')
        blocked = rate_limited(acct_key, 1, RESET_RESEND_SECONDS)
        if is_sms:
            blocked = blocked or rate_limited(sms_acct_key, RESET_SMS_HOURLY_LIMIT, 3600) or rate_limited(sms_ip_key, RESET_SMS_HOURLY_LIMIT, 3600)
        if not blocked and u:
            channel = 'sms' if is_sms else 'email'
            row_id, code = issue_reset_code(conn, u, channel)
            if is_sms:
                rate_hit(sms_acct_key); rate_hit(sms_ip_key)
            rate_hit(acct_key); rate_hit(ip_key)
            site = resort_row(); site_name = (site['name'] if site else '') or 'Lazaro Private Resort'
            message = 'Your %s password reset code is %s. It expires in %s minutes. For security verification only.' % (site_name, code, RESET_CODE_MINUTES) + ' Account: ' + u['email']
            delivered = False
            if via == 'phone':
                dest = norm_e164(u['phone'] or '')
                if dest:
                    delivered = send_sms(dest, message)
                    session['reset_contact'] = u['phone']; session['reset_channel'] = 'sms'; session['reset_phone'] = dest
            else:
                to = deliverable_email(u['backup_email'] if 'backup_email' in u.keys() else '') if via == 'backup' else (deliverable_email(u['email']) or reset_delivery_address(u)[0])
                if to:
                    delivered = send_email(to, 'Your password reset code', message + ' If you did not request this, ignore this message.')
                session['reset_channel'] = 'email'; session['reset_contact'] = contact
            reset_audit('Password reset requested', u, 'Recovery channel ' + via + ('; delivered' if delivered else '; not delivered'))
            session['reset_email'] = u['email']; session['reset_code_sent'] = True; session['reset_via'] = via
        flash(neutral, 'success')
        return redirect(url_for('reset_password', via=via))
    return render_template('forgot_password.html', next=nxt, minutes=RESET_CODE_MINUTES)


@app.route('/reset-password', methods=['GET', 'POST'])
def reset_password():
    if current_user():
        return redirect(url_for('dashboard'))
    conn = db()
    verified = reset_session_user()
    via = (request.form.get('via') or request.args.get('via') or 'email').strip().lower()
    if via == 'backup_email': via = 'backup'
    if via not in ('email', 'phone', 'backup'):
        via = 'email'
    email = (request.form.get('email') or '').strip()
    if not email and via != 'phone':
        email = (session.get('reset_email') or '').strip().lower()
    if request.method == 'POST':
        key = 'reset:' + (request.remote_addr or '')
        if rate_limited(key, 10, 600):
            flash('Too many reset attempts. Please wait a few minutes and try again.', 'danger')
            return render_reset('password' if verified else 'code', email, 429, via=via)
        if request.form.get('action') == 'password':
            if not verified:
                flash('Verify the emailed code again before choosing a new password.', 'danger')
                return render_reset('code', email, via=via)
            new = request.form.get('new_password', '')
            confirm = request.form.get('confirm_password', '')
            strength_error = reset_password_strength_error(new)
            if strength_error:
                flash(strength_error, 'danger')
            elif new != confirm:
                flash('failed: The new password and confirmation do not match.', 'danger')
            else:
                changed = conn.execute(
                    'UPDATE users SET password_hash=? WHERE id=? AND password_hash=?',
                    (generate_password_hash(new), verified['id'], verified['password_hash']))
                if not changed.rowcount:
                    session.pop('pwd_reset', None)
                    flash('This reset was already used. Request a new code.', 'danger')
                    rate_hit(key)
                    return redirect(url_for('forgot_password'))
                conn.execute('DELETE FROM password_reset_codes WHERE user_id=?', (verified['id'],))
                _ATTEMPTS.pop('reset-cooldown:' + str(verified['id']).lower(), None)
                reset_audit('Password reset via email code', verified)
                enhance.log_login('Password reset via email code', verified)
                session.clear()
                rate_hit(key)
                flash('Password reset successfully. Please log in with your new password.', 'success')
                return redirect(url_for('login', next=safe_next('')))
            rate_hit(key)
            return render_reset('password', verified['email'])
        # step one: check the emailed code
        code = (request.form.get('code') or '').strip()
        found, error = code_reset_user(conn, email, code)
        rate_hit(key)
        if found:
            conn.execute('DELETE FROM password_reset_codes WHERE user_id=?', (found['id'],))
            session['pwd_reset'] = {'uid': found['id'], 'fp': password_fingerprint(found),
                                    'until': reset_expiry(RESET_VERIFIED_MINUTES)}
            session['reset_email'] = found['email']
            session.pop('reset_code_sent', None)
            reset_audit('Password reset code verified', found)
            flash('Code verified. Choose a new password.', 'success')
            return render_reset('password', found['email'])
        if error == 'expired':
            flash('That code has expired. Request a new one.', 'danger')
        elif error == 'locked':
            flash('Too many wrong codes for this reset. Request a new code.', 'danger')
        else:
            flash('That code is not correct. Check it and try again.', 'danger')
        return render_reset('code', email, via=via)
    return render_reset('password' if verified else 'code', verified['email'] if verified else email,
                        via=via)


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password_link(token):
    """Old emailed links are retired: a code is used now."""
    flash('Password reset links are no longer used. Request a 6-digit code instead.', 'danger')
    return redirect(url_for('forgot_password'))


@app.route('/logout', methods=['POST'])
def logout():
    if session.get('user_id'):
        log('Logout')
        enhance.log_login('Logout')
    session.clear()
    flash('You have been logged out.', 'success')
    return redirect(url_for('index'))


# --------------------------------------------------------------------------
# Calendar & Bookings (main dashboard)
# --------------------------------------------------------------------------
def conflict_map(conn, rows):
    out = {}
    for r in rows:
        if r['status'] == 'Pending':
            c = find_resort_conflicts(conn, r['checkin'], r['stay_end'], BLOCKING + ('Pending',), r['id'])
            if c:
                out[r['id']] = [x['reference'] for x in c]
    return out


def reservation_rows(conn, a):
    """Filtered reservation list shared by the Reservations page (search, status, accommodation, dates)."""
    acc_id = a.get('acc', type=int)
    q, status = a.get('q', '').strip(), a.get('status', '')
    dfrom, dto = a.get('from', ''), a.get('to', '')
    where, params = ['COALESCE(r.deleted,0)=0'], []
    if q:
        cols = ['g.name LIKE ?', 'r.reference LIKE ?'] + (['g.phone LIKE ?', 'g.email LIKE ?'] if can('guests') else [])
        where.append('(' + ' OR '.join(cols) + ')')
        params += [f'%{q}%'] * len(cols)
    if status in STATUSES:
        where.append('r.status=?')
        params.append(status)
    if acc_id:
        where.append('r.accommodation_id=?')
        params.append(acc_id)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
        where.append('r.checkin>=?')
        params.append(dfrom)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
        where.append('r.checkin<=?')
        params.append(dto)
    base = f"FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id WHERE {' AND '.join(where)}"
    total = conn.execute('SELECT COUNT(*) ' + base, params).fetchone()[0]
    show_all = a.get('show') == 'all'
    limit = '' if show_all else f' LIMIT {RESERVATION_PREVIEW_LIMIT}'
    rows = conn.execute(
        f"SELECT r.*,{STAY_END_SQL} stay_end,g.name guest_name,g.email,g.phone,g.facebook,a.name accommodation {base} ORDER BY (r.status='Pending') DESC, r.checkin DESC, r.id DESC{limit}",
        params).fetchall()
    return rows, total, {'q': q, 'status': status, 'acc': acc_id or '', 'from': dfrom, 'to': dto,
                         'show_all': show_all}


@app.route('/dashboard')
@login_required
def dashboard():
    conn = db()
    a = request.args
    acc_id = a.get('acc', type=int)
    cal = build_calendar(a.get('month'), acc_id, staff=True)
    hour = datetime.now().hour
    kpi = {'greeting': 'Good morning' if hour < 12 else ('Good afternoon' if hour < 18 else 'Good evening')}
    day_data = {d['date']: d['items'] for w in cal['weeks'] for d in w if d['items']}
    return render_template('dashboard.html', kpi=kpi, calendar_data=cal, day_data=day_data,
                           accs=conn.execute('SELECT id,name FROM accommodations ORDER BY name').fetchall(),
                           f={'acc': acc_id or '', 'month': cal['month_value']})


@app.route('/reservations')
@login_required
def reservations():
    conn = db()
    rows, total, f = reservation_rows(conn, request.args)
    kept = {k: f[k] for k in ('q', 'status', 'acc', 'from', 'to') if f[k]}
    return render_template('reservations.html', rows=rows, total=total, f=f, conflicts=conflict_map(conn, rows),
                           accs=conn.execute('SELECT id,name FROM accommodations ORDER BY name').fetchall(),
                           statuses=STATUSES, preview_limit=RESERVATION_PREVIEW_LIMIT,
                           show_all_url=url_for('reservations', **kept, show='all'),
                           show_less_url=url_for('reservations', **kept))


def get_reservation(rid):
    return db().execute(
        f"""SELECT r.*,{STAY_END_SQL} stay_end,g.name guest_name,g.email,g.phone,g.facebook,a.name accommodation,a.capacity,a.status accommodation_status
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id
        WHERE r.id=? AND COALESCE(r.deleted,0)=0""", (rid,)).fetchone()


@app.route('/reservation/<int:rid>')
@login_required
def reservation_detail(rid):
    conn = db()
    r = get_reservation(rid)
    if not r:
        abort(404)
    payments_ = conn.execute('SELECT p.*,u.name verifier FROM payments p LEFT JOIN users u ON u.id=p.verified_by WHERE p.reservation_id=? ORDER BY p.payment_date DESC,p.id DESC', (rid,)).fetchall()
    paid = sum(p['amount'] for p in payments_ if p['status'] == 'Verified')
    payment_methods = []
    for p in payments_:
        if p['method'] and p['method'] not in payment_methods:
            payment_methods.append(p['method'])
    conflicts = find_resort_conflicts(conn, r['checkin'], r['stay_end'], BLOCKING + ('Pending',), rid) if r['status'] == 'Pending' else []
    return render_template('reservation_detail.html', r=r, payments=payments_, paid=paid, balance=max(0, r['amount'] - paid),
                           payment_type=', '.join(payment_methods), conflicts=conflicts)


TRANSITIONS = {  # action -> (allowed current statuses, new status)
    'confirm': (('Pending',), 'Confirmed'),
    'decline': (('Pending',), 'Declined'),
    'cancel': (('Pending', 'Confirmed'), 'Cancelled'),
    'checkin': (('Confirmed',), 'Checked-in'),
    'checkout': (('Checked-in',), 'Checked-out'),
}


@app.route('/reservation/<int:rid>/<action>', methods=['POST'])
@login_required
@perm_required('bookings')
def reservation_action(rid, action):
    if action not in TRANSITIONS:
        abort(404)
    back = safe_next(url_for('reservation_detail', rid=rid))
    allowed, new_status = TRANSITIONS[action]
    reason = request.form.get('reason', '').strip()[:300]
    with tx() as c:
        r = c.execute(f"SELECT r.*,{STAY_END_SQL} stay_end,a.status acc_status,a.capacity,a.name acc_name,g.name guest_name FROM reservations r JOIN accommodations a ON a.id=r.accommodation_id JOIN guests g ON g.id=r.guest_id WHERE r.id=?", (rid,)).fetchone()
        if not r:
            abort(404)
        if r['status'] not in allowed:
            flash(f"This action is not valid for a {r['status']} reservation.", 'warning')
            return redirect(back)
        if action == 'confirm':
            if r['acc_status'] != 'Available':
                flash(f"Cannot confirm: {r['acc_name']} is currently {r['acc_status'].lower()}.", 'danger')
                return redirect(back)
            if not rooms.is_unlimited(r['capacity']) and r['guests_count'] > r['capacity']:
                flash('Cannot confirm: guest count exceeds the accommodation capacity.', 'danger')
                return redirect(back)
            clash = find_resort_conflicts(c, r['checkin'], r['stay_end'], BLOCKING, rid)
            if clash:
                flash(f"Cannot confirm: dates overlap confirmed booking {clash[0]['reference']}. Decline or reschedule this request.", 'danger')
                return redirect(back)
        if action == 'checkin' and r['checkin'] > today().isoformat():
            flash(f"Note: check-in recorded early (scheduled {pdate(r['checkin'])}).", 'info')
        stamp = now()
        sets, args = 'status=?,updated_at=?', [new_status, stamp]
        if action == 'checkin':
            sets += ',actual_checkin_at=?,timer_end_at=?,one_hour_warned=0'
            args += [stamp, compute_timer_end(stamp, r['extension_hours'] or 0)]
        elif action == 'checkout':
            sets += ',actual_checkout_at=?'
            args.append(stamp)
        if action in ('decline', 'cancel'):
            sets += ',decline_reason=?'
            args.append(reason)
        if new_status == 'Cancelled':
            sets += ',payment_status=?'
            args.append('Unpaid')
        c.execute(f'UPDATE reservations SET {sets} WHERE id=?', [*args, rid])
        if new_status in ('Confirmed', 'Checked-out'):
            purge_identity_for_guest(c, r['guest_id'])
        enhance.on_status_change(c, rid, r['status'], new_status, reason)
        notify('Bookings', f'Reservation {new_status.lower()}', f"{r['guest_name']} - {r['reference']} is now {new_status}.", 'reservation', rid, 'bookings')
    enhance.notify_status_email(rid, new_status)
    flash(f"Reservation {r['reference']} is now {new_status}.", 'success')
    return redirect(back)


def _parse_input_timestamp(raw):
    s = (raw or '').strip()
    if not s:
        return ''
    s = s.replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return datetime.strptime(s[:len(fmt) + 2], fmt).strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            continue
    return ''


@app.route('/reservation/<int:rid>/status', methods=['POST'])
@login_required
@perm_required('bookings')
def reservation_status_set(rid):
    """Interactive status dropdown handler on Reservations table."""
    back = safe_next(url_for('reservations'))
    new_status = (request.form.get('status') or '').strip()
    reason = (request.form.get('reason') or '').strip()[:300]
    if new_status not in STATUSES:
        flash('Invalid reservation status.', 'danger')
        return redirect(back)
    changed = False
    with tx() as c:
        r = c.execute(
            f"SELECT r.*,{STAY_END_SQL} stay_end,a.status acc_status,a.capacity,a.name acc_name,g.name guest_name "
            "FROM reservations r JOIN accommodations a ON a.id=r.accommodation_id JOIN guests g ON g.id=r.guest_id "
            "WHERE r.id=? AND COALESCE(r.deleted,0)=0", (rid,)).fetchone()
        if not r:
            abort(404)
        if r['status'] == new_status:
            return redirect(back)
        if new_status in ('Confirmed', 'Checked-in'):
            if r['acc_status'] != 'Available':
                flash(f"Cannot set {status_label(new_status)}: {r['acc_name']} is currently {r['acc_status'].lower()}.", 'danger')
                return redirect(back)
            if not rooms.is_unlimited(r['capacity']) and r['guests_count'] > r['capacity']:
                flash('Cannot confirm: guest count exceeds accommodation capacity.', 'danger')
                return redirect(back)
            clash = find_resort_conflicts(c, r['checkin'], r['stay_end'], BLOCKING, rid)
            if clash:
                flash(f"Cannot set {status_label(new_status)}: dates overlap {clash[0]['reference']}.", 'danger')
                return redirect(back)
        stamp = now()
        sets, args = 'status=?,updated_at=?', [new_status, stamp]
        if new_status == 'Checked-in' and not r['actual_checkin_at']:
            sets += ',actual_checkin_at=?,timer_end_at=?,one_hour_warned=0'
            args += [stamp, compute_timer_end(stamp, r['extension_hours'] or 0)]
        elif new_status == 'Checked-out' and not r['actual_checkout_at']:
            sets += ',actual_checkout_at=?'
            args.append(stamp)
        if new_status in ('Declined', 'Cancelled') and reason:
            sets += ',decline_reason=?'
            args.append(reason)
        if new_status == 'Cancelled':
            sets += ',payment_status=?'
            args.append('Unpaid')
        c.execute(f'UPDATE reservations SET {sets} WHERE id=?', [*args, rid])
        if new_status in ('Confirmed', 'Checked-out'):
            purge_identity_for_guest(c, r['guest_id'])
        enhance.on_status_change(c, rid, r['status'], new_status, reason)
        notify('Bookings', f'Reservation {status_label(new_status).lower()}',
               f"{r['guest_name']} - {r['reference']} is now {status_label(new_status)}.", 'reservation', rid, 'bookings')
        changed = True
    if changed:
        enhance.notify_status_email(rid, new_status)
        flash(f"Reservation {r['reference']} updated to {status_label(new_status)}.", 'success')
    return redirect(back)


@app.route('/reservation/<int:rid>/timestamps', methods=['POST'])
@login_required
@perm_required('bookings')
def reservation_timestamps(rid):
    """Allow owner/staff to edit recorded Check-in and Check-out timestamps."""
    back = safe_next(url_for('reservations'))
    field = request.form.get('field', '').strip()
    raw_val = request.form.get('timestamp', '').strip()
    ts = _parse_input_timestamp(raw_val)
    if field not in ('checkin', 'checkout') or not ts:
        flash('Enter a valid date and time.', 'danger')
        return redirect(back)
    with tx() as c:
        r = c.execute('SELECT * FROM reservations WHERE id=? AND COALESCE(deleted,0)=0', (rid,)).fetchone()
        if not r:
            abort(404)
        if field == 'checkin':
            timer_end = compute_timer_end(ts, r['extension_hours'] or 0) if r['status'] == 'Checked-in' else r['timer_end_at']
            c.execute('UPDATE reservations SET actual_checkin_at=?,timer_end_at=?,updated_at=? WHERE id=?',
                      (ts, timer_end or '', now(), rid))
            log('Updated check-in timestamp', 'reservation', rid, ts)
        else:
            c.execute('UPDATE reservations SET actual_checkout_at=?,updated_at=? WHERE id=?',
                      (ts, now(), rid))
            log('Updated check-out timestamp', 'reservation', rid, ts)
    flash('Timestamp updated.', 'success')
    return redirect(back)


@app.route('/reservation/<int:rid>/edit', methods=['POST'])
@login_required
@perm_required('bookings')
def reservation_edit(rid):
    """Edit reservation details from the Reservations table Actions dropdown."""
    back = safe_next(url_for('reservations'))
    f = request.form
    with tx() as c:
        r = c.execute('SELECT * FROM reservations WHERE id=? AND COALESCE(deleted,0)=0', (rid,)).fetchone()
        if not r:
            abort(404)
        acc_id = f.get('accommodation_id', type=int) or r['accommodation_id']
        acc = c.execute('SELECT * FROM accommodations WHERE id=?', (acc_id,)).fetchone()
        if not acc:
            flash('Invalid accommodation.', 'danger')
            return redirect(back)
        guests_count = parse_guests(f.get('guests_count'), r['guests_count'])
        if not valid_guest_count(guests_count):
            flash('Enter a valid number of guests.', 'danger')
            return redirect(back)
        checkin = (f.get('checkin') or r['checkin']).strip()
        checkout = (f.get('checkout') if 'checkout' in f else r['checkout']).strip()
        ci_time = parse_time_hhmm(f.get('checkin_time', r['checkin_time'] or ''))
        ext_hrs = parse_extension_hours(f.get('extension_hours', r['extension_hours'] or 0))
        co_time = parse_time_hhmm(f.get('checkout_time', r['checkout_time'] or ''))
        if ci_time:
            stay = compute_stay_checkout(checkin, ci_time, ext_hrs)
            if stay:
                checkout = stay['checkout_date']
                co_time = stay['checkout_time']
        try:
            date.fromisoformat(checkin)
            if checkout:
                date.fromisoformat(checkout)
        except ValueError:
            flash('Enter valid dates.', 'danger')
            return redirect(back)
        try:
            amount = round(float(f.get('amount', r['amount'])), 2)
            if not math.isfinite(amount) or amount < 0:
                raise ValueError
        except (TypeError, ValueError):
            amount = float(r['amount'] or 0)
        ext_amt = round(ext_hrs * EXTENSION_HOUR_RATE, 2)
        note = (f.get('internal_note') if 'internal_note' in f else r['internal_note'] or '').strip()[:1000]
        if r['status'] in BLOCKING:
            clash = find_resort_conflicts(c, checkin, stay_end(checkin, checkout), BLOCKING, rid)
            if clash:
                flash(f"Dates conflict with confirmed booking {clash[0]['reference']}.", 'danger')
                return redirect(back)
        timer_end = compute_timer_end(r['actual_checkin_at'], ext_hrs) if (r['status'] == 'Checked-in' and r['actual_checkin_at']) else r['timer_end_at']
        c.execute(
            """UPDATE reservations SET accommodation_id=?,guests_count=?,checkin=?,checkout=?,checkin_time=?,checkout_time=?,
               extension_hours=?,extension_amount=?,amount=?,internal_note=?,timer_end_at=?,updated_at=? WHERE id=?""",
            (acc_id, guests_count, checkin, checkout, ci_time, co_time, ext_hrs, ext_amt, amount, note, timer_end or '', now(), rid))
        enhance.recompute_payment_status(c, rid)
        log('Edited reservation details', 'reservation', rid, r['reference'])
    flash(f"Reservation {r['reference']} updated.", 'success')
    return redirect(back)


@app.route('/reservation/<int:rid>/delete', methods=['POST'])
@login_required
@perm_required('bookings')
def reservation_delete(rid):
    """Remove a reservation from active lists while keeping immutable audit/receipt records intact."""
    back = safe_next(url_for('reservations'))
    with tx() as c:
        r = c.execute('SELECT * FROM reservations WHERE id=? AND COALESCE(deleted,0)=0', (rid,)).fetchone()
        if not r:
            abort(404)
        new_status = 'Cancelled' if r['status'] in LIVE else r['status']
        c.execute('UPDATE reservations SET deleted=1,status=?,updated_at=? WHERE id=?', (new_status, now(), rid))
        log('Deleted reservation', 'reservation', rid, r['reference'])
    flash(f"Reservation {r['reference']} deleted.", 'success')
    return redirect(back)


@app.route('/reservation/<int:rid>/resend-email', methods=['POST'])
@login_required
@perm_required('bookings')
def resend_status_email(rid):
    """Manually resend the latest status email (guest + resort copy)."""
    back = safe_next(url_for('reservation_detail', rid=rid))
    row = db().execute('SELECT reference, status FROM reservations WHERE id=?', (rid,)).fetchone()
    if not row:
        abort(404)
    ok = enhance.notify_status_email(rid, row['status'], force=True)
    if ok:
        flash(f"Status email for {row['reference']} was sent to the guest and the resort inbox.", 'success')
    else:
        flash(f"Status email for {row['reference']} could not be delivered. Check the Mail settings in .env and try again.", 'warning')
    return redirect(back)


@app.route('/reservation/<int:rid>/note', methods=['POST'])
@login_required
@perm_required('bookings')
def reservation_note(rid):
    if not get_reservation(rid):
        abort(404)
    db().execute('UPDATE reservations SET internal_note=?,updated_at=? WHERE id=?', (request.form.get('internal_note', '')[:1000], now(), rid))
    log('Edited reservation note', 'reservation', rid)
    flash('Internal note saved.', 'success')
    return redirect(url_for('reservation_detail', rid=rid))


# --------------------------------------------------------------------------
# Analytics + reports
# --------------------------------------------------------------------------
def parse_range():
    today_d = today()
    rng = request.args.get('range', '12m')
    presets = {'30d': 29, '3m': 90, '6m': 182, '12m': 364}
    if rng == 'custom':
        try:
            start, end = date.fromisoformat(request.args.get('from', '')), date.fromisoformat(request.args.get('to', ''))
            if start > end:
                start, end = end, start
            return rng, start, min(end, date(2100, 12, 31))
        except ValueError:
            rng = '12m'
    if rng == 'all':
        first = db().execute('SELECT MIN(substr(created_at,1,10)) d FROM reservations').fetchone()['d']
        try:
            return rng, date.fromisoformat(first), today_d
        except (TypeError, ValueError):
            return rng, today_d - timedelta(days=364), today_d
    days = presets.get(rng, 364)
    return (rng if rng in presets else '12m'), today_d - timedelta(days=days), today_d


def period_key(d, period):
    if period == 'monthly':
        return d[:7]
    if period == 'weekly':
        dt = date.fromisoformat(d[:10])
        return (dt - timedelta(days=dt.weekday())).isoformat()
    return d[:10]


def period_label(key, period):
    if period == 'monthly':
        return datetime.strptime(key, '%Y-%m').strftime('%b %Y')
    if period == 'weekly':
        return 'Week of ' + pdate(key)
    return pdate(key)


def summary_rows(conn, period, start, end):
    s, e = start.isoformat(), end.isoformat()
    groups = {}

    def grp(k):
        return groups.setdefault(k, {'requests': 0, 'confirmed': 0, 'cancelled': 0, 'expected': 0.0, 'collected': 0.0})
    for r in conn.execute('SELECT created_at,status,amount FROM reservations WHERE substr(created_at,1,10) BETWEEN ? AND ?', (s, e)):
        x = grp(period_key(r['created_at'], period))
        x['requests'] += 1
        if r['status'] in REVENUE_STATUSES:
            x['confirmed'] += 1
            x['expected'] += r['amount']
        elif r['status'] in ('Cancelled', 'Declined'):
            x['cancelled'] += 1
    for p in conn.execute("SELECT payment_date,amount FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?", (s, e)):
        grp(period_key(p['payment_date'], period))['collected'] += p['amount']
    return [dict(key=k, label=period_label(k, period), **v) for k, v in sorted(groups.items(), reverse=True)]


def occupancy(conn, start, end):
    """Overnight room-night occupancy.

    Day-use bookings do not consume a room-night, and accommodations that are not
    currently Available are excluded from the capacity denominator.
    """
    total = conn.execute("SELECT COUNT(*) FROM accommodations WHERE active=1 AND status='Available'").fetchone()[0]
    days = (end - start).days + 1
    rows = conn.execute("""SELECT r.checkin,r.checkout stay_end FROM reservations r
        WHERE r.status IN ('Confirmed','Checked-in','Checked-out')
          AND COALESCE(r.booking_type,'Overnight')='Overnight'
          AND r.checkout<>'' AND date(r.checkout)>date(r.checkin)
          AND r.checkin<=? AND r.checkout>?""", (end.isoformat(), start.isoformat())).fetchall()
    if not total or days <= 0 or not rows:
        return None
    nights = 0
    for r in rows:
        try:
            ci, co = date.fromisoformat(r['checkin']), date.fromisoformat(r['stay_end'])
        except (TypeError, ValueError):
            continue
        a, b = max(ci, start), min(co, end + timedelta(days=1))
        if b > a:
            nights += (b - a).days
    if nights <= 0:
        return None
    return {'pct': round(100 * nights / (total * days), 1), 'nights': nights, 'capacity': total * days}


@app.route('/analytics')
@login_required
def analytics():
    conn = db()
    rng, start, end = parse_range()
    s, e = start.isoformat(), end.isoformat()
    in_range = 'substr(created_at,1,10) BETWEEN ? AND ?'
    status_counts = {st: 0 for st in STATUSES}
    for r in conn.execute(f'SELECT status,COUNT(*) n FROM reservations WHERE {in_range} GROUP BY status', (s, e)):
        status_counts[r['status']] = r['n']
    total_requests = sum(status_counts.values())
    # monthly line graph (every month in range, zero-filled)
    by_month = {r['m']: r['n'] for r in conn.execute(f'SELECT substr(created_at,1,7) m,COUNT(*) n FROM reservations WHERE {in_range} GROUP BY m', (s, e))}
    months, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append(f'{y:04d}-{m:02d}')
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    collected = conn.execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?", (s, e)).fetchone()['n']
    expected = conn.execute(f"SELECT COALESCE(SUM(amount),0) n FROM reservations WHERE status IN ({marks(REVENUE_STATUSES)}) AND checkin BETWEEN ? AND ?", (*REVENUE_STATUSES, s, e)).fetchone()['n']
    outstanding = conn.execute(f"""SELECT COALESCE(SUM(MAX(r.amount-COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0),0)),0) n
        FROM reservations r WHERE r.status IN ({marks(REVENUE_STATUSES)}) AND r.checkin BETWEEN ? AND ?""",
        (*REVENUE_STATUSES, s, e)).fetchone()['n']
    metrics = {
        'total': total_requests, 'pending': status_counts['Pending'], 'cancelled': status_counts['Cancelled'], 'declined': status_counts['Declined'],
        'current': conn.execute("SELECT COUNT(*) FROM reservations WHERE status='Checked-in'").fetchone()[0],
        'available': conn.execute("SELECT COUNT(*) FROM accommodations WHERE active=1 AND status='Available'").fetchone()[0],
        'accommodations': conn.execute('SELECT COUNT(*) FROM accommodations WHERE active=1').fetchone()[0],
        'collected': collected, 'expected': expected, 'outstanding': outstanding, 'occupancy': occupancy(conn, start, end)}
    chart = {'months': [datetime.strptime(x, '%Y-%m').strftime('%b %Y') for x in months], 'counts': [by_month.get(x, 0) for x in months],
             'status': [{'label': status_label(st), 'value': status_counts[st]} for st in STATUSES]}
    # monthly occupancy % (clipped to the selected range) for the occupancy chart
    occ_series = []
    for x in months:
        y0, m0 = int(x[:4]), int(x[5:])
        m_start = date(y0, m0, 1)
        m_end = (date(y0 + (m0 == 12), 1 if m0 == 12 else m0 + 1, 1) - timedelta(days=1))
        o = occupancy(conn, max(m_start, start), min(m_end, end))
        occ_series.append(o['pct'] if o else 0)
    chart['occupancy'] = occ_series
    # accommodation performance (reservation requests created in the period)
    perf = []
    for r in conn.execute(f"""SELECT a.id,a.name,a.kind,COUNT(r.id) n,
        SUM(CASE WHEN r.status IN ({marks(REVENUE_STATUSES)}) THEN 1 ELSE 0 END) booked,
        COALESCE(SUM(CASE WHEN r.status IN ({marks(REVENUE_STATUSES)}) THEN r.amount ELSE 0 END),0) value
        FROM accommodations a LEFT JOIN reservations r ON r.accommodation_id=a.id AND substr(r.created_at,1,10) BETWEEN ? AND ?
        WHERE a.active=1 GROUP BY a.id ORDER BY n DESC, a.name""", (*REVENUE_STATUSES, *REVENUE_STATUSES, s, e)):
        perf.append({'name': r['name'], 'kind': r['kind'], 'count': r['n'], 'booked': r['booked'] or 0, 'value': r['value'],
                     'pct': round(100 * r['n'] / total_requests, 1) if total_requests else 0})
    chart['perf'] = perf
    show_money = can('payments')
    if show_money:
        by_pay = {r['m']: r['n'] for r in conn.execute("SELECT substr(payment_date,1,7) m,COALESCE(SUM(amount),0) n FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ? GROUP BY m", (s, e))}
        chart['payments'] = [round(by_pay.get(x, 0), 2) for x in months]
        chart['methods'] = [{'label': r['method'] or 'Other', 'value': round(r['n'], 2), 'count': r['c']} for r in conn.execute(
            "SELECT method,COALESCE(SUM(amount),0) n,COUNT(*) c FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ? GROUP BY method ORDER BY n DESC", (s, e))]
    sums = {p: summary_rows(conn, p, start, end)[:12] for p in ('daily', 'weekly', 'monthly')}
    # At-a-glance context derived from the same figures as the charts. Nothing is
    # written to the database here; these are presentation-only rollups.
    active_stays = sum(status_counts[st] for st in ('Confirmed', 'Checked-in', 'Checked-out'))
    peak = max(range(len(months)), key=lambda i: chart['counts'][i]) if months else None
    insights = {
        'requests': total_requests,
        'active': active_stays,
        'active_rate': round(100 * active_stays / total_requests, 1) if total_requests else 0,
        'pending': status_counts['Pending'],
        'closed': status_counts['Cancelled'] + status_counts['Declined'],
        'busiest_month': {'label': chart['months'][peak], 'count': chart['counts'][peak]}
                         if peak is not None and chart['counts'][peak] else None,
        'top_room': perf[0] if perf and perf[0]['count'] else None,
        'current': metrics['current'],
        'occupancy': metrics['occupancy'],
    }
    # Booking history for the period: the same rows the status legend opens.
    bookings = [{
        'id': r['id'], 'reference': r['reference'], 'guest': r['guest_name'],
        'phone': r['phone'] or '', 'email': r['email'] or '',
        'accommodation': r['accommodation'], 'guests': r['guests_count'],
        'dates': pdate(r['checkin']) + (' to ' + pdate(r['checkout']) if r['checkout'] else ' · Day-use'),
        'amount_label': peso(r['amount']), 'status': r['status'], 'label': status_label(r['status']),
    } for r in conn.execute(
        f"""SELECT r.id,r.reference,r.status,r.checkin,r.checkout,r.guests_count,r.amount,
        g.name guest_name,g.email,g.phone,a.name accommodation
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id
        WHERE substr(r.created_at,1,10) BETWEEN ? AND ? ORDER BY r.created_at DESC, r.id DESC""", (s, e))]
    chart['bookings'] = bookings
    return render_template('analytics.html', metrics=metrics, chart=chart, sums=sums, rng=rng,
                           start=s, end=e, show_money=show_money, perf=perf, insights=insights,
                           bookings=bookings)


@app.route('/reports')
@owner_required
def reports():
    period = request.args.get('period', 'daily')
    period = period if period in ('daily', 'weekly', 'monthly') else 'daily'
    rng, start, end = parse_range()
    rows = summary_rows(db(), period, start, end)
    return render_template('reports.html', rows=rows, period=period, rng=rng, start=start.isoformat(), end=end.isoformat())


@app.route('/reports.csv')
@owner_required
def reports_csv():
    period = request.args.get('period', 'daily')
    period = period if period in ('daily', 'weekly', 'monthly') else 'daily'
    _, start, end = parse_range()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['Period', 'Reservation requests', 'Confirmed / active / completed', 'Cancelled or declined', 'Expected revenue (PHP)', 'Verified collections (PHP)'])
    for r in summary_rows(db(), period, start, end):
        w.writerow([r['label'], r['requests'], r['confirmed'], r['cancelled'], f"{r['expected']:.2f}", f"{r['collected']:.2f}"])
    log('Exported report', 'report', 0, f'{period} {start} to {end}')
    site = resort_row()
    resort_name = (site['name'] if site else '') or 'Lazaro Private Resort'
    notify_resort_by_email(
        f'{resort_name} - {period} report ({start} to {end})',
        'A report was exported from the dashboard.\n\n' + out.getvalue())
    return Response(out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename=lazaro_{period}_report.csv'})


# --------------------------------------------------------------------------
# Maintenance
# --------------------------------------------------------------------------
def restore_accommodation(c, acc_id):
    """Set an accommodation back to Available when no open blocking issue remains."""
    still = c.execute("SELECT 1 FROM maintenance WHERE accommodation_id=? AND blocks_accommodation=1 AND status<>'Completed'", (acc_id,)).fetchone()
    if not still:
        c.execute("UPDATE accommodations SET status='Available' WHERE id=? AND status='Maintenance'", (acc_id,))


@app.route('/maintenance', methods=['GET', 'POST'])
@login_required
def maintenance():
    u = current_user()
    focused = request.args.get('record', type=int)
    # Staff without the general maintenance permission may still open the one
    # report assigned to them (via a targeted notification), read-only.
    if not can('maintenance') and not (
            request.method == 'GET' and focused and
            db().execute('SELECT 1 FROM maintenance WHERE id=? AND assigned_to=?', (focused, u['id'])).fetchone()):
        abort(403)
    conn = db()
    if request.method == 'POST':
        facility = request.form.get('facility', '').strip()[:120]
        desc = request.form.get('description', '').strip()[:1000]
        category = request.form.get('category') if request.form.get('category') in MAINT_CATEGORIES else 'Other'
        priority = request.form.get('priority') if request.form.get('priority') in PRIORITIES else 'Normal'
        aid = request.form.get('accommodation_id', type=int)
        assigned = request.form.get('assigned_to', type=int)
        if not facility or not desc:
            flash('Please enter the affected item and a description of the issue.', 'danger')
            return redirect(url_for('maintenance'))
        with tx() as c:
            if aid and not c.execute('SELECT 1 FROM accommodations WHERE id=?', (aid,)).fetchone():
                aid = None
            if assigned and not c.execute('SELECT 1 FROM users WHERE id=? AND active=1', (assigned,)).fetchone():
                assigned = None
            # The same open report should not be filed twice. Compare the
            # meaningful fields with whitespace/case normalised so a resubmit
            # opens the existing record instead of creating a duplicate.
            def normal(value):
                return re.sub(r'\s+', ' ', (value or '').strip()).casefold()
            duplicate = None
            for row in c.execute("SELECT id, reference, facility, category, description, accommodation_id "
                                 "FROM maintenance WHERE status<>'Completed'").fetchall():
                if (row['category'] == category and row['accommodation_id'] == aid and
                        normal(row['facility']) == normal(facility) and
                        normal(row['description']) == normal(desc)):
                    duplicate = row
                    break
            if duplicate:
                flash(f'This report already exists as {duplicate["reference"]}. Opened the existing report instead.', 'info')
                return redirect(url_for('maintenance', record=duplicate['id']))
            # Only the checkbox submits a value; the last value wins if a
            # client sends duplicates. An unchecked box means no block.
            block = 1 if (aid and request.form.getlist('block')[-1:] == ['yes']) else 0
            for _ in range(10):
                ref = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(5))
                try:
                    mid = c.execute(
                        """INSERT INTO maintenance(reference,accommodation_id,facility,category,description,priority,status,reporter_id,assigned_to,reported_at,updated_by,updated_at,blocks_accommodation)
                        VALUES(?,?,?,?,?,?,'Pending',?,?,?,?,?,?)""",
                        (ref, aid, facility, category, desc, priority, current_user()['id'], assigned, now(), current_user()['id'], now(), block)).lastrowid
                    break
                except Exception:
                    mid = None
                    continue
            if not mid:
                flash('Could not generate a unique reference. Please try again.', 'danger')
                return redirect(url_for('maintenance'))
            if block:
                c.execute("UPDATE accommodations SET status='Maintenance' WHERE id=?", (aid,))
            log('Created maintenance report', 'maintenance', mid, ref)
            if assigned:
                notify_target(
                    assigned, 'Maintenance', 'Maintenance assigned to you',
                    f'{ref}: {facility} ({priority} priority). Open the report to view details.',
                    'maintenance', mid)
            notify('Maintenance', 'New maintenance report',
                   f'{ref}: {facility} ({priority} priority)', 'maintenance', mid,
                   'maintenance', skip_ids={assigned} if assigned else None)
        notify_resort_by_email(
            'Lazaro Private Resort - new maintenance report ' + ref,
            f'A new maintenance report was created.\n\nReference: {ref}\nFacility: {facility}\n'
            f'Category: {category}\nPriority: {priority}\n\nOpen the dashboard to view details.')
        flash(f'Maintenance report {ref} created.' + (' The accommodation is now marked unavailable.' if block else ''), 'success')
        return redirect(url_for('maintenance'))
    a = request.args
    where, params = ['1=1'], []
    if focused:
        where.append('m.id=?')
        params.append(focused)
    if a.get('status') in MAINT_STATUSES:
        where.append('m.status=?')
        params.append(a['status'])
    if a.get('priority') in PRIORITIES:
        where.append('m.priority=?')
        params.append(a['priority'])
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.get('from', '')):
        where.append('substr(m.reported_at,1,10)>=?')
        params.append(a['from'])
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.get('to', '')):
        where.append('substr(m.reported_at,1,10)<=?')
        params.append(a['to'])
    if a.get('q', '').strip():
        where.append('(m.facility LIKE ? OR m.description LIKE ? OR m.reference LIKE ?)')
        params += [f"%{a['q'].strip()}%"] * 3
    rows = conn.execute(
        f"""SELECT m.*,acc.name accommodation,acc.status acc_status,rep.name reporter,asg.name assignee,upd.name updater FROM maintenance m
        LEFT JOIN accommodations acc ON acc.id=m.accommodation_id LEFT JOIN users rep ON rep.id=m.reporter_id
        LEFT JOIN users asg ON asg.id=m.assigned_to LEFT JOIN users upd ON upd.id=m.updated_by
        WHERE {' AND '.join(where)} ORDER BY (m.status='Completed'), CASE m.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1 WHEN 'Normal' THEN 2 ELSE 3 END, m.reported_at DESC""", params).fetchall()
    counts = {s: 0 for s in MAINT_STATUSES}
    for r in conn.execute('SELECT status,COUNT(*) n FROM maintenance GROUP BY status'):
        counts[r['status']] = r['n']
    return render_template('maintenance.html', rows=rows, counts=counts,
                           accs=conn.execute('SELECT id,name,status FROM accommodations ORDER BY name').fetchall(),
                           staff=conn.execute('SELECT id,name,role FROM users WHERE active=1 ORDER BY name').fetchall(), f=a,
                           categories=MAINT_CATEGORIES, priorities=PRIORITIES, statuses=MAINT_STATUSES,
                           focused=bool(focused), can_manage=can('maintenance'),
                           assigned_id=u['id'])


@app.route('/maintenance/<int:mid>/update', methods=['POST'])
@login_required
def maintenance_update(mid):
    """Managers may update any report; an assignee may update their own.

    Either way the same row is written, so the owner dashboard always shows
    the newest status without a second update.
    """
    u = current_user()
    manager = can('maintenance')
    if not manager and not db().execute(
            'SELECT 1 FROM maintenance WHERE id=? AND assigned_to=?', (mid, u['id'])).fetchone():
        abort(403)
    status = request.form.get('status')
    if status not in MAINT_STATUSES:
        flash('Choose a valid maintenance status.', 'danger')
        return redirect(url_for('maintenance'))
    action_taken = request.form.get('resolution', '').strip()[:1000]
    done_date = request.form.get('completed_on', '')
    with tx() as c:
        m = c.execute('SELECT * FROM maintenance WHERE id=?', (mid,)).fetchone()
        if not m:
            abort(404)
        if manager:
            assigned = request.form.get('assigned_to', type=int)
            if assigned and not c.execute('SELECT 1 FROM users WHERE id=? AND active=1', (assigned,)).fetchone():
                assigned = None
        else:
            # An assignee keeps the current assignment and accommodation block.
            assigned = m['assigned_to']
        if status == 'Completed':
            try:
                done = date.fromisoformat(done_date).isoformat()
            except ValueError:
                done = today().isoformat()
            if not action_taken:
                flash('Please describe the action taken before marking this issue Completed.', 'danger')
                return redirect(url_for('maintenance'))
        else:
            done = ''
        # Only a manager can change the accommodation block. An assignee keeps
        # the existing value because their form does not offer that control.
        if manager:
            block = 1 if (m['accommodation_id'] and request.form.getlist('block')[-1:] == ['yes']) else 0
        else:
            block = m['blocks_accommodation'] or 0
        c.execute('UPDATE maintenance SET status=?,assigned_to=?,resolution=?,resolved_at=?,blocks_accommodation=?,updated_by=?,updated_at=? WHERE id=?',
                  (status, assigned, action_taken, done, block, u['id'], now(), mid))
        if m['accommodation_id']:
            if block and status != 'Completed':
                c.execute("UPDATE accommodations SET status='Maintenance' WHERE id=?", (m['accommodation_id'],))
            else:
                restore_accommodation(c, m['accommodation_id'])
        log('Updated maintenance report', 'maintenance', mid, f"{m['reference']} -> {status}")
        newly_assigned = bool(assigned and assigned != m['assigned_to'])
        if newly_assigned:
            notify_target(
                assigned, 'Maintenance', 'Maintenance assigned to you',
                f"{m['reference']}: {m['facility']} is now {status}. Open the report to view details.",
                'maintenance', mid)
        skip = {u['id']} if not manager else ({assigned} if newly_assigned else None)
        notify('Maintenance', 'Maintenance update',
               f"{m['reference']} ({m['facility']}) is now {status}.", 'maintenance', mid,
               'maintenance', skip_ids=skip)
    notify_resort_by_email(
        'Lazaro Private Resort - maintenance update ' + m['reference'],
        f"Maintenance report {m['reference']} ({m['facility']}) is now {status}.\n\n"
        'Open the dashboard to view details.')
    flash(f"{m['reference']} updated to {status}.", 'success')
    return redirect(url_for('maintenance'))


# --------------------------------------------------------------------------
# Payments
# --------------------------------------------------------------------------
def reference_image_ext(file):
    """Return a safe extension only for a real PNG/JPEG/WEBP upload."""
    if not file or not file.filename or '.' not in file.filename:
        return ''
    ext = file.filename.rsplit('.', 1)[-1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        return ''
    head = file.stream.read(16)
    file.stream.seek(0)
    if ext == 'png':
        valid = head.startswith(b'\x89PNG\r\n\x1a\n')
    elif ext in ('jpg', 'jpeg'):
        valid = head.startswith(b'\xff\xd8\xff')
    else:
        valid = head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    return ext if valid else ''


def save_reference_image(file, ext):
    name = 'ref-' + secrets.token_hex(10) + '.' + ext
    file.save(os.path.join(PAYMENT_UPLOAD_DIR, name))
    return name


@app.route('/payment-proof/<path:filename>')
@login_required
def payment_proof(filename):
    """Private payment proof: never exposed through the public static tree."""
    if not can('payments'):
        abort(403)
    name = os.path.basename(filename)
    if not re.fullmatch(r'ref-[0-9a-f]{20}\.(png|jpg|jpeg|webp)', name):
        abort(404)
    return send_from_directory(PAYMENT_UPLOAD_DIR, name, max_age=0)


@app.route('/payments', methods=['GET', 'POST'])
@login_required
@perm_required('payments')
def payments():
    conn = db()
    if request.method == 'POST':
        back = safe_next(url_for('payments'))
        try:
            rid = int(request.form.get('reservation_id'))
            amount = round(float(request.form.get('amount')), 2)
            if not math.isfinite(amount):
                raise ValueError
        except (TypeError, ValueError):
            flash('Choose a reservation and enter a valid amount.', 'danger')
            return redirect(back)
        method = request.form.get('method') if request.form.get('method') in PAYMENT_METHODS else 'Cash'
        pdate_ = request.form.get('payment_date') or today().isoformat()
        try:
            date.fromisoformat(pdate_)
        except ValueError:
            pdate_ = today().isoformat()
        note = request.form.get('reference_note', '')[:150]
        image_file = request.files.get('reference_image')
        image_ext = reference_image_ext(image_file)
        if image_file and image_file.filename and not image_ext:
            flash('Receipt / reference image must be a PNG, JPG or WEBP file.', 'danger')
            return redirect(back)
        nonce = (request.form.get('payment_nonce') or '').strip()
        if nonce and nonce != session.get('payment_nonce'):
            flash('This payment form expired. Refresh the page and try again.', 'warning')
            return redirect(url_for('payments'))
        # A nonce prevents a double submit; the fallback still blocks accidental
        # repeated posts with identical details inside the same minute.
        idem = ('nonce:' + nonce) if nonce else (
            'auto:{}:{}:{}:{}:{}:{}:{}'.format(
                rid, amount, method, pdate_, note, current_user()['id'],
                now()[:16]))
        with tx() as c:
            r = c.execute('SELECT * FROM reservations WHERE id=?', (rid,)).fetchone()
            paid = c.execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE reservation_id=? AND status='Verified'", (rid,)).fetchone()['n']
            payment_id = None
            if not r or r['status'] in ('Cancelled', 'Declined'):
                flash('Payments can only be recorded for active reservations.', 'danger')
            elif amount <= 0 or amount > max(0, r['amount'] - paid) + 0.001:
                flash('Payment amount must be positive and cannot exceed the remaining balance.', 'danger')
            else:
                reference_image = save_reference_image(image_file, image_ext) if image_ext else ''
                try:
                    payment_id = c.execute(
                        '''INSERT INTO payments(reservation_id,amount,method,reference_note,reference_image,payment_date,status,verified_by,created_at,idempotency_key)
                           VALUES(?,?,?,?,?,?,?,?,?,?)''',
                        (rid, amount, method, note, reference_image, pdate_, 'Verified',
                         current_user()['id'], now(), idem)).lastrowid
                except DB_INTEGRITY_ERROR:
                    if reference_image:
                        try:
                            os.remove(os.path.join(PAYMENT_UPLOAD_DIR, reference_image))
                        except OSError:
                            pass
                    flash('This payment was already recorded. No duplicate was added.', 'warning')
            if payment_id:
                enhance.generate_receipt(payment_id, c)
                enhance.recompute_payment_status(c, rid)
                new_status = c.execute('SELECT payment_status FROM reservations WHERE id=?', (rid,)).fetchone()['payment_status']
                log('Recorded verified payment', 'reservation', rid, f'Amount: {amount:.2f}')
                notify('Payments', 'Payment recorded', f"{peso(amount)} recorded for {r['reference']} ({new_status}).", 'reservation', rid, 'payments')
                flash('Verified payment recorded and receipt generated.', 'success')
                session.pop('payment_nonce', None)
        return redirect(back)
    open_res = conn.execute("""SELECT r.id,r.reference,r.amount,r.status,r.payment_status,r.checkin,r.checkout,
        a.name accommodation,g.name guest_name,
        COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0) paid,
        COALESCE((SELECT SUM(f.amount) FROM refunds f WHERE f.reservation_id=r.id AND COALESCE(NULLIF(f.status,''),'Completed')='Completed'),0) refunded
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id
        WHERE COALESCE(r.deleted,0)=0 AND r.status NOT IN ('Cancelled','Declined') ORDER BY r.created_at DESC""").fetchall()
    open_list = []
    for row in open_res:
        d_row = dict(row)
        net = max(0.0, float(d_row['paid']) - float(d_row['refunded']))
        bal = max(0.0, float(d_row['amount']) - net)
        d_row['balance'] = bal
        if bal > 0.001:
            open_list.append(d_row)

    month_key = today().strftime('%Y-%m')
    month_label = today().strftime('%B %Y')
    month_pay = conn.execute(
        "SELECT COALESCE(SUM(amount),0) total, COUNT(*) cnt FROM payments WHERE status='Verified' AND substr(payment_date,1,7)=?",
        (month_key,)).fetchone()
    month_ref = conn.execute(
        "SELECT COALESCE(SUM(amount),0) total, COUNT(*) cnt FROM refunds WHERE substr(refund_date,1,7)=?",
        (month_key,)).fetchone()
    outstanding_rows = [
        r for r in open_list
        if r['status'] in ('Confirmed', 'Checked-in', 'Checked-out')
    ]
    pay_stats = {
        'month_label': month_label,
        'collected_month': float(month_pay['total'] or 0),
        'payments_month_count': int(month_pay['cnt'] or 0),
        'outstanding_total': sum(r['balance'] for r in outstanding_rows),
        'outstanding_count': len(outstanding_rows),
        'refunded_month': float(month_ref['total'] or 0),
        'refunds_month_count': int(month_ref['cnt'] or 0),
    }

    tx_rows = conn.execute(
        """SELECT p.*, r.reference, r.amount res_amount, r.payment_status res_payment_status,
                  r.checkin, r.checkout,
                  g.name guest_name, a.name accommodation,
                  u.name verifier_name,
                  rc.id receipt_id, rc.receipt_no, rc.balance receipt_balance,
                  COALESCE((SELECT SUM(p2.amount) FROM payments p2 WHERE p2.reservation_id=r.id AND p2.status='Verified' AND p2.id < p.id),0) prev_paid,
                  COALESCE((SELECT SUM(f.amount) FROM refunds f WHERE f.payment_id=p.id),0) refunded_amt,
                  COALESCE((SELECT SUM(f2.amount) FROM refunds f2 WHERE f2.reservation_id=r.id),0) res_refunded
           FROM payments p
           JOIN reservations r ON r.id=p.reservation_id
           JOIN guests g ON g.id=r.guest_id
           JOIN accommodations a ON a.id=r.accommodation_id
           LEFT JOIN users u ON u.id=p.verified_by
           LEFT JOIN receipts rc ON rc.payment_id=p.id
           WHERE COALESCE(r.deleted,0)=0
           ORDER BY p.payment_date DESC, p.id DESC LIMIT 200""").fetchall()
    recent_transactions = []
    for t in tx_rows:
        dt = dict(t)
        if float(dt['refunded_amt'] or 0) > 0.001:
            dt['tx_badge'] = 'Part refunded' if float(dt['refunded_amt']) < float(dt['amount']) else 'Refunded'
        elif (dt['res_payment_status'] or '') == 'Paid':
            dt['tx_badge'] = 'Paid'
        elif (dt['res_payment_status'] or '') == 'Partially Paid':
            dt['tx_badge'] = 'Partial'
        else:
            dt['tx_badge'] = 'Paid' if dt['status'] == 'Verified' else dt['status']
        dt['remaining_balance'] = max(0.0, float(dt['res_amount'] or 0) - max(0.0, float(dt['prev_paid'] or 0) + float(dt['amount'] or 0) - float(dt['res_refunded'] or 0)))
        recent_transactions.append(dt)

    method_rows = conn.execute(
        """SELECT method, COALESCE(SUM(amount),0) total
           FROM payments WHERE status='Verified' AND substr(payment_date,1,7)=?
           GROUP BY method""", (month_key,)).fetchall()
    method_map = {r['method']: float(r['total'] or 0) for r in method_rows}
    m_bank = method_map.get('Bank Transfer', 0.0)
    m_cash = method_map.get('Cash', 0.0)
    m_gcash = method_map.get('GCash', 0.0)
    m_other = sum(v for k, v in method_map.items() if k not in ('Bank Transfer', 'Cash', 'GCash'))
    m_sum = max(m_bank + m_cash + m_gcash, 1.0)
    method_totals = {
        'bank_transfer': m_bank,
        'cash': m_cash,
        'gcash': m_gcash,
        'other': m_other,
        'bank_pct': round((m_bank / m_sum) * 100, 1) if (m_bank + m_cash + m_gcash) > 0 else 34,
        'cash_pct': round((m_cash / m_sum) * 100, 1) if (m_bank + m_cash + m_gcash) > 0 else 33,
        'gcash_pct': round((m_gcash / m_sum) * 100, 1) if (m_bank + m_cash + m_gcash) > 0 else 33,
    }

    nonce = session.get('payment_nonce') or secrets.token_hex(16)
    session['payment_nonce'] = nonce
    is_owner = current_user()['role'] == 'Owner'
    show_receipts = can('payments')
    show_refunds = is_owner
    ctx = {
        'open_res': open_list,
        'pre': request.args.get('reservation_id', type=int),
        'payment_nonce': nonce,
        'show_receipts': show_receipts,
        'show_revenue': is_owner,
        'show_refunds': show_refunds,
        'pay_stats': pay_stats,
        'recent_transactions': recent_transactions,
        'method_totals': method_totals,
    }
    ctx.update(enhance.payment_history_context(hub=True))
    if show_receipts:
        receipts = enhance.receipts_context()
        ctx.update({
            'receipt_summary': receipts['summary'],
            'receipt_rows': receipts['rows'],
            'receipt_page': receipts['page'],
            'receipt_f': receipts['f'],
        })
    if is_owner:
        rev = enhance.revenue_context(hub=True)
        ctx.update(rev)
        enhance.audit('Viewed revenue dashboard', 'report', 0,
                      '{} {} to {}'.format(rev['group'], rev['start'], rev['end']))
        refunds = enhance.refund_context()
        ctx.update({
            'refund_rows': refunds['rows'],
            'refund_payments': refunds['payments'],
            'refund_stats': refunds['refund_stats'],
        })
    return render_template('payments.html', **ctx)


@app.route('/payments/export.csv')
@login_required
@perm_required('payments')
def payments_export_csv():
    conn = db()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['Type', 'Date', 'Reservation', 'Guest', 'Accommodation', 'Method', 'Amount', 'Status', 'Reference / Reason'])
    for p in conn.execute(
        """SELECT p.payment_date, r.reference, g.name guest_name, a.name accommodation,
                  p.method, p.amount, p.status, p.reference_note
           FROM payments p
           JOIN reservations r ON r.id=p.reservation_id
           JOIN guests g ON g.id=r.guest_id
           JOIN accommodations a ON a.id=r.accommodation_id
           WHERE COALESCE(r.deleted,0)=0
           ORDER BY p.payment_date DESC, p.id DESC"""):
        w.writerow(['Payment', p['payment_date'], p['reference'], p['guest_name'], p['accommodation'],
                    p['method'], f"{float(p['amount'] or 0):.2f}", p['status'], p['reference_note'] or ''])
    if current_user()['role'] == 'Owner':
        for rf in conn.execute(
            """SELECT rf.refund_date, r.reference, g.name guest_name, a.name accommodation,
                      COALESCE(NULLIF(rf.method,''), p.method) method, rf.amount,
                      COALESCE(NULLIF(rf.status,''), 'Completed') status, rf.reason
               FROM refunds rf
               JOIN payments p ON p.id=rf.payment_id
               JOIN reservations r ON r.id=rf.reservation_id
               JOIN guests g ON g.id=r.guest_id
               JOIN accommodations a ON a.id=r.accommodation_id
               ORDER BY rf.refund_date DESC, rf.id DESC"""):
            w.writerow(['Refund', rf['refund_date'], rf['reference'], rf['guest_name'], rf['accommodation'],
                        rf['method'], f"-{float(rf['amount'] or 0):.2f}", rf['status'], rf['reason'] or ''])
    log('Exported payments report CSV', 'report', 0)
    return Response(
        buf.getvalue(), mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename=lazaro-payments-{today().isoformat()}.csv'})


# --------------------------------------------------------------------------
# Owner management: accommodations, staff, activity
# --------------------------------------------------------------------------
def save_image(file):
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in ALLOWED_EXTENSIONS:
        return None
    name = secrets.token_hex(8) + '.' + ext
    file.save(os.path.join(UPLOAD_DIR, name))
    return name


@app.route('/admin/accommodations', methods=['GET', 'POST'])
@owner_required
def accommodations():
    conn = db()
    if request.method == 'POST' and request.form.get('action') in ('photo_delete', 'photo_main'):
        f = request.form
        aid = f.get('id', type=int)
        ph = conn.execute('SELECT * FROM accommodation_photos WHERE id=? AND accommodation_id=?', (f.get('photo_id', type=int), aid)).fetchone()
        if ph and f.get('action') == 'photo_delete':
            conn.execute('DELETE FROM accommodation_photos WHERE id=?', (ph['id'],))
            log('Removed accommodation photo', 'accommodation', aid)
            flash('Photo removed.', 'success')
        elif ph:
            old = conn.execute('SELECT image FROM accommodations WHERE id=?', (aid,)).fetchone()
            conn.execute('UPDATE accommodations SET image=? WHERE id=?', (ph['filename'], aid))
            conn.execute('DELETE FROM accommodation_photos WHERE id=?', (ph['id'],))
            if old and old['image']:
                conn.execute('INSERT INTO accommodation_photos(accommodation_id,filename,created_at) VALUES(?,?,?)', (aid, old['image'], now()))
            log('Changed accommodation main photo', 'accommodation', aid)
            flash('Main photo changed.', 'success')
        return redirect(url_for('accommodations', edit=aid) + '#photos')
    if request.method == 'POST' and request.form.get('action') == 'delete':
        aid = request.form.get('id', type=int)
        row = conn.execute('SELECT name FROM accommodations WHERE id=?', (aid,)).fetchone()
        if not row:
            abort(404)
        with tx() as c:
            c.execute('UPDATE accommodations SET active=0 WHERE id=?', (aid,))
            log('Deleted accommodation (hidden from guests)', 'accommodation', aid, row['name'])
        flash(f"{row['name']} was deleted from the guest list. Its reservations, photos and history were kept.", 'success')
        return redirect(url_for('accommodations'))
    if request.method == 'POST':
        f = request.form
        aid = f.get('id', type=int)
        name = f.get('name', '').strip()[:100]
        kind = f.get('kind') if f.get('kind') in ACC_KINDS else 'Cottage'
        unit = f.get('price_unit', 'per booking').strip()[:40] or 'per booking'
        status = f.get('status') if f.get('status') in ('Available', 'Unavailable', 'Maintenance') else 'Available'
        try:
            price, capacity = float(f.get('price', '0')), int(f.get('capacity', '1'))
            if not math.isfinite(price):
                raise ValueError
        except (TypeError, ValueError):
            flash('Price and capacity must be valid numbers.', 'danger')
            return redirect(url_for('accommodations', edit=aid) if aid else url_for('accommodations'))
        if not name or price < 0 or capacity < 0 or capacity > MAX_GUESTS:
            flash(f'Enter a name, a non-negative price, and a capacity from 0 to {MAX_GUESTS} (0 means no guest limit).', 'danger')
            return redirect(url_for('accommodations', edit=aid) if aid else url_for('accommodations'))
        image = ''
        up = request.files.get('image')
        if up and up.filename:
            image = save_image(up)
            if not image:
                flash('Use JPG, PNG, or WEBP images only.', 'danger')
                return redirect(url_for('accommodations'))
        vals = (name, kind, f.get('description', '').strip()[:1000], price, unit, capacity, f.get('amenities', '').strip()[:1000], status, 1 if f.get('active') else 0)
        if aid:
            old = conn.execute('SELECT image FROM accommodations WHERE id=?', (aid,)).fetchone()
            if not old:
                abort(404)
            conn.execute('UPDATE accommodations SET name=?,kind=?,description=?,price=?,price_unit=?,capacity=?,amenities=?,status=?,active=?,image=? WHERE id=?',
                         (*vals, image or old['image'], aid))
            log('Updated accommodation', 'accommodation', aid, name)
        else:
            aid = conn.execute('INSERT INTO accommodations(name,kind,description,price,price_unit,capacity,amenities,status,active,image,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                               (*vals, image, now())).lastrowid
            log('Created accommodation', 'accommodation', aid, name)
        added = 0
        for up in request.files.getlist('gallery'):
            if up and up.filename:
                fn = save_image(up)
                if fn:
                    conn.execute('INSERT INTO accommodation_photos(accommodation_id,filename,created_at) VALUES(?,?,?)', (aid, fn, now()))
                    added += 1
        flash('Accommodation saved.' + (f' {added} extra photo(s) added.' if added else ''), 'success')
        return redirect(url_for('accommodations', edit=aid) + '#photos' if added else url_for('accommodations'))
    edit = conn.execute('SELECT * FROM accommodations WHERE id=?', (request.args.get('edit', type=int),)).fetchone() if request.args.get('edit') else None
    rows = conn.execute('SELECT * FROM accommodations ORDER BY active DESC, kind, name').fetchall()
    extra = conn.execute('SELECT * FROM accommodation_photos WHERE accommodation_id=? ORDER BY id', (edit['id'],)).fetchall() if edit else []
    return render_template('accommodations.html', rows=rows, edit=edit, kinds=ACC_KINDS, extra_photos=extra,
                           max_guests=MAX_GUESTS)


@app.route('/staff', methods=['GET', 'POST'])
@owner_required
def staff():
    conn = db()
    if request.method == 'POST':
        f = request.form
        action = f.get('action')
        perms = lambda: [int(bool(f.get(k))) for k in ('can_bookings', 'can_payments', 'can_maintenance', 'can_guests', 'can_inventory')]
        uid = f.get('id', type=int)
        if action == 'create':
            name, email, password = f.get('name', '').strip(), f.get('email', '').strip().lower(), f.get('password', '')
            if len(name) < 2 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email) or len(password) < 8:
                flash('Enter a valid name, email, and a password of at least 8 characters.', 'danger')
            else:
                try:
                    conn.execute("INSERT INTO users(name,email,password_hash,role,active,can_bookings,can_payments,can_maintenance,can_guests,can_inventory,created_at) VALUES(?,?,?,'Staff',1,?,?,?,?,?,?)",
                                 (name, email, generate_password_hash(password), *perms(), now()))
                    log('Created staff account', 'user', 0, email)
                    flash('Staff account created.', 'success')
                except DB_INTEGRITY_ERROR:
                    flash('That email address is already in use.', 'danger')
        elif action == 'toggle' and uid:
            conn.execute("UPDATE users SET active=CASE active WHEN 1 THEN 0 ELSE 1 END WHERE id=? AND role='Staff'", (uid,))
            log('Changed staff account status', 'user', uid)
            flash('Staff account status updated.', 'success')
        elif action == 'permissions' and uid:
            conn.execute("UPDATE users SET can_bookings=?,can_payments=?,can_maintenance=?,can_guests=?,can_inventory=? WHERE id=? AND role='Staff'", (*perms(), uid))
            log('Updated staff permissions', 'user', uid)
            flash('Permissions saved.', 'success')
        elif action == 'reset_password' and uid:
            pw = f.get('new_password', '')
            if len(pw) < 8:
                flash('The new password must be at least 8 characters.', 'danger')
            else:
                conn.execute("UPDATE users SET password_hash=? WHERE id=? AND role='Staff'", (generate_password_hash(pw), uid))
                log('Reset staff password', 'user', uid)
                flash('Staff password reset.', 'success')
        return redirect(url_for('staff'))
    return render_template('staff.html', rows=conn.execute("SELECT * FROM users WHERE role='Staff' ORDER BY name").fetchall())


@app.route('/activity')
@owner_required
def activity():
    # Focused compatibility view; the combined hub lives at /booking-history.
    ctx = enhance.activity_context(request.args, collapsed_limit=3, max_total=None, expanded_limit=None)
    kept = {k: request.args[k] for k in ('month', 'user', 'q', 'from', 'to') if request.args.get(k)}
    ctx.update(show_all_url=url_for('activity', show=1, all=1, **kept),
               show_less_url=url_for('activity', show=1, **kept))
    return render_template('activity.html', **ctx)


# --------------------------------------------------------------------------
# Account and Resort Profile / Account Settings / Notifications
# --------------------------------------------------------------------------
@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    conn, u = db(), current_user()
    if request.method == 'POST':
        action = request.form.get('action')
        f = request.form
        if action == 'profile':
            name = f.get('name', '').strip()
            if len(name) < 2:
                flash('Name is required.', 'danger')
            else:
                conn.execute('UPDATE users SET name=?,phone=? WHERE id=?', (name[:80], f.get('phone', '').strip()[:30], u['id']))
                log('Updated own profile', 'user', u['id'])
                flash('Account information saved.', 'success')
            return redirect(url_for('profile') + '#account')
        elif u['role'] != 'Owner':
            abort(403)
        elif action == 'resort':
            conn.execute('UPDATE resort SET name=?,description=?,phone=?,email=?,address=?,facebook=?,hours=?,policies=?,payment_instructions=?,bank_name=?,bank_account_number=?,gcash_number=? WHERE id=1',
                         (f.get('name', '').strip()[:100] or 'Lazaro Private Resort', f.get('description', '').strip()[:2000], f.get('phone', '').strip()[:40],
                          f.get('email', '').strip()[:120], f.get('address', '').strip()[:200], f.get('facebook', '').strip()[:200], f.get('hours', '').strip()[:120],
                          f.get('policies', '').strip()[:2000], f.get('payment_instructions', '').strip()[:1000],
                          f.get('bank_name', '').strip()[:100], f.get('bank_account_number', '').strip()[:80],
                          f.get('gcash_number', '').strip()[:40]))
            if f.get('clear_payment_qr'):
                conn.execute('UPDATE resort SET payment_qr=? WHERE id=1', ('',))
            qr = request.files.get('payment_qr')
            if qr and qr.filename:
                fn = save_image(qr)
                if not fn:
                    flash('The payment QR must be a JPG, PNG, or WEBP image.', 'danger')
                    return redirect(url_for('profile') + '#resort')
                conn.execute('UPDATE resort SET payment_qr=? WHERE id=1', (fn,))
            for field, col in (('cover_image', 'cover_image'),):
                up = request.files.get(field)
                if up and up.filename:
                    fn = save_image(up)
                    if fn:
                        conn.execute(f'UPDATE resort SET {col}=? WHERE id=1', (fn,))
                    else:
                        flash('Images must be JPG, PNG, or WEBP.', 'danger')
                        return redirect(url_for('profile') + '#resort')
            log('Updated resort information', 'resort', 1)
            flash('Resort information saved.', 'success')
            return redirect(url_for('profile') + '#resort')
        elif action == 'banner_save':
            banners_existing = conn.execute('SELECT id FROM resort_photos WHERE category=?', (BANNER_CATEGORY,)).fetchall()
            updated = 0
            for b in banners_existing:
                key = f"caption_{b['id']}"
                if key in f:
                    conn.execute('UPDATE resort_photos SET caption=? WHERE id=?', (f.get(key, '').strip()[:120], b['id']))
                    updated += 1
            uploads = [up for up in request.files.getlist('image') if up and up.filename]
            added = 0
            for up in uploads:
                fn = save_image(up)
                if fn:
                    conn.execute('INSERT INTO resort_photos(filename,caption,category,uploaded_by,created_at) VALUES(?,?,?,?,?)',
                                 (fn, f.get('caption', '').strip()[:120], BANNER_CATEGORY, u['id'], now()))
                    added += 1
            log('Saved homepage pictures', 'photo')
            if added:
                flash(f"Homepage pictures saved ({added} added).", 'success')
            else:
                flash('Homepage picture captions saved.', 'success')
            return redirect(url_for('profile') + '#banners')
        elif action == 'photo_upload':
            uploads = [u for u in request.files.getlist('image') if u and u.filename]
            if not uploads:
                flash('Choose an image to upload.', 'danger')
            else:
                cat = f.get('category') if f.get('category') in PHOTO_CATEGORIES else 'Resort Photos'
                desc = f.get('description', '').strip()[:240]
                added = 0
                for up in uploads:
                    fn = save_image(up)
                    if not fn:
                        continue
                    conn.execute('INSERT INTO resort_photos(filename,caption,description,category,uploaded_by,created_at) VALUES(?,?,?,?,?,?)',
                                 (fn, f.get('caption', '').strip()[:120], desc, cat, u['id'], now()))
                    added += 1
                if added:
                    log('Uploaded resort photo', 'photo')
                    if cat == BANNER_CATEGORY:
                        flash(f"{added} homepage {'picture' if added == 1 else 'pictures'} added.", 'success')
                    else:
                        flash(f"{added} photo{'s' if added != 1 else ''} uploaded.", 'success')
                else:
                    flash('Use JPG, PNG, or WEBP images only.', 'danger')
            return redirect(url_for('profile') + ('#banners' if f.get('category') == BANNER_CATEGORY else '#photos'))
        elif action == 'photo_delete':
            ph = conn.execute('SELECT filename FROM resort_photos WHERE id=?', (f.get('id', type=int),)).fetchone()
            if ph:
                conn.execute('DELETE FROM resort_photos WHERE id=?', (f.get('id', type=int),))
                try:
                    os.remove(os.path.join(UPLOAD_DIR, ph['filename']))
                except OSError:
                    pass
                log('Deleted resort photo', 'photo')
                flash('Photo deleted.', 'success')
            return redirect(url_for('profile') + ('#banners' if f.get('back') == 'banners' else '#photos'))
        return redirect(url_for('profile'))
    allp = conn.execute('SELECT * FROM resort_photos ORDER BY created_at DESC').fetchall()
    return render_template('profile.html', photos=[p for p in allp if p['category'] != BANNER_CATEGORY], banners=[p for p in allp if p['category'] == BANNER_CATEGORY],
                           photo_categories=[c for c in PHOTO_CATEGORIES if c != BANNER_CATEGORY], staff_count=conn.execute("SELECT COUNT(*) FROM users WHERE role='Staff'").fetchone()[0])


@app.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    u = current_user()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'password':
            cur, new, conf = request.form.get('current_password', ''), request.form.get('new_password', ''), request.form.get('confirm_password', '')
            if not check_password_hash(u['password_hash'], cur):
                flash('Your current password is incorrect.', 'danger')
            elif len(new) < 8:
                flash('The new password must be at least 8 characters.', 'danger')
            elif new != conf:
                flash('The new password and confirmation do not match.', 'danger')
            else:
                new_hash = generate_password_hash(new)
                db().execute('UPDATE users SET password_hash=? WHERE id=?', (new_hash, u['id']))
                session['fp'] = password_fingerprint({'password_hash': new_hash})
                g.pop('current_user', None)
                log('Changed own password', 'user', u['id'])
                flash('Password updated.', 'success')
        elif action == 'backup' and u['role'] == 'Owner':
            name = backup_db('manual')
            log('Created database backup', 'system', 0, name)
            flash(f'Database backup created: backups/{name}', 'success')
        elif action == 'email_save' and u['role'] == 'Owner':
            cur_mail = mail_config()
            provider = (request.form.get('email_provider') or 'smtp').strip().lower()
            if provider not in ('smtp', 'resend'):
                provider = 'smtp'
            updates = {
                'EMAIL_PROVIDER': provider,
                'MAIL_SERVER': (request.form.get('mail_server') or 'smtp.gmail.com').strip(),
                'MAIL_PORT': str(request.form.get('mail_port') or '587').strip(),
                'MAIL_USERNAME': (request.form.get('mail_username') or '').strip(),
                'MAIL_USE_TLS': 'True' if request.form.get('mail_use_tls') else 'False',
                'MAIL_FROM_NAME': (request.form.get('mail_from_name') or 'Lazaro Private Resort').strip(),
                'RESEND_FROM': (request.form.get('resend_from') or '').strip(),
            }
            new_pw = (request.form.get('mail_password') or '').strip()
            if new_pw:
                updates['MAIL_PASSWORD'] = new_pw
            elif cur_mail['password']:
                updates['MAIL_PASSWORD'] = cur_mail['password']
            new_key = (request.form.get('resend_api_key') or '').strip()
            if new_key:
                updates['RESEND_API_KEY'] = new_key
            elif cur_mail['api_key']:
                updates['RESEND_API_KEY'] = cur_mail['api_key']
            _save_env_keys(updates)
            log('Updated email delivery configuration', 'system', 0, f'provider={provider}')
            if mail_configured():
                flash('Email settings saved and active.', 'success')
            else:
                flash('Email settings saved, but required credentials (App Password or API Key) are still missing.', 'warning')
        elif action == 'email_test' and u['role'] == 'Owner':
            target = deliverable_email(request.form.get('test_email') or u['email'] or RESORT_EMAIL)
            if not mail_configured():
                flash('Save valid SMTP or Resend credentials first before sending a test email.', 'danger')
            elif not target:
                flash('Enter a valid recipient email address for the test.', 'danger')
            else:
                ok = send_email(
                    target,
                    'Lazaro Private Resort — Email Delivery Test',
                    f'Hello,\n\nThis is a live email test sent from Lazaro Private Resort at {now()}.\n\nEmail notifications are working!',
                )
                if ok:
                    flash(f'Test email sent successfully to {target}.', 'success')
                else:
                    detail = f' ({_LAST_MAIL_ERROR})' if _LAST_MAIL_ERROR else ''
                    flash(f'Test email failed{detail}. Check your SMTP server, port, and App Password.', 'danger')
        else:
            abort(403)
        return redirect(url_for('settings'))
    backups = sorted(os.listdir(BACKUP_DIR), reverse=True)[:5] if u['role'] == 'Owner' and os.path.isdir(BACKUP_DIR) else []
    mc = mail_config()
    mail_state = {
        'ready': mail_configured(),
        'provider': mc['provider'],
        'server': mc['server'] or 'smtp.gmail.com',
        'port': mc['port'],
        'username': mc['username'] or (resort_row()['email'] or RESORT_EMAIL if resort_row() else RESORT_EMAIL),
        'use_tls': mc['use_tls'],
        'from_name': mc['from_name'] or 'Lazaro Private Resort',
        'from_email': mc['from_email'],
        'has_password': bool(mc['password'] and 'your' not in mc['password'].lower()),
        'has_api_key': bool(mc['api_key'] and 'your' not in mc['api_key'].lower()),
    }
    return render_template('settings.html', backups=backups, mail_state=mail_state, resort_email=RESORT_EMAIL)


@app.route('/notifications', methods=['GET', 'POST'])
@login_required
def notifications():
    conn, u = db(), current_user()
    if request.method == 'POST':
        if request.form.get('action') == 'all':
            conn.execute('UPDATE notifications SET is_read=1 WHERE recipient_id=?', (u['id'],))
        else:
            conn.execute('UPDATE notifications SET is_read=1 WHERE id=? AND recipient_id=?', (request.form.get('id', type=int), u['id']))
        return redirect(safe_next(url_for('notifications')))
    cats = ['Bookings', 'Payments', 'Maintenance', 'Arrivals']
    f = request.args.get('f', 'all')
    if f not in ['all', 'unread'] + cats:
        f = 'all'
    sql, args = 'SELECT * FROM notifications WHERE recipient_id=?', [u['id']]
    if f == 'unread':
        sql += ' AND is_read=0'
    elif f in cats:
        sql += ' AND category=?'; args.append(f)
    rows = conn.execute(sql + ' ORDER BY created_at DESC, id DESC LIMIT 100', args).fetchall()
    counts = {r['category']: r['n'] for r in conn.execute(
        'SELECT category, COUNT(*) n FROM notifications WHERE recipient_id=? AND is_read=0 GROUP BY category', (u['id'],)).fetchall()}
    # group by day: Today / Yesterday / Earlier
    groups, today_d = {}, today()
    for r in rows:
        try:
            days = (today_d - datetime.strptime(str(r['created_at'])[:10], '%Y-%m-%d').date()).days
        except ValueError:
            days = 99
        label = 'Today' if days <= 0 else 'Yesterday' if days == 1 else 'Earlier'
        groups.setdefault(label, []).append(r)
    ordered = [(k, groups[k]) for k in ('Today', 'Yesterday', 'Earlier') if k in groups]
    return render_template('notifications.html', groups=ordered, total=len(rows), f=f, cats=cats, counts=counts)


@app.route('/notifications/summary')
@login_required
def notifications_summary():
    """Tiny JSON used by the bell to refresh its badge without a page reload."""
    try:
        process_stay_timers()
    except DB_ERROR:
        pass
    u = current_user()
    n = db().execute('SELECT COUNT(*) n FROM notifications WHERE recipient_id=? AND is_read=0', (u['id'],)).fetchone()['n']
    resp = jsonify(unread=n)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/notifications/<int:nid>/open')
@login_required
def notification_open(nid):
    conn, u = db(), current_user()
    n = conn.execute('SELECT * FROM notifications WHERE id=? AND recipient_id=?', (nid, u['id'])).fetchone()
    if not n:
        abort(404)
    conn.execute('UPDATE notifications SET is_read=1 WHERE id=?', (nid,))
    if n['related_type'] == 'reservation' and conn.execute('SELECT 1 FROM reservations WHERE id=?', (n['related_id'],)).fetchone():
        return redirect(url_for('reservation_detail', rid=n['related_id']))
    if n['related_type'] == 'maintenance':
        target = url_for('maintenance')
        if conn.execute('SELECT 1 FROM maintenance WHERE id=?', (n['related_id'],)).fetchone():
            target = url_for('maintenance', record=n['related_id']) + f'#issue-{n["related_id"]}'
        return redirect(target)
    return redirect(url_for('notifications'))


# retired pages now redirect to their new home
@app.route('/pictures')
@login_required
def pictures():
    return redirect(url_for('profile') + '#photos')


@app.route('/favorites')
@app.route('/ongoing')
@login_required
def retired_pages():
    return redirect(url_for('dashboard'))


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
def _error(code, message):
    return render_template('error.html', code=code, message=message), code


@app.errorhandler(400)
def bad_request(e):
    return _error(400, getattr(e, 'description', None) or 'The request could not be processed.')


@app.errorhandler(403)
def forbidden(_):
    return _error(403, 'You do not have permission to open this page.')


@app.errorhandler(404)
def missing(_):
    return _error(404, 'The page or record you are looking for was not found.')


@app.errorhandler(413)
def too_large(_):
    return _error(413, 'That file is too large. Images must be 10 MB or smaller.')


@app.errorhandler(500)
def server_error(e):
    # Keep the friendly page, but leave a real traceback in the server log so
    # the next failure can be diagnosed without guessing from a screenshot.
    original = getattr(e, 'original_exception', None) or e
    app.logger.error('Unhandled server error on %s', request.full_path,
                     exc_info=(type(original), original, original.__traceback__))
    return _error(500, 'Something went wrong on our side. Your data was not changed. Please try again.')


_STAY_TIMER_THREAD = None


def start_stay_timer_scheduler():
    """Run process_stay_timers() every 60s in a background daemon thread."""
    global _STAY_TIMER_THREAD
    if os.environ.get('LAZARO_DISABLE_BG_THREADS') == '1' or app.config.get('TESTING'):
        return None
    if os.environ.get('FLASK_DEBUG') == '1' and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return None
    if _STAY_TIMER_THREAD is not None and _STAY_TIMER_THREAD.is_alive():
        return _STAY_TIMER_THREAD
    import threading

    def _loop():
        while True:
            try:
                with app.app_context():
                    process_stay_timers(force=True)
            except Exception:
                app.logger.exception('Background stay timer sweep failed')
            time.sleep(60)

    _STAY_TIMER_THREAD = threading.Thread(target=_loop, daemon=True, name='stay-timer-scheduler')
    _STAY_TIMER_THREAD.start()
    return _STAY_TIMER_THREAD


if os.environ.get('LAZARO_DISABLE_BG_THREADS') != '1' and not app.config.get('TESTING'):
    start_stay_timer_scheduler()


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=int(os.environ.get('PORT', 5000)), debug=os.environ.get('FLASK_DEBUG') == '1')
