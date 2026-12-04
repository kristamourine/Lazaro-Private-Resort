"""Identity routes for Lazaro Private Resort."""
import io
import json
import os
import re
import secrets
from auth import current_user, rate_hit, rate_limited, safe_next
from config import (
    IDENTITY_BUILD,
    VERIFY_FACE_THRESHOLD,
    VERIFY_MAX_ATTEMPTS,
    VERIFY_POSES,
    VERIFY_POSE_KEYS,
    app,
)
from database import db, now
from flask import abort, jsonify, request, send_from_directory, session, url_for
from identity_ocr import (
    FIELD_KEYS,
    ID_TYPES,
    ID_TYPE_SCHEMAS,
    NAME_KEYS,
    age_from_dob,
    consensus_identity_fields,
    crop_fields,
    descriptor_distance,
    detect_identity_type,
    hybrid_identity_fields,
    identity_clean,
    identity_field_problems,
    merge_scan_fields,
    normalize_identity_number,
    parse_descriptor,
    parse_identity_date,
    separate_qr_names,
    structured_fields,
    today,
)


def update_identity_record(vid, **fields):
    fields['updated_at'] = now()
    cols = ','.join(f'{key}=?' for key in fields)
    db().execute(f'UPDATE identity_verifications SET {cols} WHERE id=?', (*fields.values(), vid))


def start_identity_verification(demo=False):
    key = secrets.token_urlsafe(18)
    stamp = now()
    vid = db().execute(
        'INSERT INTO identity_verifications(verify_key,status,stage,is_demo,created_at,updated_at) '
        'VALUES(?,?,?,?,?,?)', (key, 'Started', 'upload', 1 if demo else 0, stamp, stamp)).lastrowid
    session['verify_id'] = int(vid)
    session['verify_key'] = key
    session['verify_stage'] = 'upload'
    return current_verification()


def current_verification():
    vid, key = session.get('verify_id'), session.get('verify_key')
    if not vid or not key:
        return None
    row = db().execute('SELECT * FROM identity_verifications WHERE id=? AND verify_key=?', (vid, key)).fetchone()
    if not row or row['status'] == 'Reset':
        for k in ('verify_id', 'verify_key', 'verify_stage'):
            session.pop(k, None)
        return None
    return row


def booking_verification():
    """Only a consented, fully staged verification may unlock /book."""
    v = current_verification()
    if not v or v['stage'] != 'verified' or not v['consent']:
        return None
    return v


def verification_fields(v):
    return {
        'full_name': v['full_name'] or '', 'dob': v['dob'] or '', 'address': v['address'] or '',
        'id_number': v['id_number'] or '', 'expiry': v['expiry'] or '', 'id_type': v['id_type'] or '',
        'age': v['age'] or 0,
        **{k:v[k] or '' for k in NAME_KEYS},
    }


def booking_target_url(values=None, accommodation_id=None):
    """Build the /book URL that follows the plan-your-visit fields."""
    values = values or {}
    allowed = ('accommodation_id', 'booking_type', 'checkin', 'checkout', 'guests')
    args = {k: values.get(k) for k in allowed if values.get(k)}
    if accommodation_id is not None and 'accommodation_id' not in args:
        args['accommodation_id'] = accommodation_id
    return url_for('book', **args)


def demo_identity_allowed():
    """Sample records are dev/admin-only, never a public ?demo=1 switch."""
    if os.environ.get('IDENTITY_DEMO_MODE', '0') == '1':
        return True
    u = current_user()
    return bool(u and u['role'] == 'Owner')


def identity_view_context(next_url, modal=False, auto_open=False, form_selector='', demo=False):
    """Context for the shared verification slides, inline or in a popup."""
    v = current_verification()
    if not v:
        v = start_identity_verification(demo=bool(demo))
    elif demo and not v['is_demo'] and v['stage'] == 'upload':
        update_identity_record(v['id'], is_demo=1)
        v = current_verification()
    return {
        'v': v, 'id_types': ID_TYPES,
        'poses': [{'key': key, 'label': label} for key, label in VERIFY_POSES],
        'max_attempts': VERIFY_MAX_ATTEMPTS, 'next_url': next_url, 'demo': bool(v['is_demo']),
        'identity_build': IDENTITY_BUILD, 'fields': verification_fields(v), 'idv_modal': bool(modal),
        'idv_auto_open': bool(auto_open), 'idv_form': form_selector,
    }


def purge_identity_for_guest(conn, guest_id):
    """Anonymize extracted identity data once a booking is confirmed/completed.

    Contact details used for the reservation stay; verification PII, face
    descriptors and the guest-side identity copies do not. The verification
    row remains as a non-identifying audit record with status 'Purged'.
    """
    if not guest_id:
        return
    stamp = now()
    for row in conn.execute(
            "SELECT id FROM identity_verifications WHERE guest_id=? AND status<>'Purged'", (guest_id,)).fetchall():
        conn.execute(
            "UPDATE identity_verifications SET full_name='', last_name='', given_name='', middle_name='', suffix='', dob='', address='', id_number='', "
            "expiry='', id_type='', age=0, id_descriptor='', selfie_descriptor='', match_score=0, "
            "failure_reason='', consent=0, verified_at='', stage='upload', status='Purged', "
            "updated_at=? WHERE id=?", (stamp, row['id']))
    conn.execute(
        "UPDATE guests SET dob='', address='', id_number='', id_type='', id_expiry='', "
        "identity_verified_at='', identity_verification_id=NULL WHERE id=?", (guest_id,))


def identity_audit(action, detail, related_id=0):
    db().execute(
        'INSERT INTO activity_logs(user_id,action,related_type,related_id,details,created_at) '
        'VALUES(NULL,?,?,?,?,?)', (action, 'identity', related_id, detail, now()))


def identity_notify(title, message, related_id=0):
    conn = db()
    for u in conn.execute('SELECT id FROM users WHERE active=1 AND (role=? OR can_guests=1)', ('Owner',)).fetchall():
        conn.execute(
            'INSERT INTO notifications(recipient_id,category,title,message,related_type,related_id,created_at) '
            'VALUES(?,?,?,?,?,?,?)', (u['id'], 'Verifications', title, message, 'identity', related_id, now()))


def verify_json_error(message, status=422, stage=None, **extra):
    payload = {'ok': False, 'error': message}
    if stage:
        payload['stage'] = stage
    payload.update(extra)
    return jsonify(payload), status


def verification_payload(v):
    """JSON body for an active verification, or None when its key is stale."""
    data = request.get_json(silent=True) or {}
    return data if data.get('verify_key') == v['verify_key'] else None


@app.route('/verify')
def verify_identity():
    """Direct link to the same identity check used during booking."""
    from app import render_template
    ctx = identity_view_context(safe_next(url_for('book')), demo=demo_identity_allowed())
    return render_template('identity_verify.html', **ctx)


@app.route('/verify/reader/<build>.js')
def verify_reader(build):
    if build != IDENTITY_BUILD:
        abort(404)
    return send_from_directory(app.static_folder, 'identity.js', mimetype='application/javascript', max_age=0)


def scanned_full_name(fields):
    if not (fields.get('last_name') and fields.get('given_name')):
        return ''
    return ' '.join(fields[k] for k in ('given_name', 'last_name') if fields.get(k))


def verification_request(stages, stage_message, check_failed=False):
    v = current_verification()
    if not v:
        return None, None, verify_json_error('Your verification session expired. Please refresh the page.', 401, restart=True)
    if check_failed and v['status'] == 'Failed':
        return v, None, verify_json_error('This verification has reached its retry limit. Start a new verification.',
                                          429, stage=v['stage'], restart=True)
    if v['stage'] not in stages:
        return v, None, verify_json_error(stage_message, 409, stage=v['stage'])
    data = verification_payload(v)
    if data is None:
        return v, None, verify_json_error('The verification token no longer matches this session.', 401, restart=True)
    return v, data, None


@app.route('/verify/scan', methods=['POST'])
def verify_scan():
    v, data, error = verification_request(('upload',), 'This ID has already been scanned.', check_failed=True)
    if error is not None:
        return error

    reader_build = data.get('reader_build')
    if reader_build and reader_build != IDENTITY_BUILD:
        return verify_json_error('The ID reader is outdated. Reload the page before scanning.', 409, stage='upload')

    ocr_text = str(data.get('ocr_text') or '')[:8000].replace('\x00', '')
    qr_text = str(data.get('qr_text') or '')[:4000].replace('\x00', '')
    submitted_type = identity_clean(data.get('id_type'), 40)
    detected = detect_identity_type(qr_text) or detect_identity_type(ocr_text)
    id_type = detected or submitted_type
    if id_type not in ID_TYPES:
        return verify_json_error('Choose the correct supported ID type.', 422, stage='upload')
    if data.get('preview_only') is True:
        fields = structured_fields(id_type, qr_text)
        fields.update(separate_qr_names(qr_text))
        required = ['last_name', 'given_name', 'dob', 'id_number']
        if ID_TYPE_SCHEMAS[id_type]['address_required']:
            required.append('address')
        if ID_TYPE_SCHEMAS[id_type]['expiry_required']:
            required.append('expiry')
        return jsonify(ok=True, id_type=id_type, missing=[k for k in required if not fields.get(k)])
    raw_readings = data.get('ocr_readings')
    readings = [t[:8000].replace('\x00', '') for t in raw_readings[:3] if isinstance(t, str)] if isinstance(raw_readings, list) else []
    readings = readings or [ocr_text]
    is_demo_sample = bool(v['is_demo']) and not data.get('field_readings') and len(readings) <= 1 and ('SAMPLE' in ocr_text.upper() or not ocr_text.strip())
    if is_demo_sample:
        fields, sources, conflicts = hybrid_identity_fields(ocr_text, id_type, qr_text)
    else:
        fields, sources, conflicts = consensus_identity_fields(readings, id_type, qr_text)
        general_full = fields.get('full_name', '')
        qr = structured_fields(id_type, qr_text)
        qr.update(separate_qr_names(qr_text))
        crops = crop_fields(data.get('field_readings'), id_type)
        fields, sources, conflicts = merge_scan_fields(readings, id_type, qr, crops, fields, sources, conflicts)
        combined = scanned_full_name(fields)
        fields['full_name'] = combined or general_full
    fields['id_type'] = id_type
    fields['id_number'] = normalize_identity_number(fields.get('id_number'), id_type)
    descriptor = parse_descriptor(data.get('id_descriptor'))
    # OCR is only a convenience for pre-filling the form. Never reject an ID
    # for missing/uncertain OCR fields, unreadable labels, or an OCR timeout.
    # Retain the existing portrait/face matching and specimen checks.
    reasons = []
    if descriptor is None:
        reasons.append('the portrait on the ID could not be detected')
    if not v['is_demo'] and (any(re.search(r'\bSPECIMEN\b', t, re.I) for t in readings) or
            re.search(r'\bSAMPLE\b', fields['full_name'], re.I)):
        reasons.append('sample and specimen IDs are not accepted')

    # Leave clearly invalid suggestions blank so a customer can enter the
    # actual printed value. Do not erase a valid formatted number.
    if not re.fullmatch(ID_TYPE_SCHEMAS[id_type]['id_number_pattern'], fields['id_number']):
        fields['id_number'] = ''
    if fields['dob'] and (fields['dob'] > today().isoformat() or age_from_dob(fields['dob']) > 120):
        fields['dob'] = ''
        sources['dob'] = 'Needs input'
    manual_review = bool(conflicts or identity_field_problems(fields, demo=bool(v['is_demo'])) or not fields['address'])

    attempts = int(v['scan_attempts'] or 0) + 1
    if reasons:
        failed = attempts >= VERIFY_MAX_ATTEMPTS
        update_identity_record(
            v['id'], scan_attempts=attempts, status='Failed' if failed else v['status'],
            id_type=fields['id_type'],
            failure_reason='Unacceptable ID: ' + ', '.join(reasons))
        return verify_json_error(
            'ID portrait check: ' + '; '.join(reasons) + '. The text fields do not require a rescan.',
            422, stage='upload', missing=reasons, problems=reasons,
            attempts=attempts, limit=VERIFY_MAX_ATTEMPTS, restart=failed)

    # Only extracted fields and descriptors are kept; the OCR text is checked
    # above and deliberately discarded rather than stored.
    update_identity_record(v['id'], stage='scan', status='Scanned', scan_attempts=attempts,
                           failure_reason='', **fields, age=age_from_dob(fields['dob']),
                           id_descriptor=json.dumps(descriptor))
    return jsonify(ok=True, stage='scan', fields=fields, manual_review=manual_review, sources=sources, conflicts=conflicts,
                   message='Review ID details and complete any missing fields.' if manual_review else 'ID scanned. Review the extracted information.')


@app.route('/verify/rescan-field', methods=['POST'])
def verify_rescan_field():
    v = current_verification()
    if not v or v['stage'] != 'scan': return verify_json_error('Scan the ID first.',409)
    data = verification_payload(v)
    if data is None: return verify_json_error('Session expired.',401)
    key = data.get('field')
    if key not in FIELD_KEYS: return verify_json_error('Invalid field.',422)
    if rate_limited('field:'+v['verify_key']+':'+key, 3, 900): return verify_json_error('Use manual review or another ID.',429)
    rate_hit('field:'+v['verify_key']+':'+key)
    value = crop_fields({key:data.get('readings')},v['id_type']).get(key,'')
    if not value: return verify_json_error('Field readings did not agree. Try a clearer ID photo or manual review.',422)
    fields = verification_fields(v); fields[key]=value
    changes = {key:value}
    if key in NAME_KEYS:
        changes['full_name'] = scanned_full_name(fields)
    if key == 'dob': changes['age']=age_from_dob(value)
    update_identity_record(v['id'], **changes)
    return jsonify(ok=True, fields=verification_fields(current_verification()))


@app.route('/verify/update-fields', methods=['POST'])
def verify_update_fields():
    v, data, error = verification_request(('scan',), 'Scan a valid ID before editing its fields.', check_failed=False)
    if error is not None:
        return error
    def _pick(key, limit=80):
        return identity_clean(data.get(key) if key in data else v[key], limit)
    last_name = _pick('last_name', 80).upper()
    given_name = _pick('given_name', 80).upper()
    full_name = scanned_full_name({'last_name': last_name, 'given_name': given_name}) or _pick('full_name', 80).upper()
    fields = {
        'last_name': last_name,
        'given_name': given_name,
        'full_name': full_name,
        'dob': parse_identity_date(_pick('dob', 30)),
        'address': _pick('address', 180),
        'id_number': _pick('id_number', 40).upper(),
        'expiry': parse_identity_date(_pick('expiry', 30)),
        'id_type': v['id_type'],
    }
    fields['id_number'] = normalize_identity_number(fields['id_number'], fields['id_type'])
    if not ID_TYPE_SCHEMAS.get(fields['id_type'], {}).get('expiry_required'):
        fields['expiry'] = ''
    missing = [label for key, label in (
        ('last_name', 'Last Name'), ('given_name', 'Given Name(s)'),
        ('dob', 'Date of Birth'), ('id_number', 'ID Number'))
        if not fields[key]]
    if ID_TYPE_SCHEMAS.get(fields['id_type'], {}).get('address_required', True) and not fields['address']:
        missing.append('Address')
    problems = identity_field_problems(fields, demo=bool(v['is_demo']))
    if missing or problems:
        issues = list(dict.fromkeys(missing + [problem for problem in problems if not (
            'ID Number' in missing and problem == 'ID number as printed on your document')]))
        return verify_json_error(
            'Complete or correct these details before continuing: ' + ', '.join(issues) + '.',
            422, stage='scan', missing=issues)
    update_identity_record(
        v['id'], last_name=fields['last_name'], given_name=fields['given_name'],
        full_name=fields['full_name'], dob=fields['dob'],
        address=fields['address'], id_number=fields['id_number'],
        expiry=fields['expiry'], age=age_from_dob(fields['dob']))
    return jsonify(ok=True, stage='scan', fields=fields,
                   message='ID details saved for verification.')


@app.route('/verify/register', methods=['POST'])
def verify_register():
    v, data, error = verification_request(('scan', 'face'), 'Scan a valid ID before registering your face.', check_failed=True)
    if error is not None:
        return error

    # Do not allow incomplete scan details to advance by calling this route directly.
    saved_fields = {key: v[key] for key in ('full_name', 'dob', 'address', 'id_number', 'expiry', 'id_type')}
    if (not v['is_demo'] and not (v['last_name'] and v['given_name'])) or (ID_TYPE_SCHEMAS.get(saved_fields['id_type'], {}).get('address_required', True) and not saved_fields['address']) or identity_field_problems(saved_fields, demo=bool(v['is_demo'])):
        return verify_json_error('Complete and correct your ID details first.', 422, stage='scan')

    descriptor = parse_descriptor(data.get('selfie_descriptor'))
    try:
        frames = int(data.get('frames', 0))
    except (TypeError, ValueError):
        frames = 0
    raw_poses = data.get('poses')
    poses = {str(p).strip().lower() for p in raw_poses} if isinstance(raw_poses, list) else set()
    missing = [key for key in VERIFY_POSE_KEYS if key not in poses]
    if descriptor is None or frames < len(VERIFY_POSE_KEYS) or missing:
        update_identity_record(v['id'], failure_reason='Face capture needs every required pose.')
        return verify_json_error('Complete every face position before continuing.',
                                 422, stage=v['stage'], attempts=int(v['face_attempts'] or 0),
                                 limit=VERIFY_MAX_ATTEMPTS)

    update_identity_record(v['id'], stage='face', status='Face Registered', failure_reason='',
                           selfie_descriptor=json.dumps(descriptor))
    return jsonify(ok=True, stage='face', frames=frames,
                   message='Face registered. Checking it against your ID…')


@app.route('/verify/match', methods=['POST'])
def verify_match():
    v, data, error = verification_request(('face',), 'Register your face before running the match.', check_failed=True)
    if error is not None:
        return error

    distance = descriptor_distance(v['id_descriptor'], v['selfie_descriptor'])
    attempts = int(v['face_attempts'] or 0) + 1
    if distance is None or distance > VERIFY_FACE_THRESHOLD:
        failed = attempts >= VERIFY_MAX_ATTEMPTS
        update_identity_record(
            v['id'], face_attempts=attempts, match_score=round(distance, 4) if distance is not None else 0,
            status='Failed' if failed else v['status'],
            failure_reason='Face similarity below the required threshold.')
        return verify_json_error(
            'The face did not match the ID.', 422, stage='face',
            attempts=attempts, limit=VERIFY_MAX_ATTEMPTS, restart=failed)

    update_identity_record(v['id'], stage='personal', status='Face Matched', face_attempts=attempts,
                           match_score=round(distance, 4), failure_reason='')
    return jsonify(ok=True, stage='personal', fields=verification_fields(v),
                   message='Face matched. Review your personal information.')


@app.route('/verify/finalize', methods=['POST'])
def verify_finalize():
    v, data, error = verification_request(('personal',), 'Complete the earlier verification steps first.', check_failed=False)
    if error is not None:
        return error
    if not bool(data.get('consent')):
        return verify_json_error('Please give consent before final verification.', 422, stage='personal')

    fields = {key: v[key] or '' for key in
              ('full_name', 'dob', 'address', 'id_number', 'expiry', 'id_type')}
    fields['id_number'] = normalize_identity_number(fields['id_number'], fields['id_type'])
    required_fields = [('full_name', 'Full Name'), ('dob', 'Date of Birth'), ('id_number', 'ID Number')]
    if ID_TYPE_SCHEMAS.get(fields['id_type'], {}).get('address_required', True):
        required_fields.append(('address', 'Current address'))
    missing = [label for key, label in required_fields if not fields[key]]
    missing += [problem for problem in identity_field_problems(fields, demo=bool(v['is_demo']))
                if not ('ID Number' in missing and problem == 'ID number as printed on your document')]
    if missing:
        return verify_json_error('Rescan or request manual review before final verification: '
                                 + ', '.join(missing), 422, stage='personal', missing=missing)

    age = age_from_dob(fields['dob'])
    stamp = now()
    update_identity_record(v['id'], stage='verified', status='Verified', consent=1, age=age,
                           verified_at=stamp, guest_id=session.get('guest_id'), **fields)
    # Audit/notification details stay PII-free; extracted identity fields are
    # only in the verification record and are purged after booking confirmation.
    identity_audit('Identity verified', f"Record #{v['id']} ({v['verify_key'][:8]})", v['id'])
    identity_notify('Identity verification completed',
                    f"ID + face verification completed (record #{v['id']}).", v['id'])

    nxt = str(data.get('next') or '')
    if not (nxt.startswith('/') and not nxt.startswith('//') and '\\' not in nxt):
        nxt = url_for('book')
    return jsonify(ok=True, stage='verified', verify_id=v['id'], next_url=nxt,
                   id_type=fields['id_type'], verified_at=stamp,
                   message='Verification complete. Your personal information is ready for booking.')


def invalidate_identity_verification(v, reason):
    if not v or v['guest_id']:
        return
    update_identity_record(
        v['id'], status='Reset', stage='upload', consent=0, full_name='', dob='',
        address='', id_number='', expiry='', id_type='', age=0, id_descriptor='',
        selfie_descriptor='', match_score=0, verified_at='', failure_reason=reason)


@app.route('/verify/reset', methods=['POST'])
def verify_reset():
    session.pop("manual_id_mode", None)
    v = current_verification()
    if not v:
        v = start_identity_verification()
        return jsonify(ok=True, stage='upload', verify_key=v['verify_key'])
    invalidate_identity_verification(v, 'Guest restarted verification')
    fresh = start_identity_verification(demo=bool(v['is_demo']))
    return jsonify(ok=True, stage='upload', verify_key=fresh['verify_key'])


@app.route('/verify/manual', methods=['POST'])
def verify_manual():
    v = current_verification()
    if not v or v['stage'] == 'verified' or verification_payload(v) is None or not v['scan_attempts']:
        return verify_json_error('No active verification session.', 409)
    session['manual_id_mode'] = True
    return jsonify(ok=True)


def manual_image(field, required=False):
    upload = request.files.get(field)
    if not upload or not upload.filename:
        if required:
            raise ValueError('Upload the front of your ID.')
        return None
    from PIL import Image, ImageOps
    raw = upload.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError('Each ID image must be under 2 MB.')
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ('JPEG', 'PNG', 'WEBP') or im.width * im.height > 20000000:
                raise ValueError('Unsupported ID image.')
            im = ImageOps.exif_transpose(im).convert('RGB')
            im.thumbnail((2400, 2400))
            out = io.BytesIO()
            im.save(out, format='JPEG', quality=92)
            return out.getvalue()
    except Exception as exc:
        raise ValueError('Upload a readable JPEG, PNG or WebP image.') from exc
