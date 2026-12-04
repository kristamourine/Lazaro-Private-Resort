"""Guest for Lazaro Private Resort."""
import json
import lazaro_rooms as rooms
import sqlite3
from auth import rate_hit, rate_limited
from config import BANNER_CATEGORY, BLOCKING, GUEST_STAY_TYPES, MAX_GUESTS, app
from database import db, now, tx
from datetime import date, timedelta
from flask import abort, flash, jsonify, redirect, request, session, url_for
from identity_ocr import ID_TYPES, identity_clean, today
from identity_routes import (
    booking_target_url,
    booking_verification,
    current_verification,
    demo_identity_allowed,
    identity_view_context,
    invalidate_identity_verification,
    manual_image,
)
from notifications import send_booking_emails
from reservations import (
    build_calendar,
    capacity_limit,
    compute_amount,
    find_resort_conflicts,
    new_reference,
    norm_phone,
    normalize_reference,
    parse_guests,
    stay_end,
    valid_guest_count,
    validate_booking,
)
from web_helpers import pdate, peso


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
    from app import render_template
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
    from app import render_template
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
    from app import render_template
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
    checkin, checkout = request.args.get('checkin', ''), request.args.get('checkout', '') if btype == 'Overnight' else ''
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
        co = date.fromisoformat(checkout) if checkout else None
    except ValueError:
        return jsonify(**res, available=None, state='nodate', message='Choose your dates to check availability.')
    if ci < today():
        return jsonify(**res, available=False, state='invalid', message='The check-in date cannot be in the past.')
    if btype == 'Overnight':
        if not co:
            return jsonify(**res, available=None, state='nodate', message='Choose a check-out date.')
        if co <= ci:
            return jsonify(**res, available=False, state='invalid', message='Check-out must be later than check-in.')
    quote = compute_amount(acc, guests, checkin, checkout, btype)
    end = stay_end(checkin, checkout)
    res.update(nights=quote['nights'], total=peso(quote['amount']), breakdown=quote['breakdown'])
    if find_resort_conflicts(conn, checkin, end, BLOCKING):
        return jsonify(**res, available=False, state='booked', message='Already booked for these dates. Please choose other dates or another accommodation.')
    if find_resort_conflicts(conn, checkin, end, ('Pending',)):
        return jsonify(**res, available=True, state='pending',
                       message='Another request for these dates is still waiting for review. You may still submit; the resort will confirm availability.')
    return jsonify(**res, available=True, state='open', message='Available for your dates.')


@app.route('/book/back')
def leave_booking():
    session.pop("manual_id_mode", None)
    v = current_verification()
    invalidate_identity_verification(v, 'Guest left the booking flow')
    for key in ('verify_id', 'verify_key', 'verify_stage'):
        session.pop(key, None)
    return redirect(url_for('guest_accommodations'))


def render_book(errors=None, form_data=None, status=200):
    from app import render_template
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
        parts = {k: identity_clean(form.get(k), 80) for k in
                 ('last_name', 'given_name')}
        form['name'] = ' '.join(parts[k] for k in ('given_name', 'last_name') if parts[k])
        errors, d, acc = validate_booking(form)
        if not parts['last_name'] or not parts['given_name']:
            errors['name'] = 'Last name and given name are required.'
        if form.get('id_type') not in ID_TYPES or not form.get('manual_consent'):
            errors['_form'] = 'Select an ID type and consent to manual review.'
        try:
            front, back = manual_image('manual_front', True), manual_image('manual_back')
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
            if manual:
                identity = (d['dob'], d['address'], d['id_number'], d['id_expiry'], d['id_type'], '', None)
            if g_row:
                gid = g_row['id']
                if not manual:
                    c.execute(
                    'UPDATE guests SET name=?,facebook=?,dob=?,address=?,id_number=?,id_type=?,id_expiry=?,'
                    'identity_verified_at=?,identity_verification_id=? WHERE id=?',
                    (d['name'], d['facebook'], *identity, gid))
                dup = c.execute("""SELECT reference FROM reservations WHERE guest_id=? AND accommodation_id=? AND checkin=? AND checkout=?
                    AND status IN ('Pending','Confirmed','Checked-in')""", (gid, acc['id'], d['checkin'], d['checkout'])).fetchone()
                if dup:
                    errors['checkin'] = f"You already have an active request for these dates ({dup['reference']}). Use Track Booking to view it."
                    raise ValueError('duplicate')
            else:
                gid = c.execute(
                    'INSERT INTO guests(name,email,phone,facebook,created_at,dob,address,id_number,id_type,id_expiry,'
                    'identity_verified_at,identity_verification_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                    (d['name'], d['email'], d['phone'], d['facebook'], now(), *identity)).lastrowid
            if not manual:
                c.execute('UPDATE identity_verifications SET guest_id=? WHERE id=? AND verify_key=?',
                      (gid, verify['id'], verify['verify_key']))
            ref = new_reference(c)
            rid = c.execute(
                """INSERT INTO reservations(reference,guest_id,accommodation_id,checkin,checkout,booking_type,guests_count,amount,status,payment_status,message,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,'Pending','Unpaid',?,?,?)""",
                (ref, gid, acc['id'], d['checkin'], d['checkout'], d['booking_type'], d['guests'], d['amount'], d['message'], now(), now())).lastrowid
            if manual:
                snapshot = {**parts, **{k: d[k] for k in ('dob','address','id_number','id_type','id_expiry')}}
                c.execute('INSERT INTO manual_id_reviews(reservation_id,fields,front,back,created_at) VALUES(?,?,?,?,?)',
                          (rid, json.dumps(snapshot), front, back, now()))
            for u in c.execute('SELECT * FROM users WHERE active=1').fetchall():
                if u['role'] == 'Owner' or u['can_bookings']:
                    c.execute('INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) VALUES(?,?,?,?,?,?,?)',
                              (u['id'], 'Bookings', 'New booking request', f"{d['name']} requested {acc['name']} ({ref}) for {pdate(d['checkin'])}.", 'reservation', rid, now()))
    except ValueError:
        return render_book(errors, form, 409)
    except sqlite3.Error:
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
    for key in ('verify_id', 'verify_key', 'verify_stage'):
        session.pop(key, None)
    session.pop('manual_id_mode', None)
    return redirect(url_for('booking_confirmation', ref=ref, new=1))


def booking_view(ref):
    ref = normalize_reference(ref)
    return db().execute(
        """SELECT r.*,(SELECT status FROM manual_id_reviews WHERE reservation_id=r.id) manual_id_status,g.name guest_name,g.email,g.phone,g.facebook,a.name accommodation,a.kind,a.price,a.price_unit,a.capacity
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id WHERE r.reference=?""", (ref,)).fetchone()


@app.route('/booking/<ref>')
def booking_confirmation(ref):
    from app import render_template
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
    from app import render_template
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
