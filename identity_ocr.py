"""ID parsing, OCR consensus, field validation and face descriptor utilities."""
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    APP_TZ = ZoneInfo('Asia/Manila')
except ZoneInfoNotFoundError:
    # Windows has no system tz database; tzdata is optional in requirements.
    # Asia/Manila is a fixed UTC+8 zone, so this is an exact equivalent.
    APP_TZ = timezone(timedelta(hours=8))

def today():
    """Current calendar date in Asia/Manila."""
    return datetime.now(APP_TZ).date()



ID_TYPES = ('Philippine National ID', "Driver's License", 'Passport', 'UMID')
# The OCR text must actually look like the ID type the guest selected. These
# are local, heuristic checks - they cannot confirm that a document is genuine.
ID_TYPE_KEYWORDS = {
    'Philippine National ID': ('philippine national id', 'philippine nationa',
                               'philippine identification', 'philsys', 'national id',
                               'ephilid', 'e-philid', 'pambansang pagkakakilanlan',
                               'pambansang pagkakakilanlan', 'pcn'),
    "Driver's License": ("driver's license", 'drivers license', 'driver license',
                         'drivers licence', 'driving licence', 'land transportation office',
                         'lto'),
    'Passport': ('passport', 'pasaporte'),
    'UMID': ('umid', 'unified multi-purpose id', 'unified multipurpose id', 'crn'),
}
ID_TYPE_SCHEMAS = {
    'Philippine National ID': {
        'expiry_required': False, 'address_required': True,
        'id_number_pattern': r'(?:\d{4}-){3}\d{4}|(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{6}',
        'id_number_label': '16-digit PhilSys Card Number or 6-character Digital ID',
        'keywords': ('republika ng pilipinas', 'republic of the philippines',
                     'pambansang pagkakakilanlan', 'philippine national id',
                     'philippine identification', 'apelyido', 'mga pangalan',
                     'tirahan', 'philsys', 'pcn'),
    },
    'UMID': {
        'expiry_required': False, 'address_required': True,
        'id_number_pattern': r'\d{4}-\d{7}-\d',
        'id_number_label': '12-digit CRN (XXXX-XXXXXXX-X)',
        'keywords': ('umid', 'unified multi-purpose id', 'unified multipurpose id', 'umid no'),
    },
    "Driver's License": {
        'expiry_required': True, 'address_required': True,
        'id_number_pattern': r'[A-Z]\d{2}-\d{2}-\d{6}',
        'id_number_label': 'License No. (X00-00-000000)',
        'keywords': ("driver's license", 'drivers license', 'driver license', 'drivers licence', 'driving licence'),
    },
    'Passport': {
        'expiry_required': True, 'address_required': False,
        'id_number_pattern': r'[A-Z0-9]{9}',
        'id_number_label': 'Passport No.',
        'keywords': ('passport',),
    },
}

OCR_FIELD_LABELS = {
    'full_name': ('full name', 'name of holder', 'surname', 'apelyido',
                  'last name', 'first name', 'given names', 'pangalan'),
    'dob': ('date of birth', 'birth date', 'd.o.b', 'dob',
            'petsa ng kapanganakan', 'kapanganakan'),
    'address': ('address', 'adoress', 'tirahan'),
    'id_number': ('id no', 'id number', 'id #', 'license no', 'license #',
                  'dl no', 'passport no', 'passport #', 'umid no', 'crn',
                  'digital id number', 'philsys card number', 'philsys card no',
                  'card number', 'card no', 'pcn', 'psn'),
}
IDENTITY_MONTHS = {
    'january': 1, 'jan': 1, 'february': 2, 'feb': 2, 'march': 3, 'mar': 3,
    'april': 4, 'apr': 4, 'may': 5, 'june': 6, 'jun': 6, 'july': 7, 'jul': 7,
    'august': 8, 'aug': 8, 'september': 9, 'sep': 9, 'october': 10, 'oct': 10,
    'november': 11, 'nov': 11, 'december': 12, 'dec': 12,
    'enero': 1, 'pebrero': 2, 'marso': 3, 'abril': 4, 'mayo': 5, 'hunyo': 6,
    'hulyo': 7, 'agosto': 8, 'septiyembre': 9, 'oktubre': 10, 'nobyembre': 11,
    'disyembre': 12,
}
OCR_LABEL_PATTERNS = {
    'full_name': re.compile(
        r'\b(?:full\s*name|name\s*of\s*holder)\b', re.I),
    'dob': re.compile(
        r'(?:date\s*o[fe]\s*birth|birth\s*date|birthdate|d\.?\s*o\.?\s*b\.?|'
        r'petsa\s*ng\s*kapanganakan|kapanganakan)', re.I),
    'address': re.compile(r'(?:address|adoress|tirahan)', re.I),
    'id_number': re.compile(
        r'\b(?:digital\s*id\s*number|phil\s*sys\s*(?:card\s*)?(?:no\.?|number|#)|'
        r'card\s*(?:no\.?|number|#)|pcn|psn|id\s*(?:no\.?|number|#)|'
        r'license\s*(?:no\.?|number|#)|dl\s*(?:no\.?|number)|'
        r'passport\s*(?:no\.?|number|#)|umid\s*(?:no\.?|number)|crn)\b', re.I),
    'expiry': re.compile(
        r'\b(?:date\s*of\s*expiry|expiry|expiration|valid\s*until|expires|hanggang)\b', re.I),
}
OCR_NAME_COMPONENTS = re.compile(
    r'(?:first\s*name|given\s*names?|mga\s*pangalan|gitnang\s*apelyido|middle\s*name|'
    r'last\s*name|surname|apelyido|pangalan)', re.I)

def identity_clean(value, limit=180):
    return re.sub(r'\s+', ' ', str(value or '')).strip()[:limit]


def parse_identity_date(value):
    """Normalise common ID date formats, including month names, to YYYY-MM-DD."""
    s = identity_clean(value, 40).replace('–', '-').replace('—', '-')
    s = re.sub(r'\s*,\s*', ' ', s)
    s = re.sub(r'\s*[-/.]\s*', '-', s)
    s = re.sub(r'\s+', ' ', s).strip()
    s = re.sub(r'(?<=\d)\s+(?=\d)', '-', s) if re.fullmatch(r'\d{1,4}\s+\d{1,2}\s+\d{1,4}', s) else s
    s = re.sub(r'(?<=[A-Za-z])[-.](?=\s*\d)', ' ', s)
    s = re.sub(r'(?<=\d)-(?=[A-Za-z])', ' ', s)
    s = re.sub(r'(?<=[A-Za-z])-(?=\d)', ' ', s)
    m = re.fullmatch(r'(\d{4})-(\d{1,2})-(\d{1,2})', s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.fullmatch(r'(\d{1,2})-(\d{1,2})-(\d{4})', s)
        if m:
            mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if mo > 12 and d <= 12:
                mo, d = d, mo
        else:
            m = re.fullmatch(r'([A-Za-z]+)\s+(\d{1,2})(?:,)?\s*(\d{4})', s)
            if m and m.group(1).lower() in IDENTITY_MONTHS:
                mo, d, y = IDENTITY_MONTHS[m.group(1).lower()], int(m.group(2)), int(m.group(3))
            else:
                m = re.fullmatch(r'(\d{1,2})\s+([A-Za-z]+)(?:,)?\s*(\d{4})', s)
                if not m or m.group(2).lower() not in IDENTITY_MONTHS:
                    return ''
                d, mo, y = int(m.group(1)), IDENTITY_MONTHS[m.group(2).lower()], int(m.group(3))
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ''


def detect_identity_type(text):
    """Classify a Philippine ID from its printed header, MRZ, or QR field names."""
    raw = str(text or '')
    s = re.sub(r'\s+', ' ', raw).upper()
    compact_pcn = re.sub(r'[\s\-]', '', s)
    if re.fullmatch(r'\d{16}', compact_pcn):
        return 'Philippine National ID'
    if re.search(r"\b(?:LAND TRANSPORTATION OFFICE|DRIVER'?S LICEN[CS]E|DRIVER LICEN[CS]E|LTO)\b", s):
        return "Driver's License"
    if re.search(r'\b(?:UNIFIED MULTI[- ]?PURPOSE ID|UMID|CRN)\b', s):
        return 'UMID'
    national_markers = (
        'PHILIPPINE IDENTIFICATION', 'PHILIPPINE NATIONAL ID', 'PHILSYS',
        'PAMBANSANG PAGKAKAKILANLAN', 'PCN', 'EPHILID', 'E-PHILID',
        'PHILIPPINE NATIONA',
    )
    philsys_structure = ('DIGITAL ID NUMBER' in s and any(
        marker in s for marker in ('APELYIDO', 'TIRAHAN', 'MGA PANGALAN')))
    if any(marker in s for marker in national_markers) or philsys_structure:
        return 'Philippine National ID'
    mrz_lines = [re.sub(r'\s+', '', line).upper() for line in raw.splitlines()]
    has_td3_mrz = any(
        re.match(r'^(?:P<PHL|PPPHL)[A-Z0-9<]{35,}', line) and
        index + 1 < len(mrz_lines) and
        re.match(r'^[A-Z0-9<]{40,}', mrz_lines[index + 1])
        for index, line in enumerate(mrz_lines))
    if has_td3_mrz or re.search(r'\b(?:PASAPORTE|PASSPORT)\b', s):
        return 'Passport'
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        payload = None
    if isinstance(payload, dict):
        keys = {re.sub(r'[^a-z]', '', str(key).lower()) for key in payload}
        if 'pcn' in keys or {'firstname', 'lastname', 'birthdate'} <= keys:
            return 'Philippine National ID'
    return ''


def parse_mrz_date(raw, expiry=False):
    """Resolve a YYMMDD MRZ date against today, including century rollover."""
    value = re.sub(r'\D', '', str(raw or ''))
    if len(value) != 6:
        return ''
    yy, month, day = int(value[:2]), int(value[2:4]), int(value[4:6])
    year = (today().year // 100) * 100 + yy
    try:
        parsed = date(year, month, day)
    except ValueError:
        return ''
    if not expiry and parsed >= today():
        year -= 100
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ''


OCR_UI_NOISE = re.compile(
    r'^(?:[\[\]()={}<>|\\/_:;,.+\-\s]+|enlarge\s*qr|show\s*back(?:\s*id)?|'
    r'back\s*id|close(?:\s*x)?|view|scan|qr|fi|lp|hx)$', re.I)


def extract_national_number(text, qr_number=''):
    """Extract a PCN or explicitly labeled digital code; reject ambiguous candidates."""
    raw = str(text or '').upper().translate(str.maketrans({0x2013: '-', 0x2014: '-', 0x2212: '-', 0x2011: '-'}))
    qr = re.sub(r'[\s.\-]', '', str(qr_number or '').upper())
    def format_pcn(value):
        return '-'.join(value[i:i+4] for i in range(0, 16, 4))
    if re.fullmatch(r'[0-9]{16}', qr):
        return format_pcn(qr)
    # Permit wrapped groups and spacing within groups, but never join unrelated lines.
    matches = re.findall(r'(?<![A-Z0-9])([0-9]{4}(?:[ \t.\-]*[0-9]{4}){3})(?![A-Z0-9])', raw)
    matches += re.findall(r'(?m)^\s*([0-9]{4}[ \t.\-]+[0-9]{4}[ \t.\-]*\n[ \t]*[0-9]{4}[ \t.\-]+[0-9]{4})[ \t]*$', raw)
    numbers = {re.sub(r'\D', '', value) for value in matches}
    if len(numbers) == 1:
        return format_pcn(numbers.pop())
    if len(numbers) > 1:
        return ''
    label = re.compile(r'\bDIG[I1L]TAL\s*[I1L]D\s*(?:NUMBER|NUM8ER|N0\.?|NO\.?|#)\s*[:./-]*[ \t]*')
    def digital(value):
        value = re.sub(r'[ \t-]', '', value.strip().upper())
        return value if re.fullmatch(r'(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{6}', value) else ''
    codes = set()
    for match in label.finditer(raw):
        tail = raw[match.end():].split('\n')
        for line in tail[:2] if not tail[0].strip() else tail[:1]:
            code = digital(line.strip(' :;,.|'))
            if code:
                codes.add(code)
    if digital(qr):
        codes.add(digital(qr))
    return codes.pop() if len(codes) == 1 else ''


def parse_identity_ocr(text, id_type='', qr_text=''):
    """Conservatively extract labeled ID fields; never invent missing values."""
    raw_text = str(text or '')
    qr_fields = {}
    try:
        qr_payload = json.loads(str(qr_text or ''))
    except (TypeError, ValueError):
        qr_payload = None
    if isinstance(qr_payload, dict):
        for nested_key in ('subject', 'data', 'demographics'):
            nested = qr_payload.get(nested_key)
            if isinstance(nested, dict):
                qr_payload = {**qr_payload, **nested}
        aliases = {
            'surname': ('surname', 'lastname', 'last_name', 'family_name'),
            'given_name': ('givenname', 'given_name', 'firstname', 'first_name', 'given_names'),
            'dob': ('dob', 'birthdate', 'birth_date', 'dateofbirth', 'date_of_birth'),
            'address': ('address', 'residentialaddress', 'residential_address'),
            'id_number': ('pcn', 'idnumber', 'id_number', 'digitalidnumber', 'digital_id_number'),
        }
        payload_keys = {re.sub(r'[^a-z0-9]', '', str(key).lower()): value for key, value in qr_payload.items()}
        for field, names in aliases.items():
            for alias in names:
                key = re.sub(r'[^a-z0-9]', '', alias.lower())
                if key in payload_keys and isinstance(payload_keys[key], (str, int)):
                    qr_fields[field] = identity_clean(payload_keys[key], 180)
                    break

    lines = [identity_clean(line, 240) for line in raw_text.splitlines()]
    lines = [line for line in lines if line and not OCR_UI_NOISE.fullmatch(line)]
    mrz = None
    mrz_name = None
    for line in lines:
        if not mrz_name:
            mrz_name = re.search(
                r'\bP<[A-Z0-9<]{3}([A-Z<]+?)<<([A-Z<]+?)<*$', line.upper())
        candidate = line.replace(' ', '').upper()
        mrz = re.search(
            r'^([A-Z0-9<]{9})\d[A-Z]{3}(\d{6})\d([MF<])(\d{6})\d', candidate)
        if mrz:
            break

    def value_after_label(line, pattern):
        match = pattern.search(line)
        value = line[match.end():] if match else line
        for other in OCR_LABEL_PATTERNS.values():
            if other is not pattern:
                value = other.split(value, maxsplit=1)[0]
        value = re.sub(r'\b(?:full\s*name|name\s*of\s*holder|given\s*names?|mga\s*pangalan|'
                       r'first\s*name|gitnang\s*apelyido|middle\s*name|last\s*name|surname|apelyido|pangalan|'
                       r'date\s*of\s*birth|birth\s*date|birthdate|d\.?\s*o\.?\s*b\.?|'
                       r'petsa\s*ng\s*kapanganakan|kapanganakan|address|adoress|tirahan|'
                       r'digital\s*id\s*number|phil\s*sys\s*(?:card\s*)?(?:no\.?|number|#)|'
                       r'card\s*(?:no\.?|number|#)|pcn|psn|id\s*(?:no\.?|number|#)|'
                       r'license\s*(?:no\.?|number|#)|dl\s*(?:no\.?|number)|'
                       r'passport\s*(?:no\.?|number|#)|umid\s*(?:no\.?|number)|'
                       r'crn|date\s*of\s*expiry|'
                       r'expiry|expiration|valid\s*until|expires|hanggang)\b', ' ', value, flags=re.I)
        return re.sub(r'^[\s:/;,.\-]+|[\s:/;,.\-]+$', '', re.sub(r'\s+', ' ', value)).strip()

    def following(key, accept, max_lines=4):
        pattern = OCR_LABEL_PATTERNS[key]
        for index, line in enumerate(lines):
            if not pattern.search(line):
                continue
            inline = value_after_label(line, pattern)
            if inline and accept(inline):
                return inline
            for candidate in lines[index + 1:index + max_lines + 1]:
                if OCR_NAME_COMPONENTS.search(candidate) or any(
                        other.search(candidate) for name, other in OCR_LABEL_PATTERNS.items()
                        if name != key):
                    break
                if OCR_UI_NOISE.fullmatch(candidate):
                    continue
                if accept(candidate):
                    return candidate
        return ''

    def valid_name(value):
        value = re.sub(
            r'\b(?:republic|philippines|pilipinas|national|identity|identification|'
            r'pambansang|pagkakakilanlan|full\s*name|given\s*names?|first\s*name|'
            r'middle\s*name|last\s*name|surname|apelyido|pangalan|address|tirahan|'
            r'date\s*of\s*birth|kapanganakan|id\s*(?:no\.?|number))\b',
            ' ', value, flags=re.I)
        value = re.sub(r'\s+', ' ', value).strip().upper()
        words = value.split()
        return (value if 1 <= len(words) <= 12 and value and value[0].isalpha() and
                all(c.isalpha() or c in " .,'’-" for c in value) else '')

    qr_id_type = detect_identity_type(qr_text)
    ocr_id_type = detect_identity_type(raw_text)
    selected_id_type = (qr_id_type if qr_id_type == 'Philippine National ID' else
                        ocr_id_type or qr_id_type or identity_clean(id_type, 40))
    qr_name = ''
    if qr_fields.get('given_name') and qr_fields.get('surname'):
        qr_name = valid_name(' '.join(filter(None, (
            qr_fields.get('given_name'), qr_fields.get('surname')))))
    name = qr_name if selected_id_type == 'Philippine National ID' else ''
    if selected_id_type == 'Passport' and mrz_name:
        surname = re.sub(r'<+', ' ', mrz_name.group(1)).strip()
        given_names = re.sub(r'<+', ' ', mrz_name.group(2)).strip()
        name = valid_name(given_names + ' ' + surname)
    if not name:
        name = valid_name(following('full_name', valid_name))
    if not name:
        # Split-name layouts often label each component separately; read only given + last name.
        component_patterns = (
            re.compile(r'\b(?:first\s*name|given\s*names?|mga\s*pangalan|pangalan)\b', re.I),
            re.compile(r'\b(?:surname|last\s*name|(?<!gitnang )apelyido)\b', re.I),
        )
        middle_guard = re.compile(r'\b(?:middle\s*name|gitnang\s*apelyido|gitnang\s*pangalan)\b', re.I)
        parts = []
        for component in component_patterns:
            component_value = ''
            for line_index, line in enumerate(lines):
                if not component.search(line):
                    continue
                if component is component_patterns[1] and middle_guard.search(line):
                    continue
                component_value = valid_name(value_after_label(line, component))
                if not component_value:
                    for candidate in lines[line_index + 1:line_index + 4]:
                        if OCR_NAME_COMPONENTS.search(candidate) or any(
                                other.search(candidate) for other in OCR_LABEL_PATTERNS.values()):
                            break
                        component_value = valid_name(candidate)
                        if component_value:
                            break
                if component_value:
                    break
            parts.append(component_value)
        name = ' '.join(filter(None, parts)) if parts[0] and parts[1] else ''
    if not name and selected_id_type == "Driver's License":
        for line in lines:
            match = re.fullmatch(r'\s*([A-Z][A-Z .\'-]+),\s*([A-Z][A-Z .\'-]+)\s*', line, re.I)
            if match:
                name = valid_name(match.group(2) + ' ' + match.group(1))
                if name:
                    break
    if not name and mrz_name:
        surname = re.sub(r'<+', ' ', mrz_name.group(1)).strip()
        given_names = re.sub(r'<+', ' ', mrz_name.group(2)).strip()
        name = valid_name(given_names + ' ' + surname)
    if not name and qr_fields.get('given_name') and qr_fields.get('surname'):
        name = valid_name(' '.join(filter(None, (
            qr_fields.get('given_name'), qr_fields.get('surname')))))

    def labeled_dob(value):
        # Read a date only from the DOB label or its immediate value, not expiry.
        if OCR_LABEL_PATTERNS['expiry'].search(value):
            value = OCR_LABEL_PATTERNS['expiry'].split(value, maxsplit=1)[0]
        pattern = (r'(?<!\w)(?:\d{4}\s*[-/. ]\s*\d{1,2}\s*[-/. ]\s*\d{1,2}|'
                   r'\d{1,2}\s*[-/. ]\s*\d{1,2}\s*[-/. ]\s*\d{4}|'
                   r'[A-Za-z]+\.?[ -]+\d{1,2}\s*,?\s*[- ]?\s*\d{4}|'
                   r'\d{1,2}[ -]+[A-Za-z]+\.?[ ,.-]+\d{4})(?!\w)')
        dates = {parse_identity_date(m.group()) for m in re.finditer(pattern, value)} - {''}
        return next(iter(dates)) if len(dates) == 1 else ''

    dob_raw = ''
    if selected_id_type == 'Passport' and mrz:
        dob_raw = parse_mrz_date(mrz.group(2), expiry=False)
    if not dob_raw:
        for i, line in enumerate(lines):
            label = OCR_LABEL_PATTERNS['dob'].search(line)
            if not label:
                continue
            tail = line[label.end():]
            dob_raw = labeled_dob(tail)
            if not dob_raw:
                for candidate in lines[i+1:i+4]:
                    if OCR_LABEL_PATTERNS['dob'].search(candidate):
                        dob_raw = labeled_dob(OCR_LABEL_PATTERNS['dob'].split(candidate, maxsplit=1)[-1])
                    elif OCR_NAME_COMPONENTS.search(candidate) or any(p.search(candidate) for k,p in OCR_LABEL_PATTERNS.items() if k != 'dob'):
                        break
                    else:
                        dob_raw = labeled_dob(candidate)
                    if dob_raw:
                        break
            if dob_raw:
                break
    qr_dob = labeled_dob(qr_fields.get('dob', ''))
    if qr_dob and (selected_id_type == 'Philippine National ID' or not dob_raw):
        dob_raw = qr_dob
    if not dob_raw and mrz:
        dob_raw = parse_mrz_date(mrz.group(2), expiry=False)

    address = ''
    address_hints = re.compile(
        r'\b(?:street|st\.?|road|rd\.?|highway|hwy\.?|barangay|brgy\.?|purok|sitio|'
        r'zone|village|subdivision|subd\.?|city|municipality|province|philippines|'
        r'batangas|lipa|calabarzon|block|blk\.?|lot|unit|phase|poblacion)\b', re.I)

    def address_fragment(value):
        value = identity_clean(value, 180)
        value = re.sub(
            r'\b(?:\d{4}(?:[-.\s]?\d{4}){3}|[A-Z]{1,3}\d{4,})\b',
            ' ', value, flags=re.I)
        value = re.sub(r'(?:^|,\s*)PHL(?:\s*,|\s*$)', ' ', value, flags=re.I)
        value = re.sub(r'\s*,\s*(?:,\s*)+', ', ', value)
        value = re.sub(r'\s+', ' ', value).strip(' ,;:/-')
        if (len(value) < 3 or not re.search(r'[A-Za-z]', value) or
                OCR_UI_NOISE.fullmatch(value) or parse_identity_date(value) or
                OCR_NAME_COMPONENTS.search(value) or
                any(other.search(value) for name, other in OCR_LABEL_PATTERNS.items()
                    if name != 'address')):
            return ''
        if re.fullmatch(r'[A-Z0-9-]{5,}', value, re.I) and (
                re.search(r'\d', value) or len(value) < 3):
            return ''
        return value

    def looks_like_address(value):
        return bool(address_hints.search(value) or
                    (re.search(r'\d', value) and re.search(r'[A-Za-z]', value)) or
                    (',' in value and len(value.split()) >= 2))

    if selected_id_type == 'Philippine National ID':
        address = address_fragment(qr_fields.get('address', ''))
    for index, line in enumerate(lines):
        if address:
            break
        pattern = OCR_LABEL_PATTERNS['address']
        if not pattern.search(line):
            continue
        fragments = []
        inline = address_fragment(value_after_label(line, pattern))
        if inline:
            fragments.append(inline)
        interleaved = False
        for candidate in lines[index + 1:index + 9]:
            if OCR_UI_NOISE.fullmatch(candidate) or parse_identity_date(candidate):
                continue
            if pattern.search(candidate):
                if fragments:
                    break
                continue
            other_label = (re.match(r'^(?:nationality|sex|gender|blood type|height|weight|restrictions|conditions)\s*[:.]', candidate, re.I) or OCR_NAME_COMPONENTS.search(candidate) or
                           any(other.search(candidate) for name, other in OCR_LABEL_PATTERNS.items()
                               if name != 'address'))
            if other_label:
                if fragments:
                    break
                # Only the digital number label may share the address row/column.
                if not re.search(r'\bdigital\s*id\s*number\b', candidate, re.I):
                    break
                interleaved = True
                continue
            fragment = address_fragment(candidate)
            if fragment and (not interleaved or looks_like_address(fragment)):
                fragments.append(fragment)
            elif fragments:
                break
        if fragments:
            address = ', '.join(fragments)
            break

    if not address and selected_id_type != 'Passport':
        address = address_fragment(qr_fields.get('address', ''))

    id_number = ''
    if selected_id_type == 'Passport' and mrz:
        id_number = mrz.group(1).replace('<', '')
    if not id_number and selected_id_type == "Driver's License":
        license_match = re.search(r'\b([A-Z]\d{2})[ \t.\-–—]*([0-9]{2})[ \t.\-–—]*([0-9]{6})\b', raw_text, re.I)
        if license_match:
            id_number = '-'.join(license_match.groups())
    if not id_number and selected_id_type == 'UMID':
        crn_match = re.search(r'\b(\d{4})[-\s]?(\d{7})[-\s]?(\d)\b', raw_text)
        if crn_match:
            id_number = '-'.join(crn_match.groups())
    if not id_number and selected_id_type == 'Philippine National ID':
        id_number = extract_national_number(raw_text, qr_fields.get('id_number', ''))
    if not id_number and selected_id_type != 'Philippine National ID':
        schema_pattern = ID_TYPE_SCHEMAS.get(selected_id_type, {}).get('id_number_pattern')
        id_number = following('id_number', lambda value: bool(schema_pattern and re.fullmatch(
            schema_pattern, value.upper())), 2)
    if not id_number:
        # Accept explicitly labeled numbers with unusual formatting; never guess from unrelated text.
        id_number = following('id_number', lambda value: bool(
            re.fullmatch(r'[A-Z0-9][A-Z0-9 .–—/\-]{3,39}', value.upper())
            and any(c.isdigit() for c in value) and not parse_identity_date(value)), 2)
    id_number = normalize_identity_number(id_number, selected_id_type)
    expiry_raw = following('expiry', lambda value: bool(parse_identity_date(value)), 4)
    if not expiry_raw and mrz:
        expiry_raw = parse_mrz_date(mrz.group(4), expiry=True)
    if selected_id_type == 'Philippine National ID':
        digits = re.sub(r'[-.\s]', '', id_number)
        if re.fullmatch(r'\d{16}', digits):
            id_number = '-'.join(digits[i:i + 4] for i in range(0, 16, 4))
    elif selected_id_type == 'UMID':
        digits = re.sub(r'[-.\s]', '', id_number)
        if re.fullmatch(r'\d{12}', digits):
            id_number = digits[:4] + '-' + digits[4:11] + '-' + digits[11]

    return {
        'full_name': name.upper()[:80],
        'dob': parse_identity_date(dob_raw),
        'address': address[:180],
        'id_number': id_number[:40],
        'expiry': parse_identity_date(expiry_raw) if ID_TYPE_SCHEMAS.get(selected_id_type, {}).get('expiry_required') else '',
    }


def hybrid_identity_fields(text, id_type, qr_text):
    """Merge structured QR suggestions with printed OCR; conflicts require review."""
    printed = parse_identity_ocr(text, id_type, '')
    qr = {key: '' for key in printed}
    try:
        payload = json.loads(qr_text or '')
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        # Inspect known demographic containers, including nested signed envelopes.
        values = {}
        def collect(obj, depth=0):
            if not isinstance(obj, dict) or depth > 5:
                return
            for key, value in obj.items():
                key = re.sub(r'[^a-z0-9]', '', str(key).lower())
                if isinstance(value, (str, int)) and not isinstance(value, bool):
                    values.setdefault(key, str(value))
                elif key in ('subject', 'data', 'demographics', 'payload', 'credentialsubject', 'credential', 'vc'):
                    collect(value, depth + 1)
        collect(payload)
        def pick(*keys):
            return next((values[k] for k in keys if values.get(k)), '')
        name = pick('fullname', 'name')
        if not name:
            given = pick('firstname', 'givenname', 'givennames', 'fname', 'firstnames')
            surname = pick('lastname', 'surname', 'familyname', 'lname')
            if given and surname:
                name = ' '.join(filter(None, (given, surname)))
        name = identity_clean(name, 80).upper()
        if name and all(c.isalpha() or c in " .,'’-" for c in name):
            qr['full_name'] = name
        qr['dob'] = parse_identity_date(pick('dob', 'birthdate', 'dateofbirth'))
        if id_type != 'Passport':
            qr['address'] = identity_clean(pick('address', 'residentialaddress'), 180)
        number = pick('pcn', 'philsyscardnumber', 'digitalidnumber') if id_type == 'Philippine National ID' else pick('idnumber', 'licensenumber', 'passportnumber', 'crn')
        qr['id_number'] = normalize_identity_number(number, id_type)
        if ID_TYPE_SCHEMAS.get(id_type, {}).get('expiry_required'):
            qr['expiry'] = parse_identity_date(pick('expiry', 'expirationdate', 'dateofexpiry'))
    else:
        raw_qr = re.sub(r'[\s\-]', '', str(qr_text or '').strip())
        if re.fullmatch(r'\d{16}', raw_qr):
            qr['id_number'] = normalize_identity_number(raw_qr, id_type)
    sources, conflicts = {}, []
    for key in printed:
        a, b = printed[key], qr[key]
        if key == 'id_number':
            if a and not valid_identity_number(a, id_type): a = ''
            if b and not valid_identity_number(b, id_type): b = ''
        def comparable(value):
            return re.sub(r'[^\w]', '', value.casefold())
        if a and b and comparable(a) != comparable(b):
            conflicts.append(key)
            printed[key] = ''
            sources[key] = 'Conflict — enter printed value'
        elif b:
            printed[key] = b
            sources[key] = 'QR + OCR' if a else 'QR (unverified)'
        else:
            printed[key] = a
            sources[key] = 'OCR' if a else 'Needs input'
    return printed, sources, conflicts


def checked_mrz(text):
    lines = [re.sub(r'\s+', '', line).upper() for line in text.splitlines()]
    def check(value, digit):
        return digit.isdigit() and sum(('0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'.index(c) if c != '<' else 0) * (7, 3, 1)[i % 3] for i, c in enumerate(value)) % 10 == int(digit)
    for i, a in enumerate(lines[:-1]):
        b = lines[i+1]
        if not re.fullmatch(r'P<PHL[A-Z<]{39}', a) or not re.fullmatch(r'[A-Z0-9<]{44}', b):
            continue
        if not all(check(v, d) for v, d in [(b[:9], b[9]), (b[13:19], b[19]), (b[21:27], b[27]), (b[:10]+b[13:20]+b[21:43], b[43])]):
            continue
        return {'id_number': b[:9].replace('<',''), 'dob': parse_mrz_date(b[13:19]), 'expiry': parse_mrz_date(b[21:27], True)}
    return {}


def structured_fields(id_type, qr_text):
    fields, _, _ = hybrid_identity_fields('', id_type, qr_text)
    if not re.fullmatch(ID_TYPE_SCHEMAS[id_type]['id_number_pattern'], fields['id_number']):
        fields['id_number'] = ''
    if fields['dob'] and (fields['dob'] > today().isoformat() or age_from_dob(fields['dob']) > 120):
        fields['dob'] = ''
    return fields


NAME_KEYS = ('last_name', 'given_name')
FIELD_KEYS = NAME_KEYS + ('dob', 'address', 'id_number', 'expiry')

def separate_qr_names(raw):
    aliases = {'last_name': ('lastname','surname','familyname','lname'), 'given_name': ('givenname','givennames','firstname','firstnames','fname')}
    values = {}
    def visit(obj, depth=0):
        if not isinstance(obj, dict) or depth > 5: return
        for k,v in obj.items():
            if isinstance(v, dict): visit(v, depth+1)
            elif isinstance(v,str): values.setdefault(re.sub('[^a-z0-9]','',k.lower()),v)
    try: visit(json.loads(raw or '{}'))
    except (ValueError, TypeError): pass
    return {k: clean_field_crop(k,next((values[a] for a in aa if values.get(a)),''),'') for k,aa in aliases.items()}

def clean_field_crop(key, raw, id_type):
    value = identity_clean(raw, 180 if key == 'address' else 80)
    if key in NAME_KEYS:
        if not value or not all(c.isalpha() or c in " .,'’ -" for c in value): return ''
        if re.search(r'\b(NAME|APELYIDO|PANGALAN|SURNAME|SPECIMEN|SAMPLE)\b',value,re.I): return ''
        return value.upper()
    if key in ('dob','expiry'):
        parsed = parse_identity_date(value)
        if key == 'dob' and parsed and (parsed > today().isoformat() or age_from_dob(parsed)>120): return ''
        return parsed
    if key == 'id_number':
        value = normalize_identity_number(value,id_type)
        return value if re.fullmatch(ID_TYPE_SCHEMAS.get(id_type, {}).get('id_number_pattern', r'(?!)'), value) else ''
    if key == 'address':
        return value if len(value)>=8 and not re.search(r'\b(ADDRESS|TIRAHAN)\b',value,re.I) else ''
    return ''

def crop_fields(raw, id_type):
    raw = raw if isinstance(raw,dict) else {}
    result = {}
    for key in FIELD_KEYS:
        items = raw.get(key,[])
        if not isinstance(items,list): continue
        vals = [clean_field_crop(key,x,id_type) for x in items[:3] if isinstance(x,str)]
        for value in vals:
            if value and sum(v.casefold() == value.casefold() for v in vals) >= 2:
                result[key] = value
                break
    return result

def labeled_name_fields(text):
    patterns = {
        'last_name': r'(?:(?:apelyido\s*/?\s*)?(?:last\s*name|surname|family\s*name)|(?<!gitnang )apelyido(?:\s*/?\s*last\s*name)?)',
        'given_name': r'(?:(?:mga\s*pangalan\s*/?\s*)?given\s*names?|first\s*names?|mga\s*pangalan)',
    }
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    result = {}
    for i, line in enumerate(lines):
        if re.search(r'(?:middle\s*name|gitnang\s*apelyido|gitnang\s*pangalan|suffix)', line, re.I):
            continue
        for key, pattern in patterns.items():
            cleaned_line = re.sub(r'^\s*(?:\d{4}[-\s]?){3}\d{4}\s*', '', line) if key == 'last_name' else line
            match = re.match(r'^' + pattern, cleaned_line, re.I)
            if not match:
                continue
            tail = re.sub(r'^\s*[/|:-]\s*', '', cleaned_line[match.end():]).strip()
            tail = re.sub(r'^' + pattern + r'\s*[:/-]?\s*', '', tail, flags=re.I)
            candidate = tail or (lines[i + 1] if i + 1 < len(lines) else '')
            value = clean_field_crop(key, candidate, '')
            if value and not re.search(r'\b(BIRTH|DATE|TIRAHAN|ADDRESS|REPUBLIC|PHILIPPINES|PILIPINAS|ID|GITNANG|LASTNAME|GIVENNAME)\b', value, re.I):
                result[key] = value
    if not (result.get('last_name') and result.get('given_name')):
        for line in lines:
            mrz = re.search(r'\bP<[A-Z0-9<]{3}([A-Z<]+?)<<([A-Z<]+?)<*$', line.upper())
            if mrz:
                result.setdefault('last_name', clean_field_crop('last_name', re.sub(r'<+', ' ', mrz.group(1)), ''))
                result.setdefault('given_name', clean_field_crop('given_name', re.sub(r'<+', ' ', mrz.group(2)), ''))
                break
            dl = re.fullmatch(r'\s*([A-Z][A-Z .\'-]{1,35}),\s*([A-Z][A-Z .\'-]{1,45})\s*', line, re.I)
            if dl:
                result.setdefault('last_name', clean_field_crop('last_name', dl.group(1), ''))
                result.setdefault('given_name', clean_field_crop('given_name', dl.group(2), ''))
                break
    return result


def merge_scan_fields(readings, id_type, qr, crops, general, general_sources, conflicts):
    names = [labeled_name_fields(t) for t in readings if t.strip()]
    result, sources = {}, {}
    conflicts = set(conflicts)
    def _compact(v):
        return re.sub(r'[^a-z0-9]', '', str(v or '').lower())
    for key in FIELD_KEYS:
        values = [n[key] for n in names if n.get(key)] if key in NAME_KEYS else []
        fallback = next((v for v in values if values.count(v)>=2), '') if key in NAME_KEYS else clean_field_crop(key,general.get(key,''),id_type)
        if key not in NAME_KEYS and 'single reading' in general_sources.get(key,'').lower(): fallback = ''
        # The six-character digital reference is distinct from the 16-digit card number.
        if key == 'id_number' and id_type == 'Philippine National ID' and re.fullmatch(r'(?:\d{4}-){3}\d{4}', qr.get(key,'') or crops.get(key,'')) and re.fullmatch(r'[A-Z0-9]{6}', fallback or ''):
            fallback = ''
        candidates = [v for v in (qr.get(key),crops.get(key),fallback) if v]
        # Treat whitespace/punctuation differences ("SABRIA KRISELLE" vs "SABRIAKRISELLE") as agreement, not conflict
        distinct_norms = {_compact(v) for v in candidates if _compact(v)}
        if len(distinct_norms) > 1 or (key in conflicts and not qr.get(key) and not crops.get(key)):
            result[key], sources[key] = '', 'Conflicting readings — rescan'; conflicts.add(key)
        elif candidates:
            conflicts.discard(key)
            # Prefer spaced/cleaner value among candidates (QR -> Spatial crop -> Spaced fallback)
            chosen = candidates[0]
            if not qr.get(key) and crops.get(key):
                chosen = crops[key]
            result[key] = chosen
            sources[key] = 'QR (unverified)' if qr.get(key) else 'Field OCR agreement' if crops.get(key) else 'General OCR agreement — review'
        else:
            result[key], sources[key] = '', 'Needs rescan'
    return result, sources, sorted(conflicts)


def consensus_identity_fields(readings, id_type, qr_text):
    parsed = [parse_identity_ocr(t, id_type, '') for t in readings if t.strip()]
    qr = structured_fields(id_type, qr_text)
    mrzs = [checked_mrz(t) for t in readings] if id_type == 'Passport' else []
    fields, sources, conflicts = {}, {}, []
    for key, q in qr.items():
        if q:
            fields[key], sources[key] = q, 'QR (unverified)'
            continue
        mrz = {m[key] for m in mrzs if m.get(key)}
        if len(mrz) == 1:
            fields[key], sources[key] = mrz.pop(), 'MRZ checksum passed — review'
            continue
        candidates = [p[key] for p in parsed if p[key]]
        if key == 'id_number':
            candidates = [normalize_identity_number(v, id_type) for v in candidates]
            candidates = [v for v in candidates if re.fullmatch(ID_TYPE_SCHEMAS[id_type]['id_number_pattern'], v)]
        groups = {}
        for v in candidates:
            groups.setdefault(' '.join(v.casefold().split()), []).append(v)
        if len(groups) == 1 and not mrz:
            fields[key] = candidates[0]

            if len(candidates) >= 2:
                sources[key] = 'OCR passes agree — review'
            else:
                sources[key] = 'OCR single reading — verify manually'

        elif len(groups) > 1 and not mrz:
            best = max(groups.values(), key=len)

            if len(best) >= 2 and len(best) > len(candidates) / 2:
                fields[key] = best[0]
                sources[key] = 'OCR majority match — review'
                conflicts.append(key)
            else:
                fields[key] = ''
                sources[key] = 'Conflicting readings — enter manually'
                conflicts.append(key)

        else:
            fields[key] = ''
            sources[key] = 'Needs manual input'

            if len(mrz) > 1:
                conflicts.append(key)
    return fields, sources, conflicts


def age_from_dob(dob):
    try:
        born = date.fromisoformat(dob)
        t = today()
        return max(0, t.year - born.year - ((t.month, t.day) < (born.month, born.day)))
    except (TypeError, ValueError):
        return 0


def identity_ocr_problems(text, id_type, id_number='', qr_fields=None):
    """Reject text that does not read like the selected kind of ID."""
    raw = str(text or '')[:4000]
    s = identity_clean(raw, 4000).lower()
    qr_fields = qr_fields or {}
    has_philsys_qr_data = id_type == 'Philippine National ID' and all(
        qr_fields.get(key) for key in ('full_name', 'dob', 'id_number'))
    problems = []
    if len(s) < 30 and not has_philsys_qr_data:
        problems.append('enough readable ID text')
        return problems
    keywords = ID_TYPE_KEYWORDS.get(id_type, ())
    required_labels = ('full_name', 'dob', 'id_number')
    if id_type != 'Passport':
        required_labels += ('address',)
    has_mrz = id_type == 'Passport' and bool(
        re.search(r'(?m)^\s*(?:P<[A-Z0-9<]{3}|PPPHL)', raw, re.I))
    if not any(k in s for k in keywords) and not has_philsys_qr_data and not has_mrz:
        problems.append(f'text matching the selected {id_type}')
    for label in required_labels:
        field_key = 'full_name' if label == 'full_name' else label
        if has_philsys_qr_data and qr_fields.get(field_key):
            continue
        if (label == 'id_number' and id_type == 'Philippine National ID' and
                re.fullmatch(ID_TYPE_SCHEMAS[id_type]['id_number_pattern'],
                             identity_clean(id_number, 40).upper().replace(' ', '-'))):
            continue
        if has_mrz and label in ('full_name', 'dob', 'id_number'):
            continue
        if label == 'dob' and qr_fields.get('dob') and OCR_LABEL_PATTERNS['dob'].search(raw):
            continue
        if not any(term in s for term in OCR_FIELD_LABELS[label]):
            problems.append('a readable ' + label.replace('_', ' '))
    return problems


def normalize_identity_number(value, id_type):
    """Preserve printed characters; normalise common separators, never guess digits."""
    value = identity_clean(value, 40).upper().translate(str.maketrans({0x2013: '-', 0x2014: '-', 0x2212: '-', 0x2011: '-'}))
    compact = re.sub(r'[\s.\-/]+', '', value)
    if id_type == 'Philippine National ID' and re.fullmatch(r'[0-9]{16}', compact):
        return '-'.join(compact[i:i+4] for i in range(0, 16, 4))
    if id_type == 'UMID' and re.fullmatch(r'[0-9]{12}', compact):
        return compact[:4] + '-' + compact[4:11] + '-' + compact[11:]
    return value


def valid_identity_number(value, id_type):
    """Basic plausibility only; this is not an ID authenticity check."""
    compact = re.sub(r'[\s.\-/]+', '', normalize_identity_number(value, id_type))
    return bool(id_type in ID_TYPES and re.fullmatch(r'[A-Z0-9]{3,40}', compact)
                and (any(c.isdigit() for c in compact) or
                     (id_type == 'Philippine National ID' and len(compact) == 6)))


def identity_field_problems(fields, demo=False):
    """Plausibility checks applied to both scan and final verification."""
    problems = []
    name = identity_clean(fields.get('full_name'), 80).upper()
    if (len(name) < 4 or len(name.split()) < 2 or
            not all(c.isalpha() or c in " .,'’-" for c in name)):
        problems.append('a readable first and last name')

    raw_dob = identity_clean(fields.get('dob'), 30)
    dob = parse_identity_date(raw_dob)
    if not dob:
        problems.append('a valid date of birth')
    else:
        born = date.fromisoformat(dob)
        if born > today() or born.year < 1900 or age_from_dob(dob) > 120:
            problems.append('a believable date of birth')

    id_type = identity_clean(fields.get('id_type'), 40)
    schema = ID_TYPE_SCHEMAS.get(id_type, {})
    raw_expiry = identity_clean(fields.get('expiry'), 30)
    expiry = parse_identity_date(raw_expiry)
    # Expiration is NOT universal. PN/UMID never expire; only Driver's License + Passport require it.
    no_expiry_tokens = ('n/a', 'none', 'no expiration', '-', '—', '')
    if raw_expiry and raw_expiry.lower() not in no_expiry_tokens and not expiry:
        problems.append('a valid expiration date')
    elif expiry and expiry < today().isoformat():
        problems.append('an unexpired ID')
    if schema.get('expiry_required') and not expiry:
        problems.append('an expiration date for ' + id_type)

    if not valid_identity_number(fields.get('id_number'), id_type):
        problems.append('ID number as printed on your document')

    if not demo:
        scan_text = (identity_clean(fields.get('full_name'), 80) + ' ' +
                     identity_clean(fields.get('ocr_text'), 4000)).upper()
        if re.search(r'\bSPECIMEN\b', scan_text) or re.search(r'\bSAMPLE\b', name.upper()):
            problems.append('a genuine ID (sample and specimen images are not accepted)')
    return problems


def parse_descriptor(value):
    """Accept a JSON array of 128 finite numbers; return rounded floats or None."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, (list, tuple)) or len(value) != 128:
        return None
    out = []
    for item in value:
        if isinstance(item, bool):
            return None
        try:
            f = float(item)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f):
            return None
        out.append(round(f, 6))
    return out


def descriptor_distance(left, right):
    a, b = parse_descriptor(left), parse_descriptor(right)
    if a is None or b is None:
        return None
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


