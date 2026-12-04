"""Maintenance for Lazaro Private Resort."""
import re
import os
from config import UPLOAD_DIR
from payments import reference_image_ext
import secrets
from auth import can, current_user, login_required
from config import MAINT_CATEGORIES, MAINT_STATUSES, PRIORITIES, app
from database import db, now, tx
from datetime import date
from flask import abort, flash, redirect, request, url_for
from identity_ocr import today
from notifications import log, notify, notify_target
from web_helpers import notify_resort_by_email


def restore_accommodation(c, acc_id):
    """Set an accommodation back to Available when no open blocking issue remains."""
    still = c.execute("SELECT 1 FROM maintenance WHERE accommodation_id=? AND blocks_accommodation=1 AND status<>'Completed'", (acc_id,)).fetchone()
    if not still:
        c.execute("UPDATE accommodations SET status='Available' WHERE id=? AND status='Maintenance'", (acc_id,))


@app.route('/maintenance', methods=['GET', 'POST'])
@login_required
def maintenance():
    from app import render_template
    u = current_user()
    focused = request.args.get('record', type=int)
    # Staff without the general maintenance permission may still open the one
    # report assigned to them (via a targeted notification), read-only.
    if not can('maintenance') and not (
            request.method == 'GET' and focused and
            db().execute('SELECT 1 FROM maintenance WHERE id=? AND assigned_to=?', (focused, u['id'])).fetchone()):
        abort(403)
    conn = db()
    if request.method == 'POST':
        facility = request.form.get('facility', '').strip()[:120]
        desc = request.form.get('description', '').strip()[:1000]
        category = request.form.get('category') if request.form.get('category') in MAINT_CATEGORIES else 'Other'
        priority = request.form.get('priority') if request.form.get('priority') in PRIORITIES else 'Normal'
        aid = request.form.get('accommodation_id', type=int)
        assigned = request.form.get('assigned_to', type=int)
        photo_file = request.files.get('photo')
        photo_ext = reference_image_ext(photo_file) if photo_file and photo_file.filename else ''
        if photo_file and photo_file.filename and not photo_ext:
            flash('Issue photo must be a PNG, JPG or WEBP file.', 'danger')
            return redirect(url_for('maintenance'))
        if not facility or not desc:
            flash('Please enter the affected item and a description of the issue.', 'danger')
            return redirect(url_for('maintenance'))
        with tx() as c:
            if aid and not c.execute('SELECT 1 FROM accommodations WHERE id=?', (aid,)).fetchone():
                aid = None
            if assigned and not c.execute('SELECT 1 FROM users WHERE id=? AND active=1', (assigned,)).fetchone():
                assigned = None
            # The same open report should not be filed twice. Compare the
            # meaningful fields with whitespace/case normalised so a resubmit
            # opens the existing record instead of creating a duplicate.
            def normal(value):
                return re.sub(r'\s+', ' ', (value or '').strip()).casefold()
            duplicate = None
            for row in c.execute("SELECT id, reference, facility, category, description, accommodation_id "
                                 "FROM maintenance WHERE status<>'Completed'").fetchall():
                if (row['category'] == category and row['accommodation_id'] == aid and
                        normal(row['facility']) == normal(facility) and
                        normal(row['description']) == normal(desc)):
                    duplicate = row
                    break
            if duplicate:
                flash(f'This report already exists as {duplicate["reference"]}. Opened the existing report instead.', 'info')
                return redirect(url_for('maintenance', record=duplicate['id']))
            # Only the checkbox submits a value; the last value wins if a
            # client sends duplicates. An unchecked box means no block.
            block = 1 if (aid and request.form.getlist('block')[-1:] == ['yes']) else 0
            photo = ''
            if photo_ext:
                photo = 'maint-' + secrets.token_hex(10) + '.' + photo_ext
                photo_file.save(os.path.join(UPLOAD_DIR, photo))
            for _ in range(10):
                ref = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(5))
                try:
                    mid = c.execute(
                        """INSERT INTO maintenance(reference,accommodation_id,facility,category,description,priority,status,reporter_id,assigned_to,reported_at,updated_by,updated_at,blocks_accommodation,photo)
                        VALUES(?,?,?,?,?,?,'Pending',?,?,?,?,?,?,?)""",
                        (ref, aid, facility, category, desc, priority, current_user()['id'], assigned, now(), current_user()['id'], now(), block, photo)).lastrowid
                    break
                except Exception:
                    mid = None
                    continue
            if not mid:
                flash('Could not generate a unique reference. Please try again.', 'danger')
                return redirect(url_for('maintenance'))
            if block:
                c.execute("UPDATE accommodations SET status='Maintenance' WHERE id=?", (aid,))
            log('Created maintenance report', 'maintenance', mid, ref)
            if assigned:
                notify_target(
                    assigned, 'Maintenance', 'Maintenance assigned to you',
                    f'{ref}: {facility} ({priority} priority). Open the report to view details.',
                    'maintenance', mid)
            notify('Maintenance', 'New maintenance report',
                   f'{ref}: {facility} ({priority} priority)', 'maintenance', mid,
                   'maintenance', skip_ids={assigned} if assigned else None)
        notify_resort_by_email(
            'Lazaro Private Resort - new maintenance report ' + ref,
            f'A new maintenance report was created.\n\nReference: {ref}\nFacility: {facility}\n'
            f'Category: {category}\nPriority: {priority}\n\nOpen the dashboard to view details.')
        flash(f'Maintenance report {ref} created.' + (' The accommodation is now marked unavailable.' if block else ''), 'success')
        return redirect(url_for('maintenance'))
    a = request.args
    where, params = ['1=1'], []
    if focused:
        where.append('m.id=?')
        params.append(focused)
    if a.get('status') in MAINT_STATUSES:
        where.append('m.status=?')
        params.append(a['status'])
    if a.get('priority') in PRIORITIES:
        where.append('m.priority=?')
        params.append(a['priority'])
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.get('from', '')):
        where.append('substr(m.reported_at,1,10)>=?')
        params.append(a['from'])
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.get('to', '')):
        where.append('substr(m.reported_at,1,10)<=?')
        params.append(a['to'])
    if a.get('q', '').strip():
        where.append('(m.facility LIKE ? OR m.description LIKE ? OR m.reference LIKE ?)')
        params += [f"%{a['q'].strip()}%"] * 3
    rows = conn.execute(
        f"""SELECT m.*,acc.name accommodation,acc.status acc_status,rep.name reporter,asg.name assignee,upd.name updater FROM maintenance m
        LEFT JOIN accommodations acc ON acc.id=m.accommodation_id LEFT JOIN users rep ON rep.id=m.reporter_id
        LEFT JOIN users asg ON asg.id=m.assigned_to LEFT JOIN users upd ON upd.id=m.updated_by
        WHERE {' AND '.join(where)} ORDER BY (m.status='Completed'), CASE m.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1 WHEN 'Normal' THEN 2 ELSE 3 END, m.reported_at DESC""", params).fetchall()
    counts = {s: 0 for s in MAINT_STATUSES}
    for r in conn.execute('SELECT status,COUNT(*) n FROM maintenance GROUP BY status'):
        counts[r['status']] = r['n']
    # Unfiltered copy for the "Show All" popup so it always lists every report.
    all_rows = conn.execute(
        """SELECT m.*,acc.name accommodation,acc.status acc_status,rep.name reporter,asg.name assignee,upd.name updater FROM maintenance m
        LEFT JOIN accommodations acc ON acc.id=m.accommodation_id LEFT JOIN users rep ON rep.id=m.reporter_id
        LEFT JOIN users asg ON asg.id=m.assigned_to LEFT JOIN users upd ON upd.id=m.updated_by
        ORDER BY (m.status='Completed'), CASE m.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1 WHEN 'Normal' THEN 2 ELSE 3 END, m.reported_at DESC""").fetchall() if can("maintenance") else rows
    return render_template('maintenance.html', rows=rows, counts=counts, all_rows=all_rows,
                           accs=conn.execute('SELECT id,name,status FROM accommodations ORDER BY name').fetchall(),
                           staff=conn.execute('SELECT id,name,role FROM users WHERE active=1 ORDER BY name').fetchall(), f=a,
                           categories=MAINT_CATEGORIES, priorities=PRIORITIES, statuses=MAINT_STATUSES,
                           focused=bool(focused), can_manage=can('maintenance'),
                           assigned_id=u['id'])


@app.route('/maintenance/<int:mid>/update', methods=['POST'])
@login_required
def maintenance_update(mid):
    """Managers may update any report; an assignee may update their own.

    Either way the same row is written, so the owner dashboard always shows
    the newest status without a second update.
    """
    u = current_user()
    manager = can('maintenance')
    if not manager and not db().execute(
            'SELECT 1 FROM maintenance WHERE id=? AND assigned_to=?', (mid, u['id'])).fetchone():
        abort(403)
    status = request.form.get('status')
    if status not in MAINT_STATUSES:
        flash('Choose a valid maintenance status.', 'danger')
        return redirect(url_for('maintenance'))
    action_taken = request.form.get('resolution', '').strip()[:1000]
    done_date = request.form.get('completed_on', '')
    with tx() as c:
        m = c.execute('SELECT * FROM maintenance WHERE id=?', (mid,)).fetchone()
        if not m:
            abort(404)
        if manager:
            assigned = request.form.get('assigned_to', type=int)
            if assigned and not c.execute('SELECT 1 FROM users WHERE id=? AND active=1', (assigned,)).fetchone():
                assigned = None
        else:
            # An assignee keeps the current assignment and accommodation block.
            assigned = m['assigned_to']
        if status == 'Completed':
            try:
                done = date.fromisoformat(done_date).isoformat()
            except ValueError:
                done = today().isoformat()
            if not action_taken:
                flash('Please describe the action taken before marking this issue Completed.', 'danger')
                return redirect(url_for('maintenance'))
        else:
            done = ''
        # Only a manager can change the accommodation block. An assignee keeps
        # the existing value because their form does not offer that control.
        if manager:
            block = 1 if (m['accommodation_id'] and request.form.getlist('block')[-1:] == ['yes']) else 0
        else:
            block = m['blocks_accommodation'] or 0
        c.execute('UPDATE maintenance SET status=?,assigned_to=?,resolution=?,resolved_at=?,blocks_accommodation=?,updated_by=?,updated_at=? WHERE id=?',
                  (status, assigned, action_taken, done, block, u['id'], now(), mid))
        if m['accommodation_id']:
            if block and status != 'Completed':
                c.execute("UPDATE accommodations SET status='Maintenance' WHERE id=?", (m['accommodation_id'],))
            else:
                restore_accommodation(c, m['accommodation_id'])
        log('Updated maintenance report', 'maintenance', mid, f"{m['reference']} -> {status}")
        newly_assigned = bool(assigned and assigned != m['assigned_to'])
        if newly_assigned:
            notify_target(
                assigned, 'Maintenance', 'Maintenance assigned to you',
                f"{m['reference']}: {m['facility']} is now {status}. Open the report to view details.",
                'maintenance', mid)
        skip = {u['id']} if not manager else ({assigned} if newly_assigned else None)
        notify('Maintenance', 'Maintenance update',
               f"{m['reference']} ({m['facility']}) is now {status}.", 'maintenance', mid,
               'maintenance', skip_ids=skip)
    notify_resort_by_email(
        'Lazaro Private Resort - maintenance update ' + m['reference'],
        f"Maintenance report {m['reference']} ({m['facility']}) is now {status}.\n\n"
        'Open the dashboard to view details.')
    flash(f"{m['reference']} updated to {status}.", 'success')
    return redirect(url_for('maintenance'))
