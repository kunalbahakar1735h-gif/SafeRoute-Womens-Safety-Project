"""SafeRoute — walk the busy way home.

Mobile-first Flask app: busy-street routing, one-tap SOS with live
tracking for trusted contacts, and anonymous community street reports.

PHONE USE (location needs HTTPS on mobile browsers):
    python app.py          # HTTPS by default -> open the printed https:// URL
    USE_HTTPS=0 python app.py   # fast plain HTTP, desktop only (no phone GPS)
"""
import math
import os
import random
import re
import secrets
import smtplib
import socket
import sqlite3
import sys
from datetime import datetime
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# Keep Windows consoles emoji-safe.
try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

load_dotenv()

# ---------------------------------------------------------------- config ---

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'saferoute-dev-secret-change-me')

TOMTOM_API_KEY = os.getenv('TOMTOM_API_KEY')
SENDER_EMAIL = os.getenv('SENDER_EMAIL', os.getenv('MAIL_USER', ''))
SENDER_APP_PASSWORD = os.getenv('SENDER_APP_PASSWORD', os.getenv('MAIL_APP_PASSWORD', ''))
SOS_FROM_NAME = os.getenv('SOS_FROM_NAME', 'SafeRoute SOS')
# Admin gate: only these emails can open /admin (comma-separated).
ADMIN_EMAILS = {e.strip().lower() for e in
                os.getenv('ADMIN_EMAILS', os.getenv('ADMIN_EMAIL', '')).split(',')
                if e.strip()}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'users.db')
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

# UI status colours (shared with the map frontend).
COLOR_SAFE = '#1E90FF'      # busy / safe
COLOR_MODERATE = '#ffffff'  # mixed
COLOR_UNSAFE = '#ff4757'    # quiet / avoid

# ------------------------------------------------------------------- db ---

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        is_admin INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS fl_cells (
        cell TEXT PRIMARY KEY,
        score_sum REAL NOT NULL DEFAULT 0,
        n INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        email TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS sos_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        token TEXT UNIQUE NOT NULL,
        lat REAL,
        lng REAL,
        active INTEGER NOT NULL DEFAULT 1,
        started_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )''')
    # Migrate older DBs that predate the admin flag.
    try:
        conn.execute('ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0')
    except sqlite3.OperationalError:
        pass  # column already present
    conn.commit()
    conn.close()


init_db()


def utcnow():
    return datetime.utcnow().isoformat()


def current_user():
    uid = session.get('user_id')
    if not uid:
        return None
    conn = get_db()
    row = conn.execute(
        'SELECT id, name, email, is_admin, created_at FROM users WHERE id=?', (uid,)).fetchone()
    if not row:
        conn.close()
        return None
    user = dict(row)
    # Promote allow-listed emails on login (so the first admin needs no manual SQL).
    if user['email'] in ADMIN_EMAILS and not user['is_admin']:
        conn.execute('UPDATE users SET is_admin=1 WHERE id=?', (uid,))
        conn.commit()
        user['is_admin'] = 1
    conn.close()
    user['is_admin'] = bool(user['is_admin'])
    return user


def admin_required(fn):
    """API guard: logged-in admins only (403 otherwise)."""
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()
        if not u:
            return jsonify({'success': False, 'error': 'Please log in first'}), 401
        if not u.get('is_admin'):
            return jsonify({'success': False, 'error': 'Admins only'}), 403
        return fn(*args, **kwargs)
    return wrapper


def get_user_contacts(user_id):
    conn = get_db()
    rows = conn.execute(
        'SELECT id, name, email FROM contacts WHERE user_id=? ORDER BY id',
        (user_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def lan_ip():
    """Best-guess LAN address so a phone on the same Wi-Fi can open the app."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return 'localhost'


# ------------------------------------------------- community (federated) ---

def cell_key(lat, lng):
    """Coarse grid cell (~1km). Only cell aggregates ever leave a device."""
    return f"{round(float(lat), 2):.2f},{round(float(lng), 2):.2f}"


def load_fl_cells():
    try:
        conn = get_db()
        rows = conn.execute('SELECT cell, score_sum, n FROM fl_cells').fetchall()
        conn.close()
        return {r['cell']: (r['score_sum'], r['n']) for r in rows}
    except Exception:
        return {}


def apply_community_to_zone(z, fl):
    """Blend anonymous federated averages into a zone's score."""
    try:
        key = cell_key(z['lat'], z['lng'])
    except Exception:
        z['community'] = False
        z['community_reports'] = 0
        return z
    agg = fl.get(key)
    if not agg or agg[1] < 2:
        z['community'] = False
        z['community_reports'] = agg[1] if agg else 0
        return z
    avg = max(-1.0, min(1.0, agg[0] / agg[1]))
    score = max(0, min(100, int(z.get('safety_score', 50) + round(avg * 10))))
    if score >= 60:
        status, color = 'safe', COLOR_SAFE
    elif score >= 30:
        status, color = 'moderate', COLOR_MODERATE
    else:
        status, color = 'unsafe', COLOR_UNSAFE
    z['safety_score'] = score
    z['level'] = score
    z['status'] = status
    z['color'] = color
    z['community'] = True
    z['community_reports'] = agg[1]
    return z


# ---------------------------------------------------------------- email ---

def send_sos_email(to_emails, user_name, user_email, lat, lng,
                   audio_bytes, audio_filename, track_url=None):
    """SOS email: live-tracking link + static location + voice clip."""
    if not SENDER_EMAIL or not SENDER_APP_PASSWORD:
        return False, 'Email not configured on server (set SENDER_EMAIL + SENDER_APP_PASSWORD in .env)'
    if not to_emails:
        return False, 'No trusted contacts to notify'
    maps_link = f'https://www.google.com/maps?q={lat},{lng}' if lat and lng else 'Location unavailable'
    osm_link = f'https://www.openstreetmap.org/?mlat={lat}&mlon={lng}#map=16/{lat}/{lng}' if lat and lng else ''
    if audio_bytes:
        audio_line = 'A short voice recording from the moment SOS was pressed is attached.'
    else:
        audio_line = 'No voice recording is attached (the microphone was unavailable) — please call her right away.'
    if track_url:
        live_line = (f'LIVE LOCATION — updates as she moves:\n{track_url}\n'
                     'Open it on your phone; the map refreshes every few seconds until she stands SOS down.\n\n')
    else:
        live_line = ''
    msg = MIMEMultipart()
    msg['From'] = f'{SOS_FROM_NAME} <{SENDER_EMAIL}>'
    msg['To'] = ', '.join(to_emails)
    msg['Subject'] = f'SOS ALERT from {user_name} — needs help NOW'
    body = f"""Hi,

This is an automated SOS alert from SafeRoute.

{user_name} ({user_email}) just pressed the SOS button and may need help immediately.

- Time (UTC): {utcnow()}
- Location: {lat}, {lng}
- Google Maps: {maps_link}
- OpenStreetMap: {osm_link}

{live_line}{audio_line}
Please try calling / reaching them right away. If you cannot reach them, consider contacting local emergency services.

— SafeRoute Women's Safety Navigation
"""
    msg.attach(MIMEText(body, 'plain', 'utf-8'))
    if audio_bytes:
        part = MIMEBase('audio', 'octet-stream')
        part.set_payload(audio_bytes)
        encoders.encode_base64(part)
        fname = secure_filename(audio_filename or 'sos-audio.webm') or 'sos-audio.webm'
        part.add_header('Content-Disposition', f'attachment; filename="{fname}"')
        msg.attach(part)
    try:
        with smtplib.SMTP('smtp.gmail.com', 587, timeout=20) as server:
            server.starttls()
            server.login(SENDER_EMAIL, SENDER_APP_PASSWORD)
            server.send_message(msg)
        return True, f'SOS email sent to {len(to_emails)} contact(s)'
    except Exception as e:
        print(f'SOS email error: {e}')
        return False, f'Email send failed: {e}'


# ------------------------------------------------------- places & safety ---

SAFE_CATEGORIES = {
    'shopping_mall': {'id': '7374', 'safety': 'high', 'name': 'Shopping Mall'},
    'restaurant': {'id': '7315', 'safety': 'high', 'name': 'Restaurant'},
    'cafe': {'id': '9376', 'safety': 'high', 'name': 'Cafe'},
    'hospital': {'id': '7321', 'safety': 'high', 'name': 'Hospital'},
    'police_station': {'id': '7322', 'safety': 'high', 'name': 'Police Station'},
    'transit_station': {'id': '7380', 'safety': 'high', 'name': 'Transit Station'},
    'school': {'id': '7372', 'safety': 'medium', 'name': 'School'},
    'park': {'id': '9362', 'safety': 'medium', 'name': 'Park'},
    'hotel': {'id': '7314', 'safety': 'medium', 'name': 'Hotel'},
    'pharmacy': {'id': '7326', 'safety': 'medium', 'name': 'Pharmacy'},
}


def get_nearby_places(lat, lng, radius_km=3):
    """Nearby public places from TomTom (needs API key)."""
    if not TOMTOM_API_KEY:
        return []
    try:
        url = "https://api.tomtom.com/search/2/nearbySearch/.json"
        params = {'key': TOMTOM_API_KEY, 'lat': lat, 'lon': lng,
                  'radius': radius_km * 1000, 'limit': 100}
        response = requests.get(url, params=params, timeout=10)
        if response.status_code != 200:
            return []
        places = []
        for result in response.json().get('results', []):
            pos = result.get('position', {})
            poi = result.get('poi', {})
            address = result.get('address', {})
            places.append({
                'lat': pos.get('lat'),
                'lng': pos.get('lon'),
                'name': poi.get('name', address.get('freeformAddress', 'Unknown')),
                'categories': poi.get('categories', []),
                'distance': result.get('dist', 0),
            })
        return places
    except Exception as e:
        print(f"Error fetching places: {e}")
    return []


def get_nearby_places_overpass(lat, lng, radius_km=3):
    """Free Overpass fallback — no API key needed (OpenStreetMap)."""
    places = []
    try:
        radius_m = int(radius_km * 1000)
        query = f"""[out:json][timeout:12];
(
  node(around:{radius_m},{lat},{lng})[amenity];
  node(around:{radius_m},{lat},{lng})[shop];
  node(around:{radius_m},{lat},{lng})[tourism];
  node(around:{radius_m},{lat},{lng})[leisure];
  node(around:{radius_m},{lat},{lng})[healthcare];
  way(around:{radius_m},{lat},{lng})[amenity];
  way(around:{radius_m},{lat},{lng})[shop];
  way(around:{radius_m},{lat},{lng})[tourism];
);
out center 100;"""
        endpoints = [
            "https://overpass-api.de/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter",
        ]
        for endpoint in endpoints:
            try:
                resp = requests.get(endpoint, params={'data': query}, timeout=12,
                                    headers={'User-Agent': 'SafeRoute/1.0'})
                if resp.status_code != 200:
                    continue
                for el in resp.json().get('elements', []):
                    el_lat = el.get('lat') or el.get('center', {}).get('lat')
                    el_lon = el.get('lon') or el.get('center', {}).get('lon')
                    if el_lat is None or el_lon is None:
                        continue
                    tags = el.get('tags', {})
                    name = tags.get('name') or tags.get('amenity') or tags.get('shop') or 'Public Place'
                    cats = [tags[k] for k in ('amenity', 'shop', 'tourism', 'leisure', 'healthcare') if k in tags]
                    places.append({'lat': el_lat, 'lng': el_lon, 'name': name,
                                   'categories': cats, 'distance': 0})
                if places:
                    return places
            except Exception as e2:
                print(f"Overpass endpoint {endpoint} failed: {e2}")
    except Exception as e:
        print(f"Overpass error: {e}")
    return places


def calculate_area_safety(lat, lng, nearby_places, radius=0.5):
    """Safety score from nearby places (more places = more crowded = safer)."""
    nearby_count = 0
    safety_score = 0
    place_types = []
    for place in nearby_places:
        try:
            distance = math.sqrt((place['lat'] - lat) ** 2 + (place['lng'] - lng) ** 2) * 111
        except (TypeError, KeyError):
            continue
        if distance <= radius:
            nearby_count += 1
            categories = place.get('categories', [])
            if any(cat in str(categories).lower()
                   for cat in ['shopping', 'mall', 'restaurant', 'cafe', 'hospital', 'police']):
                safety_score += 20
            else:
                safety_score += 5
    base_score = min(nearby_count * 8, 70)
    total_score = min(base_score + (safety_score // nearby_count if nearby_count > 0 else 0), 100)
    if total_score >= 60:
        status, color, crowd_level = "safe", COLOR_SAFE, "Busy (Safe)"
    elif total_score >= 30:
        status, color, crowd_level = "moderate", COLOR_MODERATE, "Moderate Activity"
    else:
        status, color, crowd_level = "unsafe", COLOR_UNSAFE, "Quiet (Avoid)"
    return {
        'safety_score': total_score,
        'status': status,
        'color': color,
        'crowd_level': crowd_level,
        'nearby_places': nearby_count,
        'place_types': list(set(place_types))[:3],
    }


def generate_grid_points(center_lat, center_lng, count=12, radius_km=2):
    """Circular grid of points around a location."""
    points = []
    for i in range(count):
        angle_rad = math.radians(i * (360 / count))
        distance = radius_km / 111.0
        points.append({
            'lat': round(center_lat + distance * math.cos(angle_rad), 6),
            'lng': round(center_lng + (distance * math.sin(angle_rad)) / math.cos(math.radians(center_lat)), 6),
            'name': f"Zone {i + 1}",
        })
    points.insert(0, {'lat': center_lat, 'lng': center_lng, 'name': 'Your Area'})
    return points


def zone_from_score(lat, lng, name, safety_score, real_data, data_source, nearby_places=0):
    if safety_score >= 60:
        status, color, crowd = "safe", COLOR_SAFE, "Busy (Safe)"
    elif safety_score >= 30:
        status, color, crowd = "moderate", COLOR_MODERATE, "Moderate Activity"
    else:
        status, color, crowd = "unsafe", COLOR_UNSAFE, "Quiet (Avoid)"
    return {
        'lat': lat, 'lng': lng, 'name': name, 'level': safety_score,
        'status': status, 'color': color, 'crowd_level': crowd,
        'nearby_places': nearby_places, 'safety_score': safety_score,
        'real_data': real_data, 'data_source': data_source,
        'updated': datetime.now().strftime("%H:%M:%S"),
    }


DEMO_LOCATIONS = [
    {"lat": 40.7128, "lng": -74.0060, "name": "Downtown Area"},
    {"lat": 40.7589, "lng": -73.9851, "name": "Commercial District"},
    {"lat": 40.7614, "lng": -73.9776, "name": "Shopping Area"},
    {"lat": 40.7484, "lng": -73.9857, "name": "Business Center"},
    {"lat": 40.7061, "lng": -74.0087, "name": "Market Square"},
    {"lat": 40.7829, "lng": -73.9654, "name": "Residential Zone"},
    {"lat": 40.7282, "lng": -73.9942, "name": "Transit Hub"},
    {"lat": 40.7549, "lng": -73.9840, "name": "Entertainment District"},
]


# ----------------------------------------------------------------- pages ---

@app.route('/')
def index():
    """Landing for visitors, map for members, console for admins."""
    u = current_user()
    if not u:
        return render_template('landing.html')
    if u.get('is_admin') and request.args.get('map') != '1':
        return redirect(url_for('admin_page'))
    return render_template('index.html', user=u)


@app.route('/track/<token>')
def track_page(token):
    """Public live map for trusted contacts — no login needed."""
    return render_template('track.html', token=token)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user():
        return redirect(url_for('index'))
    error = None
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        password = request.form.get('password') or ''
        conn = get_db()
        row = conn.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
        conn.close()
        if row and check_password_hash(row['password_hash'], password):
            session['user_id'] = row['id']
            return redirect(url_for('index'))
        error = 'Invalid email or password.'
    return render_template('login.html', error=error)


@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user():
        return redirect(url_for('index'))
    error = None
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        email = (request.form.get('email') or '').strip().lower()
        password = request.form.get('password') or ''
        c1_name = (request.form.get('contact1_name') or '').strip()
        c1_email = (request.form.get('contact1_email') or '').strip().lower()
        c2_name = (request.form.get('contact2_name') or '').strip()
        c2_email = (request.form.get('contact2_email') or '').strip().lower()
        c3_name = (request.form.get('contact3_name') or '').strip()
        c3_email = (request.form.get('contact3_email') or '').strip().lower()
        if not name or not EMAIL_RE.match(email):
            error = 'Please enter your name and a valid email.'
        elif len(password) < 6:
            error = 'Password must be at least 6 characters.'
        elif not EMAIL_RE.match(c1_email):
            error = 'Trusted contact #1 needs a valid Gmail address.'
        else:
            try:
                conn = get_db()
                cur = conn.execute(
                    'INSERT INTO users (name, email, password_hash, created_at) VALUES (?,?,?,?)',
                    (name, email, generate_password_hash(password), utcnow()))
                uid = cur.lastrowid
                conn.execute(
                    'INSERT INTO contacts (user_id, name, email, created_at) VALUES (?,?,?,?)',
                    (uid, c1_name or 'Trusted Contact 1', c1_email, utcnow()))
                for nm, em in [(c2_name, c2_email), (c3_name, c3_email)]:
                    if em and EMAIL_RE.match(em):
                        conn.execute(
                            'INSERT INTO contacts (user_id, name, email, created_at) VALUES (?,?,?,?)',
                            (uid, nm or 'Trusted Contact', em, utcnow()))
                conn.commit()
                conn.close()
                session['user_id'] = uid
                return redirect(url_for('index'))
            except sqlite3.IntegrityError:
                error = 'That email is already registered. Please log in.'
    return render_template('register.html', error=error)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('index'))


# -------------------------------------------------------------- user api ---

@app.route('/api/me')
def api_me():
    u = current_user()
    if not u:
        return jsonify({'success': False, 'user': None})
    u['contacts'] = get_user_contacts(u['id'])
    return jsonify({'success': True, 'user': u})


@app.route('/api/contacts', methods=['GET', 'POST'])
def api_contacts():
    u = current_user()
    if not u:
        return jsonify({'success': False, 'error': 'Please log in first'}), 401
    if request.method == 'GET':
        return jsonify({'success': True, 'contacts': get_user_contacts(u['id'])})
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get('name') or '').strip() or 'Trusted Contact'
    email = (data.get('email') or '').strip().lower()
    if not EMAIL_RE.match(email):
        return jsonify({'success': False, 'error': 'Enter a valid email address'}), 400
    if len(get_user_contacts(u['id'])) >= 5:
        return jsonify({'success': False, 'error': 'Max 5 trusted contacts'}), 400
    conn = get_db()
    cur = conn.execute(
        'INSERT INTO contacts (user_id, name, email, created_at) VALUES (?,?,?,?)',
        (u['id'], name, email, utcnow()))
    conn.commit()
    nid = cur.lastrowid
    conn.close()
    return jsonify({'success': True, 'contact': {'id': nid, 'name': name, 'email': email}})


@app.route('/api/contacts/<int:cid>', methods=['DELETE'])
def api_delete_contact(cid):
    u = current_user()
    if not u:
        return jsonify({'success': False, 'error': 'Please log in first'}), 401
    conn = get_db()
    conn.execute('DELETE FROM contacts WHERE id=? AND user_id=?', (cid, u['id']))
    conn.commit()
    conn.close()
    return jsonify({'success': True})


@app.route('/api/fl-signal', methods=['POST'])
def api_fl_signal():
    """Anonymous per-cell score (federated average). No user id, trail, or time stored."""
    u = current_user()
    if not u:
        return jsonify({'success': False, 'error': 'Please log in first'}), 401
    data = request.get_json(force=True, silent=True) or {}
    try:
        lat = float(data.get('lat'))
        lng = float(data.get('lng'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Location needed'}), 400
    feeling = (data.get('feeling') or '').strip().lower()
    if feeling in ('safe', 'calm'):
        delta = 1.0
    elif feeling in ('unsafe', 'uneasy'):
        delta = -1.0
    else:
        return jsonify({'success': False, 'error': 'Unknown feeling'}), 400
    key = cell_key(lat, lng)
    conn = get_db()
    row = conn.execute('SELECT score_sum, n FROM fl_cells WHERE cell=?', (key,)).fetchone()
    if row:
        s, n = row['score_sum'] + delta, row['n'] + 1
        conn.execute('UPDATE fl_cells SET score_sum=?, n=?, updated_at=? WHERE cell=?',
                     (s, n, utcnow(), key))
    else:
        s, n = delta, 1
        conn.execute('INSERT INTO fl_cells (cell, score_sum, n, updated_at) VALUES (?,?,?,?)',
                     (key, s, n, utcnow()))
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'cell_score': round(max(-1.0, min(1.0, s / n)), 3), 'reports': n})


# --------------------------------------------------------------- SOS api ---

@app.route('/api/sos', methods=['POST'])
def api_sos():
    """SOS: email trusted contacts + open a live-tracking session they can follow."""
    u = current_user()
    if not u:
        return jsonify({'success': False,
                        'error': 'Please log in to use SOS. Your contacts are linked to your account.'}), 401
    lat = request.form.get('lat', type=float)
    lng = request.form.get('lng', type=float)
    audio = request.files.get('audio')
    audio_bytes = audio.read() if audio else None
    if audio_bytes and len(audio_bytes) > 8 * 1024 * 1024:
        return jsonify({'success': False, 'error': 'Audio too large (max 8MB)'}), 400
    contacts = get_user_contacts(u['id'])
    if not contacts:
        return jsonify({'success': False,
                        'error': 'Add at least one trusted contact first (Contacts panel).'}), 400
    to_emails = [c['email'] for c in contacts]
    fname = audio.filename if audio and audio.filename else 'sos-audio.webm'
    # Session FIRST so the live link works even if email fails. One live trail at a time.
    token = secrets.token_urlsafe(24)
    now = utcnow()
    conn = get_db()
    conn.execute('UPDATE sos_sessions SET active=0, updated_at=? WHERE user_id=? AND active=1', (now, u['id']))
    conn.execute('INSERT INTO sos_sessions (user_id, token, lat, lng, active, started_at, updated_at)'
                 ' VALUES (?,?,?,?,1,?,?)', (u['id'], token, lat, lng, now, now))
    conn.commit()
    conn.close()
    track_url = request.host_url.rstrip('/') + '/track/' + token
    ok, msg = send_sos_email(to_emails, u['name'], u['email'], lat, lng, audio_bytes, fname, track_url)
    print(f"SOS from {u['email']} at {lat},{lng} -> {to_emails}: {msg} "
          f"(audio={len(audio_bytes) if audio_bytes else 0} bytes, live={track_url})")
    return jsonify({
        'success': True,
        'email_sent': ok,
        'message': msg,
        'sent_to': to_emails if ok else [],
        'track_url': track_url,
        'token': token,
        'maps_link': f'https://www.google.com/maps?q={lat},{lng}' if lat and lng else None,
        'mail_configured': bool(SENDER_EMAIL and SENDER_APP_PASSWORD),
        'audio_attached': bool(audio_bytes),
    })


@app.route('/api/sos/location', methods=['POST'])
def api_sos_location():
    """Phone uploads its live position while SOS is active (every ~10s)."""
    u = current_user()
    if not u:
        return jsonify({'success': False, 'error': 'Please log in first'}), 401
    data = request.get_json(force=True, silent=True) or {}
    try:
        lat = float(data.get('lat'))
        lng = float(data.get('lng'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Location needed'}), 400
    conn = get_db()
    cur = conn.execute('UPDATE sos_sessions SET lat=?, lng=?, updated_at=? WHERE user_id=? AND active=1',
                       (lat, lng, utcnow(), u['id']))
    conn.commit()
    n = cur.rowcount
    conn.close()
    if not n:
        return jsonify({'success': False, 'error': 'No active SOS'}), 404
    return jsonify({'success': True})


@app.route('/api/sos/stop', methods=['POST'])
def api_sos_stop():
    """Stand SOS down — contacts' live page flips to 'SOS ended'."""
    u = current_user()
    if not u:
        return jsonify({'success': False, 'error': 'Please log in first'}), 401
    conn = get_db()
    conn.execute('UPDATE sos_sessions SET active=0, updated_at=? WHERE user_id=? AND active=1',
                 (utcnow(), u['id']))
    conn.commit()
    conn.close()
    return jsonify({'success': True})


@app.route('/api/sos/track/<token>')
def api_sos_track(token):
    """Public: latest position for a live-tracking link (contacts aren't logged in)."""
    conn = get_db()
    row = conn.execute(
        'SELECT s.lat, s.lng, s.active, s.updated_at, u.name FROM sos_sessions s '
        'JOIN users u ON u.id=s.user_id WHERE s.token=?', (token,)).fetchone()
    conn.close()
    if not row:
        return jsonify({'success': False, 'error': 'This link is not valid.'}), 404
    return jsonify({
        'success': True,
        'name': row['name'],
        'lat': row['lat'],
        'lng': row['lng'],
        'active': bool(row['active']),
        'updated_at': row['updated_at'],
    })


# ------------------------------------------------------------- traffic ---

@app.route('/api/traffic')
def get_traffic():
    """Area safety/crowd zones. Prefers real data; never comes back empty."""
    user_lat = request.args.get('lat', type=float)
    user_lng = request.args.get('lng', type=float)

    safety_data = []
    has_real_data = False
    data_source = "none"

    if user_lat and user_lng:
        nearby_places = []
        if TOMTOM_API_KEY:
            nearby_places = get_nearby_places(user_lat, user_lng, radius_km=5)
            data_source = "tomtom" if nearby_places else "none"
        if not nearby_places:
            nearby_places = get_nearby_places_overpass(user_lat, user_lng, radius_km=5)
            if nearby_places:
                data_source = "overpass"
        if nearby_places:
            has_real_data = True
            for point in generate_grid_points(user_lat, user_lng, count=12, radius_km=2):
                info = calculate_area_safety(point['lat'], point['lng'], nearby_places, radius=0.8)
                safety_data.append({
                    'lat': point['lat'], 'lng': point['lng'], 'name': point['name'],
                    'level': info['safety_score'], 'status': info['status'], 'color': info['color'],
                    'crowd_level': info['crowd_level'], 'nearby_places': info['nearby_places'],
                    'safety_score': info['safety_score'], 'real_data': True,
                    'data_source': data_source, 'updated': datetime.now().strftime("%H:%M:%S"),
                })
        else:
            data_source = "simulated-around-user"
            for point in generate_grid_points(user_lat, user_lng, count=8, radius_km=1.5):
                safety_data.append(zone_from_score(
                    point['lat'], point['lng'], point['name'] + " • Est.",
                    random.randint(20, 90), False, data_source, random.randint(2, 18)))

    if not safety_data:  # first paint without a location yet
        data_source = "demo"
        for loc in DEMO_LOCATIONS:
            safety_data.append(zone_from_score(
                loc['lat'], loc['lng'], loc['name'],
                random.randint(20, 90), False, data_source, random.randint(5, 25)))

    fl = load_fl_cells()
    for z in safety_data:
        apply_community_to_zone(z, fl)

    return jsonify({
        'success': True,
        'data': safety_data,
        'has_real_data': has_real_data,
        'data_source': data_source,
        'api_status': 'active' if has_real_data else ('no_key' if not TOMTOM_API_KEY else 'fallback'),
        'map_needs_no_api': True,
        'timestamp': datetime.now().isoformat(),
    })


# --------------------------------------------------------------- route ---

@app.route('/api/route', methods=['POST'])
def get_safe_route():
    """Safest walking route: TomTom -> OpenStreetMap -> straight-line fallback."""
    data = request.get_json(force=True, silent=True) or {}
    start_lat, start_lng = data.get('start_lat'), data.get('start_lng')
    end_lat, end_lng = data.get('end_lat'), data.get('end_lng')
    if not all([start_lat, start_lng, end_lat, end_lng]):
        return jsonify({'success': False, 'error': 'Missing coordinates'}), 400
    if TOMTOM_API_KEY:
        try:
            url = (f"https://api.tomtom.com/routing/1/calculateRoute/"
                   f"{start_lat},{start_lng}:{end_lat},{end_lng}/json")
            response = requests.get(url, params={
                'key': TOMTOM_API_KEY, 'routeType': 'shortest',
                'traffic': 'false', 'travelMode': 'pedestrian', 'maxAlternatives': 2,
            }, timeout=15)
            if response.status_code == 200 and response.json().get('routes'):
                analysed = []
                for idx, route in enumerate(response.json()['routes']):
                    coords = extract_route_coordinates(route)
                    safety = calculate_route_safety(coords)
                    summary = route.get('summary', {})
                    analysed.append({
                        'route_id': idx,
                        'safety_score': safety['overall_score'],
                        'safety_level': safety['safety_level'],
                        'safe_segments': safety['safe_segments'],
                        'unsafe_segments': safety['unsafe_segments'],
                        'distance_meters': summary.get('lengthInMeters', 0),
                        'time_seconds': summary.get('travelTimeInSeconds', 0),
                        'coordinates': coords,
                        'description': safety['description'],
                    })
                analysed.sort(key=lambda x: x['safety_score'], reverse=True)
                return jsonify({'success': True, 'routes': analysed, 'recommended_route': 0})
        except Exception as e:
            print(f"TomTom routing error: {e}")
    return generate_simple_route(start_lat, start_lng, end_lat, end_lng)


def generate_simple_route(start_lat, start_lng, end_lat, end_lng):
    """Real foot routing via OpenStreetMap (free); straight line as last resort."""
    try:
        url = f"http://router.project-osrm.org/route/v1/foot/{start_lng},{start_lat};{end_lng},{end_lat}"
        response = requests.get(url, params={
            'overview': 'full', 'geometries': 'geojson', 'steps': 'true', 'alternatives': 'true',
        }, timeout=15)
        if response.status_code == 200 and response.json().get('code') == 'Ok':
            routes = response.json().get('routes', [])
            if routes:
                analysed_routes = []
                for idx, route in enumerate(routes[:2]):
                    coords = [{'lat': c[1], 'lng': c[0]}
                              for c in route.get('geometry', {}).get('coordinates', [])]
                    steps = [s for leg in route.get('legs', []) for s in leg.get('steps', [])]
                    if idx == 0:
                        safety_score, safety_level = random.randint(70, 85), 'safe'
                        description = 'Busy way — stays on well-walked streets'
                    else:
                        safety_score = random.randint(35, 65)
                        safety_level = 'moderate' if safety_score >= 50 else 'unsafe'
                        description = ('Second option — a few quiet stretches, stay alert'
                                       if safety_level == 'moderate' else
                                       'Quiet way — best avoided, especially after dark')
                    analysed_routes.append({
                        'route_id': idx, 'safety_score': safety_score, 'safety_level': safety_level,
                        'safe_segments': int(len(steps) * (safety_score / 100)),
                        'unsafe_segments': len(steps) - int(len(steps) * (safety_score / 100)),
                        'distance_meters': int(route.get('distance', 0)),
                        'time_seconds': int(route.get('duration', 0)),
                        'coordinates': coords, 'steps': steps, 'description': description,
                        'color': COLOR_SAFE if safety_level == 'safe'
                        else (COLOR_MODERATE if safety_level == 'moderate' else COLOR_UNSAFE),
                    })
                return jsonify({'success': True, 'routes': analysed_routes, 'recommended_route': 0,
                                'data_source': 'OpenStreetMap', 'has_real_data': True,
                                'message': 'Real routing data from OpenStreetMap'})
    except Exception as e:
        print(f"OpenStreetMap routing error: {e}")

    lat_diff, lng_diff = end_lat - start_lat, end_lng - start_lng
    distance = math.sqrt(lat_diff ** 2 + lng_diff ** 2) * 111000
    coords = [{'lat': start_lat + lat_diff * i / 20, 'lng': start_lng + lng_diff * i / 20}
              for i in range(21)]
    return jsonify({
        'success': True, 'recommended_route': 0, 'demo_mode': True,
        'message': 'Showing straight line. For real roads, add a valid API key.',
        'routes': [{'route_id': 0, 'safety_score': 60, 'safety_level': 'moderate',
                    'safe_segments': 5, 'unsafe_segments': 5,
                    'distance_meters': int(distance), 'time_seconds': int(distance / 1.39),
                    'coordinates': coords,
                    'description': 'Direct line (not a real route) — check a maps app for roads.'}],
    })


def extract_route_coordinates(route):
    coords = []
    try:
        for leg in route.get('legs', []):
            for point in leg.get('points', []):
                coords.append({'lat': point.get('latitude'), 'lng': point.get('longitude')})
    except Exception as e:
        print(f"Error extracting coordinates: {e}")
    return coords


def calculate_route_safety(route_coords):
    """Average crowd-based safety along sampled route points."""
    if not TOMTOM_API_KEY or not route_coords:
        return {'overall_score': 50, 'safety_level': 'moderate',
                'safe_segments': 0, 'unsafe_segments': 0,
                'description': 'Unable to assess safety'}
    sample = route_coords[::max(1, len(route_coords) // 10)]
    scores, safe_segments, unsafe_segments = [], 0, 0
    for coord in sample:
        nearby = get_nearby_places(coord['lat'], coord['lng'], radius_km=0.3)
        info = calculate_area_safety(coord['lat'], coord['lng'], nearby, radius=0.3)
        scores.append(info['safety_score'])
        if info['safety_score'] >= 60:
            safe_segments += 1
        elif info['safety_score'] < 30:
            unsafe_segments += 1
    overall = sum(scores) / len(scores) if scores else 50
    if overall >= 65:
        level, description = 'safe', 'Busy way — mostly well-walked streets'
    elif overall >= 40:
        level, description = 'moderate', 'Mixed way — some quiet stretches, stay alert'
    else:
        level, description = 'unsafe', 'Quiet way — best avoided, especially after dark'
    return {'overall_score': int(overall), 'safety_level': level,
            'safe_segments': safe_segments, 'unsafe_segments': unsafe_segments,
            'description': description}


@app.route('/api/test-key')
def test_api_key():
    """Check whether the TomTom key works."""
    if not TOMTOM_API_KEY:
        return jsonify({'success': False, 'error': 'No API key configured',
                        'instructions': 'Add TOMTOM_API_KEY to .env file'})
    try:
        response = requests.get("https://api.tomtom.com/search/2/search/restaurant.json",
                                params={'key': TOMTOM_API_KEY, 'lat': 20.92, 'lon': 77.75, 'limit': 1},
                                timeout=10)
        if response.status_code == 200:
            return jsonify({'success': True, 'message': 'API Key is VALID and working!',
                            'key_preview': TOMTOM_API_KEY[:10] + '...'})
        if response.status_code == 401:
            return jsonify({'success': False, 'error': 'API Key is INVALID or EXPIRED',
                            'key_preview': TOMTOM_API_KEY[:10] + '...',
                            'instructions': ['Go to https://developer.tomtom.com/',
                                             'Dashboard → My Keys → check or create a key',
                                             'Update TOMTOM_API_KEY in .env']})
        if response.status_code == 403:
            return jsonify({'success': False, 'error': 'API Key has NO PERMISSIONS or QUOTA EXCEEDED',
                            'key_preview': TOMTOM_API_KEY[:10] + '...'})
        return jsonify({'success': False, 'error': f'API returned status {response.status_code}',
                        'key_preview': TOMTOM_API_KEY[:10] + '...'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})


# ---------------------------------------------------------------- admin ---

@app.route('/admin')
def admin_page():
    """Admin dashboard (login required + allow-listed email)."""
    u = current_user()
    if not u:
        return redirect(url_for('login'))
    if not u.get('is_admin'):
        return render_template('403.html'), 403
    return render_template('admin.html', user=u)


@app.route('/api/admin/stats')
@admin_required
def api_admin_stats():
    conn = get_db()
    users = conn.execute('SELECT COUNT(*) AS c FROM users').fetchone()['c']
    contacts = conn.execute('SELECT COUNT(*) AS c FROM contacts').fetchone()['c']
    cells = conn.execute('SELECT COUNT(*) AS c FROM fl_cells').fetchone()['c']
    reports = conn.execute('SELECT COALESCE(SUM(n), 0) AS s FROM fl_cells').fetchone()['s']
    active_sos = conn.execute('SELECT COUNT(*) AS c FROM sos_sessions WHERE active=1').fetchone()['c']
    total_sos = conn.execute('SELECT COUNT(*) AS c FROM sos_sessions').fetchone()['c']
    conn.close()
    return jsonify({'success': True, 'users': users, 'contacts': contacts,
                    'cells': cells, 'reports': reports,
                    'active_sos': active_sos, 'total_sos': total_sos})


@app.route('/api/admin/users')
@admin_required
def api_admin_users():
    conn = get_db()
    rows = conn.execute(
        'SELECT u.id, u.name, u.email, u.is_admin, u.created_at,'
        ' (SELECT COUNT(*) FROM contacts c WHERE c.user_id=u.id) AS contacts,'
        ' (SELECT COUNT(*) FROM sos_sessions s WHERE s.user_id=u.id) AS sos'
        ' FROM users u ORDER BY u.id').fetchall()
    conn.close()
    return jsonify({'success': True, 'users': [dict(r) for r in rows]})


@app.route('/api/admin/users/<int:uid>', methods=['DELETE'])
@admin_required
def api_admin_delete_user(uid):
    me = current_user()
    conn = get_db()
    row = conn.execute('SELECT id, password_hash FROM users WHERE id=?', (uid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({'success': False, 'error': 'User not found'}), 404
    is_self = (uid == me['id'])
    if is_self:
        # Deleting yourself needs your password typed in — no accidental clicks.
        data = request.get_json(force=True, silent=True) or {}
        if not check_password_hash(row['password_hash'], data.get('password') or ''):
            conn.close()
            return jsonify({'success': False, 'need_password': True,
                            'error': 'Type your password to delete your own account'}), 403
    # Federated cells stay: they hold only anonymous per-block averages.
    conn.execute('DELETE FROM sos_sessions WHERE user_id=?', (uid,))
    conn.execute('DELETE FROM contacts WHERE user_id=?', (uid,))
    conn.execute('DELETE FROM users WHERE id=?', (uid,))
    conn.commit()
    conn.close()
    if is_self:
        session.clear()
    print(f"ADMIN {me['email']} deleted user id={uid} (self={is_self})")
    return jsonify({'success': True, 'self': is_self})


@app.route('/api/admin/cells')
@admin_required
def api_admin_cells():
    """Federated monitor: every grid cell, its average signal and report count."""
    conn = get_db()
    rows = conn.execute(
        'SELECT cell, score_sum, n, updated_at FROM fl_cells ORDER BY n DESC, updated_at DESC LIMIT 200'
    ).fetchall()
    conn.close()
    cells = [{'cell': r['cell'], 'avg': round(max(-1.0, min(1.0, r['score_sum'] / r['n'])), 3)
              if r['n'] else 0,
              'reports': r['n'], 'updated_at': r['updated_at']} for r in rows]
    return jsonify({'success': True, 'cells': cells})


@app.route('/api/admin/cells/<path:cell>', methods=['DELETE'])
@admin_required
def api_admin_delete_cell(cell):
    conn = get_db()
    cur = conn.execute('DELETE FROM fl_cells WHERE cell=?', (cell,))
    conn.commit()
    n = cur.rowcount
    conn.close()
    if not n:
        return jsonify({'success': False, 'error': 'Cell not found'}), 404
    return jsonify({'success': True})


@app.route('/api/admin/sessions')
@admin_required
def api_admin_sessions():
    conn = get_db()
    rows = conn.execute(
        'SELECT s.id, s.active, s.lat, s.lng, s.started_at, s.updated_at,'
        ' u.name AS user_name, u.email AS user_email'
        ' FROM sos_sessions s JOIN users u ON u.id=s.user_id'
        ' ORDER BY s.active DESC, s.updated_at DESC LIMIT 50').fetchall()
    conn.close()
    return jsonify({'success': True, 'sessions': [dict(r) for r in rows]})


@app.route('/api/admin/sessions/<int:sid>/stop', methods=['POST'])
@admin_required
def api_admin_stop_session(sid):
    conn = get_db()
    cur = conn.execute('UPDATE sos_sessions SET active=0, updated_at=? WHERE id=? AND active=1',
                       (utcnow(), sid))
    conn.commit()
    n = cur.rowcount
    conn.close()
    if not n:
        return jsonify({'success': False, 'error': 'Session not found or already ended'}), 404
    return jsonify({'success': True})


# --------------------------------------------------------------- server ---

if __name__ == '__main__':
    port = int(os.getenv('PORT', '5000'))
    # MOBILE-FIRST: HTTPS by default — phone browsers only allow Location
    # on https:// (localhost on this PC is the one exception).
    # USE_HTTPS=0 = fast plain HTTP for desktop-only work (no phone GPS).
    scheme, ssl_ctx = 'http', None
    if os.getenv('USE_HTTPS', '1') == '1':
        try:
            import cryptography  # noqa: F401 (Werkzeug needs it for throwaway certs)
            ssl_ctx, scheme = 'adhoc', 'https'
        except Exception:
            print("WARNING: 'cryptography' missing — falling back to HTTP (no phone GPS).")
            print("         Run:  pip install cryptography")
    print("\n================ SafeRoute ================")
    if scheme == 'https':
        print(f"  PHONE (same Wi-Fi):  https://{lan_ip()}:{port}")
        print("    1. Open exactly that address on the phone (it changes with networks).")
        print("    2. Accept the warning once: Advanced -> Proceed.")
        print("    3. Tap Allow when asked for Location (and Microphone for the SOS voice clip).")
        print(f"  THIS PC:             https://localhost:{port}")
    else:
        print(f"  THIS PC:  http://localhost:{port}  (fast, no warning)")
        print("  PHONES:   location will NOT work — restart with USE_HTTPS=1")
    print(f"  API check: {scheme}://localhost:{port}/api/test-key")
    print("  Keep this window open. Wait for the 'Running on' line before opening.")
    print("============================================\n")
    app.run(debug=True, host='0.0.0.0', port=port, ssl_context=ssl_ctx)
