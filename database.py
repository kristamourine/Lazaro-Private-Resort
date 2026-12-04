"""Database for Lazaro Private Resort."""
import lazaro_enhancements as enhance
import lazaro_rooms as rooms
import os
import json
import time
import re
import sqlite3
from config import SAFE_BACKUP_DIR, SAFE_BACKUP_KEEP, BACKUP_DIR, DB_PATH, SCHEMA_VERSION, app
from contextlib import contextmanager
from datetime import datetime
from flask import g
from identity_ocr import APP_TZ
from werkzeug.security import generate_password_hash


SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('Owner','Staff')), active INTEGER NOT NULL DEFAULT 1, can_bookings INTEGER DEFAULT 1, can_payments INTEGER DEFAULT 0, can_maintenance INTEGER DEFAULT 1, can_guests INTEGER DEFAULT 1, phone TEXT DEFAULT '', last_login TEXT DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS resort (id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL, description TEXT DEFAULT '', phone TEXT DEFAULT '', email TEXT DEFAULT '', address TEXT DEFAULT '', facebook TEXT DEFAULT '', hours TEXT DEFAULT '', policies TEXT DEFAULT '', cover_image TEXT DEFAULT '', logo TEXT DEFAULT '', payment_instructions TEXT DEFAULT '', bank_name TEXT DEFAULT '', bank_account_number TEXT DEFAULT '', gcash_number TEXT DEFAULT '', payment_qr TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS accommodations (id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, description TEXT DEFAULT '', price REAL NOT NULL DEFAULT 0, price_unit TEXT NOT NULL DEFAULT 'per booking', capacity INTEGER NOT NULL DEFAULT 1, amenities TEXT DEFAULT '', image TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'Available', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS guests (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL, facebook TEXT DEFAULT '', created_at TEXT NOT NULL, dob TEXT DEFAULT '', address TEXT DEFAULT '', id_number TEXT DEFAULT '', id_type TEXT DEFAULT '', id_expiry TEXT DEFAULT '', identity_verified_at TEXT DEFAULT '', identity_verification_id INTEGER, UNIQUE(email, phone));
CREATE TABLE IF NOT EXISTS identity_verifications (id INTEGER PRIMARY KEY, verify_key TEXT UNIQUE NOT NULL, guest_id INTEGER REFERENCES guests(id), status TEXT NOT NULL DEFAULT 'Started', stage TEXT NOT NULL DEFAULT 'upload', id_type TEXT DEFAULT '', full_name TEXT DEFAULT '', dob TEXT DEFAULT '', address TEXT DEFAULT '', id_number TEXT DEFAULT '', expiry TEXT DEFAULT '', age INTEGER DEFAULT 0, id_descriptor TEXT DEFAULT '', selfie_descriptor TEXT DEFAULT '', match_score REAL DEFAULT 0, consent INTEGER DEFAULT 0, is_demo INTEGER DEFAULT 0, scan_attempts INTEGER DEFAULT 0, face_attempts INTEGER DEFAULT 0, failure_reason TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, verified_at TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS reservations (id INTEGER PRIMARY KEY, reference TEXT UNIQUE NOT NULL, guest_id INTEGER NOT NULL REFERENCES guests(id), accommodation_id INTEGER NOT NULL REFERENCES accommodations(id), checkin TEXT NOT NULL, checkout TEXT DEFAULT '', booking_type TEXT DEFAULT 'Overnight', guests_count INTEGER NOT NULL, amount REAL NOT NULL DEFAULT 0, down_payment REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'Pending', payment_status TEXT NOT NULL DEFAULT 'Unpaid', message TEXT DEFAULT '', decline_reason TEXT DEFAULT '', internal_note TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS payments (id INTEGER PRIMARY KEY, reservation_id INTEGER NOT NULL REFERENCES reservations(id), amount REAL NOT NULL, method TEXT NOT NULL, reference_note TEXT DEFAULT '', reference_image TEXT DEFAULT '', payment_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'Verified', verified_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS maintenance (id INTEGER PRIMARY KEY, reference TEXT UNIQUE NOT NULL, accommodation_id INTEGER REFERENCES accommodations(id), facility TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL, priority TEXT NOT NULL DEFAULT 'Normal', status TEXT NOT NULL DEFAULT 'Pending', reporter_id INTEGER REFERENCES users(id), assigned_to INTEGER REFERENCES users(id), resolution TEXT DEFAULT '', reported_at TEXT NOT NULL, resolved_at TEXT DEFAULT '', updated_by INTEGER REFERENCES users(id), updated_at TEXT DEFAULT '', blocks_accommodation INTEGER NOT NULL DEFAULT 0, photo TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY, recipient_id INTEGER REFERENCES users(id), category TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, related_type TEXT DEFAULT '', related_id INTEGER DEFAULT 0, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS favorites (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), target_type TEXT NOT NULL, target_id INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(user_id,target_type,target_id));
CREATE TABLE IF NOT EXISTS activity_logs (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), action TEXT NOT NULL, related_type TEXT DEFAULT '', related_id INTEGER DEFAULT 0, details TEXT DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS resort_photos (id INTEGER PRIMARY KEY, filename TEXT NOT NULL, caption TEXT DEFAULT '', category TEXT NOT NULL DEFAULT 'Resort Photos', uploaded_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL);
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


def now():
    """Consistent Asia/Manila timestamp for every audit and business record."""
    return datetime.now(APP_TZ).strftime('%Y-%m-%d %H:%M:%S')


def _copy_database(dest):
    """Consistent copy of the live database using SQLite's online backup API."""
    folder = os.path.dirname(dest)
    if folder:
        os.makedirs(folder, exist_ok=True)
    src = sqlite3.connect(DB_PATH, timeout=10)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def _db_signature():
    """Row counts used to skip a snapshot when nothing changed since the last one."""
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            counts = []
            for table in ('reservations', 'guests', 'payments', 'activity_logs',
                          'accommodations', 'users', 'maintenance'):
                try:
                    counts.append(conn.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0])
                except sqlite3.Error:
                    counts.append(-1)
            return counts
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _data_weight(path):
    """Row total used to decide which copy deserves the stable 'latest' name."""
    try:
        conn = sqlite3.connect(path)
        try:
            total = 0
            for table in ('reservations', 'guests', 'payments'):
                try:
                    total += conn.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
                except sqlite3.Error:
                    pass
            return total
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def _rotate_safe_backups():
    """Keep the newest SAFE_BACKUP_KEEP dated snapshots; the latest copy always stays."""
    try:
        files = [f for f in os.listdir(SAFE_BACKUP_DIR)
                 if f.startswith('lazaro_resort_') and f.endswith('.db')
                 and f != 'lazaro_resort_latest.db']
        files.sort(key=lambda f: os.path.getmtime(os.path.join(SAFE_BACKUP_DIR, f)), reverse=True)
        for stale in files[SAFE_BACKUP_KEEP:]:
            try:
                os.remove(os.path.join(SAFE_BACKUP_DIR, stale))
            except OSError:
                pass
    except OSError:
        pass


def safe_backup(label='auto', force=False):
    """Snapshot the database outside the project folder.

    Writes a dated copy plus `lazaro_resort_latest.db` (a stable name that can
    be copied back at any time) so losing the project folder never loses the
    bookings. Identical snapshots are skipped unless force=True.
    Returns the new file name, or None when nothing was written.
    """
    if not (os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0):
        return None
    try:
        os.makedirs(SAFE_BACKUP_DIR, exist_ok=True)
    except OSError:
        return None
    marker = os.path.join(SAFE_BACKUP_DIR, 'last_backup.json')
    signature = _db_signature()
    if not force and signature is not None:
        try:
            with open(marker, encoding='utf-8') as fh:
                last = json.load(fh)
        except (OSError, ValueError):
            last = {}
        if (last.get('signature') == signature and last.get('file')
                and os.path.exists(os.path.join(SAFE_BACKUP_DIR, last['file']))):
            return None
    name = f"lazaro_resort_{label}_{datetime.now():%Y%m%d_%H%M%S}.db"
    try:
        _copy_database(os.path.join(SAFE_BACKUP_DIR, name))
    except (OSError, sqlite3.Error):
        return None
    latest = os.path.join(SAFE_BACKUP_DIR, 'lazaro_resort_latest.db')
    try:
        # An empty or freshly seeded database must never replace a fuller copy.
        if not os.path.exists(latest) or _data_weight(DB_PATH) >= _data_weight(latest):
            _copy_database(latest)
    except (OSError, sqlite3.Error):
        pass
    try:
        with open(marker, 'w', encoding='utf-8') as fh:
            json.dump({'file': name, 'signature': signature or [], 'saved_at': now()}, fh)
    except OSError:
        pass
    _rotate_safe_backups()
    return name


def _auto_backup_loop(interval_hours=6.0):
    """Keep snapshotting while the server runs, so a long uptime still gets copies."""
    while True:
        time.sleep(interval_hours * 3600)
        try:
            safe_backup('periodic')
        except Exception:  # never let a backup problem stop the app
            app.logger.exception('Automatic database backup failed')


def backup_db(label='manual'):
    """Copy the live database into backups/ and the outside-the-project folder."""
    name = f"lazaro_resort_{label}_{datetime.now():%Y%m%d_%H%M%S}.db"
    _copy_database(os.path.join(BACKUP_DIR, name))
    safe_backup(label, force=True)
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
        except sqlite3.OperationalError:
            pass
    for table, column in (('notifications', 'message'), ('notifications', 'title'),
                          ('activity_logs', 'details'), ('activity_logs', 'action'),
                          ('audit', 'details'), ('audit', 'action')):
        try:
            for old, new in remap.items():
                if old:
                    conn.execute('UPDATE ' + table + ' SET ' + column + '=REPLACE(' + column + ', ?, ?) WHERE ' + column + ' LIKE ?',
                                 (old, new, '%' + old + '%'))
        except sqlite3.OperationalError:
            pass
        except sqlite3.IntegrityError:
            # Audit rows are append-only (a trigger rejects every UPDATE), so the
            # old reference stays in their recorded text. Never let that stop the
            # migration: the reservations themselves are already renumbered.
            pass


def init_db():
    """Create the database on first run and upgrade older files in place.

    Existing records are never deleted. A backup copy is made before any
    schema upgrade of an existing database.
    """
    existed = os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        has_tables = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        if existed and has_tables and version < SCHEMA_VERSION:
            conn.close()
            backup_db(f'before_upgrade_v{SCHEMA_VERSION}')
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        conn.execute("""CREATE TABLE IF NOT EXISTS manual_id_reviews (
            reservation_id INTEGER PRIMARY KEY REFERENCES reservations(id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'ID Not Confirmed',
            fields TEXT NOT NULL, front BLOB, back BLOB,
            reviewed_by INTEGER, reviewed_at TEXT, remarks TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL)""")
        # additive migrations for databases created by earlier versions
        for key in ('last_name','given_name','middle_name','suffix'):
            _add_column(conn, 'identity_verifications', key, "TEXT DEFAULT ''")
        _add_column(conn, 'manual_id_reviews', 'resubmit_hash', "TEXT DEFAULT ''")
        _add_column(conn, 'manual_id_reviews', 'resubmit_until', "INTEGER DEFAULT 0")
        conn.execute('CREATE TABLE IF NOT EXISTS manual_id_corrections (id INTEGER PRIMARY KEY, reservation_id INTEGER NOT NULL, staff_id INTEGER NOT NULL, old_fields TEXT NOT NULL, new_fields TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL)')
        for key in ('phone', 'backup_email', 'last_login'):
            _add_column(conn, 'users', key, "TEXT DEFAULT ''")
        _add_column(conn, 'password_reset_codes', 'salt', "TEXT DEFAULT ''")
        _add_column(conn, 'password_reset_codes', 'channel', "TEXT DEFAULT 'email'")
        _add_column(conn, 'password_reset_codes', 'last_sent_at', "TEXT DEFAULT ''")
        for key in ('logo', 'payment_instructions', 'bank_name', 'bank_account_number', 'gcash_number', 'payment_qr'):
            _add_column(conn, 'resort', key, "TEXT DEFAULT ''")
        _add_column(conn, 'maintenance', 'updated_by', 'INTEGER')
        _add_column(conn, 'maintenance', 'updated_at', "TEXT DEFAULT ''")
        _add_column(conn, 'maintenance', 'blocks_accommodation', 'INTEGER NOT NULL DEFAULT 0')
        _add_column(conn, 'maintenance', 'photo', "TEXT DEFAULT ''")
        # v7: guest identity data prefilled from the OCR/face verification wizard.
        for key in ('dob', 'address', 'id_number', 'id_type', 'id_expiry', 'identity_verified_at'):
            _add_column(conn, 'guests', key, "TEXT DEFAULT ''")
        _add_column(conn, 'guests', 'identity_verification_id', 'INTEGER')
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


def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys = ON')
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
