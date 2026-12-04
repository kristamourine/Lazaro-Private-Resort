"""Notifications for Lazaro Private Resort."""
import json
import os
import smtplib
import sqlite3
import time
import urllib.request
from auth import current_user
from config import BASE_DIR, _load_env_file, app
from database import db, marks, now, tx
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from flask import request, session
from identity_ocr import today
from urllib.parse import urlencode
from web_helpers import deliverable_email, payment_options_text, pdate, resort_inbox, resort_row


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
        notify_target(r['id'], category, title, message, related_type, related_id)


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


@app.before_request
def housekeeping():
    if request.endpoint not in (None, 'static') and session.get('user_id'):
        try:
            ensure_upcoming_notifications()
        except sqlite3.Error:
            pass


_last_pending_sweep = 0.0


@app.before_request
def sweep_expired_holds():
    """Close stale Pending holds on public and staff requests (throttled)."""
    from reservations import expire_stale_pending
    global _last_pending_sweep
    if request.endpoint in (None, 'static') or request.method not in ('GET', 'HEAD', 'POST'):
        return
    if time.time() - _last_pending_sweep < 60:
        return
    _last_pending_sweep = time.time()
    try:
        with tx() as c:
            expire_stale_pending(c)
    except sqlite3.Error:
        app.logger.exception('Could not sweep expired pending reservations')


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


def _send_resend(cfg, recipients, subject, body):
    """Send through Resend's REST API over HTTPS (works on Render Free)."""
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
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        detail = exc.read(400).decode('utf-8', 'replace')
        app.logger.error('Resend rejected email (%s): %s', exc.code, detail)
        return False
    except Exception:
        app.logger.exception('Could not send email via Resend: %s', subject)
        return False


def send_sms(to_number, body):
    """Send an OTP SMS through configured Twilio or Semaphore; never reveal secrets."""
    from reservations import norm_e164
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
            app.logger.info('Email delivered to %s: %s', recipient, subject)
            return True
        except Exception:
            app.logger.exception('Could not send email to %s: %s', recipient, subject)
            return False

    results = [deliver(addr) for addr in recipients]
    return all(results)


def _booking_email_details(r):
    site = resort_row()
    resort_name = (site['name'] if site else '') or 'Lazaro Private Resort'
    ptype = r['booking_type'] or 'Overnight'
    amount = f'\u20b1{float(r["amount"] or 0):,.2f}'
    if ptype == 'Day-use' or not r['checkout']:
        dates = f'Date: {pdate(r["checkin"])} (day-use)'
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
    from app import send_email
    from guest import booking_view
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
