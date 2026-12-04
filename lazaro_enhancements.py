import math
import re
import secrets
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Blueprint, Response, abort, flash, redirect, render_template,
                   request, url_for)

bp = Blueprint('enh', __name__)
lz = None  # set by register(): the original app module

STATUS_LABELS = {
    'Pending': 'Pending',
    'Confirmed': 'Confirmed',
    'Checked-in': 'Checked-in',
    'Checked-out': 'Completed',
    'Declined': 'Rejected',
    'Cancelled': 'Cancelled',
}
STAY_END = "COALESCE(NULLIF(r.checkout,''), date(r.checkin,'+1 day'))"

SCHEMA = '''
CREATE TABLE IF NOT EXISTS login_activity (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    actor_name TEXT DEFAULT '',
    role TEXT DEFAULT '',
    event TEXT NOT NULL,
    email TEXT DEFAULT '',
    ip TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS booking_status_history (
    id INTEGER PRIMARY KEY,
    reservation_id INTEGER NOT NULL REFERENCES reservations(id),
    from_status TEXT DEFAULT '',
    to_status TEXT NOT NULL,
    changed_by INTEGER REFERENCES users(id),
    changed_at TEXT NOT NULL,
    reason TEXT DEFAULT '',
    email_sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY,
    receipt_no TEXT UNIQUE NOT NULL,
    payment_id INTEGER NOT NULL UNIQUE REFERENCES payments(id),
    reservation_id INTEGER NOT NULL REFERENCES reservations(id),
    guest_name TEXT DEFAULT '',
    guest_email TEXT DEFAULT '',
    guest_phone TEXT DEFAULT '',
    reference TEXT DEFAULT '',
    reference_image TEXT DEFAULT '',
    accommodation TEXT DEFAULT '',
    checkin TEXT DEFAULT '',
    checkout TEXT DEFAULT '',
    booking_type TEXT DEFAULT '',
    guests_count INTEGER DEFAULT 0,
    total_amount REAL NOT NULL DEFAULT 0,
    amount_paid REAL NOT NULL DEFAULT 0,
    balance REAL NOT NULL DEFAULT 0,
    payment_status TEXT DEFAULT '',
    payment_date TEXT DEFAULT '',
    payment_method TEXT DEFAULT '',
    resort_name TEXT DEFAULT '',
    resort_address TEXT DEFAULT '',
    resort_phone TEXT DEFAULT '',
    resort_email TEXT DEFAULT '',
    issued_at TEXT NOT NULL,
    issued_by INTEGER REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    payment_id INTEGER NOT NULL REFERENCES payments(id),
    reservation_id INTEGER NOT NULL REFERENCES reservations(id),
    amount REAL NOT NULL,
    reason TEXT DEFAULT '',
    refund_date TEXT NOT NULL,
    recorded_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'General',
    quantity REAL NOT NULL DEFAULT 0 CHECK(quantity >= 0),
    unit TEXT NOT NULL DEFAULT 'pcs',
    low_stock_threshold REAL NOT NULL DEFAULT 5,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory_transactions (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES inventory_items(id),
    change_qty REAL NOT NULL,
    balance_after REAL NOT NULL,
    tx_type TEXT NOT NULL DEFAULT 'Adjustment',
    note TEXT DEFAULT '',
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);
'''

INDEXES = '''
CREATE INDEX IF NOT EXISTS idx_login_activity_created ON login_activity(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_login_activity_event ON login_activity(event, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_status_hist_res ON booking_status_history(reservation_id, changed_at DESC);
CREATE INDEX IF NOT EXISTS idx_receipts_res ON receipts(reservation_id);
CREATE INDEX IF NOT EXISTS idx_refunds_payment ON refunds(payment_id);
CREATE INDEX IF NOT EXISTS idx_inventory_tx_item ON inventory_transactions(item_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_idem ON payments(idempotency_key)
    WHERE idempotency_key IS NOT NULL AND idempotency_key <> '';
'''

TRIGGERS = '''
CREATE TRIGGER IF NOT EXISTS trg_no_overlap_insert
BEFORE INSERT ON reservations
WHEN NEW.status IN ('Confirmed','Checked-in') AND EXISTS (
    SELECT 1 FROM reservations r
    WHERE r.accommodation_id = NEW.accommodation_id
      AND r.status IN ('Confirmed','Checked-in')
      AND NEW.checkin < COALESCE(NULLIF(r.checkout,''), date(r.checkin,'+1 day'))
      AND COALESCE(NULLIF(NEW.checkout,''), date(NEW.checkin,'+1 day')) > r.checkin
)
BEGIN SELECT RAISE(ABORT, 'Dates overlap a confirmed booking for this accommodation.'); END;

CREATE TRIGGER IF NOT EXISTS trg_no_overlap_update
BEFORE UPDATE OF status, checkin, checkout, accommodation_id ON reservations
WHEN NEW.status IN ('Confirmed','Checked-in') AND EXISTS (
    SELECT 1 FROM reservations r
    WHERE r.accommodation_id = NEW.accommodation_id
      AND r.id <> NEW.id
      AND r.status IN ('Confirmed','Checked-in')
      AND NEW.checkin < COALESCE(NULLIF(r.checkout,''), date(r.checkin,'+1 day'))
      AND COALESCE(NULLIF(NEW.checkout,''), date(NEW.checkin,'+1 day')) > r.checkin
)
BEGIN SELECT RAISE(ABORT, 'Dates overlap a confirmed booking for this accommodation.'); END;

CREATE TRIGGER IF NOT EXISTS trg_inventory_nonnegative
BEFORE UPDATE OF quantity ON inventory_items
WHEN NEW.quantity < 0
BEGIN SELECT RAISE(ABORT, 'Stock quantity cannot be negative.'); END;

CREATE TRIGGER IF NOT EXISTS trg_refund_positive
BEFORE INSERT ON refunds
WHEN NEW.amount <= 0
BEGIN SELECT RAISE(ABORT, 'Refund amount must be positive.'); END;

CREATE TRIGGER IF NOT EXISTS trg_activity_append_only_update
BEFORE UPDATE ON activity_logs
BEGIN SELECT RAISE(ABORT, 'Audit records cannot be modified.'); END;
CREATE TRIGGER IF NOT EXISTS trg_activity_append_only_delete
BEFORE DELETE ON activity_logs
BEGIN SELECT RAISE(ABORT, 'Audit records cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_login_activity_append_only_update
BEFORE UPDATE ON login_activity
BEGIN SELECT RAISE(ABORT, 'Login activity records cannot be modified.'); END;
CREATE TRIGGER IF NOT EXISTS trg_login_activity_append_only_delete
BEFORE DELETE ON login_activity
BEGIN SELECT RAISE(ABORT, 'Login activity records cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_status_history_append_only_update
BEFORE UPDATE OF from_status, to_status, changed_by, changed_at, reason ON booking_status_history
BEGIN SELECT RAISE(ABORT, 'Status history records cannot be modified.'); END;
CREATE TRIGGER IF NOT EXISTS trg_status_history_append_only_delete
BEFORE DELETE ON booking_status_history
BEGIN SELECT RAISE(ABORT, 'Status history records cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_receipts_append_only_update
BEFORE UPDATE OF receipt_no, payment_id, amount_paid, total_amount, balance ON receipts
BEGIN SELECT RAISE(ABORT, 'Receipts cannot be modified.'); END;
CREATE TRIGGER IF NOT EXISTS trg_receipts_append_only_delete
BEFORE DELETE ON receipts
BEGIN SELECT RAISE(ABORT, 'Receipts cannot be deleted.'); END;
CREATE TRIGGER IF NOT EXISTS trg_inventory_tx_append_only_update
BEFORE UPDATE ON inventory_transactions
BEGIN SELECT RAISE(ABORT, 'Inventory transactions cannot be modified.'); END;
CREATE TRIGGER IF NOT EXISTS trg_inventory_tx_append_only_delete
BEFORE DELETE ON inventory_transactions
BEGIN SELECT RAISE(ABORT, 'Inventory transactions cannot be deleted.'); END;
'''


# ---------------------------------------------------------------------------
# Migration + small helpers
# ---------------------------------------------------------------------------
def _add_column(conn, table, name, ddl):
    cols = [r[1] for r in conn.execute('PRAGMA table_info({})'.format(table))]
    if name not in cols:
        conn.execute('ALTER TABLE {} ADD COLUMN {} {}'.format(table, name, ddl))


def migrate(conn):
    """Add all enhancement structures. Safe to run repeatedly."""
    conn.executescript(SCHEMA)
    _add_column(conn, 'payments', 'idempotency_key', "TEXT DEFAULT ''")
    _add_column(conn, 'payments', 'reference_image', "TEXT DEFAULT ''")
    _add_column(conn, 'receipts', 'reference_image', "TEXT DEFAULT ''")
    _add_column(conn, 'users', 'can_inventory', 'INTEGER DEFAULT 0')
    _add_column(conn, 'refunds', 'status', "TEXT NOT NULL DEFAULT 'Completed'")
    _add_column(conn, 'refunds', 'method', "TEXT DEFAULT ''")
    _add_column(conn, 'refunds', 'reference_no', "TEXT DEFAULT ''")
    _add_column(conn, 'refunds', 'proof_image', "TEXT DEFAULT ''")
    conn.executescript(INDEXES)
    conn.executescript(TRIGGERS)


def register(app, app_module):
    global lz
    lz = app_module
    app.register_blueprint(bp)
    app.jinja_env.globals.update(
        status_label=status_label,
        receipt_for_payment=receipt_for_payment,
        receipt_for_reservation=receipt_for_reservation,
    )


def status_label(value):
    return STATUS_LABELS.get(value or '', value or '')


def _conn():
    return lz.db()


def _user():
    return lz.current_user()


def audit(action, related_type='', related_id=0, details=''):
    u = _user()
    _conn().execute(
        'INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) VALUES(?,?,?,?,?,?)',
        (u['id'] if u else None, action, related_type, related_id, str(details or '')[:500], lz.now()))


def log_login(event, user=None, email=''):
    conn = _conn()
    actor = user or _user()
    conn.execute(
        '''INSERT INTO login_activity(user_id,actor_name,role,event,email,ip,created_at)
           VALUES(?,?,?,?,?,?,?)''',
        (actor['id'] if actor else None,
         (actor['name'] if actor else ''),
         (actor['role'] if actor else 'Unknown'),
         event,
         (email or (actor['email'] if actor else ''))[:160],
         (request.remote_addr if request else '')[:64] if request else '',
         lz.now()))


def on_status_change(conn, reservation_id, from_status, to_status, reason=''):
    """Write the immutable status transition record + audit entry."""
    conn.execute(
        '''INSERT INTO booking_status_history(reservation_id,from_status,to_status,changed_by,changed_at,reason)
           VALUES(?,?,?,?,?,?)''',
        (reservation_id, from_status or '', to_status,
         _user()['id'] if _user() else None, lz.now(), (reason or '')[:300]))
    audit('Changed booking status', 'reservation', reservation_id,
          '{} -> {}{}'.format(status_label(from_status), status_label(to_status),
                              (' | ' + reason) if reason else ''))


def notify_status_email(reservation_id, to_status, force=False):
    """Send the guest + resort emails for a status change; mark the history row once handled.

    force=True is used by the owner's manual "Resend status email" action: it
    re-sends the newest row for this status even if it was already marked sent.
    """
    conn = _conn()
    row = conn.execute(
        '''SELECT h.*, r.reference FROM booking_status_history h
           JOIN reservations r ON r.id=h.reservation_id
           WHERE h.reservation_id=? AND h.to_status=?'''
        + ('' if force else ' AND h.email_sent=0') +
        ' ORDER BY h.id DESC LIMIT 1', (reservation_id, to_status)).fetchone()
    if not row:
        return False
    r = lz.booking_view(row['reference'])
    if not r:
        return False
    guest_email = lz.deliverable_email(r['email'])
    site = lz.resort_row()
    resort_name = (site['name'] if site else '') or 'Lazaro Private Resort'
    subject = '{} - booking {} is {}'.format(resort_name, r['reference'], status_label(to_status).lower())
    lines = [
        'Dear {},'.format(r['guest_name']),
        '',
        ('Your booking with {} is confirmed. We look forward to welcoming you!'.format(resort_name)
         if to_status == 'Confirmed' else 'Your booking status has been updated.'),
        '',
        'Booking reference: {}'.format(r['reference']),
        'Accommodation: {}'.format(r['accommodation']),
        'New status: {}'.format(status_label(to_status)),
    ]
    if to_status == 'Confirmed':
        try:
            _, ptype, amount, dates, _, pay = lz._booking_email_details(r)
            lines += ['', 'Stay type: {}'.format(ptype), dates, 'Total amount: {}'.format(amount)]
            if pay:
                lines += ['', 'Payment options:', pay]
        except Exception:
            pass  # the essential confirmation details above are already present
    if row['reason'] and to_status in ('Declined', 'Cancelled'):
        lines += ['Reason: {}'.format(row['reason'])]
    lines += ['', 'You can track your booking on our website with your reference and contact detail.', '', '- ' + resort_name]

    # Keep the resort inbox informed of every status change (including confirmations).
    resort_body = (
        'Booking status updated.\n\nReference: {}\nGuest: {}\nNew status: {}\n\n'
        'Open the dashboard for details.'.format(
            r['reference'], r['guest_name'], status_label(to_status)))
    resort_ok = bool(lz.notify_resort_by_email(subject, resort_body))
    if not resort_ok:
        audit('Resort copy not delivered', 'reservation', reservation_id,
              'Could not email the resort inbox about {}.'.format(status_label(to_status)))
    ok = False
    if guest_email:
        ok = bool(lz.send_email(guest_email, subject, '\n'.join(lines)))
    if ok:
        conn.execute('UPDATE booking_status_history SET email_sent=1 WHERE id=?', (row['id'],))
        audit('Status email delivered', 'reservation', reservation_id,
              '{} notification delivered to {}.'.format(status_label(to_status), guest_email))
    else:
        detail = 'Guest notification for {} was not delivered'.format(status_label(to_status))
        if not guest_email:
            detail += ' (no valid guest email on file)'
        elif not lz.mail_configured():
            detail += ' (mail is not configured)'
        audit('Status email not delivered', 'reservation', reservation_id, detail)
        # Keep email_sent=0: the failed notification remains visible and retryable.
    return bool(ok)


def receipt_number(conn):
    prefix = 'RCP-{}-'.format(lz.now()[:10].replace('-', ''))
    for _ in range(50):
        candidate = prefix + secrets.token_hex(2).upper()
        if not conn.execute('SELECT 1 FROM receipts WHERE receipt_no=?', (candidate,)).fetchone():
            return candidate
    raise RuntimeError('Could not create a unique receipt number')


def generate_receipt(payment_id, conn=None):
    """Create exactly one receipt for a verified payment; return its id."""
    conn = conn or _conn()
    existing = conn.execute('SELECT id FROM receipts WHERE payment_id=?', (payment_id,)).fetchone()
    if existing:
        return existing['id']
    row = conn.execute(
        '''SELECT p.*, r.reference, r.checkin, r.checkout, r.booking_type, r.guests_count,
                  r.amount booking_amount, g.name guest_name, g.email guest_email, g.phone guest_phone,
                  a.name accommodation, s.name resort_name, s.address resort_address,
                  s.phone resort_phone, s.email resort_email
           FROM payments p
           JOIN reservations r ON r.id=p.reservation_id
           JOIN guests g ON g.id=r.guest_id
           JOIN accommodations a ON a.id=r.accommodation_id
           LEFT JOIN resort s ON s.id=1
           WHERE p.id=?''', (payment_id,)).fetchone()
    if not row:
        return None
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount),0) n FROM payments WHERE reservation_id=? AND status='Verified'",
        (row['reservation_id'],)).fetchone()['n']
    refunded = conn.execute(
        'SELECT COALESCE(SUM(amount),0) n FROM refunds WHERE reservation_id=?',
        (row['reservation_id'],)).fetchone()['n']
    net = max(0.0, float(paid) - float(refunded))
    balance = max(0.0, float(row['booking_amount']) - net)
    if refunded > 0:
        payment_status = 'Refunded' if net <= 0.001 else 'Partially Refunded'
    else:
        payment_status = 'Paid' if balance <= 0.001 else 'Partially Paid'
    u = _user()
    cur = conn.execute(
        '''INSERT INTO receipts(receipt_no,payment_id,reservation_id,guest_name,guest_email,guest_phone,
              reference,reference_image,accommodation,checkin,checkout,booking_type,guests_count,total_amount,amount_paid,
              balance,payment_status,payment_date,payment_method,resort_name,resort_address,resort_phone,
              resort_email,issued_at,issued_by)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (receipt_number(conn), payment_id, row['reservation_id'], row['guest_name'], row['guest_email'],
         row['guest_phone'], row['reference'], row['reference_image'] or '', row['accommodation'],
         row['checkin'], row['checkout'], row['booking_type'], row['guests_count'],
         round(float(row['booking_amount']), 2), round(float(row['amount']), 2), round(balance, 2),
         payment_status, row['payment_date'], row['method'],
         row['resort_name'] or 'Lazaro Private Resort', row['resort_address'] or '',
         row['resort_phone'] or '', row['resort_email'] or '', lz.now(), u['id'] if u else None))
    audit('Generated receipt', 'payment', payment_id, 'Receipt for {} / {}'.format(row['reference'], row['method']))
    return cur.lastrowid


def receipt_for_payment(payment_id):
    row = _conn().execute('SELECT * FROM receipts WHERE payment_id=?', (payment_id,)).fetchone()
    return row


def receipt_for_reservation(reservation_id):
    return _conn().execute(
        'SELECT * FROM receipts WHERE reservation_id=? ORDER BY id DESC LIMIT 1', (reservation_id,)).fetchone()


def recompute_payment_status(conn, reservation_id):
    row = conn.execute('SELECT amount,status FROM reservations WHERE id=?', (reservation_id,)).fetchone()
    if not row:
        return
    if (row['status'] or '') == 'Cancelled':
        conn.execute("UPDATE reservations SET payment_status='Unpaid',updated_at=? WHERE id=?", (lz.now(), reservation_id))
        return
    amount = float(row['amount'])
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount),0) n FROM payments WHERE reservation_id=? AND status='Verified'",
        (reservation_id,)).fetchone()['n']
    refunded = conn.execute(
        'SELECT COALESCE(SUM(amount),0) n FROM refunds WHERE reservation_id=?',
        (reservation_id,)).fetchone()['n']
    net = max(0.0, float(paid) - float(refunded))
    status = 'Unpaid' if net <= 0.001 else ('Paid' if net >= amount - 0.001 else 'Partially Paid')
    conn.execute('UPDATE reservations SET payment_status=?,updated_at=? WHERE id=?',
                 (status, lz.now(), reservation_id))


def _date_or_none(value):
    try:
        return date.fromisoformat((value or '')[:10])
    except (TypeError, ValueError):
        return None


def _range_args():
    today = lz.today()
    preset = request.args.get('range', '30d')
    presets = {'today': 0, '7d': 6, '30d': 29, '90d': 89, '12m': 364}
    if preset == 'custom':
        start = _date_or_none(request.args.get('from', ''))
        end = _date_or_none(request.args.get('to', ''))
        if not start or not end:
            start, end = today - timedelta(days=29), today
        if start > end:
            start, end = end, start
        return preset, start, end
    days = presets.get(preset, 29)
    if preset not in presets:
        preset = '30d'
    return preset, today - timedelta(days=days), today


def _page_args(total, per_page=25):
    page = max(1, request.args.get('page', type=int) or 1)
    pages = max(1, int(math.ceil(float(total) / per_page)))
    page = min(page, pages)
    return page, pages, (page - 1) * per_page, per_page


def _query_page(sql, params, count_sql, count_params=None, per_page=25):
    conn = _conn()
    total = conn.execute(count_sql, count_params if count_params is not None else params).fetchone()[0]
    page, pages, offset, limit = _page_args(total, per_page)
    rows = conn.execute(sql + ' LIMIT ? OFFSET ?', [*params, limit, offset]).fetchall()
    return rows, {'page': page, 'pages': pages, 'total': total, 'per_page': per_page}


# ---------------------------------------------------------------------------
# Local decorators (do not depend on app.py at import time)
# ---------------------------------------------------------------------------
def login_only(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        if not _user():
            return redirect(url_for('login', next=request.full_path.rstrip('?')))
        return fn(*a, **kw)
    return wrapped


def owner_only(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        u = _user()
        if not u:
            return redirect(url_for('login', next=request.full_path.rstrip('?')))
        if u['role'] != 'Owner':
            abort(403)
        return fn(*a, **kw)
    return wrapped


def perm_only(perm):
    def deco(fn):
        @wraps(fn)
        def wrapped(*a, **kw):
            u = _user()
            if not u:
                return redirect(url_for('login', next=request.full_path.rstrip('?')))
            if not lz.can(perm):
                abort(403)
            return fn(*a, **kw)
        return wrapped
    return deco


def guest_only(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        from flask import session
        gid = session.get('guest_id')
        guest = _conn().execute('SELECT * FROM guests WHERE id=?', (gid,)).fetchone() if gid else None
        if not guest:
            flash('Enter your booking reference and contact detail to view your booking history.', 'info')
            return redirect(url_for('track'))
        return fn(*a, **kw)
    return wrapped


# ---------------------------------------------------------------------------
# Private access alias
# ---------------------------------------------------------------------------
@bp.route('/admin-access', methods=['GET', 'POST'])
def admin_access():
    """Private Staff/Owner login route. Deliberately not linked from guest pages."""
    return lz.login()


# ---------------------------------------------------------------------------
# Login activity
# ---------------------------------------------------------------------------
@bp.route('/login-activity')
@owner_only
def login_activity():
    conn = _conn()
    today = lz.today().isoformat()
    summary = {
        'total': conn.execute('SELECT COUNT(*) FROM login_activity').fetchone()[0],
        'today': conn.execute('SELECT COUNT(*) FROM login_activity WHERE substr(created_at,1,10)=?', (today,)).fetchone()[0],
        'success': conn.execute("SELECT COUNT(*) FROM login_activity WHERE event='Login success'").fetchone()[0],
        'failed': conn.execute("SELECT COUNT(*) FROM login_activity WHERE event='Login failed'").fetchone()[0],
        'logout': conn.execute("SELECT COUNT(*) FROM login_activity WHERE event='Logout'").fetchone()[0],
    }
    show = request.args.get('show') == '1'
    rows, page = [], {}
    if show:
        where, params = ['1=1'], []
        q = (request.args.get('q') or '').strip()
        role = request.args.get('role', '')
        event = request.args.get('event', '')
        dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
        if q:
            where.append('(actor_name LIKE ? OR email LIKE ? OR ip LIKE ?)')
            params += ['%{}%'.format(q)] * 3
        if role in ('Owner', 'Staff', 'Unknown'):
            where.append('role=?'); params.append(role)
        if event in ('Login success', 'Login failed', 'Logout'):
            where.append('event=?'); params.append(event)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
            where.append('substr(created_at,1,10)>=?'); params.append(dfrom)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
            where.append('substr(created_at,1,10)<=?'); params.append(dto)
        base = 'FROM login_activity WHERE ' + ' AND '.join(where)
        rows, page = _query_page(
            'SELECT * ' + base + ' ORDER BY id DESC', params,
            'SELECT COUNT(*) ' + base, params)
    return render_template('login_activity.html', summary=summary, rows=rows, page=page, show=show,
                           f=request.args, roles=['Owner', 'Staff', 'Unknown'],
                           events=['Login success', 'Login failed', 'Logout'])


@bp.route('/login-activity/<int:lid>')
@owner_only
def login_activity_detail(lid):
    row = _conn().execute('SELECT * FROM login_activity WHERE id=?', (lid,)).fetchone()
    if not row:
        abort(404)
    audit('Viewed login activity detail', 'login_activity', lid)
    return render_template('login_activity_detail.html', row=row)


# ---------------------------------------------------------------------------
# Activity log context (shared by /activity and the combined history hub)
# ---------------------------------------------------------------------------
def activity_context(args, show_key='show', all_key='all', collapsed_limit=5, max_total=6, expanded_limit=None):
    """Build the compact/on-demand activity-log view from request arguments.

    ``show_key`` lets the combined history hub keep the activity reveal separate
    from the booking-history reveal while reusing exactly the same query logic.
    Records are scoped to one month at a time so the list never becomes a very
    long scroll.
    """
    conn = _conn()
    where, params = ['1=1'], []
    uid = args.get('user', type=int)
    if uid:
        where.append('l.user_id=?'); params.append(uid)
    q = (args.get('q') or '').strip()
    if q:
        where.append('(l.action LIKE ? OR l.details LIKE ?)')
        params += ['%{}%'.format(q)] * 2
    dfrom, dto = args.get('from', ''), args.get('to', '')
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
        where.append('substr(l.created_at,1,10)>=?'); params.append(dfrom)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
        where.append('substr(l.created_at,1,10)<=?'); params.append(dto)

    # Month selector: default to a date filter's month, this month when it has
    # activity, otherwise the newest month that has records.
    month_values = [r[0] for r in conn.execute(
        "SELECT DISTINCT substr(created_at,1,7) m FROM activity_logs "
        "WHERE created_at IS NOT NULL AND created_at<>'' ORDER BY m DESC")]
    month_counts = {r['m']: r['n'] for r in conn.execute(
        "SELECT substr(created_at,1,7) m, COUNT(*) n FROM activity_logs "
        "WHERE created_at IS NOT NULL AND created_at<>'' GROUP BY m")}
    requested = args.get('month', '')
    if re.fullmatch(r'\d{4}-\d{2}', requested or ''):
        month = requested
    elif re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
        month = dfrom[:7]
    elif re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
        month = dto[:7]
    else:
        current = lz.today().strftime('%Y-%m')
        month = current if current in month_values else (month_values[0] if month_values else current)
    where.append('substr(l.created_at,1,7)=?'); params.append(month)

    def month_label(value):
        try:
            return datetime.strptime(value, '%Y-%m').strftime('%B %Y')
        except (TypeError, ValueError):
            return value or 'Unknown month'

    months = [{'value': v, 'label': month_label(v), 'count': month_counts.get(v, 0)}
              for v in sorted(set(month_values + [month]), reverse=True)]

    summary = {
        'total': conn.execute('SELECT COUNT(*) FROM activity_logs').fetchone()[0],
        'today': conn.execute('SELECT COUNT(*) FROM activity_logs WHERE substr(created_at,1,10)=?',
                              (lz.today().isoformat(),)).fetchone()[0],
        'users': conn.execute('SELECT COUNT(DISTINCT user_id) FROM activity_logs').fetchone()[0],
    }
    show = args.get(show_key, '1') == '1'
    show_all = args.get(all_key) == '1'
    rows, page, all_rows = [], {}, []
    if show:
        clause = ' AND '.join(where)
        total = conn.execute('SELECT COUNT(*) FROM activity_logs l WHERE ' + clause, params).fetchone()[0]
        # Let callers choose the compact page size and whether expansion is capped.
        display_total = total if max_total is None else min(total, max_total)
        if show_all:
            per_page = expanded_limit if expanded_limit is not None else display_total
        else:
            per_page = collapsed_limit
        pg, pages, offset, limit = _page_args(display_total, max(1, per_page))
        limit = min(limit, max(0, display_total - offset))
        if expanded_limit is not None:
            limit = min(limit, expanded_limit)
        rows = conn.execute(
            'SELECT l.*,u.name username FROM activity_logs l LEFT JOIN users u ON u.id=l.user_id '
            'WHERE ' + clause + ' ORDER BY l.id DESC LIMIT ? OFFSET ?',
            [*params, limit, offset]).fetchall()
        page = {'page': pg, 'pages': pages, 'total': display_total, 'per_page': limit}
        all_rows = conn.execute(
            'SELECT l.*,u.name username FROM activity_logs l LEFT JOIN users u ON u.id=l.user_id '
            'WHERE ' + clause + ' ORDER BY l.id DESC', params).fetchall()
    return {'summary': summary, 'rows': rows, 'all_rows': all_rows, 'page': page, 'show': show, 'show_all': show_all,
            'users': conn.execute('SELECT id,name FROM users ORDER BY name').fetchall(), 'f': args,
            'month': month, 'month_label': month_label(month), 'months': months}


# ---------------------------------------------------------------------------
# Booking history (on demand, separate from the original Reservations page)
# ---------------------------------------------------------------------------
@bp.route('/booking-history')
@login_only
def booking_history():
    conn = _conn()
    summary = {'total': conn.execute('SELECT COUNT(*) FROM reservations').fetchone()[0]}
    for st in lz.STATUSES:
        summary[st] = conn.execute('SELECT COUNT(*) FROM reservations WHERE status=?', (st,)).fetchone()[0]
    # Records are visible by default. The show flag is kept for old bookmarked
    # URLs and for callers that intentionally pass show=0.
    show = request.args.get('show', '1') == '1'
    history_all = request.args.get('all') == '1'
    rows, page = [], {}
    if show:
        where, params = ['1=1'], []
        q = (request.args.get('q') or '').strip()
        status = request.args.get('status', '')
        dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
        if q:
            where.append('(r.reference LIKE ? OR g.name LIKE ? OR a.name LIKE ?)')
            params += ['%{}%'.format(q)] * 3
        if status in lz.STATUSES:
            where.append('r.status=?'); params.append(status)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
            where.append('substr(r.created_at,1,10)>=?'); params.append(dfrom)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
            where.append('substr(r.created_at,1,10)<=?'); params.append(dto)
        base = ('FROM reservations r JOIN guests g ON g.id=r.guest_id '
                'JOIN accommodations a ON a.id=r.accommodation_id WHERE ' + ' AND '.join(where))
        rows, page = _query_page(
            'SELECT r.*,g.name guest_name,a.name accommodation ' + base + ' ORDER BY r.created_at DESC,r.id DESC',
            params, 'SELECT COUNT(*) ' + base, params,
            per_page=(500 if history_all else 5))
    user = lz.current_user()
    can_activity = bool(user and user['role'] == 'Owner')
    tab = request.args.get('tab', 'history')
    if tab not in ('history', 'activity') or (tab == 'activity' and not can_activity):
        tab = 'history'
    def history_url(**extra):
        params = {'show': '1', 'tab': 'history'}
        for key in ('q', 'status', 'from', 'to'):
            value = request.args.get(key, '')
            if value:
                params[key] = value
        if request.args.get('ashow') == '1':
            params['ashow'] = '1'
        params.update(extra)
        return url_for('enh.booking_history', **params)

    def bubble_url(status=''):
        return history_url(**({'all': '1'} if history_all else {}), **({'status': status} if status else {}))

    def activity_url(**extra):
        params = {'ashow': '1', 'tab': 'activity'}
        if show:
            params['show'] = '1'
        for key in ('month', 'user', 'q', 'from', 'to'):
            value = request.args.get(key, '')
            if value:
                params[key] = value
        params.update(extra)
        return url_for('enh.booking_history', **params)

    ctx = {'summary': summary, 'rows': rows, 'page': page, 'show': show,
           'statuses': lz.STATUSES, 'labels': STATUS_LABELS, 'f': request.args,
           'tab': tab, 'can_activity': can_activity,
           'bubble_url': bubble_url, 'history_all': history_all,
           'show_all_url': history_url(all='1'),
           'show_less_url': history_url()}
    if can_activity:
        act = activity_context(request.args, show_key='ashow', all_key='aall')
        ctx.update({'activity_summary': act['summary'], 'activity_rows': act['rows'],
                    'activity_all_rows': act['all_rows'],
                    'activity_page': act['page'], 'activity_show': act['show'],
                    'activity_show_all': act['show_all'], 'activity_users': act['users'],
                    'activity_f': act['f'], 'activity_month': act['month'],
                    'activity_month_label': act['month_label'], 'activity_months': act['months'],
                    'activity_show_all_url': activity_url(aall='1'),
                    'activity_show_less_url': activity_url()})
    return render_template('booking_history.html', **ctx)


# ---------------------------------------------------------------------------
# Payment history + refunds
# ---------------------------------------------------------------------------
def payment_history_context(hub=False):
    """Build the payment-history context shared by /payment-history and /payments."""
    conn = _conn()
    paid = conn.execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='Verified'").fetchone()['n']
    refunded = conn.execute('SELECT COALESCE(SUM(amount),0) n FROM refunds').fetchone()['n']
    summary = {
        'payments': conn.execute("SELECT COUNT(*) FROM payments WHERE status='Verified'").fetchone()[0],
        'paid': paid, 'refunds': refunded, 'net': max(0.0, float(paid) - float(refunded)),
        'receipts': conn.execute('SELECT COUNT(*) FROM receipts').fetchone()[0],
    }
    show = request.args.get('show') == '1'
    all_rows = request.args.get('all') == '1'

    def history_url(**extra):
        params = {k: request.args[k] for k in ('q', 'from', 'to') if request.args.get(k)}
        if hub:
            params['tab'] = 'history'
        else:
            params['show'] = '1'
        params.update({k: v for k, v in extra.items() if v})
        return url_for('payments', **params) if hub else url_for('enh.payment_history', **params)

    rows, page = [], {}
    if show or hub:
        where, params = ['1=1'], []
        q = (request.args.get('q') or '').strip()
        dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
        if q:
            where.append('(r.reference LIKE ? OR g.name LIKE ? OR p.method LIKE ?)')
            params += ['%{}%'.format(q)] * 3
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
            where.append('substr(p.payment_date,1,10)>=?'); params.append(dfrom)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
            where.append('substr(p.payment_date,1,10)<=?'); params.append(dto)
        base = ('FROM payments p JOIN reservations r ON r.id=p.reservation_id '
                'JOIN guests g ON g.id=r.guest_id LEFT JOIN users u ON u.id=p.verified_by '
                'WHERE ' + ' AND '.join(where))
        rows, page = _query_page(
            'SELECT p.*,r.reference,g.name guest_name,u.name verifier ' + base +
            ' ORDER BY p.payment_date DESC,p.id DESC',
            params, 'SELECT COUNT(*) ' + base, params,
            per_page=200 if all_rows else 5)
    return {'summary': summary, 'rows': rows, 'page': page, 'show': show, 'f': request.args, 'hub': hub,
            'all_rows': all_rows, 'show_all_url': history_url(all='1'), 'show_less_url': history_url()}


@bp.route('/payment-history')
@perm_only('payments')
def payment_history():
    return render_template('payment_history.html', **payment_history_context())


def refund_context():
    """Shared refund data for /refunds and the combined Payments dashboard."""
    conn = _conn()
    rows = conn.execute(
        '''SELECT rf.*,p.amount payment_amount,p.method payment_method,
                  COALESCE(NULLIF(rf.method,''), p.method) method,
                  COALESCE(NULLIF(rf.status,''), 'Completed') status,
                  rf.reference_no, rf.proof_image,
                  r.reference,g.name guest_name,u.name recorded_by_name
           FROM refunds rf JOIN payments p ON p.id=rf.payment_id
           JOIN reservations r ON r.id=rf.reservation_id JOIN guests g ON g.id=r.guest_id
           LEFT JOIN users u ON u.id=rf.recorded_by ORDER BY rf.id DESC LIMIT 300''').fetchall()
    payments = conn.execute(
        '''SELECT p.id,p.amount,p.payment_date,r.reference,g.name guest_name,p.method,
                  COALESCE((SELECT SUM(amount) FROM refunds WHERE payment_id=p.id),0) refunded
           FROM payments p JOIN reservations r ON r.id=p.reservation_id JOIN guests g ON g.id=r.guest_id
           WHERE p.status='Verified' ORDER BY p.payment_date DESC,p.id DESC LIMIT 300''').fetchall()
    month_key = lz.today().strftime('%Y-%m')
    month_label = lz.today().strftime('%B %Y')
    refunded_month = sum(float(r['amount'] or 0) for r in rows if str(r['refund_date'] or '')[:7] == month_key)
    refunded_month_count = sum(1 for r in rows if str(r['refund_date'] or '')[:7] == month_key)
    pending_rows = [r for r in rows if (r['status'] or 'Completed') == 'Pending']
    completed_rows = [r for r in rows if (r['status'] or 'Completed') == 'Completed']
    return {
        'rows': rows,
        'payments': payments,
        'refund_stats': {
            'month_label': month_label,
            'refunded_month': refunded_month,
            'refunded_month_count': refunded_month_count,
            'pending_total': sum(float(r['amount'] or 0) for r in pending_rows),
            'pending_count': len(pending_rows),
            'completed_total': sum(float(r['amount'] or 0) for r in completed_rows),
            'completed_count': len(completed_rows),
        },
    }


def _refund_redirect():
    """Return to the originating refund form without a top-of-page jump."""
    if request.form.get('hub') == '1':
        return redirect(url_for('payments', tab='refunds'))
    return redirect(url_for('enh.refunds'))


@bp.route('/refunds', methods=['GET', 'POST'])
@owner_only
def refunds():
    if request.method == 'POST':
        try:
            pid = int(request.form.get('payment_id'))
            amount = round(float(request.form.get('amount')), 2)
            if not math.isfinite(amount):
                raise ValueError
        except (TypeError, ValueError):
            flash('Choose a payment and enter a valid refund amount.', 'danger')
            return _refund_redirect()
        reason = (request.form.get('reason') or '').strip()[:300]
        rdate = request.form.get('refund_date') or lz.today().isoformat()
        if not _date_or_none(rdate):
            rdate = lz.today().isoformat()
        method = (request.form.get('refund_method') or '').strip()[:60]
        ref_no = (request.form.get('reference_no') or '').strip()[:120]
        req_status = (request.form.get('refund_status') or 'Completed').strip()
        status = req_status if req_status in ('Completed', 'Pending') else 'Completed'
        proof_file = request.files.get('proof_image')
        proof_ext = lz.reference_image_ext(proof_file)
        if proof_file and proof_file.filename and not proof_ext:
            flash('Proof of refund must be a PNG, JPG or WEBP image.', 'danger')
            return _refund_redirect()
        with lz.tx() as c:
            p = c.execute('SELECT * FROM payments WHERE id=? AND status=?', (pid, 'Verified')).fetchone()
            if not p:
                flash('Only verified payments can be refunded.', 'danger')
            else:
                already = c.execute('SELECT COALESCE(SUM(amount),0) n FROM refunds WHERE payment_id=?', (pid,)).fetchone()['n']
                if amount <= 0 or amount > round(float(p['amount']) - float(already), 2) + 0.001:
                    flash('Refund must be positive and cannot exceed the unrefunded payment amount.', 'danger')
                else:
                    proof_name = lz.save_reference_image(proof_file, proof_ext) if proof_ext else ''
                    c.execute('''INSERT INTO refunds(payment_id,reservation_id,amount,reason,refund_date,recorded_by,created_at,status,method,reference_no,proof_image)
                                 VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                              (pid, p['reservation_id'], amount, reason, rdate, _user()['id'], lz.now(),
                               status, method or p['method'], ref_no, proof_name))
                    recompute_payment_status(c, p['reservation_id'])
                    audit('Recorded refund', 'payment', pid,
                          '₱{:,.2f} refunded for payment #{} ({})'.format(amount, pid, status))
                    lz.notify('Payments', 'Refund recorded',
                              'Payment #{} refunded ₱{:,.2f}.'.format(pid, amount),
                              'payment', pid, 'payments')
                    flash('Refund recorded and balances updated.', 'success')
        return _refund_redirect()
    return render_template('refunds.html', **refund_context())


@bp.route('/refunds/<int:rfid>/complete', methods=['POST'])
@owner_only
def refund_complete(rfid):
    with lz.tx() as c:
        rf = c.execute('SELECT * FROM refunds WHERE id=?', (rfid,)).fetchone()
        if not rf:
            abort(404)
        c.execute("UPDATE refunds SET status='Completed' WHERE id=?", (rfid,))
        recompute_payment_status(c, rf['reservation_id'])
        audit('Completed refund', 'payment', rf['payment_id'],
              'Marked refund #{} as Completed'.format(rfid))
    flash('Refund marked as completed.', 'success')
    return _refund_redirect()


# ---------------------------------------------------------------------------
# Guest booking history
# ---------------------------------------------------------------------------
@bp.route('/my-bookings')
@guest_only
def my_bookings():
    from flask import session
    conn = _conn()
    gid = session.get('guest_id')
    guest = conn.execute('SELECT * FROM guests WHERE id=?', (gid,)).fetchone()
    summary = {'total': conn.execute('SELECT COUNT(*) FROM reservations WHERE guest_id=?', (gid,)).fetchone()[0]}
    for st in lz.STATUSES:
        summary[st] = conn.execute('SELECT COUNT(*) FROM reservations WHERE guest_id=? AND status=?', (gid, st)).fetchone()[0]
    show = request.args.get('show') == '1'
    rows, page = [], {}
    if show:
        where, params = ['r.guest_id=?'], [gid]
        q = (request.args.get('q') or '').strip()
        status = request.args.get('status', '')
        dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
        if q:
            where.append('(r.reference LIKE ? OR a.name LIKE ?)')
            params += ['%{}%'.format(q)] * 2
        if status in lz.STATUSES:
            where.append('r.status=?'); params.append(status)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
            where.append('substr(r.checkin,1,10)>=?'); params.append(dfrom)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
            where.append('substr(r.checkin,1,10)<=?'); params.append(dto)
        base = ('FROM reservations r JOIN accommodations a ON a.id=r.accommodation_id WHERE '
                + ' AND '.join(where))
        rows, page = _query_page(
            'SELECT r.*,a.name accommodation ' + base + ' ORDER BY r.checkin DESC,r.id DESC',
            params, 'SELECT COUNT(*) ' + base, params)
    return render_template('my_bookings.html', guest=guest, summary=summary, rows=rows, page=page,
                           show=show, statuses=lz.STATUSES, labels=STATUS_LABELS, f=request.args)


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------
@bp.route('/inventory', methods=['GET', 'POST'])
@login_only
@perm_only('inventory')
def inventory():
    conn = _conn()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'create':
            if _user()['role'] != 'Owner':
                abort(403)
            name = (request.form.get('name') or '').strip()[:120]
            category = (request.form.get('category') or 'General').strip()[:60]
            unit = (request.form.get('unit') or 'pcs').strip()[:20]
            try:
                qty = float(request.form.get('quantity', '0'))
                threshold = float(request.form.get('low_stock_threshold', '5'))
                if not (math.isfinite(qty) and math.isfinite(threshold)):
                    raise ValueError
            except (TypeError, ValueError):
                flash('Enter valid numbers for quantity and low-stock threshold.', 'danger')
                return redirect(url_for('enh.inventory'))
            if not name or qty < 0 or threshold < 0:
                flash('Enter an item name and non-negative quantities.', 'danger')
                return redirect(url_for('enh.inventory'))
            with lz.tx() as c:
                iid = c.execute(
                    '''INSERT INTO inventory_items(name,category,quantity,unit,low_stock_threshold,active,created_at,updated_at)
                       VALUES(?,?,?,?,?,1,?,?)''',
                    (name, category, qty, unit, threshold, lz.now(), lz.now())).lastrowid
                c.execute('''INSERT INTO inventory_transactions(item_id,change_qty,balance_after,tx_type,note,user_id,created_at)
                             VALUES(?,?,?,?,?,?,?)''',
                          (iid, qty, qty, 'Opening stock', 'Item created', _user()['id'], lz.now()))
                audit('Created inventory item', 'inventory', iid, name)
            flash('Inventory item created.', 'success')
            return redirect(url_for('enh.inventory'))
        if action == 'adjust':
            try:
                iid = int(request.form.get('item_id'))
                change = float(request.form.get('change_qty'))
                if not math.isfinite(change):
                    raise ValueError
            except (TypeError, ValueError):
                flash('Choose an item and enter a valid quantity.', 'danger')
                return redirect(url_for('enh.inventory'))
            note = (request.form.get('note') or '').strip()[:300]
            tx_type = 'Stock addition' if change > 0 else 'Stock deduction'
            with lz.tx() as c:
                item = c.execute('SELECT * FROM inventory_items WHERE id=? AND active=1', (iid,)).fetchone()
                if not item:
                    flash('Inventory item not found.', 'danger')
                elif not change:
                    flash('Quantity change cannot be zero.', 'warning')
                else:
                    new_qty = round(float(item['quantity']) + change, 4)
                    if new_qty < 0:
                        flash('Stock cannot become negative.', 'danger')
                    else:
                        c.execute('UPDATE inventory_items SET quantity=?,updated_at=? WHERE id=?',
                                  (new_qty, lz.now(), iid))
                        c.execute('''INSERT INTO inventory_transactions(item_id,change_qty,balance_after,tx_type,note,user_id,created_at)
                                     VALUES(?,?,?,?,?,?,?)''',
                                  (iid, change, new_qty, tx_type, note, _user()['id'], lz.now()))
                        audit('Adjusted inventory', 'inventory', iid,
                              '{}: {:+} {} ({})'.format(item['name'], change, item['unit'], tx_type))
                        flash('Stock updated.', 'success')
            return redirect(url_for('enh.inventory'))
        if action == 'toggle' and _user()['role'] == 'Owner':
            iid = request.form.get('item_id', type=int)
            if iid:
                _conn().execute('UPDATE inventory_items SET active=CASE active WHEN 1 THEN 0 ELSE 1 END WHERE id=?', (iid,))
                audit('Changed inventory item status', 'inventory', iid)
                flash('Inventory item status updated.', 'success')
            return redirect(url_for('enh.inventory'))
        abort(400)

    items = conn.execute('SELECT * FROM inventory_items ORDER BY active DESC, name').fetchall()
    summary = {
        'items': len(items),
        'low': sum(1 for i in items if i['active'] and i['quantity'] <= i['low_stock_threshold']),
        'units': round(sum(float(i['quantity']) for i in items if i['active']), 2),
        'transactions': conn.execute('SELECT COUNT(*) FROM inventory_transactions').fetchone()[0],
    }
    show = request.args.get('show') == '1'
    txrows, page = [], {}
    if show:
        where, params = ['1=1'], []
        iid = request.args.get('item', type=int)
        q = (request.args.get('q') or '').strip()
        dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
        if iid:
            where.append('t.item_id=?'); params.append(iid)
        if q:
            where.append('(i.name LIKE ? OR t.note LIKE ? OR t.tx_type LIKE ?)')
            params += ['%{}%'.format(q)] * 3
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
            where.append('substr(t.created_at,1,10)>=?'); params.append(dfrom)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
            where.append('substr(t.created_at,1,10)<=?'); params.append(dto)
        base = ('FROM inventory_transactions t JOIN inventory_items i ON i.id=t.item_id '
                'LEFT JOIN users u ON u.id=t.user_id WHERE ' + ' AND '.join(where))
        txrows, page = _query_page(
            'SELECT t.*,i.name item_name,u.name actor ' + base + ' ORDER BY t.id DESC',
            params, 'SELECT COUNT(*) ' + base, params)
    return render_template('inventory.html', items=items, summary=summary, txrows=txrows, page=page,
                           show=show, f=request.args, is_owner=_user()['role'] == 'Owner')


# ---------------------------------------------------------------------------
# Revenue dashboard
# ---------------------------------------------------------------------------
def revenue_context(hub=False):
    """Build the revenue context shared by /revenue and the combined /payments page."""
    conn = _conn()
    preset, start, end = _range_args()
    group = request.args.get('group', 'monthly')
    if group not in ('daily', 'weekly', 'monthly', 'yearly'):
        group = 'monthly'
    s, e = start.isoformat(), end.isoformat()

    collected = conn.execute(
        "SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?",
        (s, e)).fetchone()['n']
    refunded = conn.execute(
        'SELECT COALESCE(SUM(amount),0) n FROM refunds WHERE refund_date BETWEEN ? AND ?',
        (s, e)).fetchone()['n']
    payments_count = conn.execute(
        "SELECT COUNT(*) FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?",
        (s, e)).fetchone()[0]

    balances, partial = [], 0
    for r in conn.execute(
        '''SELECT r.id,r.amount,
                  COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0) paid,
                  COALESCE((SELECT SUM(f.amount) FROM refunds f WHERE f.reservation_id=r.id),0) refunded
           FROM reservations r WHERE r.status IN ('Confirmed','Checked-in','Checked-out')
             AND substr(r.checkin,1,10) BETWEEN ? AND ?''', (s, e)):
        net = max(0.0, float(r['paid']) - float(r['refunded']))
        bal = max(0.0, float(r['amount']) - net)
        balances.append(bal)
        if 0.001 < net < float(r['amount']) - 0.001:
            partial += 1

    series = {}

    def bucket(value):
        d = _date_or_none(value)
        if not d:
            return 'Unknown'
        if group == 'daily':
            return d.isoformat()
        if group == 'weekly':
            return (d - timedelta(days=d.weekday())).isoformat()
        if group == 'yearly':
            return str(d.year)
        return d.strftime('%Y-%m')

    for p in conn.execute(
        "SELECT payment_date,amount FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?", (s, e)):
        key = bucket(p['payment_date'])
        series.setdefault(key, {'collected': 0.0, 'refunds': 0.0})
        series[key]['collected'] += float(p['amount'])
    for f in conn.execute('SELECT refund_date,amount FROM refunds WHERE refund_date BETWEEN ? AND ?', (s, e)):
        key = bucket(f['refund_date'])
        series.setdefault(key, {'collected': 0.0, 'refunds': 0.0})
        series[key]['refunds'] += float(f['amount'])
    trends = []
    for key in sorted(series):
        item = series[key]
        if group == 'monthly':
            label = datetime.strptime(key, '%Y-%m').strftime('%b %Y')
        elif group == 'daily' or group == 'weekly':
            label = lz.pdate(key)
        else:
            label = key
        trends.append({'key': key, 'label': label, 'collected': item['collected'],
                       'refunds': item['refunds'], 'net': item['collected'] - item['refunds']})
    max_value = max([abs(t['net']) for t in trends] + [1.0])

    return {'preset': preset, 'start': s, 'end': e, 'group': group,
            'collected': collected, 'refunded': refunded,
            'net': float(collected) - float(refunded),
            'outstanding': sum(balances), 'partial': partial,
            'payments_count': payments_count, 'hub': hub,
            'bookings': len(balances), 'trends': trends, 'max_value': max_value}


@bp.route('/revenue')
@owner_only
def revenue():
    ctx = revenue_context()
    audit('Viewed revenue dashboard', 'report', 0,
          '{} {} to {}'.format(ctx['group'], ctx['start'], ctx['end']))
    return render_template('revenue.html', **ctx)


# ---------------------------------------------------------------------------
# Receipts
# ---------------------------------------------------------------------------
def receipts_context():
    """Shared receipt data for /receipts and the combined Payments dashboard."""
    conn = _conn()
    total = conn.execute('SELECT COUNT(*) FROM receipts').fetchone()[0]
    amount = conn.execute('SELECT COALESCE(SUM(amount_paid),0) n FROM receipts').fetchone()['n']
    summary = {'total': total, 'amount': amount}
    where, params = ['1=1'], []
    q = (request.args.get('q') or '').strip()
    dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
    if q:
        where.append('(rc.receipt_no LIKE ? OR rc.reference LIKE ? OR rc.guest_name LIKE ?)')
        params += ['%{}%'.format(q)] * 3
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
        where.append('substr(rc.issued_at,1,10)>=?'); params.append(dfrom)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
        where.append('substr(rc.issued_at,1,10)<=?'); params.append(dto)
    base = 'FROM receipts rc WHERE ' + ' AND '.join(where)
    rows, page = _query_page('SELECT rc.* ' + base + ' ORDER BY rc.id DESC', params,
                             'SELECT COUNT(*) ' + base, params)
    return {'summary': summary, 'rows': rows, 'page': page, 'f': request.args}


@bp.route('/receipts')
@perm_only('payments')
def receipts():
    return render_template('receipts.html', **receipts_context())


def _receipt_allowed(row):
    if not row:
        abort(404)
    u = _user()
    if u and lz.can('payments'):
        return
    from flask import session
    gid = session.get('guest_id')
    if gid and _conn().execute('SELECT 1 FROM reservations WHERE id=? AND guest_id=?',
                               (row['reservation_id'], gid)).fetchone():
        return
    abort(403)


def _receipt_context(row, printable=False):
    refunds_ = _conn().execute(
        'SELECT amount,reason,refund_date FROM refunds WHERE reservation_id=? ORDER BY id',
        (row['reservation_id'],)).fetchall()
    refund_total = sum(float(r['amount']) for r in refunds_)
    return {'r': row, 'refunds': refunds_, 'refund_total': refund_total,
            'current_balance': max(0.0, float(row['balance']) - refund_total),
            'printable': printable, 'site': lz.resort_row()}


@bp.route('/receipt/<int:rid>')
def receipt(rid):
    row = _conn().execute('SELECT * FROM receipts WHERE id=?', (rid,)).fetchone()
    _receipt_allowed(row)
    return render_template('receipt.html', **_receipt_context(row))


@bp.route('/receipt/<int:rid>/print')
def receipt_print(rid):
    row = _conn().execute('SELECT * FROM receipts WHERE id=?', (rid,)).fetchone()
    _receipt_allowed(row)
    return render_template('receipt.html', **_receipt_context(row, True))


# ---------------------------------------------------------------------------
# Consolidated audit trail
# ---------------------------------------------------------------------------
@bp.route('/audit-trail')
@owner_only
def audit_trail():
    conn = _conn()
    sources = {
        'activity_logs': 'General activity',
        'login_activity': 'Login activity',
        'booking_status_history': 'Booking status',
        'receipts': 'Receipts',
        'refunds': 'Refunds',
        'inventory_transactions': 'Inventory',
    }
    summary = {}
    for key, label in sources.items():
        table = key
        summary[label] = conn.execute('SELECT COUNT(*) FROM {}'.format(table)).fetchone()[0]

    events = []
    for r in conn.execute(
        '''SELECT l.created_at,'Login activity' source,l.actor_name actor,l.event action,
                  l.email||' ('||COALESCE(l.role,'')||')' details,l.id ref
           FROM login_activity l'''):
        events.append(dict(r))
    for r in conn.execute(
        '''SELECT a.created_at,'General activity' source,COALESCE(u.name,'System') actor,a.action action,
                  COALESCE(a.details,'') details,a.id ref
           FROM activity_logs a LEFT JOIN users u ON u.id=a.user_id'''):
        events.append(dict(r))
    for r in conn.execute(
        '''SELECT h.changed_at created_at,'Booking status' source,COALESCE(u.name,'System') actor,
                  h.from_status||' -> '||h.to_status action,
                  COALESCE(h.reason,'') details,h.id ref
           FROM booking_status_history h LEFT JOIN users u ON u.id=h.changed_by'''):
        item = dict(r)
        before, _, after = str(item['action']).partition(' -> ')
        item['action'] = '{} -> {}'.format(status_label(before), status_label(after))
        events.append(item)
    for r in conn.execute(
        '''SELECT rc.issued_at created_at,'Receipts' source,COALESCE(u.name,'System') actor,'Generated '||rc.receipt_no action,
                  rc.reference details,rc.id ref FROM receipts rc LEFT JOIN users u ON u.id=rc.issued_by'''):
        events.append(dict(r))
    for r in conn.execute(
        '''SELECT rf.created_at,'Refunds' source,COALESCE(u.name,'System') actor,'Recorded refund' action,
                  printf('PHP %.2f',rf.amount)||' | '||COALESCE(rf.reason,'') details,rf.id ref
           FROM refunds rf LEFT JOIN users u ON u.id=rf.recorded_by'''):
        events.append(dict(r))
    for r in conn.execute(
        '''SELECT t.created_at,'Inventory' source,COALESCE(u.name,'System') actor,t.tx_type action,
                  i.name||' '||printf('%+.2f',t.change_qty)||' ('||COALESCE(t.note,'')||')' details,t.id ref
           FROM inventory_transactions t JOIN inventory_items i ON i.id=t.item_id
           LEFT JOIN users u ON u.id=t.user_id'''):
        events.append(dict(r))

    q = (request.args.get('q') or '').strip().lower()
    source = request.args.get('source', '')
    dfrom, dto = request.args.get('from', ''), request.args.get('to', '')
    if q:
        events = [e for e in events if q in ' '.join(str(v) for v in e.values()).lower()]
    if source in sources.values():
        events = [e for e in events if e['source'] == source]
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dfrom):
        events = [e for e in events if str(e['created_at'])[:10] >= dfrom]
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dto):
        events = [e for e in events if str(e['created_at'])[:10] <= dto]
    events.sort(key=lambda e: (str(e['created_at']), e['ref']), reverse=True)
    show = request.args.get('show') == '1'
    total = len(events)
    page, pages, offset, limit = _page_args(total, 40)
    rows = events[offset:offset + limit] if show else []
    return render_template('audit_trail.html', summary=summary, rows=rows,
                           page={'page': page, 'pages': pages, 'total': total, 'per_page': 40},
                           show=show, sources=list(sources.values()), f=request.args)


# ---------------------------------------------------------------------------
# Owner-only, read-only data integrity check
# ---------------------------------------------------------------------------
@bp.route('/integrity-check')
@owner_only
def integrity_check():
    conn = _conn()
    checks = []

    def add(name, sql, params=(), severity='Warning', suggestion='', ok_if_zero=True):
        row = conn.execute(sql, params).fetchone()
        n = (row[0] if row and row[0] is not None else 0)
        problem = (n > 0) if ok_if_zero else (n == 0)
        checks.append({'name': name, 'count': n, 'problem': problem,
                       'severity': severity, 'suggestion': suggestion})

    add('Overlapping confirmed bookings',
        '''SELECT COUNT(*) FROM reservations a JOIN reservations b
           ON a.id<b.id AND a.accommodation_id=b.accommodation_id
           AND a.status IN ('Confirmed','Checked-in') AND b.status IN ('Confirmed','Checked-in')
           AND a.checkin < COALESCE(NULLIF(b.checkout,''),date(b.checkin,'+1 day'))
           AND COALESCE(NULLIF(a.checkout,''),date(a.checkin,'+1 day')) > b.checkin''',
        severity='Critical', suggestion='Review the two reservations and reschedule or cancel one after owner approval.')
    add('Payments exceeding booking amount',
        '''SELECT COUNT(*) FROM reservations r WHERE
           COALESCE((SELECT SUM(amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0) > r.amount + 0.001''',
        severity='Critical', suggestion='Review whether a refund or payment correction is required.')
    add('Verified payments on unconfirmed bookings',
        '''SELECT COUNT(*) FROM payments p JOIN reservations r ON r.id=p.reservation_id
           WHERE p.status='Verified' AND r.status NOT IN ('Confirmed','Checked-in','Checked-out')''',
        severity='Warning',
        suggestion='Reconcile this manual payment with the resort before confirming or refunding the request.')
    add('Refunds exceeding their payment',
        '''SELECT COUNT(*) FROM refunds f JOIN payments p ON p.id=f.payment_id
           GROUP BY f.payment_id HAVING SUM(f.amount) > p.amount + 0.001''',
        severity='Critical', suggestion='Review the refund records for this payment.')
    add('Reservation payment status mismatch',
        '''SELECT COUNT(*) FROM reservations r WHERE
           CASE WHEN COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0)
                     - COALESCE((SELECT SUM(f.amount) FROM refunds f WHERE f.reservation_id=r.id),0) <= 0.001 THEN 'Unpaid'
                WHEN COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0)
                     - COALESCE((SELECT SUM(f.amount) FROM refunds f WHERE f.reservation_id=r.id),0) >= r.amount - 0.001 THEN 'Paid'
                ELSE 'Partially Paid' END <> r.payment_status''',
        severity='Warning', suggestion='Recalculate payment status after reviewing the underlying payments and refunds.')
    add('Duplicate receipts for one payment',
        'SELECT COUNT(*) FROM (SELECT payment_id FROM receipts GROUP BY payment_id HAVING COUNT(*)>1)',
        severity='Critical', suggestion='Do not delete receipts. Investigate the duplicate entry with the database administrator.')
    add('Verified payments without a receipt',
        '''SELECT COUNT(*) FROM payments p WHERE p.status='Verified'
           AND NOT EXISTS (SELECT 1 FROM receipts rc WHERE rc.payment_id=p.id)''',
        severity='Warning', suggestion='Regenerate receipts for the listed payments after review.')
    add('Negative inventory quantities',
        'SELECT COUNT(*) FROM inventory_items WHERE quantity < 0',
        severity='Critical', suggestion='Review the latest inventory transactions before correcting stock.')
    add('Overnight reservations with invalid dates',
        "SELECT COUNT(*) FROM reservations WHERE booking_type='Overnight' AND checkout<>'' AND checkout<=checkin",
        severity='Critical', suggestion='Review and correct the reservation dates after owner approval.')
    add('Maintenance blocks without Available accommodation state',
        '''SELECT COUNT(*) FROM maintenance m JOIN accommodations a ON a.id=m.accommodation_id
           WHERE m.blocks_accommodation=1 AND m.status<>'Completed' AND a.status<>'Maintenance' ''',
        severity='Warning', suggestion='Confirm whether the accommodation should be marked unavailable.')
    add('Accommodations marked Maintenance without an open block',
        '''SELECT COUNT(*) FROM accommodations a WHERE a.status='Maintenance'
           AND NOT EXISTS (SELECT 1 FROM maintenance m WHERE m.accommodation_id=a.id
                           AND m.blocks_accommodation=1 AND m.status<>'Completed')''',
        severity='Warning', suggestion='Restore availability only after verifying that no open issue remains.')
    add('Orphaned reservation references',
        '''SELECT (SELECT COUNT(*) FROM reservations r LEFT JOIN guests g ON g.id=r.guest_id WHERE g.id IS NULL)
                 + (SELECT COUNT(*) FROM reservations r LEFT JOIN accommodations a ON a.id=r.accommodation_id WHERE a.id IS NULL)''',
        severity='Critical', suggestion='Restore the missing parent record before making further changes.')
    add('Orphaned payment references',
        'SELECT COUNT(*) FROM payments p LEFT JOIN reservations r ON r.id=p.reservation_id WHERE r.id IS NULL',
        severity='Critical', suggestion='Restore the missing reservation before making further changes.')
    add('Status transitions without history (legacy records)',
        '''SELECT COUNT(*) FROM reservations r WHERE r.status<>'Pending'
           AND NOT EXISTS (SELECT 1 FROM booking_status_history h WHERE h.reservation_id=r.id)''',
        severity='Info', suggestion='Older records predate the status tracker; no correction is required.')

    problems = [c for c in checks if c['problem']]
    # Read-only: this page intentionally writes no audit/activity rows.
    return render_template('integrity_check.html', checks=checks, problems=problems)
