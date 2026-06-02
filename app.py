import os
import hashlib
import secrets
import re
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, jsonify, g, Response, session, redirect, url_for
import csv
import io
import psycopg2
from psycopg2.extras import RealDictCursor

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', secrets.token_hex(32))
DATABASE_URL = os.environ.get('DATABASE_URL', '')
APP_PASSWORD_HASH = hashlib.sha256(os.environ.get('APP_PASSWORD', 'caliog2026').encode()).hexdigest()

PLANS = {
    1: {'label': '1 Month', 'months': 1, 'price': 7000},
    3: {'label': '3 Months', 'months': 3, 'price': 16000},
    6: {'label': '6 Months', 'months': 6, 'price': 25000},
}


def get_db():
    if 'db' not in g:
        g.db = psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    conn = psycopg2.connect(DATABASE_URL)
    cur = conn.cursor()
    cur.execute('''CREATE TABLE IF NOT EXISTS members (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        phone TEXT DEFAULT '',
        join_date TEXT NOT NULL,
        last_payment TEXT NOT NULL,
        plan INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    conn.commit()
    cur.close()
    conn.close()


def calc_next_due(last_payment, plan_months):
    dt = datetime.strptime(last_payment, '%Y-%m-%d')
    month = dt.month + plan_months
    year = dt.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    day = min(dt.day, [31, 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
    return datetime(year, month, day).strftime('%Y-%m-%d')


def days_until(date_str):
    target = datetime.strptime(date_str, '%Y-%m-%d')
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return (target - today).days


def member_to_dict(row):
    m = dict(row)
    if m.get('created_at'):
        m['created_at'] = str(m['created_at'])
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


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('authenticated'):
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Unauthorized'}), 401
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        password = request.form.get('password', '')
        if hashlib.sha256(password.encode()).hexdigest() == APP_PASSWORD_HASH:
            session['authenticated'] = True
            session.permanent = True
            app.permanent_session_lifetime = timedelta(days=30)
            return redirect(url_for('index'))
        return render_template('login.html', error='Wrong password. Try again.')
    return render_template('login.html', error=None)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/')
@login_required
def index():
    return render_template('index.html')


@app.route('/api/members', methods=['GET'])
@login_required
def get_members():
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT * FROM members ORDER BY name')
    members = [member_to_dict(r) for r in cur.fetchall()]
    cur.close()
    return jsonify(members)


@app.route('/api/members', methods=['POST'])
@login_required
def add_member():
    data = request.json
    if not data.get('name') or not data.get('join_date') or not data.get('last_payment'):
        return jsonify({'error': 'Name, join date, and last payment are required'}), 400
    plan = int(data.get('plan', 1))
    if plan not in PLANS:
        plan = 1
    db = get_db()
    cur = db.cursor()
    cur.execute(
        'INSERT INTO members (name, phone, join_date, last_payment, plan) VALUES (%s, %s, %s, %s, %s)',
        (data['name'].strip(), data.get('phone', '').strip(), data['join_date'], data['last_payment'], plan)
    )
    db.commit()
    cur.close()
    return jsonify({'success': True}), 201


@app.route('/api/members/<int:member_id>', methods=['PUT'])
@login_required
def update_member(member_id):
    data = request.json
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT * FROM members WHERE id = %s', (member_id,))
    existing = cur.fetchone()
    if not existing:
        cur.close()
        return jsonify({'error': 'Member not found'}), 404
    cur.execute(
        'UPDATE members SET name=%s, phone=%s, join_date=%s, last_payment=%s, plan=%s WHERE id=%s',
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
    cur.close()
    return jsonify({'success': True})


@app.route('/api/members/<int:member_id>', methods=['DELETE'])
@login_required
def delete_member(member_id):
    db = get_db()
    cur = db.cursor()
    cur.execute('DELETE FROM members WHERE id = %s', (member_id,))
    db.commit()
    cur.close()
    return jsonify({'success': True})


@app.route('/api/members/import', methods=['POST'])
@login_required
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
    cur = db.cursor()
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

        cur.execute(
            'INSERT INTO members (name, phone, join_date, last_payment, plan) VALUES (%s, %s, %s, %s, %s)',
            (name, phone, join_date, last_payment, plan)
        )
        imported += 1

    db.commit()
    cur.close()
    return jsonify({'imported': imported})


@app.route('/api/members/export')
@login_required
def export_members():
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT * FROM members ORDER BY name')
    members = [member_to_dict(r) for r in cur.fetchall()]
    cur.close()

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
@login_required
def get_stats():
    db = get_db()
    cur = db.cursor()
    cur.execute('SELECT * FROM members')
    members = [member_to_dict(r) for r in cur.fetchall()]
    cur.close()
    total = len(members)
    active = sum(1 for m in members if m['status'] == 'active')
    expiring = sum(1 for m in members if m['status'] == 'expiring')
    expired = sum(1 for m in members if m['status'] == 'expired')
    return jsonify({'total': total, 'active': active, 'expiring': expiring, 'expired': expired})


def parse_date(s):
    if not s:
        return None
    s = s.strip()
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
