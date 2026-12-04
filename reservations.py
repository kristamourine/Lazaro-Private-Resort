"""Reservations for Lazaro Private Resort."""
import calendar
import hashlib
import json
import lazaro_enhancements as enhance
import lazaro_rooms as rooms
import os
import re
import secrets
import time
from auth import can, current_user, login_required, perm_required, safe_next
from config import (
    BLOCKING,
    LIVE,
    MAX_GUESTS,
    MAX_NIGHTS,
    PENDING_HOLD_HOURS,
    RESERVATION_PREVIEW_LIMIT,
    STATUSES,
    app,
)
from database import REFERENCE_PREFIX, REFERENCE_RE, db, marks, now, tx
from datetime import date, datetime, timedelta
from flask import Response, abort, flash, redirect, request, url_for
from identity_ocr import (
    APP_TZ,
    NAME_KEYS,
    clean_field_crop,
    identity_clean,
    parse_identity_date,
    today,
)
from notifications import log, notify
from web_helpers import pdate, peso, show_phone


STAY_END_SQL = "COALESCE(NULLIF(r.checkout,''), date(r.checkin,'+1 day'))"


def stay_end(checkin, checkout):
    """Exclusive end date of a stay. Day-use occupies only its visit date."""
    if checkout:
        return checkout
    return (date.fromisoformat(checkin) + timedelta(days=1)).isoformat()


def find_conflicts(conn, acc_id, start, end_excl, statuses, exclude_id=None):
    sql = f"""SELECT r.id,r.reference,r.status,r.checkin,{STAY_END_SQL} AS stay_end FROM reservations r
        WHERE r.accommodation_id=? AND r.status IN ({marks(statuses)}) AND r.checkin < ? AND {STAY_END_SQL} > ?"""
    args = [acc_id, *statuses, end_excl, start]
    if exclude_id:
        sql += ' AND r.id<>?'
        args.append(exclude_id)
    return conn.execute(sql, args).fetchall()


def find_resort_conflicts(conn, start, end_excl, statuses, exclude_id=None):
    """The resort is single-occupancy: one confirmed stay blocks every option."""
    sql = f"""SELECT r.id,r.reference,r.status,r.checkin,{STAY_END_SQL} AS stay_end,r.accommodation_id FROM reservations r
        WHERE r.status IN ({marks(statuses)}) AND r.checkin < ? AND {STAY_END_SQL} > ?"""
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


def compute_amount(acc, guests, checkin, checkout, booking_type):
    """Total = rate x guests (if priced per person) x nights (if priced per night)."""
    unit = (acc['price_unit'] or 'per booking').lower()
    per_person = any(w in unit for w in ('person', 'head', 'pax', 'guest'))
    per_night = 'night' in unit or unit.strip() in ('per day', 'daily')
    nights = 1
    if booking_type == 'Overnight' and checkout and checkin:
        nights = max((date.fromisoformat(checkout) - date.fromisoformat(checkin)).days, 1)
    mult_n = nights if per_night else 1
    mult_g = guests if per_person else 1
    price = float(acc['price'] or 0)
    parts = [peso(price)]
    if per_night:
        parts.append(f"{nights} night{'s' if nights != 1 else ''}")
    if per_person:
        parts.append(f"{guests} guest{'s' if guests != 1 else ''}")
    return {'amount': round(price * mult_n * mult_g, 2), 'nights': nights,
            'breakdown': ' x '.join(parts) if len(parts) > 1 else f'{peso(price)} flat rate'}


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
    d = {
        'name': ' '.join(form.get('name', '').split()),
        'email': form.get('email', '').strip().lower(),
        'phone': norm_phone(form.get('phone', '')),
        'facebook': form.get('facebook', '').strip(),
        'booking_type': form.get('booking_type', 'Overnight'),
        'checkin': form.get('checkin', '').strip(),
        'checkout': form.get('checkout', '').strip(),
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
    if d['booking_type'] == 'Overnight':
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
        d['amount'] = compute_amount(acc, n, d['checkin'], d['checkout'], d['booking_type'])['amount']
    return e, d, acc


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
        WHERE r.status IN ({marks(statuses)}) AND r.checkin<=? AND {STAY_END_SQL}>?"""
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
    where, params = ['1=1'], []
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
        f"SELECT r.*,(SELECT status FROM manual_id_reviews WHERE reservation_id=r.id) manual_id_status,{STAY_END_SQL} stay_end,g.name guest_name,g.email,g.phone,a.name accommodation {base} ORDER BY (r.status='Pending') DESC, r.checkin DESC, r.id DESC{limit}",
        params).fetchall()
    return rows, total, {'q': q, 'status': status, 'acc': acc_id or '', 'from': dfrom, 'to': dto,
                         'show_all': show_all}


@app.route('/dashboard')
@login_required
def dashboard():
    from app import render_template
    conn = db()
    a = request.args
    acc_id = a.get('acc', type=int)
    cal = build_calendar(a.get('month'), acc_id, staff=True)
    hour = datetime.now().hour
    kpi = {'greeting': 'Good morning' if hour < 12 else ('Good afternoon' if hour < 18 else 'Good evening')}
    day_data = {d['date']: d['items'] for w in cal['weeks'] for d in w if d['items']}
    # Unique reservations in the viewed month, so the Summary panel can display
    # all of them automatically (without having to click a date first).
    _seen = set()
    month_summary = []
    for _w in cal['weeks']:
        for _d in _w:
            if _d.get('empty'):
                continue
            for _it in (_d.get('items') or []):
                if _it['id'] not in _seen:
                    _seen.add(_it['id'])
                    month_summary.append(_it)
    month_summary.sort(key=lambda r: (str(r.get('checkin') or ''), r.get('id') or 0))
    return render_template('dashboard.html', kpi=kpi, calendar_data=cal, day_data=day_data,
                           month_summary=month_summary,
                           accs=conn.execute('SELECT id,name FROM accommodations ORDER BY name').fetchall(),
                           f={'acc': acc_id or '', 'month': cal['month_value']})


@app.route('/reservations')
@login_required
def reservations():
    from app import render_template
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
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id WHERE r.id=?""", (rid,)).fetchone()


@app.route('/reservation/<int:rid>')
@login_required
def reservation_detail(rid):
    from app import render_template
    conn = db()
    r = get_reservation(rid)
    if not r:
        abort(404)
    payments_ = conn.execute('SELECT p.*,u.name verifier FROM payments p LEFT JOIN users u ON u.id=p.verified_by WHERE p.reservation_id=? ORDER BY p.payment_date DESC,p.id DESC', (rid,)).fetchall()
    paid = sum(p['amount'] for p in payments_ if p['status'] == 'Verified')
    conflicts = find_resort_conflicts(conn, r['checkin'], r['stay_end'], BLOCKING + ('Pending',), rid) if r['status'] == 'Pending' else []
    history = conn.execute("SELECT l.*,u.name username FROM activity_logs l LEFT JOIN users u ON u.id=l.user_id WHERE l.related_type='reservation' AND l.related_id=? ORDER BY l.id DESC", (rid,)).fetchall()
    review = conn.execute('SELECT reservation_id,status,fields,remarks,back IS NOT NULL has_back FROM manual_id_reviews WHERE reservation_id=?', (rid,)).fetchone()
    return render_template('reservation_detail.html', review=review, review_fields=json.loads(review['fields']) if review else {}, r=r, payments=payments_, paid=paid, balance=max(0, r['amount'] - paid),
                           conflicts=conflicts, history=history)


@app.route('/reservation/<int:rid>/manual-id/<side>')
@perm_required('bookings')
def manual_id_image(rid, side):
    if side not in ('front', 'back'):
        abort(404)
    row = db().execute('SELECT front,back FROM manual_id_reviews WHERE reservation_id=?', (rid,)).fetchone()
    if not row or not row[side]:
        abort(404)
    return Response(row[side], mimetype='image/jpeg', headers={'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'})


@app.route('/reservation/<int:rid>/manual-id-review', methods=['POST'])
@perm_required('bookings')
def manual_id_review(rid):
    from app import send_email
    decision = request.form.get('decision')
    status = {'confirm':'Manually Verified', 'reject':'ID Rejected', 'request':'Needs Resubmission', 'correct':'ID Not Confirmed'}.get(decision)
    remarks = identity_clean(request.form.get('remarks'), 500)
    if not status or not remarks: abort(400)
    token = secrets.token_urlsafe(32) if decision == 'request' else ''
    with tx() as c:
        row = c.execute('SELECT m.*,g.email,r.reference FROM manual_id_reviews m JOIN reservations r ON r.id=m.reservation_id JOIN guests g ON g.id=r.guest_id WHERE m.reservation_id=?',(rid,)).fetchone()
        if not row: abort(404)
        fields = json.loads(row['fields']); old = dict(fields)
        if decision == 'correct':
            for k in NAME_KEYS + ('dob','address','id_number','id_expiry'):
                if k in request.form:
                    raw=request.form[k]; value=clean_field_crop('expiry' if k=='id_expiry' else k,raw,fields['id_type'])
                    if raw.strip() and not value: abort(400,'Invalid corrected field: '+k)
                    fields[k]=value
            if not all(fields.get(k) for k in ('last_name','given_name','dob','id_number')): abort(400,'Required fields missing.')
        if decision == 'confirm' and not request.form.get('review_confirmed'): abort(400,'Confirm the review checklist first.')
        c.execute('UPDATE manual_id_reviews SET status=?,fields=?,remarks=?,reviewed_by=?,reviewed_at=?,resubmit_hash=?,resubmit_until=? WHERE reservation_id=?',
                  (status,json.dumps(fields),remarks,current_user()['id'],now(),hashlib.sha256(token.encode()).hexdigest() if token else '',int(time.time())+86400 if token else 0,rid))
        c.execute('INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) VALUES(?,?,?,?,?,?)',
                  (current_user()['id'],'Manual ID review','reservation',rid,json.dumps({'from':row['status'],'to':status,'reason':remarks,'changed_fields':[k for k in fields if fields[k]!=old.get(k)]}),now()))
        if decision == 'correct':
            c.execute('INSERT INTO manual_id_corrections(reservation_id,staff_id,old_fields,new_fields,reason,created_at) VALUES(?,?,?,?,?,?)',(rid,current_user()['id'],json.dumps(old),json.dumps(fields),remarks,now()))
    if decision != 'correct':
        body='Your reservation '+row['reference']+' identity review status: '+status+'.'
        if token:
            base=os.environ.get('PUBLIC_BASE_URL','').rstrip('/')
            if not base.startswith('https://') and not app.debug:
                flash('Configure PUBLIC_BASE_URL with the public HTTPS address before sending resubmission links.','danger')
                return redirect(url_for('reservation_detail',rid=rid))
            body+=' Submit a new ID within 24 hours: '+(base+url_for('manual_id_resubmit',token=token) if base else url_for('manual_id_resubmit',token=token,_external=True))
        if not send_email(row['email'],'Identity review update',body): flash('Review saved, but email delivery failed.','danger')
    return redirect(url_for('reservation_detail',rid=rid))


@app.route('/id-resubmit/<token>',methods=['GET','POST'])
def manual_id_resubmit(token):
    from app import render_template
    from identity_routes import manual_image
    digest=hashlib.sha256(token.encode()).hexdigest()
    row=db().execute("SELECT reservation_id FROM manual_id_reviews WHERE resubmit_hash=? AND resubmit_until>? AND status='Needs Resubmission'",(digest,int(time.time()))).fetchone()
    if not row: abort(404)
    error=''
    if request.method=='POST':
        try:
            if not request.form.get('consent'): raise ValueError('Consent is required.')
            front,back=manual_image('manual_front',True),manual_image('manual_back')
            with tx() as c:
                result=c.execute("UPDATE manual_id_reviews SET front=?,back=?,status='ID Not Confirmed',resubmit_hash='',resubmit_until=0 WHERE reservation_id=? AND resubmit_hash=? AND resubmit_until>?",(front,back,row['reservation_id'],digest,int(time.time())))
                if result.rowcount!=1: abort(409)
            return Response('ID submitted for staff review.',headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
        except ValueError as exc: error=str(exc)
    return Response(render_template('manual_id_resubmit.html',error=error),headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


TRANSITIONS = {  # action -> (allowed current statuses, new status)
    'confirm': (('Pending',), 'Confirmed'),
    'decline': (('Pending',), 'Declined'),
    'cancel': (('Pending', 'Confirmed'), 'Cancelled'),
    'checkin': (('Confirmed',), 'Checked-in'),
    'checkout': (('Checked-in',), 'Checked-out'),
}


@app.route('/reservation/<int:rid>/<action>', methods=['POST'])
@perm_required('bookings')
def reservation_action(rid, action):
    from identity_routes import purge_identity_for_guest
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
        sets, args = 'status=?,updated_at=?', [new_status, now()]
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


@app.route('/reservation/<int:rid>/resend-email', methods=['POST'])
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
@perm_required('bookings')
def reservation_note(rid):
    if not get_reservation(rid):
        abort(404)
    db().execute('UPDATE reservations SET internal_note=?,updated_at=? WHERE id=?', (request.form.get('internal_note', '')[:1000], now(), rid))
    log('Edited reservation note', 'reservation', rid)
    flash('Internal note saved.', 'success')
    return redirect(url_for('reservation_detail', rid=rid))
