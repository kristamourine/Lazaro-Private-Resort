"""Payments for Lazaro Private Resort."""
import lazaro_enhancements as enhance
import math
import os
import re
import secrets
import sqlite3
from auth import can, current_user, login_required, perm_required, safe_next
from config import ALLOWED_EXTENSIONS, PAYMENT_METHODS, PAYMENT_UPLOAD_DIR, app
from database import db, now, tx
from datetime import date
from flask import abort, flash, redirect, request, send_from_directory, session, url_for
from identity_ocr import today
from notifications import log, notify
from web_helpers import peso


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
@perm_required('payments')
def payments():
    from app import render_template, save_reference_image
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
                except sqlite3.IntegrityError:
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
    open_res = conn.execute("""SELECT r.id,r.reference,r.amount,r.status,g.name guest_name,COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0) paid
        FROM reservations r JOIN guests g ON g.id=r.guest_id WHERE r.status NOT IN ('Cancelled','Declined') ORDER BY r.created_at DESC""").fetchall()
    nonce = session.get('payment_nonce') or secrets.token_hex(16)
    session['payment_nonce'] = nonce
    is_owner = current_user()['role'] == 'Owner'
    show_receipts = can('payments')
    show_refunds = is_owner
    ctx = {
        'open_res': [r for r in open_res if r['amount'] - r['paid'] > 0.001],
        'pre': request.args.get('reservation_id', type=int),
        'payment_nonce': nonce,
        'show_receipts': show_receipts,
        'show_revenue': is_owner,
        'show_refunds': show_refunds,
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
        ctx.update({'refund_rows': refunds['rows'], 'refund_payments': refunds['payments']})
    return render_template('payments.html', **ctx)
