"""Analytics for Lazaro Private Resort."""
import csv
import io
from auth import can, login_required, owner_required
from config import REVENUE_STATUSES, STATUSES, app, status_label
from database import db, marks
from datetime import date, datetime, timedelta
from flask import Response, request
from identity_ocr import today
from notifications import log
from web_helpers import notify_resort_by_email, pdate, peso, resort_row


def parse_range():
    today_d = today()
    rng = request.args.get('range', '12m')
    presets = {'30d': 29, '3m': 90, '6m': 182, '12m': 364}
    if rng == 'custom':
        try:
            start, end = date.fromisoformat(request.args.get('from', '')), date.fromisoformat(request.args.get('to', ''))
            if start > end:
                start, end = end, start
            return rng, start, min(end, date(2100, 12, 31))
        except ValueError:
            rng = '12m'
    if rng == 'all':
        first = db().execute('SELECT MIN(substr(created_at,1,10)) d FROM reservations').fetchone()['d']
        try:
            return rng, date.fromisoformat(first), today_d
        except (TypeError, ValueError):
            return rng, today_d - timedelta(days=364), today_d
    days = presets.get(rng, 364)
    return (rng if rng in presets else '12m'), today_d - timedelta(days=days), today_d


def period_key(d, period):
    if period == 'monthly':
        return d[:7]
    if period == 'weekly':
        dt = date.fromisoformat(d[:10])
        return (dt - timedelta(days=dt.weekday())).isoformat()
    return d[:10]


def period_label(key, period):
    if period == 'monthly':
        return datetime.strptime(key, '%Y-%m').strftime('%b %Y')
    if period == 'weekly':
        return 'Week of ' + pdate(key)
    return pdate(key)


def summary_rows(conn, period, start, end):
    s, e = start.isoformat(), end.isoformat()
    groups = {}

    def grp(k):
        return groups.setdefault(k, {'requests': 0, 'confirmed': 0, 'cancelled': 0, 'expected': 0.0, 'collected': 0.0})
    for r in conn.execute('SELECT created_at,status,amount FROM reservations WHERE substr(created_at,1,10) BETWEEN ? AND ?', (s, e)):
        x = grp(period_key(r['created_at'], period))
        x['requests'] += 1
        if r['status'] in REVENUE_STATUSES:
            x['confirmed'] += 1
            x['expected'] += r['amount']
        elif r['status'] in ('Cancelled', 'Declined'):
            x['cancelled'] += 1
    for p in conn.execute("SELECT payment_date,amount FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?", (s, e)):
        grp(period_key(p['payment_date'], period))['collected'] += p['amount']
    return [dict(key=k, label=period_label(k, period), **v) for k, v in sorted(groups.items(), reverse=True)]


def occupancy(conn, start, end):
    """Overnight room-night occupancy.

    Day-use bookings do not consume a room-night, and accommodations that are not
    currently Available are excluded from the capacity denominator.
    """
    total = conn.execute("SELECT COUNT(*) FROM accommodations WHERE active=1 AND status='Available'").fetchone()[0]
    days = (end - start).days + 1
    rows = conn.execute("""SELECT r.checkin,r.checkout stay_end FROM reservations r
        WHERE r.status IN ('Confirmed','Checked-in','Checked-out')
          AND COALESCE(r.booking_type,'Overnight')='Overnight'
          AND r.checkout<>'' AND date(r.checkout)>date(r.checkin)
          AND r.checkin<=? AND r.checkout>?""", (end.isoformat(), start.isoformat())).fetchall()
    if not total or days <= 0 or not rows:
        return None
    nights = 0
    for r in rows:
        try:
            ci, co = date.fromisoformat(r['checkin']), date.fromisoformat(r['stay_end'])
        except (TypeError, ValueError):
            continue
        a, b = max(ci, start), min(co, end + timedelta(days=1))
        if b > a:
            nights += (b - a).days
    if nights <= 0:
        return None
    return {'pct': round(100 * nights / (total * days), 1), 'nights': nights, 'capacity': total * days}


@app.route('/analytics')
@login_required
def analytics():
    from app import render_template
    conn = db()
    rng, start, end = parse_range()
    s, e = start.isoformat(), end.isoformat()
    in_range = 'substr(created_at,1,10) BETWEEN ? AND ?'
    status_counts = {st: 0 for st in STATUSES}
    for r in conn.execute(f'SELECT status,COUNT(*) n FROM reservations WHERE {in_range} GROUP BY status', (s, e)):
        status_counts[r['status']] = r['n']
    total_requests = sum(status_counts.values())
    # monthly line graph (every month in range, zero-filled)
    by_month = {r['m']: r['n'] for r in conn.execute(f'SELECT substr(created_at,1,7) m,COUNT(*) n FROM reservations WHERE {in_range} GROUP BY m', (s, e))}
    months, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append(f'{y:04d}-{m:02d}')
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    collected = conn.execute("SELECT COALESCE(SUM(amount),0) n FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ?", (s, e)).fetchone()['n']
    expected = conn.execute(f"SELECT COALESCE(SUM(amount),0) n FROM reservations WHERE status IN ({marks(REVENUE_STATUSES)}) AND checkin BETWEEN ? AND ?", (*REVENUE_STATUSES, s, e)).fetchone()['n']
    outstanding = conn.execute(f"""SELECT COALESCE(SUM(MAX(r.amount-COALESCE((SELECT SUM(p.amount) FROM payments p WHERE p.reservation_id=r.id AND p.status='Verified'),0),0)),0) n
        FROM reservations r WHERE r.status IN ({marks(REVENUE_STATUSES)}) AND r.checkin BETWEEN ? AND ?""",
        (*REVENUE_STATUSES, s, e)).fetchone()['n']
    metrics = {
        'total': total_requests, 'pending': status_counts['Pending'], 'cancelled': status_counts['Cancelled'], 'declined': status_counts['Declined'],
        'current': conn.execute("SELECT COUNT(*) FROM reservations WHERE status='Checked-in'").fetchone()[0],
        'available': conn.execute("SELECT COUNT(*) FROM accommodations WHERE active=1 AND status='Available'").fetchone()[0],
        'accommodations': conn.execute('SELECT COUNT(*) FROM accommodations WHERE active=1').fetchone()[0],
        'collected': collected, 'expected': expected, 'outstanding': outstanding, 'occupancy': occupancy(conn, start, end)}
    chart = {'months': [datetime.strptime(x, '%Y-%m').strftime('%b %Y') for x in months], 'counts': [by_month.get(x, 0) for x in months],
             'status': [{'label': status_label(st), 'value': status_counts[st]} for st in STATUSES]}
    # monthly occupancy % (clipped to the selected range) for the occupancy chart
    occ_series = []
    for x in months:
        y0, m0 = int(x[:4]), int(x[5:])
        m_start = date(y0, m0, 1)
        m_end = (date(y0 + (m0 == 12), 1 if m0 == 12 else m0 + 1, 1) - timedelta(days=1))
        o = occupancy(conn, max(m_start, start), min(m_end, end))
        occ_series.append(o['pct'] if o else 0)
    chart['occupancy'] = occ_series
    # accommodation performance (reservation requests created in the period)
    perf = []
    for r in conn.execute(f"""SELECT a.id,a.name,a.kind,COUNT(r.id) n,
        SUM(CASE WHEN r.status IN ({marks(REVENUE_STATUSES)}) THEN 1 ELSE 0 END) booked,
        COALESCE(SUM(CASE WHEN r.status IN ({marks(REVENUE_STATUSES)}) THEN r.amount ELSE 0 END),0) value
        FROM accommodations a LEFT JOIN reservations r ON r.accommodation_id=a.id AND substr(r.created_at,1,10) BETWEEN ? AND ?
        WHERE a.active=1 GROUP BY a.id ORDER BY n DESC, a.name""", (*REVENUE_STATUSES, *REVENUE_STATUSES, s, e)):
        perf.append({'name': r['name'], 'kind': r['kind'], 'count': r['n'], 'booked': r['booked'] or 0, 'value': r['value'],
                     'pct': round(100 * r['n'] / total_requests, 1) if total_requests else 0})
    chart['perf'] = perf
    show_money = can('payments')
    if show_money:
        by_pay = {r['m']: r['n'] for r in conn.execute("SELECT substr(payment_date,1,7) m,COALESCE(SUM(amount),0) n FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ? GROUP BY m", (s, e))}
        chart['payments'] = [round(by_pay.get(x, 0), 2) for x in months]
        chart['methods'] = [{'label': r['method'] or 'Other', 'value': round(r['n'], 2), 'count': r['c']} for r in conn.execute(
            "SELECT method,COALESCE(SUM(amount),0) n,COUNT(*) c FROM payments WHERE status='Verified' AND payment_date BETWEEN ? AND ? GROUP BY method ORDER BY n DESC", (s, e))]
    sums = {p: summary_rows(conn, p, start, end)[:12] for p in ('daily', 'weekly', 'monthly')}
    # At-a-glance context derived from the same figures as the charts. Nothing is
    # written to the database here; these are presentation-only rollups.
    active_stays = sum(status_counts[st] for st in ('Confirmed', 'Checked-in', 'Checked-out'))
    peak = max(range(len(months)), key=lambda i: chart['counts'][i]) if months else None
    insights = {
        'requests': total_requests,
        'active': active_stays,
        'active_rate': round(100 * active_stays / total_requests, 1) if total_requests else 0,
        'pending': status_counts['Pending'],
        'closed': status_counts['Cancelled'] + status_counts['Declined'],
        'busiest_month': {'label': chart['months'][peak], 'count': chart['counts'][peak]}
                         if peak is not None and chart['counts'][peak] else None,
        'top_room': perf[0] if perf and perf[0]['count'] else None,
        'current': metrics['current'],
        'occupancy': metrics['occupancy'],
    }
    # Booking history for the period: the same rows the status legend opens.
    bookings = [{
        'id': r['id'], 'reference': r['reference'], 'guest': r['guest_name'],
        'phone': r['phone'] or '', 'email': r['email'] or '',
        'accommodation': r['accommodation'], 'guests': r['guests_count'],
        'dates': pdate(r['checkin']) + (' to ' + pdate(r['checkout']) if r['checkout'] else ' · Day-use'),
        'amount_label': peso(r['amount']), 'status': r['status'], 'label': status_label(r['status']),
    } for r in conn.execute(
        f"""SELECT r.id,r.reference,r.status,r.checkin,r.checkout,r.guests_count,r.amount,
        g.name guest_name,g.email,g.phone,a.name accommodation
        FROM reservations r JOIN guests g ON g.id=r.guest_id JOIN accommodations a ON a.id=r.accommodation_id
        WHERE substr(r.created_at,1,10) BETWEEN ? AND ? ORDER BY r.created_at DESC, r.id DESC""", (s, e))]
    chart['bookings'] = bookings
    return render_template('analytics.html', metrics=metrics, chart=chart, sums=sums, rng=rng,
                           start=s, end=e, show_money=show_money, perf=perf, insights=insights,
                           bookings=bookings)


@app.route('/reports')
@owner_required
def reports():
    from app import render_template
    period = request.args.get('period', 'daily')
    period = period if period in ('daily', 'weekly', 'monthly') else 'daily'
    rng, start, end = parse_range()
    rows = summary_rows(db(), period, start, end)
    return render_template('reports.html', rows=rows, period=period, rng=rng, start=start.isoformat(), end=end.isoformat())


@app.route('/reports.csv')
@owner_required
def reports_csv():
    period = request.args.get('period', 'daily')
    period = period if period in ('daily', 'weekly', 'monthly') else 'daily'
    _, start, end = parse_range()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['Period', 'Reservation requests', 'Confirmed / active / completed', 'Cancelled or declined', 'Expected revenue (PHP)', 'Verified collections (PHP)'])
    for r in summary_rows(db(), period, start, end):
        w.writerow([r['label'], r['requests'], r['confirmed'], r['cancelled'], f"{r['expected']:.2f}", f"{r['collected']:.2f}"])
    log('Exported report', 'report', 0, f'{period} {start} to {end}')
    site = resort_row()
    resort_name = (site['name'] if site else '') or 'Lazaro Private Resort'
    notify_resort_by_email(
        f'{resort_name} - {period} report ({start} to {end})',
        'A report was exported from the dashboard.\n\n' + out.getvalue())
    return Response(out.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename=lazaro_{period}_report.csv'})
