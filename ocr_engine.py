"""Transient in-memory server OCR engine powered by RapidOCR (PP-OCRv4 ONNX) + OpenCV.

Images are decoded strictly in memory and discarded immediately after text extraction;
no image bytes, previews, or raw OCR dumps are ever written to disk or database.
"""
import gc
import io
import re
import threading

from PIL import Image, ImageOps

from identity_ocr import (
    FIELD_KEYS,
    ID_TYPES,
    ID_TYPE_SCHEMAS,
    clean_field_crop,
    detect_identity_type,
    identity_clean,
    parse_identity_date,
)

try:
    import cv2
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR
    _HAS_RAPIDOCR = True
except Exception:  # pragma: no cover - optional runtime fallback
    cv2 = None
    np = None
    RapidOCR = None
    _HAS_RAPIDOCR = False

_OCR_LOCK = threading.Lock()
_OCR_ENGINE = None

# Normalized (alphanumeric-only lowercase) substring markers handle glued bilingual OCR labels
# such as "MGAPANGALANGIVENNAMES" or "PETSANGKAPANGANAKANDATEOEBIRTH".
_NORM_LABEL_MARKERS = {
    'last_name': ('apelyido', 'lastname', 'surname', 'familyname'),
    'given_name': ('mgapangalan', 'givennames', 'givenname', 'firstnames', 'firstname'),
    'dob': ('petsangkapanganakan', 'kapanganakan', 'dateofbirth', 'dateoebirth', 'birthdate'),
    'address': ('tirahan', 'residentialaddress', 'address', 'adoress'),
    'id_number': ('philsyscardnumber', 'licensenumber', 'licenseno', 'passportnumber', 'passportno', 'umidnumber', 'umidno', 'idnumber'),
    'expiry': ('expirationdate', 'dateofexpiry', 'dateofexpiration', 'expirydate', 'validuntil', 'expiry', 'expiration'),
}
_NORM_IGNORE_LABELS = (
    'middlename', 'gitnangapelyido', 'gitnangpangalan', 'namesuffix', 'suffix',
    'digitalidnumber', 'digitalidno', 'nationality', 'bloodtype', 'restrictions',
    'conditions', 'maritalstatus',
)


def _norm_key(text):
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def _classify_label_box(text):
    """Return ('field', key) or ('stop', marker) or None."""
    n = _norm_key(text)
    if not n or len(n) > 48:
        return None
    for marker in _NORM_IGNORE_LABELS:
        if marker in n:
            return ('stop', marker)
    for key, markers in _NORM_LABEL_MARKERS.items():
        if any(m in n for m in markers):
            return ('field', key)
    return None


def engine_available():
    return _HAS_RAPIDOCR


def _get_engine():
    global _OCR_ENGINE
    if not _HAS_RAPIDOCR:
        return None
    if _OCR_ENGINE is None:
        with _OCR_LOCK:
            if _OCR_ENGINE is None:
                _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _decode_image_bytes(raw_bytes, max_dim=2200):
    """Decode uploaded bytes with EXIF auto-orientation into an in-memory BGR ndarray."""
    if not raw_bytes or not _HAS_RAPIDOCR:
        return None
    with Image.open(io.BytesIO(raw_bytes)) as im:
        im = ImageOps.exif_transpose(im).convert('RGB')
        w, h = im.size
        longest = max(w, h)
        if longest > max_dim:
            scale = max_dim / float(longest)
            im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        elif longest < 1400:
            scale = min(2.2, 1600.0 / float(max(1, longest)))
            im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
        arr = np.array(im, dtype=np.uint8)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def _enhance_clahe(bgr_img):
    lab = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    cl = clahe.apply(l_ch)
    merged = cv2.merge((cl, a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def _enhance_sharp(bgr_img):
    blur = cv2.GaussianBlur(bgr_img, (0, 0), 1.1)
    return cv2.addWeighted(bgr_img, 1.4, blur, -0.4, 0)


def _run_rapidocr(img):
    engine = _get_engine()
    if engine is None or img is None:
        return []
    with _OCR_LOCK:
        result, _ = engine(img)
    return result or []


def _crop_and_reread(bgr_img, rect_tuple):
    """Crop [x0,y0,x1,y1], upscale 2x with white border, and run RapidOCR for crisp word spacing."""
    if bgr_img is None or not _HAS_RAPIDOCR:
        return ''
    h, w = bgr_img.shape[:2]
    x0, y0, x1, y1 = rect_tuple
    pad_x = max(6, int((x1 - x0) * 0.04))
    pad_y = max(6, int((y1 - y0) * 0.18))
    cx0 = max(0, int(x0) - pad_x)
    cy0 = max(0, int(y0) - pad_y)
    cx1 = min(w, int(x1) + pad_x)
    cy1 = min(h, int(y1) + pad_y)
    if cx1 - cx0 < 12 or cy1 - cy0 < 8:
        return ''
    crop = bgr_img[cy0:cy1, cx0:cx1]
    crop = cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    crop = cv2.copyMakeBorder(crop, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    items = _normalize_boxes(_run_rapidocr(crop))
    return _boxes_to_lines(items).strip()


def _normalize_boxes(raw_items):
    boxes = []
    for item in raw_items or []:
        if not item or len(item) < 2:
            continue
        pts, text = item[0], str(item[1] or '').strip()
        conf = float(item[2]) if len(item) > 2 else 0.9
        if not text or conf < 0.35:
            continue
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        boxes.append({
            'text': text,
            'conf': conf,
            'x0': x0, 'x1': x1, 'y0': y0, 'y1': y1,
            'cx': (x0 + x1) * 0.5, 'cy': (y0 + y1) * 0.5,
            'h': max(8.0, y1 - y0), 'w': max(8.0, x1 - x0),
        })
    boxes.sort(key=lambda b: (b['y0'], b['x0']))
    return boxes


def _boxes_to_lines(boxes):
    """Group bounding boxes into top-to-bottom horizontal reading lines."""
    if not boxes:
        return ''
    rows = []
    for box in boxes:
        placed = False
        for row in rows:
            avg_cy = sum(b['cy'] for b in row) / len(row)
            avg_h = sum(b['h'] for b in row) / len(row)
            if abs(box['cy'] - avg_cy) <= max(10.0, avg_h * 0.55):
                row.append(box)
                placed = True
                break
        if not placed:
            rows.append([box])
    rows.sort(key=lambda r: min(b['y0'] for b in r))
    lines = []
    for row in rows:
        row.sort(key=lambda b: b['x0'])
        lines.append(' '.join(b['text'] for b in row))
    return '\n'.join(lines)


def _strip_label_prefix(text, key):
    patterns = {
        'last_name': r'(?:apelyido\s*/?\s*last\s*name|last\s*name|surname|family\s*name|(?<!gitnang\s)apelyido)',
        'given_name': r'(?:mga\s*pangalan\s*/?\s*given\s*names?|given\s*names?|first\s*names?|mga\s*pangalan)',
        'dob': r'(?:petsa\s*ng\s*kapanganakan\s*/?\s*)?(?:date\s*o[fe]\s*birth|birth\s*date|birthdate|d\.?\s*o\.?\s*b\.?|petsa\s*ng\s*kapanganakan|kapanganakan)',
        'address': r'(?:tirahan\s*/?\s*)?(?:residential\s*)?(?:address|adoress|tirahan)',
        'id_number': r'(?:philsys\s*card\s*(?:no\.?|number)|license\s*(?:no\.?|number)|passport\s*(?:no\.?|number)|umid\s*(?:no\.?|number)|id\s*(?:no\.?|number)|pcn|crn)',
        'expiry': r'(?:expiration\s*date|date\s*of\s*expiry|date\s*of\s*expiration|expiry\s*date|expiry|expiration|valid\s*until)',
    }
    cleaned = re.sub(patterns.get(key, r'(?!)'), '', text, flags=re.I)
    return re.sub(r'^[\s:/|;,-]+|[\s:/|;,-]+$', '', re.sub(r'\s+', ' ', cleaned)).strip()


def _clean_address_join(lines):
    joined = ', '.join(line.strip().rstrip(',') for line in lines if line.strip())
    joined = re.sub(r'\s*,\s*(?:,\s*)+', ', ', joined)
    joined = re.sub(r'(?:^|,\s*)PHL(?:\s*,|\s*$)', '', joined, flags=re.I)
    joined = re.sub(r'\s*,\s*', ', ', joined).strip(' ,;')
    return identity_clean(joined, 180)


def _extract_spatial_fields(boxes, img_w, img_h, id_type, bgr_img=None):
    """Use RapidOCR 2D coordinates to isolate field values accurately."""
    results = {k: '' for k in FIELD_KEYS}
    if not boxes:
        return results

    annotated = []
    for b in boxes:
        tag = _classify_label_box(b['text'])
        annotated.append((b, tag))

    label_boxes = [b for b, tag in annotated if tag is not None]

    # 1) Always look for a standalone 16-digit PhilSys PCN first on Philippine National ID
    if id_type == 'Philippine National ID':
        for b in boxes:
            m = re.search(r'(?<!\d)(\d{4})[-\s]?(\d{4})[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)', b['text'])
            if m:
                results['id_number'] = '-'.join(m.groups())
                break

    for b, tag in annotated:
        if not tag or tag[0] != 'field':
            continue
        key = tag[1]
        if key == 'expiry' and id_type and not ID_TYPE_SCHEMAS.get(id_type, {}).get('expiry_required'):
            continue
        if key == 'id_number' and results.get('id_number'):
            continue

        # Ignore label portion if PCN precedes label on same detected box
        inline_text = b['text']
        if key == 'last_name':
            inline_text = re.sub(r'^\s*(?:\d{4}[-\s]?){3}\d{4}\s*', '', inline_text)
        inline = _strip_label_prefix(inline_text, key)
        if inline:
            cleaned = clean_field_crop(key, inline, id_type)
            if cleaned:
                results[key] = cleaned
                continue

        # Look for boxes vertically stacked directly under this label, stopping at the next label in the column
        col_left = max(0.0, b['x0'] - img_w * 0.08)
        col_right = min(float(img_w), b['x0'] + (img_w * 0.72 if key == 'address' else img_w * 0.42))
        below_labels = [
            lb['y0'] for lb in label_boxes
            if lb is not b
            and lb['y0'] > b['cy'] + b['h'] * 0.3
            and lb['x0'] < col_right
            and lb['x1'] > col_left
        ]
        y_ceiling = min(below_labels) if below_labels else float(img_h)
        y_floor = b['y1'] - b['h'] * 0.2

        candidates = [
            cand for cand, ctag in annotated
            if cand is not b
            and ctag is None
            and cand['cy'] >= y_floor
            and cand['y0'] < y_ceiling - 2
            and cand['cx'] >= col_left
            and cand['cx'] <= col_right
        ]
        if key != 'address' and not below_labels:
            # Cap vertical drift when there is no label underneath
            candidates = [cand for cand in candidates if cand['y0'] <= b['y1'] + b['h'] * 3.5]

        candidates.sort(key=lambda c: (c['y0'], c['x0']))
        if not candidates:
            continue

        if key == 'address':
            # Keep consecutive lines aligned near the address left margin; exclude isolated right-edge stamps ("PHL")
            rows = []
            for cand in candidates:
                if re.fullmatch(r'PHL|PHIL|SIG\w*', cand['text'].strip(), re.I):
                    continue
                if re.fullmatch(r'(?:\d{4}[-\s]?){3}\d{4}', cand['text'].strip()):
                    continue
                if cand['x0'] > b['x0'] + img_w * 0.62:
                    continue
                if rows and cand['y0'] - rows[-1][-1]['y1'] > b['h'] * 3.0:
                    break
                if rows and abs(cand['cy'] - rows[-1][0]['cy']) <= max(10.0, b['h'] * 0.7):
                    rows[-1].append(cand)
                else:
                    rows.append([cand])
            addr_lines = []
            for row in rows:
                row.sort(key=lambda c: c['x0'])
                line_text = ' '.join(c['text'] for c in row)
                # If words were fused (e.g. "CITY OFLIPA,BATANGAS"), crop & reread row cleanly
                if bgr_img is not None and re.search(r'[A-Z]{10,}|,[A-Z]', line_text):
                    reread = _crop_and_reread(
                        bgr_img,
                        (min(c['x0'] for c in row), min(c['y0'] for c in row),
                         max(c['x1'] for c in row), max(c['y1'] for c in row)),
                    )
                    if reread and len(reread) >= len(line_text) - 4:
                        line_text = reread.replace('\n', ' ')
                addr_lines.append(line_text)
            cleaned = clean_field_crop('address', _clean_address_join(addr_lines), id_type)
            if cleaned:
                results['address'] = cleaned
                continue

        elif key == 'dob':
            for cand in candidates[:2]:
                val = parse_identity_date(cand['text'])
                if not val and bgr_img is not None:
                    reread = _crop_and_reread(bgr_img, (cand['x0'], cand['y0'], cand['x1'], cand['y1']))
                    val = parse_identity_date(reread.replace('\n', ' '))
                cleaned = clean_field_crop('dob', val, id_type) if val else ''
                if cleaned:
                    results['dob'] = cleaned
                    break

        else:
            # last_name, given_name, id_number, expiry
            first_row = [candidates[0]]
            for cand in candidates[1:4]:
                if abs(cand['cy'] - first_row[0]['cy']) <= max(10.0, first_row[0]['h'] * 0.7):
                    first_row.append(cand)
            first_row.sort(key=lambda c: c['x0'])
            val = ' '.join(c['text'] for c in first_row).strip()
            # Re-read tightly cropped name box if two names fused together ("SABRIAKRISELLE")
            if bgr_img is not None and key in ('given_name', 'last_name') and ' ' not in val and len(val) >= 10:
                reread = _crop_and_reread(
                    bgr_img,
                    (min(c['x0'] for c in first_row), min(c['y0'] for c in first_row),
                     max(c['x1'] for c in first_row), max(c['y1'] for c in first_row)),
                )
                if reread:
                    reread_clean = clean_field_crop(key, reread.replace('\n', ' '), id_type)
                    if reread_clean and (' ' in reread_clean or len(reread_clean) >= len(val)):
                        val = reread_clean
            cleaned = clean_field_crop(key, val, id_type)
            if cleaned:
                results[key] = cleaned

    # Driver's License often prints `LASTNAME, FIRSTNAME` without field labels
    if id_type == "Driver's License" and not (results['last_name'] and results['given_name']):
        for b in boxes:
            m = re.fullmatch(r"\s*([A-Z][A-Z .'-]{1,35}),\s*([A-Z][A-Z .'-]{1,45})\s*", b['text'])
            if m and not _classify_label_box(b['text']):
                ln = clean_field_crop('last_name', m.group(1), id_type)
                gn = clean_field_crop('given_name', m.group(2), id_type)
                if ln and gn:
                    results['last_name'] = results['last_name'] or ln
                    results['given_name'] = results['given_name'] or gn
                    break

    # Check 6-char Digital ID only if no 16-digit PCN was found
    if id_type == 'Philippine National ID' and not results['id_number']:
        for b in boxes:
            cand = clean_field_crop('id_number', b['text'], id_type)
            if cand:
                results['id_number'] = cand
                break

    return results


def decode_qr_bytes(raw_bytes):
    """Best-effort in-memory QR decoding via OpenCV QRCodeDetector across rotations & QR quadrant crops."""
    if not raw_bytes or not _HAS_RAPIDOCR:
        return ''
    img = None
    try:
        img = _decode_image_bytes(raw_bytes, max_dim=1800)
        if img is None:
            return ''
        detector = cv2.QRCodeDetector()
        h, w = img.shape[:2]
        regions = [
            img,
            # Upper-right quadrant (standard Philippine Digital National ID / ePhilID QR placement)
            cv2.resize(img[0:int(h * 0.72), int(w * 0.52):w], None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC),
        ]
        for region in regions:
            for rot in (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE, cv2.ROTATE_180):
                candidate = cv2.rotate(region, rot) if rot is not None else region
                val, _, _ = detector.detectAndDecode(candidate)
                if val and val.strip():
                    return val.strip()[:4000]
                gray = cv2.cvtColor(candidate, cv2.COLOR_BGR2GRAY)
                val, _, _ = detector.detectAndDecode(gray)
                if val and val.strip():
                    return val.strip()[:4000]
    except Exception:
        return ''
    finally:
        del img
        gc.collect()
    return ''


def scan_id_image_bytes(raw_bytes, hint_id_type='', back_bytes=None):
    """Run in-memory RapidOCR (PP-OCRv4) + spatial field extraction on uploaded ID bytes."""
    if not _HAS_RAPIDOCR:
        return {'ok': False, 'engine': 'unavailable', 'error': 'Server OCR engine is unavailable.'}

    img = None
    try:
        img = _decode_image_bytes(raw_bytes, max_dim=2200)
        if img is None:
            return {'ok': False, 'engine': 'rapidocr', 'error': 'Uploaded ID image could not be decoded.'}

        qr_text = decode_qr_bytes(raw_bytes)
        if back_bytes and not qr_text:
            qr_text = decode_qr_bytes(back_bytes)

        h, w = img.shape[:2]
        candidates = (
            [cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE), cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE), img]
            if h > w * 1.15
            else [img, cv2.rotate(img, cv2.ROTATE_180)]
        )

        best_img = candidates[0]
        best_boxes = []
        best_score = -1
        for cand in candidates:
            boxes = _normalize_boxes(_run_rapidocr(cand))
            text_cand = _boxes_to_lines(boxes)
            score = len(boxes) + (20 if detect_identity_type(text_cand) else 0)
            if score > best_score:
                best_score = score
                best_boxes = boxes
                best_img = cand
            if len(boxes) >= 6 and detect_identity_type(text_cand):
                break

        text_pass1 = _boxes_to_lines(best_boxes)
        sharp_img = _enhance_sharp(_enhance_clahe(best_img))
        boxes_pass2 = _normalize_boxes(_run_rapidocr(sharp_img))
        text_pass2 = _boxes_to_lines(boxes_pass2)

        readings = [t for t in (text_pass1, text_pass2) if t.strip()]
        detected_type = (
            detect_identity_type(qr_text)
            or detect_identity_type(text_pass1)
            or detect_identity_type(text_pass2)
            or (hint_id_type if hint_id_type in ID_TYPES else '')
        )

        bh, bw = best_img.shape[:2]
        sp1 = _extract_spatial_fields(best_boxes, bw, bh, detected_type, best_img)
        sp2 = _extract_spatial_fields(boxes_pass2, bw, bh, detected_type, sharp_img)

        field_readings = {}
        spatial_fields = {}
        for key in FIELD_KEYS:
            v1 = sp1.get(key) or ''
            v2 = sp2.get(key) or ''
            # Prefer cleaner spaced string when both exist
            chosen = v1 if (v1 and (' ' in v1 or not v2 or len(v1) >= len(v2))) else (v2 or v1)
            spatial_fields[key] = chosen
            if chosen:
                field_readings[key] = [chosen, chosen]

        return {
            'ok': True,
            'engine': 'rapidocr',
            'detected_type': detected_type,
            'qr_text': qr_text,
            'text': text_pass1 or text_pass2,
            'readings': readings,
            'field_readings': field_readings,
            'spatial_fields': spatial_fields,
        }
    except Exception as exc:
        return {'ok': False, 'engine': 'rapidocr', 'error': identity_clean(str(exc), 160)}
    finally:
        del img
        gc.collect()


def scan_field_bytes(raw_bytes, field_key, id_type=''):
    """Run targeted in-memory RapidOCR on a single cropped field image."""
    if not _HAS_RAPIDOCR:
        return {'ok': False, 'engine': 'unavailable', 'readings': []}
    if field_key not in FIELD_KEYS:
        return {'ok': False, 'engine': 'rapidocr', 'readings': []}
    img = None
    try:
        img = _decode_image_bytes(raw_bytes, max_dim=1400)
        if img is None:
            return {'ok': False, 'engine': 'rapidocr', 'readings': []}
        variants = [img, _enhance_clahe(img), _enhance_sharp(_enhance_clahe(img))]
        readings = []
        for variant in variants:
            boxes = _normalize_boxes(_run_rapidocr(variant))
            joined = ' '.join(b['text'] for b in boxes).strip()
            if joined:
                readings.append(joined)
        return {'ok': True, 'engine': 'rapidocr', 'readings': readings}
    except Exception:
        return {'ok': False, 'engine': 'rapidocr', 'readings': []}
    finally:
        del img
        gc.collect()
