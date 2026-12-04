"""Web helpers for Lazaro Private Resort."""
import lazaro_rooms as rooms
import os
from urllib.parse import urlencode
import re
from auth import can, csrf_token, current_user
from config import (
    MAX_GUESTS,
    PRICE_UNITS,
    RESORT_EMAIL,
    RESORT_FACEBOOK,
    RESORT_PHONE,
    STATUSES,
    app,
    status_label,
)
from database import db
from datetime import date, datetime
from flask import url_for
from identity_ocr import today
from markupsafe import Markup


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


def gmail_href(e):
    """Open Gmail web compose directly with this email as recipient; empty -> ''."""
    e = (e or '').strip()
    return 'https://mail.google.com/mail/?view=cm&fs=1&' + urlencode({'to': e}) if e else ''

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


def show_phone(p):
    return p if can('guests') else mask_phone(p)


def show_email(e):
    return e if can('guests') else 'Hidden (no guest-records access)'


app.jinja_env.globals['tel_href'] = tel_href
app.jinja_env.globals['mailto_href'] = mailto_href
app.jinja_env.globals['gmail_href'] = gmail_href
app.jinja_env.globals['facebook_url'] = facebook_url
app.jinja_env.filters['tel_href'] = tel_href
app.jinja_env.filters['mailto_href'] = mailto_href
app.jinja_env.filters['gmail_href'] = gmail_href
app.jinja_env.filters['facebook_url'] = facebook_url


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
    from app import send_email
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
           'unread_count': 0, 'recent_notifications': [], 'pending_bookings': 0}
    if u:
        conn = db()
        ctx['unread_count'] = conn.execute(
            'SELECT COUNT(*) n FROM notifications WHERE recipient_id=? AND is_read=0', (u['id'],)).fetchone()['n']
        ctx['recent_notifications'] = conn.execute(
            'SELECT * FROM notifications WHERE recipient_id=? ORDER BY created_at DESC, id DESC LIMIT 6', (u['id'],)).fetchall()
        if can('bookings'):
            ctx['pending_bookings'] = conn.execute(
                "SELECT COUNT(*) n FROM reservations WHERE status='Pending'").fetchone()['n']
    return ctx
