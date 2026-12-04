"""Config for Lazaro Private Resort."""
import lazaro_enhancements as enhance
import os
import secrets
from datetime import timedelta
from flask import Flask


BASE_DIR = os.path.abspath(os.path.dirname(__file__))
_MAIL_ENV_KEYS = set()  # keys that came from .env; safe to refresh on edits
_ENV_FILE_SIGNATURE = None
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
PAYMENT_UPLOAD_DIR = os.path.join(DATA_DIR, 'payment_uploads')


for _d in (BACKUP_DIR, INSTANCE_DIR, UPLOAD_DIR, PAYMENT_UPLOAD_DIR):
    os.makedirs(_d, exist_ok=True)


def _resolve_safe_backup_dir():
    """Return a snapshot folder that lives outside the project folder.

    The project folder is sometimes replaced wholesale (re-extracting the
    download deletes `.git`, `backups/` and the database along with it), so a
    copy kept inside it is not a real backup. Snapshots therefore go to the
    user's local application data folder, which no extraction touches.
    Override the location with LAZARO_SAFE_BACKUP_DIR.
    """
    candidates = []
    override = (os.environ.get('LAZARO_SAFE_BACKUP_DIR') or '').strip()
    if override:
        candidates.append(override)
    if os.name == 'nt':
        for root in (os.environ.get('LOCALAPPDATA'), os.environ.get('USERPROFILE')):
            if root:
                candidates.append(os.path.join(root, 'LazaroResort', 'db-backups'))
    else:
        candidates.append(os.path.join(os.path.expanduser('~'), '.lazaro-resort', 'db-backups'))
    candidates.append(os.path.join(os.path.expanduser('~'), 'LazaroResort-db-backups'))
    base = os.path.normcase(BASE_DIR)
    for path in candidates:
        path = os.path.abspath(os.path.expanduser(path))
        if os.path.normcase(path) == base or os.path.normcase(path).startswith(base + os.sep):
            continue  # never inside the folder that gets replaced
        try:
            os.makedirs(path, exist_ok=True)
            return path
        except OSError:
            continue
    return os.path.join(os.path.expanduser('~'), 'LazaroResort-db-backups')


SAFE_BACKUP_DIR = _resolve_safe_backup_dir()
try:
    SAFE_BACKUP_KEEP = max(3, int(os.environ.get('LAZARO_BACKUP_KEEP', '40')))
except (TypeError, ValueError):
    SAFE_BACKUP_KEEP = 40

for _legacy in os.listdir(UPLOAD_DIR):
    if _legacy.startswith('ref-') and os.path.isfile(os.path.join(UPLOAD_DIR, _legacy)):
        _target = os.path.join(PAYMENT_UPLOAD_DIR, _legacy)
        if not os.path.exists(_target):
            os.replace(os.path.join(UPLOAD_DIR, _legacy), _target)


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
    MAX_CONTENT_LENGTH=5 * 1024 * 1024,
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
SCHEMA_VERSION = 8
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
PHOTO_CATEGORIES = ['Resort Photos', 'Rooms', 'Cottages', 'Villas', 'Swimming Pools', 'Facilities', 'Homepage Banner']
BANNER_CATEGORY = 'Homepage Banner'
MAX_NIGHTS = 30
MAX_GUESTS = 100          # safety ceiling for "no guest limit" requests
RESET_CODE_MINUTES = 5   # an emailed/SMS password-reset code lives this long
RESET_CODE_ATTEMPTS = 5   # wrong guesses allowed before a new code is needed
RESET_RESEND_SECONDS = 60  # strict per-account resend cooldown
RESET_SMS_HOURLY_LIMIT = 3  # anti-SMS-pumping per account/IP
RESET_VERIFIED_MINUTES = 10  # time to choose a new password after the code checks out
PAYMENT_METHODS = ('Cash', 'GCash', 'Bank Transfer', 'E-wallet', 'Other')
IDENTITY_BUILD = 'hybrid-reader-v30-adaptive'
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
status_label = enhance.status_label
