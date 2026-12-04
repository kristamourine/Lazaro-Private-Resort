"""Admin for Lazaro Private Resort."""
import lazaro_enhancements as enhance
import math
import os
import re
import secrets
import sqlite3
from auth import can, current_user, login_required, owner_required, password_fingerprint, safe_next
from config import (
    ACC_KINDS,
    ALLOWED_EXTENSIONS,
    BACKUP_DIR,
    BANNER_CATEGORY,
    MAX_GUESTS,
    PHOTO_CATEGORIES,
    UPLOAD_DIR,
    app,
)
from database import backup_db, db, now, tx
from datetime import datetime
from flask import abort, flash, g, jsonify, redirect, request, session, url_for
from identity_ocr import today
from notifications import log
from werkzeug.security import check_password_hash, generate_password_hash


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
    from app import render_template, save_image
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
    from app import render_template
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
                except sqlite3.IntegrityError:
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
    from app import render_template
    ctx = enhance.activity_context(request.args, collapsed_limit=3, max_total=None, expanded_limit=None)
    kept = {k: request.args[k] for k in ('month', 'user', 'q', 'from', 'to') if request.args.get(k)}
    ctx.update(show_all_url=url_for('activity', show=1, all=1, **kept),
               show_less_url=url_for('activity', show=1, **kept))
    return render_template('activity.html', **ctx)


@app.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    from app import render_template, save_image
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
        elif action == 'photo_upload':
            uploads = [u for u in request.files.getlist('image') if u and u.filename]
            if not uploads:
                flash('Choose an image to upload.', 'danger')
            else:
                cat = f.get('category') if f.get('category') in PHOTO_CATEGORIES else 'Resort Photos'
                added = 0
                for up in uploads:
                    fn = save_image(up)
                    if not fn:
                        continue
                    conn.execute('INSERT INTO resort_photos(filename,caption,category,uploaded_by,created_at) VALUES(?,?,?,?,?)',
                                 (fn, f.get('caption', '').strip()[:120], cat, u['id'], now()))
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
    from app import render_template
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
        else:
            abort(403)
        return redirect(url_for('settings'))
    backups = sorted(os.listdir(BACKUP_DIR), reverse=True)[:5] if u['role'] == 'Owner' and os.path.isdir(BACKUP_DIR) else []
    return render_template('settings.html', backups=backups)


@app.route('/notifications', methods=['GET', 'POST'])
@login_required
def notifications():
    from app import render_template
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
    u = current_user()
    n = 0
    pending = 0
    if u:
        conn = db()
        n = conn.execute('SELECT COUNT(*) n FROM notifications WHERE recipient_id=? AND is_read=0', (u['id'],)).fetchone()['n']
        if can('bookings'):
            pending = conn.execute("SELECT COUNT(*) n FROM reservations WHERE status='Pending'").fetchone()['n']
    resp = jsonify(unread=n, pending=pending)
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


@app.route('/pictures')
@login_required
def pictures():
    return redirect(url_for('profile') + '#photos')


@app.route('/favorites')
@app.route('/ongoing')
@login_required
def retired_pages():
    return redirect(url_for('dashboard'))
