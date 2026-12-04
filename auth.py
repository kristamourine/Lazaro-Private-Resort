"""Auth for Lazaro Private Resort."""
import hashlib
import lazaro_enhancements as enhance
import re
import secrets
import time
from config import (
    IDENTITY_BUILD,
    RESET_CODE_ATTEMPTS,
    RESET_CODE_MINUTES,
    RESET_RESEND_SECONDS,
    RESET_SMS_HOURLY_LIMIT,
    RESET_VERIFIED_MINUTES,
    app,
)
from database import db, now
from datetime import datetime, timedelta
from flask import abort, flash, g, redirect, request, session, url_for
from functools import wraps
from identity_ocr import APP_TZ
from werkzeug.security import check_password_hash, generate_password_hash


def current_user():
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
    @login_required
    @wraps(fn)
    def wrapped(*a, **kw):
        if current_user()['role'] != 'Owner':
            abort(403)
        return fn(*a, **kw)
    return wrapped


def perm_required(perm):
    def deco(fn):
        @login_required
        @wraps(fn)
        def wrapped(*a, **kw):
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


@app.route('/login', methods=['GET', 'POST'])
def login():
    from app import render_template
    from notifications import log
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
    from web_helpers import deliverable_email, resort_inbox
    own = deliverable_email(user['email'])
    if own:
        return own, ''
    for addr in resort_inbox():
        return addr, user['email']
    return '', ''


def find_reset_user(conn, contact):
    """Find active account by primary email, backup email, or E.164 phone."""
    from reservations import norm_e164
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
    from reservations import norm_e164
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
    from app import render_template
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
    from app import render_template, send_email
    from notifications import send_sms
    from reservations import norm_e164
    from web_helpers import deliverable_email, resort_row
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
    from notifications import log
    if session.get('user_id'):
        log('Logout')
        enhance.log_login('Logout')
    session.clear()
    flash('You have been logged out.', 'success')
    return redirect(url_for('index'))
