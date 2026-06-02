import os
import sqlite3
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify, g, Response
import csv
import io

app = Flask(__name__)
DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'caliog.db')

PLANS = {
    1: {'label': '1 Month', 'months': 1, 'price': 7000},
    3: {'label': '3 Months', 'months': 3, 'price': 16000},
    6: {'label': '6 Months', 'months': 6, 'price': 25000},
}


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DATABASE)
    db.execute('''CREATE TABLE IF NOT EXISTS members (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT DEFAULT '',
        join_date TEXT NOT NULL,
        last_payment TEXT NOT NULL,
        plan INTEGER NOT NULL DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    db.commit()
    db.close()


def calc_next_due(last_payment, plan_months):
    dt = datetime.strptime(last_payment, '%Y-%m-%d')
    month = dt.month + plan_months
    year = dt.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    day = min(dt.day, [31,29 if year%4==0 and (year%100!=0 or year%400==0) else 28,31,30,31,30,31,31,30,31,30,31][month-1])
    return datetime(year, month, day).strftime('%Y-%m-%d')


def days_until(date_str):
    target = datetime.strptime(date_str, '%Y-%m-%d')
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return (target - today).days


def member_to_dict(row):
    m = dict(row)
    plan_info = PLANS.get(m['plan'], PLANS[1])
    next_due = calc_next_due(m['last_payment'], plan_info['months'])
    days = days_until(next_due)
    if days < 0:
        status = 'expired'
    elif days <= 7:
        status = 'expiring'
    else:
        status = 'active'
    m['next_due'] = next_due
    m['days_until_due'] = days
    m['status'] = status
    m['plan_label'] = plan_info['label']
    return m


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/members', methods=['GET'])
def get_members():
    db = get_db()
    rows = db.execute('SELECT * FROM members ORDER BY name').fetchall()
    members = [member_to_dict(r) for r in rows]
    return jsonify(members)


@app.route('/api/members', methods=['POST'])
def add_member():
    data = request.json
    if not data.get('name') or not data.get('join_date') or not data.get('last_payment'):
        return jsonify({'error': 'Name, join date, and last payment are required'}), 400
    plan = int(data.get('plan', 1))
    if plan not in PLANS:
        plan = 1
    db = get_db()
    db.execute(
        'INSERT INTO members (name, phone, join_date, last_payment, plan) VALUES (?, ?, ?, ?, ?)',
        (data['name'].strip(), data.get('phone', '').strip(), data['join_date'], data['last_payment'], plan)
    )
    db.commit()
    return jsonify({'success': True}), 201


@app.route('/api/members/<int:member_id>', methods=['PUT'])
def update_member(member_id):
    data = request.json
    db = get_db()
    existing = db.execute('SELECT * FROM members WHERE id = ?', (member_id,)).fetchone()
    if not existing:
        return jsonify({'error': 'Member not found'}), 404
    db.execute(
        'UPDATE members SET name=?, phone=?, join_date=?, last_payment=?, plan=? WHERE id=?',
        (
            data.get('name', existing['name']).strip(),
            data.get('phone', existing['phone']).strip(),
            data.get('join_date', existing['join_date']),
            data.get('last_payment', existing['last_payment']),
            int(data.get('plan', existing['plan'])),
            member_id
        )
    )
    db.commit()
    return jsonify({'success': True})


@app.route('/api/members/<int:member_id>', methods=['DELETE'])
def delete_member(member_id):
    db = get_db()
    db.execute('DELETE FROM members WHERE id = ?', (member_id,))
    db.commit()
    return jsonify({'success': True})


@app.route('/api/members/import', methods=['POST'])
def import_members():
    data = request.json
    raw = data.get('data', '')
    if not raw.strip():
        return jsonify({'error': 'No data provided'}), 400

    lines = [l for l in raw.strip().split('\n') if l.strip()]
    start = 0
    first = lines[0].lower()
    if 'name' in first or 'phone' in first or 'date' in first or 'plan' in first:
        start = 1

    db = get_db()
    imported = 0
    for line in lines[start:]:
        cols = [c.strip() for c in line.split('\t')]
        if len(cols) < 4:
            continue

        if len(cols) >= 5:
            name, phone, join_str, pay_str, plan_str = cols[0], cols[1], cols[2], cols[3], cols[4]
        else:
            name, join_str, pay_str, plan_str = cols[0], cols[1], cols[2], cols[3]
            phone = ''

        join_date = parse_date(join_str)
        last_payment = parse_date(pay_str)
        plan = parse_plan(plan_str)

        if not name or not join_date or not last_payment:
            continue

        db.execute(
            'INSERT INTO members (name, phone, join_date, last_payment, plan) VALUES (?, ?, ?, ?, ?)',
            (name, phone, join_date, last_payment, plan)
        )
        imported += 1

    db.commit()
    return jsonify({'imported': imported})


@app.route('/api/members/export')
def export_members():
    db = get_db()
    rows = db.execute('SELECT * FROM members ORDER BY name').fetchall()
    members = [member_to_dict(r) for r in rows]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Name', 'Phone', 'Join Date', 'Last Payment', 'Plan', 'Next Due', 'Days Until Due', 'Status'])
    for m in members:
        writer.writerow([m['name'], m['phone'], m['join_date'], m['last_payment'], m['plan_label'], m['next_due'], m['days_until_due'], m['status']])

    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=caliog_members.csv'}
    )


@app.route('/api/stats')
def get_stats():
    db = get_db()
    rows = db.execute('SELECT * FROM members').fetchall()
    members = [member_to_dict(r) for r in rows]
    total = len(members)
    active = sum(1 for m in members if m['status'] == 'active')
    expiring = sum(1 for m in members if m['status'] == 'expiring')
    expired = sum(1 for m in members if m['status'] == 'expired')
    return jsonify({'total': total, 'active': active, 'expiring': expiring, 'expired': expired})


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    import re
    m = re.match(r'^(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})$', s)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).strftime('%Y-%m-%d')
        except ValueError:
            return None
    m = re.match(r'^(\d{4})[/\-](\d{1,2})[/\-](\d{1,2})$', s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime('%Y-%m-%d')
        except ValueError:
            return None
    return None


def parse_plan(s):
    s = s.strip().lower()
    try:
        val = int(s)
        if val in (1, 3, 6):
            return val
    except ValueError:
        pass
    if '6' in s or 'six' in s:
        return 6
    if '3' in s or 'three' in s or 'quarter' in s:
        return 3
    return 1


if __name__ == '__main__':
    init_db()
    port = int(os.environ.get('PORT', 5050))
    app.run(host='0.0.0.0', port=port, debug=os.environ.get('FLASK_DEBUG', 'false').lower() == 'true')
