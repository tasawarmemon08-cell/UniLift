import os, sqlite3, hashlib, hmac, base64, secrets, json, re, logging
import time
from functools import lru_cache
from contextlib import contextmanager, asynccontextmanager
from datetime import datetime, date, timedelta, timezone
from html import escape
from typing import Optional
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import FastAPI, HTTPException, Depends, Header, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from emailer import send_email, is_configured, is_valid_email_address
from turso_db import TursoConnection

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(BASE, 'unilift.db')
DB = os.environ.get('UNILIFT_DB', DEFAULT_DB)
TURSO_DATABASE_URL = os.environ.get('TURSO_DATABASE_URL', '').strip()
TURSO_AUTH_TOKEN = os.environ.get('TURSO_AUTH_TOKEN', '').strip()
STUDENT_TIMETABLES = os.path.join(BASE, 'data', 'fast_student_timetables.json')
WEEKDAYS = frozenset(('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'))
PRODUCTION = os.environ.get('UNILIFT_ENV', 'development').strip().lower() == 'production'
SESSION_COOKIE = 'unilift_session'
OWNER_COOKIE = 'unilift_owner'
CSRF_COOKIE = 'unilift_csrf'
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
OWNER_SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_REQUEST_BODY_BYTES = 1024 * 1024
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        'CORS_ORIGINS',
        'http://127.0.0.1:8000,http://localhost:8000',
    ).split(',')
    if origin.strip()
]
security_log = logging.getLogger('unilift.security')
PASSWORD_HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1, hash_len=32, salt_len=16)
DUMMY_PASSWORD_HASH = PASSWORD_HASHER.hash(secrets.token_urlsafe(32))


class RequestBodySizeLimitMiddleware:
    def __init__(self, app, max_bytes):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] not in {'POST', 'PUT', 'PATCH', 'DELETE'}:
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get('headers', []))
        content_length = headers.get(b'content-length')
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    await self._too_large(send)
                    return
            except ValueError:
                await self._bad_request(send)
                return

        chunks = []
        size = 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            chunk = message.get('body', b'')
            size += len(chunk)
            if size > self.max_bytes:
                await self._too_large(send)
                return
            chunks.append(chunk)
            if not message.get('more_body', False):
                break

        body = b''.join(chunks)
        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _too_large(send):
        body = b'{"detail":"Request body too large."}'
        await send({'type': 'http.response.start', 'status': 413, 'headers': [
            (b'content-type', b'application/json'),
            (b'content-length', str(len(body)).encode()),
        ]})
        await send({'type': 'http.response.body', 'body': body})

    @staticmethod
    async def _bad_request(send):
        body = b'{"detail":"Invalid Content-Length header."}'
        await send({'type': 'http.response.start', 'status': 400, 'headers': [
            (b'content-type', b'application/json'),
            (b'content-length', str(len(body)).encode()),
        ]})
        await send({'type': 'http.response.body', 'body': body})

@asynccontextmanager
async def lifespan(application):
    student_timetables()
    if PRODUCTION:
        base_url = os.environ.get('APP_BASE_URL', '').strip()
        if (
            not email_action_secret()
            or not base_url.startswith('https://')
            or not ALLOWED_ORIGINS
            or any(not origin.startswith('https://') for origin in ALLOWED_ORIGINS)
        ):
            raise RuntimeError(
                'Production requires EMAIL_ACTION_SECRET, an HTTPS APP_BASE_URL, and HTTPS CORS_ORIGINS.'
            )
    if not is_configured():
        print('\n*** EMAIL IS OFF: run  python setup_email.py  and then restart the server. ***\n')
    if not email_action_secret() and not PRODUCTION:
        security_log.warning('EMAIL_ACTION_SECRET is missing or too short; email approval links are disabled.')
    yield


app = FastAPI(
    title='UniLift',
    version='3.0.3',
    description='Community ride-sharing network for university students and local commuters',
    lifespan=lifespan,
    docs_url=None if PRODUCTION else '/docs',
    redoc_url=None if PRODUCTION else '/redoc',
    openapi_url=None if PRODUCTION else '/openapi.json',
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'],
    allow_headers=['Authorization', 'Content-Type', 'X-CSRF-Token'],
)
app.add_middleware(RequestBodySizeLimitMiddleware, max_bytes=MAX_REQUEST_BODY_BYTES)
app.mount('/static', StaticFiles(directory=os.path.join(BASE, 'static')), name='static')


@app.middleware('http')
async def security_middleware(request: Request, call_next):
    has_cookie_auth = bool(request.cookies.get(SESSION_COOKIE) or request.cookies.get(OWNER_COOKIE))
    csrf_exempt_paths = {
        '/api/session/exchange',
        '/api/free-pass/enter',
        '/api/login',
        '/api/register',
        '/api/register/guest',
        '/api/register/quick',
        '/api/logout',
        '/api/password/forgot',
        '/api/password/reset',
        '/api/_sys/unlock',
        '/api/_sys/lock',
    }
    if (
        request.method in {'POST', 'PUT', 'PATCH', 'DELETE'}
        and has_cookie_auth
        and not request.headers.get('authorization', '').startswith('Bearer ')
        and not request.url.path.startswith('/email/request/')
        and request.url.path not in csrf_exempt_paths
    ):
        cookie_token = request.cookies.get(CSRF_COOKIE, '')
        header_token = request.headers.get('x-csrf-token', '')
        request_origin = (request.headers.get('origin') or '').strip().rstrip('/')
        req_proto = (request.headers.get('x-forwarded-proto') or request.url.scheme).split(',')[0].strip()
        req_host = (request.headers.get('x-forwarded-host') or request.headers.get('host') or '').split(',')[0].strip()
        same_origin = bool(
            request_origin
            and req_host
            and request_origin == f'{req_proto}://{req_host}'
        )
        if request_origin and request_origin not in ALLOWED_ORIGINS and not same_origin:
            return JSONResponse({'detail': 'CSRF validation failed.'}, status_code=403)
        if not cookie_token or not header_token or not secrets.compare_digest(cookie_token, header_token):
            return JSONResponse({'detail': 'CSRF validation failed.'}, status_code=403)

    if (
        request.url.path.startswith('/api/')
        and not request.url.path.startswith('/api/_sys/')
        and request.url.path not in {'/api/public/notice', '/api/logout', '/api/login'}
        and not request.cookies.get(OWNER_COOKIE)
    ):
        with db() as _mc:
            _maint = get_maintenance_mode(_mc)
        if _maint.get('enabled'):
            return JSONResponse({'detail': _maint['message'], 'maintenance': True}, status_code=503)

    response = await call_next(request)
    # Ensure active cookie sessions always have a matching CSRF cookie (e.g. after logging out
    # of a user/Free Pass session while keeping an active Owner session).
    has_set_csrf = any(
        k.lower() == b'set-cookie' and v.startswith(f'{CSRF_COOKIE}='.encode())
        for k, v in response.raw_headers
    )
    if (
        has_cookie_auth
        and not request.cookies.get(CSRF_COOKIE)
        and not has_set_csrf
        and request.url.path not in {'/api/logout', '/api/_sys/lock'}
    ):
        response.set_cookie(
            CSRF_COOKIE,
            secrets.token_urlsafe(32),
            max_age=SESSION_TTL_SECONDS,
            httponly=False,
            secure=PRODUCTION,
            samesite='lax',
            path='/',
        )
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=(self)')
    response.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'",
    )
    if PRODUCTION:
        response.headers.setdefault(
            'Strict-Transport-Security',
            'max-age=31536000; includeSubDomains',
        )
    if request.url.path.startswith('/api/'):
        response.headers.setdefault('Cache-Control', 'no-store')
    return response


class Connection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.outbox = []  # emails to send once the transaction is saved


@contextmanager
def db():
    if TURSO_DATABASE_URL and DB == DEFAULT_DB:
        c = TursoConnection(TURSO_DATABASE_URL, TURSO_AUTH_TOKEN)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
    else:
        c = sqlite3.connect(DB, timeout=30, check_same_thread=False, factory=Connection)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA busy_timeout=30000')
        c.execute('PRAGMA synchronous=NORMAL')
    try:
        yield c
        c.commit()
        for mail in c.outbox:
            send_email(*mail)
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def purge_user_records(c, uid: int, only_guest: bool = False):
    c.execute(
        'DELETE FROM connections WHERE owner_id=? OR student_id=? OR ride_id IN (SELECT id FROM rides WHERE owner_id=?) OR request_id IN (SELECT id FROM requests WHERE sender_id=? OR recipient_id=?)',
        (uid, uid, uid, uid, uid),
    )
    c.execute(
        'DELETE FROM requests WHERE sender_id=? OR recipient_id=? OR ride_id IN (SELECT id FROM rides WHERE owner_id=?)',
        (uid, uid, uid),
    )
    c.execute(
        'DELETE FROM permanent_partners WHERE user_one=? OR user_two=? OR request_id IN (SELECT id FROM permanent_partner_requests WHERE sender_id=? OR recipient_id=?)',
        (uid, uid, uid, uid),
    )
    c.execute('DELETE FROM permanent_partner_requests WHERE sender_id=? OR recipient_id=?', (uid, uid))
    c.execute('DELETE FROM rides WHERE owner_id=?', (uid,))
    c.execute('DELETE FROM passenger_requests WHERE requester_id=?', (uid,))
    c.execute('DELETE FROM notifications WHERE user_id=?', (uid,))
    c.execute('DELETE FROM timetable WHERE user_id=?', (uid,))
    c.execute('DELETE FROM password_reset_codes WHERE user_id=?', (uid,))
    c.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
    if only_guest:
        c.execute('DELETE FROM users WHERE id=? AND COALESCE(is_guest,0)=1', (uid,))
    else:
        c.execute('DELETE FROM users WHERE id=?', (uid,))


def delete_guest_user(c, gid: int):
    purge_user_records(c, gid, only_guest=True)


def cleanup_all_guests(c):
    try:
        rows = c.execute('SELECT id FROM users WHERE COALESCE(is_guest,0)=1').fetchall()
        for r in rows:
            delete_guest_user(c, r['id'])
    except Exception:
        pass


def cleanup_stale_guests(c):
    try:
        cutoff_leave = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=4)).isoformat(timespec='seconds')
        cutoff_old = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=12)).isoformat(timespec='seconds')
        has_stale = c.execute(
            'SELECT 1 FROM users WHERE COALESCE(is_guest,0)=1 AND ((leave_at IS NOT NULL AND leave_at <= ?) OR created_at <= ?) LIMIT 1',
            (cutoff_leave, cutoff_old),
        ).fetchone()
        if not has_stale:
            return
        rows = c.execute(
            'SELECT id FROM users WHERE COALESCE(is_guest,0)=1 AND ((leave_at IS NOT NULL AND leave_at <= ?) OR created_at <= ?)',
            (cutoff_leave, cutoff_old),
        ).fetchall()
        for r in rows:
            delete_guest_user(c, r['id'])
    except Exception:
        pass


def init():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript("""
  CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,email TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,student_id TEXT NOT NULL UNIQUE,department TEXT DEFAULT '',phone TEXT DEFAULT '',created_at TEXT NOT NULL,permanent_match_opt_in INTEGER NOT NULL DEFAULT 1,is_guest INTEGER NOT NULL DEFAULT 0,leave_at TEXT DEFAULT NULL,is_quick INTEGER NOT NULL DEFAULT 0);
  CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id),created_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS request_rate_limits(bucket TEXT NOT NULL,subject_hash TEXT NOT NULL,window_started INTEGER NOT NULL,attempts INTEGER NOT NULL,blocked_until INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(bucket,subject_hash));
  CREATE TABLE IF NOT EXISTS timetable(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL REFERENCES users(id),section TEXT NOT NULL,term TEXT NOT NULL,schedule_json TEXT NOT NULL,source TEXT DEFAULT '',UNIQUE(user_id,section,term));
  CREATE TABLE IF NOT EXISTS rides(id INTEGER PRIMARY KEY AUTOINCREMENT,owner_id INTEGER NOT NULL REFERENCES users(id),kind TEXT NOT NULL CHECK(kind IN ('Permanent','Instant')),origin TEXT NOT NULL,destination TEXT NOT NULL,departure_time TEXT NOT NULL,travel_date TEXT,days_json TEXT NOT NULL,seats_total INTEGER NOT NULL,price INTEGER NOT NULL,vehicle TEXT DEFAULT '',notes TEXT DEFAULT '',active INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,return_time TEXT DEFAULT '',route_stops_json TEXT NOT NULL DEFAULT '[]');
  CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY AUTOINCREMENT,ride_id INTEGER NOT NULL REFERENCES rides(id),sender_id INTEGER NOT NULL REFERENCES users(id),recipient_id INTEGER NOT NULL REFERENCES users(id),request_type TEXT NOT NULL CHECK(request_type IN ('Join','Invite')),seats INTEGER NOT NULL DEFAULT 1,message TEXT DEFAULT '',days_json TEXT NOT NULL DEFAULT '[]',status TEXT NOT NULL DEFAULT 'Pending',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,pickup TEXT DEFAULT '',dropoff TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS connections(id INTEGER PRIMARY KEY AUTOINCREMENT,ride_id INTEGER NOT NULL REFERENCES rides(id),owner_id INTEGER NOT NULL REFERENCES users(id),student_id INTEGER NOT NULL REFERENCES users(id),request_id INTEGER NOT NULL REFERENCES requests(id),seats INTEGER NOT NULL,kind TEXT NOT NULL,days_json TEXT NOT NULL,created_at TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,UNIQUE(ride_id,student_id));
  CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL REFERENCES users(id),title TEXT NOT NULL,body TEXT NOT NULL,read INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS passenger_requests(id INTEGER PRIMARY KEY AUTOINCREMENT,requester_id INTEGER NOT NULL REFERENCES users(id),origin TEXT NOT NULL,destination TEXT NOT NULL,travel_date TEXT NOT NULL,departure_time TEXT NOT NULL,seats INTEGER NOT NULL DEFAULT 1,budget INTEGER NOT NULL DEFAULT 0,message TEXT DEFAULT '',status TEXT NOT NULL DEFAULT 'Open',created_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS permanent_partner_requests(id INTEGER PRIMARY KEY AUTOINCREMENT,sender_id INTEGER NOT NULL REFERENCES users(id),recipient_id INTEGER NOT NULL REFERENCES users(id),message TEXT DEFAULT '',shared_days_json TEXT NOT NULL DEFAULT '[]',compatibility INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'Pending',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(sender_id,recipient_id));
  CREATE TABLE IF NOT EXISTS permanent_partners(id INTEGER PRIMARY KEY AUTOINCREMENT,user_one INTEGER NOT NULL REFERENCES users(id),user_two INTEGER NOT NULL REFERENCES users(id),request_id INTEGER NOT NULL REFERENCES permanent_partner_requests(id),shared_days_json TEXT NOT NULL DEFAULT '[]',created_at TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,UNIQUE(user_one,user_two));
  CREATE TABLE IF NOT EXISTS password_reset_codes(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL REFERENCES users(id),code_hash TEXT NOT NULL,expires_at TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS owner_sessions(token TEXT PRIMARY KEY,created_at TEXT NOT NULL,expires_at TEXT NOT NULL,ip_hash TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS site_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated_at TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS audit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,event_type TEXT NOT NULL,actor TEXT DEFAULT '',detail TEXT DEFAULT '',ip TEXT DEFAULT '',created_at TEXT NOT NULL);
  """)
        cols = {r['name'] for r in c.execute('PRAGMA table_info(rides)')}
        if 'route_stops_json' not in cols:
            c.execute("ALTER TABLE rides ADD COLUMN route_stops_json TEXT NOT NULL DEFAULT '[]'")
        if 'stop_prices_json' not in cols:
            c.execute("ALTER TABLE rides ADD COLUMN stop_prices_json TEXT NOT NULL DEFAULT '{}'")
        request_cols_migrate = {r['name'] for r in c.execute('PRAGMA table_info(requests)')}
        if 'fare' not in request_cols_migrate:
            c.execute("ALTER TABLE requests ADD COLUMN fare INTEGER NOT NULL DEFAULT 0")
        connection_cols_migrate = {r['name'] for r in c.execute('PRAGMA table_info(connections)')}
        if 'fare' not in connection_cols_migrate:
            c.execute("ALTER TABLE connections ADD COLUMN fare INTEGER NOT NULL DEFAULT 0")
        if 'return_time' not in cols:
            c.execute("ALTER TABLE rides ADD COLUMN return_time TEXT DEFAULT ''")
        qcols_now = {r['name'] for r in c.execute('PRAGMA table_info(requests)')}
        if 'pickup' not in qcols_now:
            c.execute("ALTER TABLE requests ADD COLUMN pickup TEXT DEFAULT ''")
        if 'dropoff' not in qcols_now:
            c.execute("ALTER TABLE requests ADD COLUMN dropoff TEXT DEFAULT ''")
        if 'days_json' not in qcols_now:
            c.execute("ALTER TABLE requests ADD COLUMN days_json TEXT NOT NULL DEFAULT '[]'")
        ucols = {r['name'] for r in c.execute('PRAGMA table_info(users)')}
        if 'permanent_match_opt_in' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN permanent_match_opt_in INTEGER NOT NULL DEFAULT 1')
        if 'is_guest' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN is_guest INTEGER NOT NULL DEFAULT 0')
        if 'leave_at' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN leave_at TEXT DEFAULT NULL')
        if 'is_quick' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN is_quick INTEGER NOT NULL DEFAULT 0')
        if 'section' not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN section TEXT DEFAULT ''")
        if 'is_banned' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN is_banned INTEGER NOT NULL DEFAULT 0')
        if 'signup_location' not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN signup_location TEXT DEFAULT ''")
        if 'signup_ip' not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN signup_ip TEXT DEFAULT ''")
        if 'signup_lat' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN signup_lat REAL DEFAULT NULL')
        if 'signup_lng' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN signup_lng REAL DEFAULT NULL')
        if 'is_verified_driver' not in ucols:
            c.execute('ALTER TABLE users ADD COLUMN is_verified_driver INTEGER NOT NULL DEFAULT 0')
        qcols = {r['name'] for r in c.execute('PRAGMA table_info(requests)')}
        if 'sender_id' not in qcols:
            c.execute('DROP TABLE IF EXISTS connections')
            c.execute('ALTER TABLE requests RENAME TO requests_legacy')
            c.execute("CREATE TABLE requests(id INTEGER PRIMARY KEY AUTOINCREMENT,ride_id INTEGER NOT NULL REFERENCES rides(id),sender_id INTEGER NOT NULL REFERENCES users(id),recipient_id INTEGER NOT NULL REFERENCES users(id),request_type TEXT NOT NULL,seats INTEGER NOT NULL DEFAULT 1,message TEXT DEFAULT '',days_json TEXT NOT NULL DEFAULT '[]',status TEXT NOT NULL DEFAULT 'Pending',created_at TEXT NOT NULL,updated_at TEXT NOT NULL)")
            old = c.execute('SELECT * FROM requests_legacy').fetchall()
            for r in old:
                c.execute('INSERT INTO requests(id,ride_id,sender_id,recipient_id,request_type,seats,message,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)', (r['id'], r['ride_id'], r['passenger_id'], c.execute('SELECT owner_id FROM rides WHERE id=?', (r['ride_id'],)).fetchone()[0], 'Join', r['seats'], r['message'], 'Accepted' if r['status'] == 'Approved' else 'Declined' if r['status'] == 'Rejected' else r['status'], r['created_at'], r['created_at']))
            c.execute('DROP TABLE requests_legacy')
            c.execute('CREATE TABLE connections(id INTEGER PRIMARY KEY AUTOINCREMENT,ride_id INTEGER NOT NULL REFERENCES rides(id),owner_id INTEGER NOT NULL REFERENCES users(id),student_id INTEGER NOT NULL REFERENCES users(id),request_id INTEGER NOT NULL REFERENCES requests(id),seats INTEGER NOT NULL,kind TEXT NOT NULL,days_json TEXT NOT NULL,created_at TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,UNIQUE(ride_id,student_id))')
            c.execute("INSERT OR IGNORE INTO connections(ride_id,owner_id,student_id,request_id,seats,kind,days_json,created_at) SELECT q.ride_id,r.owner_id,q.sender_id,q.id,q.seats,r.kind,r.days_json,q.created_at FROM requests q JOIN rides r ON r.id=q.ride_id WHERE q.status='Accepted'")
        # Re-check after legacy-table rebuilds so upgraded databases also receive route fields.
        request_cols_final = {r['name'] for r in c.execute('PRAGMA table_info(requests)')}
        if 'pickup' not in request_cols_final:
            c.execute("ALTER TABLE requests ADD COLUMN pickup TEXT DEFAULT ''")
        if 'dropoff' not in request_cols_final:
            c.execute("ALTER TABLE requests ADD COLUMN dropoff TEXT DEFAULT ''")
        ride_cols_final = {r['name'] for r in c.execute('PRAGMA table_info(rides)')}
        if 'route_stops_json' not in ride_cols_final:
            c.execute("ALTER TABLE rides ADD COLUMN route_stops_json TEXT NOT NULL DEFAULT '[]'")
        c.executescript('''
          CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token);
          CREATE INDEX IF NOT EXISTS idx_rate_limits_window ON request_rate_limits(window_started);
          CREATE INDEX IF NOT EXISTS idx_rides_active_created ON rides(active, created_at DESC);
          CREATE INDEX IF NOT EXISTS idx_rides_owner_active ON rides(owner_id, active);
          CREATE INDEX IF NOT EXISTS idx_requests_sender_created ON requests(sender_id, created_at DESC);
          CREATE INDEX IF NOT EXISTS idx_requests_recipient_created ON requests(recipient_id, created_at DESC);
          CREATE INDEX IF NOT EXISTS idx_notifications_user_id ON notifications(user_id, id DESC);
          CREATE INDEX IF NOT EXISTS idx_passenger_status_created ON passenger_requests(status, created_at DESC);
          CREATE INDEX IF NOT EXISTS idx_passenger_requester ON passenger_requests(requester_id);
          CREATE INDEX IF NOT EXISTS idx_connections_owner_active ON connections(owner_id, active);
          CREATE INDEX IF NOT EXISTS idx_connections_student_active ON connections(student_id, active);
          CREATE INDEX IF NOT EXISTS idx_users_guest ON users(is_guest, leave_at);
          CREATE INDEX IF NOT EXISTS idx_partner_req_recipient ON permanent_partner_requests(recipient_id,status,created_at DESC);
          CREATE INDEX IF NOT EXISTS idx_partner_user_one ON permanent_partners(user_one,active);
          CREATE INDEX IF NOT EXISTS idx_partner_user_two ON permanent_partners(user_two,active);
        ''')
        # Wipe previous temporary guest sessions only when Free Pass is disabled
        fp_row = c.execute("SELECT value FROM site_settings WHERE key='free_pass'").fetchone()
        fp_enabled = False
        if fp_row:
            try:
                fp_enabled = bool(json.loads(fp_row['value'] or '{}').get('enabled'))
            except Exception:
                fp_enabled = False
        if not fp_enabled:
            cleanup_all_guests(c)


init()


@lru_cache(maxsize=1)
def student_timetables():
    try:
        with open(STUDENT_TIMETABLES, encoding='utf-8') as f:
            return json.load(f).get('students', {})
    except Exception:
        return {}


def stamp():
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='seconds')


def set_session_cookies(response, token):
    csrf_token = secrets.token_urlsafe(32)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=PRODUCTION,
        samesite='lax',
        path='/',
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        max_age=SESSION_TTL_SECONDS,
        httponly=False,
        secure=PRODUCTION,
        samesite='lax',
        path='/',
    )


def clear_session_cookies(response, keep_csrf=False):
    response.delete_cookie(SESSION_COOKIE, path='/', secure=PRODUCTION, httponly=True, samesite='lax')
    if not keep_csrf:
        response.delete_cookie(CSRF_COOKIE, path='/', secure=PRODUCTION, samesite='lax')


def owner_password():
    return os.environ.get('OWNER_PASSWORD', '').strip()


def set_owner_cookies(response, request, owner_token):
    response.set_cookie(
        OWNER_COOKIE,
        owner_token,
        max_age=OWNER_SESSION_TTL_SECONDS,
        httponly=True,
        secure=PRODUCTION,
        samesite='lax',
        path='/',
    )
    if not request.cookies.get(CSRF_COOKIE):
        response.set_cookie(
            CSRF_COOKIE,
            secrets.token_urlsafe(32),
            max_age=SESSION_TTL_SECONDS,
            httponly=False,
            secure=PRODUCTION,
            samesite='lax',
            path='/',
        )


def clear_owner_cookie(response):
    response.delete_cookie(OWNER_COOKIE, path='/', secure=PRODUCTION, httponly=True, samesite='lax')


def get_site_banner(c):
    row = c.execute("SELECT value FROM site_settings WHERE key='banner'").fetchone()
    if not row:
        return {'enabled': False, 'title': '', 'message': '', 'tone': 'info'}
    try:
        data = json.loads(row['value'] or '{}')
    except Exception:
        return {'enabled': False, 'title': '', 'message': '', 'tone': 'info'}
    return {
        'enabled': bool(data.get('enabled')),
        'title': str(data.get('title') or ''),
        'message': str(data.get('message') or ''),
        'tone': str(data.get('tone') or 'info') if data.get('tone') in ('info', 'warn', 'success') else 'info',
    }


def get_free_pass(c):
    row = c.execute("SELECT value FROM site_settings WHERE key='free_pass'").fetchone()
    if not row:
        return {'enabled': False, 'label': 'Continue with Free Pass (No Login)', 'note': 'Temporary guest access enabled by Owner.'}
    try:
        data = json.loads(row['value'] or '{}')
    except Exception:
        return {'enabled': False, 'label': 'Continue with Free Pass (No Login)', 'note': 'Temporary guest access enabled by Owner.'}
    return {
        'enabled': bool(data.get('enabled')),
        'label': str(data.get('label') or 'Continue with Free Pass (No Login)'),
        'note': str(data.get('note') or 'Temporary guest access enabled by Owner.'),
    }


def require_owner(request: Request):
    if not owner_password():
        raise HTTPException(404, 'Not found.')
    tok = request.cookies.get(OWNER_COOKIE, '')
    if not tok:
        raise HTTPException(404, 'Not found.')
    now = stamp()
    with db() as c:
        c.execute('DELETE FROM owner_sessions WHERE expires_at<?', (now,))
        row = c.execute('SELECT token FROM owner_sessions WHERE token=? AND expires_at>=?', (tok, now)).fetchone()
    if not row:
        raise HTTPException(404, 'Not found.')
    return tok


def email_action_secret():
    secret = os.environ.get('EMAIL_ACTION_SECRET', '').strip()
    encoded = secret.encode()
    return encoded if len(encoded) >= 32 else None


def base64url_encode(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def base64url_decode(raw):
    return base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4))


def create_email_request_token(request_id, owner_id, decision):
    secret = email_action_secret()
    if not secret:
        raise RuntimeError('Configure a high-entropy EMAIL_ACTION_SECRET to create email approval links.')
    payload = json.dumps({
        'request_id': int(request_id),
        'owner_id': int(owner_id),
        'decision': decision,
        'expires': int((datetime.now(timezone.utc) + timedelta(days=7)).timestamp()),
    }, separators=(',', ':')).encode()
    payload_part = base64url_encode(payload)
    signature = hmac.new(secret, payload_part.encode(), hashlib.sha256).digest()
    return payload_part + '.' + base64url_encode(signature)


def verify_email_request_token(token):
    try:
        secret = email_action_secret()
        if not secret:
            return None
        payload_part, signature_part = token.split('.', 1)
        signature = base64url_decode(signature_part)
        expected = hmac.new(secret, payload_part.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(base64url_decode(payload_part).decode())
        if int(payload['expires']) < int(datetime.now(timezone.utc).timestamp()):
            return None
        if payload['decision'] not in ('Accepted', 'Declined'):
            return None
        return payload
    except Exception:
        return None


def email_request_actions(request_id, owner_id):
    if not email_action_secret():
        return []
    base = os.environ.get('APP_BASE_URL', 'http://127.0.0.1:8000').strip().rstrip('/')
    actions = []
    for label, decision in [('Approve ride', 'Accepted'), ('Decline request', 'Declined')]:
        token = create_email_request_token(request_id, owner_id, decision)
        actions.append((label, f"{base}/email/request/{token}"))
    return actions


COURSE_NAME_FIXES = {
    'CL2001': 'Data Structures - Lab',
    'SS1018': 'Understanding Holy Quran',
    'SS1019': 'Understanding Seerah',
    'SS1021': 'Understanding of Holy Quran I',
    'SS1022': 'Understanding of Holy Quran II',
}


def normalize_timetable(schedule):
    """Restore full course names where the source timetable stores abbreviated text."""
    normalized = {}
    for day, classes in (schedule or {}).items():
        normalized[day] = []
        for class_row in (classes or []):
            row = dict(class_row)
            code = str(row.get('code') or '').strip().upper()
            name = str(row.get('course') or '').strip()
            if code in COURSE_NAME_FIXES:
                row['course'] = COURSE_NAME_FIXES[code]
            elif name == 'Data Structures - La':
                row['course'] = 'Data Structures - Lab'
            elif name.startswith('Understanding of Hol'):
                row['course'] = 'Understanding of Holy Quran'
            normalized[day].append(row)
    return normalized


def auto_archive_expired_rides(c):
    cleanup_stale_guests(c)
    try:
        cutoff = (date.today() - timedelta(days=1)).isoformat()
        needs = c.execute("SELECT 1 FROM rides WHERE active=1 AND kind='Instant' AND travel_date < ? LIMIT 1", (cutoff,)).fetchone() or c.execute("SELECT 1 FROM connections cn JOIN rides r ON r.id=cn.ride_id WHERE cn.active=1 AND r.kind='Instant' AND r.travel_date < ? LIMIT 1", (cutoff,)).fetchone()
        if not needs:
            return
        c.execute("""
            UPDATE connections SET active=0
            WHERE id IN (
                SELECT cn.id FROM connections cn
                JOIN rides r ON r.id = cn.ride_id
                WHERE cn.active=1 AND r.kind='Instant' AND r.travel_date < ?
            )
        """, (cutoff,))
        c.execute("UPDATE rides SET active=0 WHERE active=1 AND kind='Instant' AND travel_date < ?", (cutoff,))
    except Exception:
        pass


def valid_pk_phone(raw):
    d = re.sub(r'\D', '', raw or '')
    return bool(d.startswith('92') and len(d) == 12 or d.startswith('0') and len(d) == 11)


def phone_variants(raw):
    """All common spellings of one Pakistani mobile number so login works with 03xx or +923xx."""
    d = re.sub(r'\D', '', raw or '')
    if d.startswith('92') and len(d) == 12:
        local = '0' + d[2:]
    else:
        local = d
    if not local:
        return []
    intl = '92' + local[1:] if local.startswith('0') else local
    return list({raw.strip(), local, intl, '+' + intl})


def hashpw(pw, salt=None):
    if salt is not None:
        return salt + '$' + hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), 180000).hex()
    return PASSWORD_HASHER.hash(pw)


def verify_password(pw, stored):
    if stored.startswith('$argon2id$'):
        try:
            PASSWORD_HASHER.verify(stored, pw)
            return True, PASSWORD_HASHER.check_needs_rehash(stored)
        except VerificationError:
            return False, False
    try:
        salt, digest = stored.split('$', 1)
        if not re.fullmatch(r'[0-9a-fA-F]{32}', salt) or not re.fullmatch(r'[0-9a-fA-F]{64}', digest):
            return False, False
        legacy = salt + '$' + hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), 180000).hex()
        return secrets.compare_digest(legacy, stored), True
    except (ValueError, TypeError, UnicodeError):
        return False, False


def checkpw(pw, stored):
    return verify_password(pw, stored)[0]


def hash_reset_code(code):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', code.encode(), salt, 180000).hex()
    return base64.urlsafe_b64encode(salt).decode().rstrip('=') + '$' + digest


def verify_reset_code(code, stored):
    try:
        if '$' not in stored:
            legacy = hashlib.sha256(code.encode()).hexdigest()
            return secrets.compare_digest(legacy, stored)
        salt_part, digest = stored.split('$', 1)
        salt = base64.urlsafe_b64decode(salt_part + '=' * (-len(salt_part) % 4))
        candidate = hashlib.pbkdf2_hmac('sha256', code.encode(), salt, 180000).hex()
        return secrets.compare_digest(candidate, digest)
    except (ValueError, TypeError, UnicodeError):
        return False


def client_ip(request):
    if os.environ.get('VERCEL'):
        real_ip = (request.headers.get('x-real-ip') or '').strip()
        if real_ip:
            return real_ip
        vercel_fwd = (request.headers.get('x-vercel-forwarded-for') or '').split(',')[0].strip()
        if vercel_fwd:
            return vercel_fwd
        forwarded = (request.headers.get('x-forwarded-for') or '').split(',')[-1].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else 'unknown'


def enforce_rate_limit(bucket, subject, max_attempts, window_seconds, lockout_seconds=None):
    now = int(time.time())
    key = hashlib.sha256(f'{bucket}:{subject}'.encode()).hexdigest()
    lockout_seconds = lockout_seconds or window_seconds
    retry_after = 0
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute(
            'DELETE FROM request_rate_limits WHERE window_started<? AND blocked_until<?',
            (now - 86400, now),
        )
        row = c.execute(
            'SELECT window_started,attempts,blocked_until FROM request_rate_limits '
            'WHERE bucket=? AND subject_hash=?',
            (bucket, key),
        ).fetchone()
        if row and row['blocked_until'] > now:
            retry_after = row['blocked_until'] - now
        elif not row or now - row['window_started'] >= window_seconds:
            c.execute(
                'INSERT INTO request_rate_limits(bucket,subject_hash,window_started,attempts,blocked_until) '
                'VALUES(?,?,?,?,0) ON CONFLICT(bucket,subject_hash) DO UPDATE SET '
                'window_started=excluded.window_started,attempts=excluded.attempts,blocked_until=0',
                (bucket, key, now, 1),
            )
        elif row['attempts'] >= max_attempts:
            retry_after = lockout_seconds
            c.execute(
                'UPDATE request_rate_limits SET attempts=attempts+1,blocked_until=? '
                'WHERE bucket=? AND subject_hash=?',
                (now + retry_after, bucket, key),
            )
        else:
            c.execute(
                'UPDATE request_rate_limits SET attempts=attempts+1 '
                'WHERE bucket=? AND subject_hash=?',
                (bucket, key),
            )
    if retry_after:
        security_log.warning('Rate limit reached for %s.', bucket)
        raise HTTPException(
            429,
            'Too many attempts. Please try again later.',
            headers={'Retry-After': str(retry_after)},
        )


def auth(request: Request, authorization: Optional[str] = Header(default=None)):
    if authorization and authorization.startswith('Bearer '):
        tok = authorization[7:].strip()
    else:
        tok = request.cookies.get(SESSION_COOKIE, '')
    if not tok:
        raise HTTPException(401, 'Please log in.')
    cutoff = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(seconds=SESSION_TTL_SECONDS)
    ).isoformat(timespec='seconds')
    with db() as c:
        cleanup_stale_guests(c)
        r = c.execute(
            'SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id '
            'WHERE s.token=? AND s.created_at>=?',
            (tok, cutoff),
        ).fetchone()
        if not r:
            c.execute('DELETE FROM sessions WHERE token=? AND created_at<?', (tok, cutoff))
    if not r:
        raise HTTPException(401, 'Session expired. Please log in again.')
    user_dict = dict(r)
    if user_dict.get('is_banned'):
        with db() as c:
            c.execute('DELETE FROM sessions WHERE user_id=?', (user_dict['id'],))
        raise HTTPException(403, 'Your account has been suspended.')
    if user_dict.get('is_guest'):
        with db() as c:
            if not get_free_pass(c).get('enabled'):
                delete_guest_user(c, user_dict['id'])
                raise HTTPException(401, 'Free Pass has been closed by the owner.')
    return user_dict


def safe_user(r):
    if not r:
        return {'id': 0, 'name': 'Student', 'student_id': '', 'department': '', 'is_guest': False, 'is_quick': False}
    d = dict(r)
    if d.get('is_guest'):
        return {'id': d['id'], 'name': 'Guest', 'student_id': 'GUEST', 'department': 'Temporary Guest', 'is_guest': True}
    return {'id': d['id'], 'name': d['name'], 'student_id': d['student_id'] if not d.get('is_quick') else 'GUEST ACCOUNT', 'department': d['department'] if not d.get('is_quick') else 'Guest Account', 'is_guest': False, 'is_quick': bool(d.get('is_quick'))}


def mask_guest_fields(item: dict, flag_key: str, name_key: str, roll_key: Optional[str] = None, dept_key: Optional[str] = None):
    is_g = bool(item.pop(flag_key, 0))
    if is_g:
        item[name_key] = 'Guest'
        if roll_key:
            item[roll_key] = 'GUEST'
        if dept_key:
            item[dept_key] = 'Temporary Guest'
    return item


def clean_stop_prices(stops, given, full_price):
    """Each intermediate stop needs its own fare (independent of base price)."""
    prices = {str(k).strip(): int(v) for k, v in given.items()}
    for stop in stops:
        fare = prices.get(stop, 0)
        if fare < 1 or fare > 100000:
            raise HTTPException(400, f'Enter a fare for {stop} between Rs 1 and Rs 100000.')
    return {stop: prices.get(stop, 0) for stop in stops}


def fare_for(ride, dropoff):
    """Stop fare when getting off at an intermediate stop, otherwise the full fare."""
    stops = json.loads(ride['route_stops_json'] or '[]')
    prices = json.loads(ride['stop_prices_json'] or '{}')
    if dropoff in stops and int(prices.get(dropoff, 0)) > 0:
        return int(prices[dropoff])
    return int(ride['price'])


def ride_details(name, ride, pickup, dropoff, days, seats, fare):
    when = ride['travel_date'] if ride['kind'] == 'Instant' else ', '.join(days)
    details = [('Name', name), ('From', pickup or ride['origin']), ('To', dropoff or ride['destination']),
               ('Date' if ride['kind'] == 'Instant' else 'Days', when), ('Departure time', ride['departure_time']),
               ('Seats', seats), ('Fare per seat', f'Rs {fare}')]
    if ride['vehicle']:
        details.append(('Vehicle', ride['vehicle']))
    return details


def offered_ride_details(owner_name, ride, stops, stop_prices):
    details = [
        ('Posted by', owner_name),
        ('Ride type', ride['kind']),
        ('From', ride['origin']),
        ('Intermediate stops', ', '.join(stops) if stops else 'No intermediate stops'),
        ('To', ride['destination']),
        ('Departure time', ride['departure_time']),
        ('Seats', ride['seats_total']),
        ('Full fare per seat', f"Rs {ride['price']}"),
    ]
    if ride['kind'] == 'Instant':
        details.append(('Travel date', ride['travel_date'] or 'Not set'))
    else:
        details.append(('Recurring days', ', '.join(ride['days'])))
    if stops:
        details.extend((f"Fare to {stop}", f"Rs {stop_prices.get(stop, 0)}") for stop in stops)
    if ride['vehicle']:
        details.append(('Vehicle', ride['vehicle']))
    if ride['notes']:
        details.append(('Notes', ride['notes']))
    return details


def notify(c, uid, title, body, email=False, details=(), phone='', email_body=None, email_actions=(), owner_sender=False):
    c.execute('INSERT INTO notifications(user_id,title,body,created_at) VALUES(?,?,?,?)', (uid, title, body, stamp()))
    if email:
        u = c.execute('SELECT email FROM users WHERE id=?', (uid,)).fetchone()
        if u:
            c.outbox.append((u['email'], title, email_body or body, details, phone, email_actions, owner_sender))


def _has_active_relationship(c, user_a: int, user_b: int) -> bool:
    if user_a == user_b:
        return True
    return bool(c.execute(
        'SELECT 1 FROM connections WHERE active=1 AND ((owner_id=? AND student_id=?) OR (owner_id=? AND student_id=?)) '
        'UNION ALL '
        'SELECT 1 FROM permanent_partners WHERE active=1 AND ((user_one=? AND user_two=?) OR (user_one=? AND user_two=?)) LIMIT 1',
        (user_a, user_b, user_b, user_a, user_a, user_b, user_b, user_a),
    ).fetchone())


def _has_pending_or_active_relationship(c, user_a: int, user_b: int) -> bool:
    if _has_active_relationship(c, user_a, user_b):
        return True
    return bool(c.execute(
        "SELECT 1 FROM requests WHERE status='Pending' AND ((sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?)) "
        "UNION ALL "
        "SELECT 1 FROM permanent_partner_requests WHERE status='Pending' AND ((sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?)) LIMIT 1",
        (user_a, user_b, user_b, user_a, user_a, user_b, user_b, user_a),
    ).fetchone())


def _try_acquire_broadcast_slot(c, publisher_id: int, cooldown_seconds: int = 1800) -> bool:
    """Allow at most one community broadcast email per user within cooldown_seconds."""
    now = int(time.time())
    key = hashlib.sha256(f'broadcast-user:{publisher_id}'.encode()).hexdigest()
    row = c.execute(
        'SELECT window_started FROM request_rate_limits WHERE bucket=? AND subject_hash=?',
        ('broadcast-user', key),
    ).fetchone()
    if row and now - row['window_started'] < cooldown_seconds:
        return False
    c.execute(
        'INSERT INTO request_rate_limits(bucket,subject_hash,window_started,attempts,blocked_until) '
        'VALUES(?,?,?,?,0) ON CONFLICT(bucket,subject_hash) DO UPDATE SET '
        'window_started=excluded.window_started,attempts=1,blocked_until=0',
        ('broadcast-user', key, now, 1),
    )
    return True


def broadcast_email(c, title, body, details=(), exclude_user_id=None, email_body=None):
    """Queue one community email to verified/registered accounts with cooldown and batch caps."""
    excluded_email = ''
    if exclude_user_id is not None:
        excluded_user = c.execute(
            'SELECT email, COALESCE(is_guest,0) AS is_guest, COALESCE(is_quick,0) AS is_quick FROM users WHERE id=?',
            (exclude_user_id,),
        ).fetchone()
        if not excluded_user or excluded_user['is_guest'] or excluded_user['is_quick']:
            return
        if not _try_acquire_broadcast_slot(c, int(exclude_user_id)):
            return
        excluded_email = str(excluded_user['email'] or '').strip().casefold()
    rows = c.execute(
        "SELECT id,email,name FROM users "
        "WHERE COALESCE(is_guest,0)=0 "
        "AND email<>'' "
        "AND email NOT LIKE '%@quick.unilift.local' "
        "ORDER BY id DESC LIMIT 40",
    ).fetchall()
    sent = set()
    for row in rows:
        uid = int(row['id'])
        if exclude_user_id is not None and uid == int(exclude_user_id):
            continue
        recipient = str(row['email'] or '').strip().casefold()
        if (
            not is_valid_email_address(recipient)
            or recipient == excluded_email
            or recipient in sent
        ):
            continue
        sent.add(recipient)
        c.outbox.append((recipient, title, email_body or body, details, '', ()))
        if len(sent) >= 25:
            break


def taken(c, ride_id, days=None):
    rows = c.execute('SELECT seats,kind,days_json FROM connections WHERE ride_id=? AND active=1', (ride_id,)).fetchall()
    total = 0
    for row in rows:
        reserved = json.loads(row['days_json'] or '[]')
        if days is None or row['kind'] == 'Instant' or (not days) or set(days).intersection(reserved):
            total += row['seats']
    return total


def sync_user_timetable(c, uid, schedule):
    schedule = normalize_timetable(schedule)
    schedule_str = json.dumps(schedule)
    existing = c.execute("SELECT id, schedule_json FROM timetable WHERE user_id=? AND term='Fall 2026' ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    if existing and existing['schedule_json'] == schedule_str:
        return
    c.execute('DELETE FROM timetable WHERE user_id=?', (uid,))
    c.execute('INSERT INTO timetable(user_id,section,term,schedule_json,source) VALUES(?,?,?,?,?)', (uid, '', 'Fall 2026', schedule_str, 'Exact roll-number lookup in FAST Fall 2026 PDF'))


class Register(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=8, max_length=128)
    student_id: str = Field(min_length=4, max_length=40)
    phone: str = Field(min_length=7, max_length=30)
    department: str = Field(min_length=2, max_length=80)
    section: str = Field(default='', max_length=20)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)


class QuickRegister(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    password: str = Field(min_length=8, max_length=128)
    phone: str = Field(min_length=7, max_length=30)
    university: str = Field(default='', max_length=120)
    email: str = Field(default='', max_length=200)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)


class UpgradeAccount(BaseModel):
    student_id: str = Field(min_length=4, max_length=40)
    department: str = Field(min_length=2, max_length=80)
    section: str = Field(min_length=1, max_length=20)
    email: str = Field(default='', max_length=200)


class Login(BaseModel):
    email: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=128)


class ForgotPassword(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class ResetPassword(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    code: str = Field(min_length=6, max_length=6)
    password: str = Field(min_length=8, max_length=128)


class Ride(BaseModel):
    kind: str
    origin: str = Field(min_length=2, max_length=150)
    destination: str = Field(min_length=2, max_length=150)
    departure_time: str = Field(min_length=4, max_length=5)
    travel_date: Optional[str] = Field(default=None, max_length=10)
    days: list[str] = Field(default_factory=list, max_length=7)
    seats_total: int = Field(ge=1, le=8)
    price: int = Field(ge=0, le=100000)
    vehicle: str = Field(default='', max_length=80)
    notes: str = Field(default='', max_length=500)
    return_time: str = Field(default='', max_length=5)
    route_stops: list[str] = Field(default_factory=list, max_length=12)
    stop_prices: dict[str, int] = Field(default_factory=dict)


class RouteUpdate(BaseModel):
    route_stops: list[str] = Field(default_factory=list, max_length=12)
    stop_prices: dict[str, int] = Field(default_factory=dict)


class RequestBody(BaseModel):
    seats: int = Field(default=1, ge=1, le=4)
    message: str = Field(default='', max_length=500)
    days: list[str] = Field(default_factory=list, max_length=7)
    pickup: str = Field(default='', max_length=150)
    dropoff: str = Field(default='', max_length=150)


class PassengerRequestBody(BaseModel):
    origin: str = Field(min_length=2, max_length=150)
    destination: str = Field(min_length=2, max_length=150)
    travel_date: str = Field(min_length=8, max_length=10)
    departure_time: str = Field(min_length=4, max_length=5)
    seats: int = Field(default=1, ge=1, le=4)
    budget: int = Field(default=0, ge=0, le=100000)
    message: str = Field(default='', max_length=500)


class Decision(BaseModel):
    decision: str = Field(min_length=1, max_length=20)


class Preference(BaseModel):
    enabled: bool


class ProfileUpdate(BaseModel):
    phone: str = Field(min_length=7, max_length=30)
    email: str = Field(default='', max_length=200)
    current_password: str = Field(default='', max_length=128)


class PartnerRequestBody(BaseModel):
    message: str = Field(default='', max_length=500)


class PartnerDecision(BaseModel):
    decision: str = Field(min_length=1, max_length=20)


class DeleteAccountBody(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    confirm_text: str = Field(min_length=1, max_length=20)


class OwnerUnlockBody(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class OwnerBannerBody(BaseModel):
    enabled: bool = False
    title: str = Field(default='', max_length=120)
    message: str = Field(default='', max_length=500)
    tone: str = Field(default='info', max_length=16)


class OwnerBroadcastBody(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=1000)
    send_email: bool = False
    user_id: Optional[int] = None


class OwnerUserPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=80)
    email: Optional[str] = Field(default=None, max_length=200)
    phone: Optional[str] = Field(default=None, max_length=30)
    student_id: Optional[str] = Field(default=None, min_length=2, max_length=40)
    department: Optional[str] = Field(default=None, max_length=80)
    section: Optional[str] = Field(default=None, max_length=20)
    is_quick: Optional[bool] = None
    permanent_match_opt_in: Optional[bool] = None
    is_banned: Optional[bool] = None
    new_password: Optional[str] = Field(default=None, min_length=8, max_length=128)


class OwnerRidePatch(BaseModel):
    kind: Optional[str] = None
    origin: Optional[str] = Field(default=None, min_length=2, max_length=150)
    destination: Optional[str] = Field(default=None, min_length=2, max_length=150)
    departure_time: Optional[str] = Field(default=None, min_length=4, max_length=5)
    return_time: Optional[str] = Field(default=None, max_length=5)
    travel_date: Optional[str] = Field(default=None, max_length=10)
    seats_total: Optional[int] = Field(default=None, ge=1, le=20)
    price: Optional[int] = Field(default=None, ge=0, le=100000)
    vehicle: Optional[str] = Field(default=None, max_length=80)
    notes: Optional[str] = Field(default=None, max_length=500)
    active: Optional[bool] = None


class OwnerPassengerStatusPatch(BaseModel):
    status: str = Field(min_length=1, max_length=20)


class OwnerFreePassBody(BaseModel):
    enabled: bool = False
    label: str = Field(default='Continue with Free Pass (No Login)', max_length=80)
    note: str = Field(default='Temporary guest access enabled by Owner.', max_length=300)


class FreePassEnterBody(BaseModel):
    name: str = Field(default='Guest', max_length=60)


class OwnerCreateUserBody(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    email: str = Field(default='', max_length=200)
    phone: str = Field(default='', max_length=30)
    password: str = Field(min_length=8, max_length=128)
    student_id: str = Field(default='', max_length=40)
    department: str = Field(default='', max_length=80)
    section: str = Field(default='', max_length=20)
    is_quick: bool = False


@app.get('/')
def home():
    return FileResponse(os.path.join(BASE, 'static', 'index.html'))


@app.get('/welcome')
def welcome_intro():
    return FileResponse(os.path.join(BASE, 'static', 'intro', 'intro.html'))


@app.get('/favicon.ico', include_in_schema=False)
def favicon():
    return FileResponse(os.path.join(BASE, 'static', 'favicon.ico'), media_type='image/x-icon')


@app.get('/apple-touch-icon.png', include_in_schema=False)
def apple_touch_icon():
    return FileResponse(os.path.join(BASE, 'static', 'apple-touch-icon.png'), media_type='image/png')


@app.post('/api/guest')
def guest_session():
    # Temporary anonymous sessions were replaced by real Guest accounts (name + phone + password).
    raise HTTPException(410, 'Create a Guest account with your name, phone number and password instead.')


@app.post('/api/guest/leave')
def guest_leave(token: Optional[str] = Query(default=None), authorization: Optional[str] = Header(default=None)):
    tok = token or (authorization[7:] if authorization and authorization.startswith('Bearer ') else None)
    if not tok:
        return {'ok': True}
    with db() as c:
        row = c.execute('SELECT u.id, u.is_guest FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token=?', (tok,)).fetchone()
        if row and row['is_guest']:
            c.execute('UPDATE users SET leave_at=? WHERE id=? AND is_guest=1', (stamp(), row['id']))
    return {'ok': True}


_DUP_ACCOUNT_MSG = 'An account with one or more of these details already exists. Log in or use different details.'


def log_audit(c, event_type: str, actor: str = '', detail: str = '', ip: str = ''):
    c.execute(
        'INSERT INTO audit_logs(event_type,actor,detail,ip,created_at) VALUES(?,?,?,?,?)',
        (event_type[:60], actor[:120], detail[:300], ip[:80], stamp()),
    )


def get_maintenance_mode(c):
    row = c.execute("SELECT value FROM site_settings WHERE key='maintenance_mode'").fetchone()
    if not row:
        return {'enabled': False, 'message': 'UniLift is under quick maintenance. Please check back shortly.'}
    try:
        data = json.loads(row['value'] or '{}')
        return {
            'enabled': bool(data.get('enabled')),
            'message': str(data.get('message') or 'UniLift is under quick maintenance. Please check back shortly.'),
        }
    except Exception:
        return {'enabled': False, 'message': 'UniLift is under quick maintenance. Please check back shortly.'}


def request_location_info(request: Request, lat=None, lng=None):
    from urllib.parse import unquote
    ip = client_ip(request)
    city = unquote((request.headers.get('x-vercel-ip-city') or '').strip())
    region = unquote((request.headers.get('x-vercel-ip-country-region') or '').strip())
    country = unquote((request.headers.get('x-vercel-ip-country') or '').strip())
    parts = [p for p in (city, region, country) if p]
    location = ', '.join(parts) if parts else ('Unknown' if not ip else f'IP: {ip}')
    if lat is None or lng is None:
        vlat = (request.headers.get('x-vercel-ip-latitude') or '').strip()
        vlng = (request.headers.get('x-vercel-ip-longitude') or '').strip()
        try:
            if vlat and vlng:
                lat, lng = float(vlat), float(vlng)
        except ValueError:
            lat, lng = None, None
    elif not parts:
        location = f'GPS ({lat:.5f}, {lng:.5f})'
    return location, ip, lat, lng


@app.post('/api/register')
def register(x: Register, request: Request, response: Response):
    enforce_rate_limit('register-ip', client_ip(request), 6, 900, 900)
    signup_loc, signup_ip, signup_lat, signup_lng = request_location_info(request, x.latitude, x.longitude)
    email = x.email.strip().lower()
    if not is_valid_email_address(email):
        raise HTTPException(400, 'Enter a valid email.')
    phone_digits = re.sub(r'\D', '', x.phone)
    if not (phone_digits.startswith('92') and len(phone_digits) == 12 or phone_digits.startswith('0') and len(phone_digits) == 11):
        raise HTTPException(400, 'Enter a valid Pakistan phone number (03XXXXXXXXX or +923XXXXXXXXX).')
    section = x.section.strip().upper()
    if not section:
        raise HTTPException(400, 'Enter your section (for example BAI-3A).')
    sid = x.student_id.strip().upper().replace(' ', '')
    sid = sid[:3] + '-' + sid[3:] if re.match(r'^\d{2}[A-Z]\d+$', sid) else sid
    student_tt = student_timetables().get(sid)
    if not student_tt:
        raise HTTPException(404, 'This roll number was not found in the uploaded FAST Fall 2026 student timetable. Check the roll number format.')
    with db() as c:
        if c.execute('SELECT 1 FROM users WHERE COALESCE(is_guest,0)=0 AND phone IN (%s) LIMIT 1' % ','.join('?' * len(phone_variants(x.phone))), phone_variants(x.phone)).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        if c.execute('SELECT 1 FROM users WHERE lower(email)=?', (email,)).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        if c.execute('SELECT 1 FROM users WHERE student_id=?', (sid,)).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        try:
            cur = c.execute(
                'INSERT INTO users(name,email,password_hash,student_id,phone,department,section,created_at,signup_location,signup_ip,signup_lat,signup_lng) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (x.name.strip(), email, hashpw(x.password), sid, x.phone.strip(), x.department.strip(), section, stamp(), signup_loc, signup_ip, signup_lat, signup_lng),
            )
            uid = cur.lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, uid, stamp()))
        set_session_cookies(response, tok)
        sync_user_timetable(c, uid, student_tt.get('days', {}))
        notify(c, uid, 'Welcome to UniLift', 'Your Verified Student account has been created.', email=True)
        log_audit(c, 'user_register', email, f'Verified Student signup · {signup_loc}', signup_ip)
    return {
        'ok': True,
        'user': {
            'id': uid,
            'name': x.name.strip(),
            'email': email,
            'student_id': sid,
            'department': x.department.strip(),
            'section': section,
            'is_guest': False,
            'is_quick': False,
        },
    }


@app.post('/api/register/guest')
@app.post('/api/register/quick')
def register_quick(x: QuickRegister, request: Request, response: Response):
    enforce_rate_limit('register-ip', client_ip(request), 6, 900, 900)
    signup_loc, signup_ip, signup_lat, signup_lng = request_location_info(request, x.latitude, x.longitude)
    digits = re.sub(r'\D', '', x.phone)
    if not (digits.startswith('92') and len(digits) == 12 or digits.startswith('0') and len(digits) == 11):
        raise HTTPException(400, 'Enter a valid Pakistan phone number (03XXXXXXXXX or +923XXXXXXXXX).')
    real_email = x.email.strip().lower()
    if real_email and not is_valid_email_address(real_email):
        raise HTTPException(400, 'Enter a valid email.')
    email = real_email or f"quick_{digits}_{secrets.token_hex(3)}@quick.unilift.local"
    sid = f"QUICK-{secrets.token_hex(5).upper()}"
    with db() as c:
        if c.execute('SELECT 1 FROM users WHERE COALESCE(is_guest,0)=0 AND phone IN (%s) LIMIT 1' % ','.join('?' * len(phone_variants(x.phone))), phone_variants(x.phone)).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        if c.execute('SELECT 1 FROM users WHERE lower(email)=?', (email,)).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        try:
            cur = c.execute('INSERT INTO users(name,email,password_hash,student_id,phone,department,created_at,permanent_match_opt_in,is_guest,is_quick,signup_location,signup_ip,signup_lat,signup_lng) VALUES(?,?,?,?,?,?,?,?,0,1,?,?,?,?)',
                (x.name.strip(), email, hashpw(x.password), sid, x.phone.strip(), (x.university.strip() or 'General User'), stamp(), 0, signup_loc, signup_ip, signup_lat, signup_lng))
            uid = cur.lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, uid, stamp()))
        set_session_cookies(response, tok)
        notify(c, uid, 'Welcome to UniLift', 'Your Guest account has been created.', email=True)
        log_audit(c, 'user_register', email, f'Community signup · {signup_loc}', signup_ip)
    return {'ok': True, 'user': {'id': uid, 'name': x.name.strip(), 'student_id': 'GUEST ACCOUNT', 'department': (x.university.strip() or 'General User'), 'is_guest': False, 'is_quick': True, 'phone': x.phone.strip()}}


@app.post('/api/account/upgrade')
def upgrade_account(x: UpgradeAccount, user=Depends(auth)):
    enforce_rate_limit('upgrade-user', str(user['id']), 5, 900, 900)
    if not user.get('is_quick'):
        raise HTTPException(400, 'This account is already a Verified Student account.')
    if not valid_pk_phone(user.get('phone')):
        raise HTTPException(400, 'Add a valid phone number to your profile first. A phone number is required for every Verified Student account.')
    sid = x.student_id.strip().upper().replace(' ', '')
    sid = sid[:3] + '-' + sid[3:] if re.match(r'^\d{2}[A-Z]\d+$', sid) else sid
    student_tt = student_timetables().get(sid)
    if not student_tt:
        raise HTTPException(404, 'This roll number was not found in the uploaded FAST Fall 2026 student timetable. Check the roll number format.')
    email = x.email.strip().lower()
    if email and not is_valid_email_address(email):
        raise HTTPException(400, 'Enter a valid email or leave it empty.')
    with db() as c:
        if c.execute('SELECT 1 FROM users WHERE student_id=? AND id<>?', (sid, user['id'])).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        if email and c.execute('SELECT 1 FROM users WHERE lower(email)=? AND id<>?', (email, user['id'])).fetchone():
            raise HTTPException(409, _DUP_ACCOUNT_MSG)
        c.execute(
            'UPDATE users SET student_id=?, department=?, section=?, is_quick=0, permanent_match_opt_in=1'
            + (', email=?' if email else '')
            + ' WHERE id=?',
            [sid, x.department.strip(), x.section.strip().upper(), *([email] if email else []), user['id']],
        )
        sync_user_timetable(c, user['id'], student_tt.get('days', {}))
        notify(c, user['id'], 'Verified Student account ready', 'Your timetable, permanent rides and partner matching are now unlocked.', email=True)
    return {'ok': True}


@app.post('/api/login')
def login(x: Login, request: Request, response: Response):
    ident = x.email.strip()
    enforce_rate_limit('login-ip', client_ip(request), 12, 900, 900)
    variants = phone_variants(ident) if '@' not in ident else []
    ident_key = sorted(variants)[0] if variants else ident.lower()
    enforce_rate_limit('login-ident', ident_key, 8, 900, 900)
    with db() as c:
        sql = 'SELECT * FROM users WHERE (lower(email)=?' + (' OR phone IN (%s)' % ','.join('?' * len(variants)) if variants else '') + ') AND COALESCE(is_guest,0)=0 ORDER BY is_quick ASC'
        candidates = c.execute(sql, [ident.lower(), *variants]).fetchall()
        u = None
        needs_rehash = False
        for candidate in candidates:
            valid, should_rehash = verify_password(x.password, candidate['password_hash'])
            if valid:
                u = candidate
                needs_rehash = should_rehash
                break
        if not u:
            try:
                PASSWORD_HASHER.verify(DUMMY_PASSWORD_HASH, x.password)
            except VerificationError:
                pass
            security_log.warning('Failed login attempt from %s.', client_ip(request))
            raise HTTPException(401, 'Incorrect email/phone or password.')
        if dict(u).get('is_banned'):
            raise HTTPException(403, 'Your account has been suspended by an administrator.')
        if needs_rehash:
            c.execute('UPDATE users SET password_hash=? WHERE id=?', (hashpw(x.password), u['id']))
        tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, u['id'], stamp()))
        set_session_cookies(response, tok)
        rec = student_timetables().get(u['student_id'])
        if rec:
            sync_user_timetable(c, u['id'], rec.get('days', {}))
    return {'ok': True, 'user': safe_user(u)}


@app.post('/api/password/forgot')
def forgot_password(x: ForgotPassword, request: Request):
    enforce_rate_limit('password-forgot-ip', client_ip(request), 5, 900, 900)
    email = x.email.strip().lower()
    enforce_rate_limit('password-forgot-email', email, 3, 900, 900)
    if not is_valid_email_address(email):
        raise HTTPException(400, 'Enter a valid email address.')

    with db() as c:
        u = c.execute(
            "SELECT id,email FROM users WHERE lower(email)=? AND COALESCE(is_guest,0)=0 "
            "AND email NOT LIKE '%@quick.unilift.local'",
            (email,),
        ).fetchone()
        if u:
            code = f'{secrets.randbelow(1000000):06d}'
            code_hash = hash_reset_code(code)
            expires = (datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=15)).isoformat(timespec='seconds')
            c.execute('DELETE FROM password_reset_codes WHERE user_id=?', (u['id'],))
            c.execute(
                'INSERT INTO password_reset_codes(user_id,code_hash,expires_at,attempts,created_at) VALUES(?,?,?,?,?)',
                (u['id'], code_hash, expires, 0, stamp()),
            )
            c.outbox.append((
                u['email'],
                'Password reset code',
                'Use the 6-digit code below to reset your UniLift password. The code expires in 15 minutes.',
                [('Reset code', code), ('Expires', '15 minutes')],
                '',
            ))

    # The same response is returned whether or not the email belongs to an account.
    return {'ok': True, 'message': 'If this email is registered, a reset code has been sent.'}


@app.post('/api/password/reset')
def reset_password(x: ResetPassword, request: Request, response: Response):
    enforce_rate_limit('password-reset-ip', client_ip(request), 10, 900, 900)
    email = x.email.strip().lower()
    enforce_rate_limit('password-reset-email', email, 5, 900, 900)
    if not is_valid_email_address(email):
        raise HTTPException(400, 'Enter a valid email address.')
    code = re.sub(r'\D', '', x.code)
    if len(code) != 6:
        raise HTTPException(400, 'Enter the 6-digit reset code.')

    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='seconds')
    error = None
    password_changed = False
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        u = c.execute(
            "SELECT id FROM users WHERE lower(email)=? AND COALESCE(is_guest,0)=0 "
            "AND email NOT LIKE '%@quick.unilift.local'",
            (email,),
        ).fetchone()
        if not u:
            error = 'The reset code is invalid or has expired.'
        else:
            row = c.execute(
                'SELECT id,code_hash,expires_at,attempts FROM password_reset_codes '
                'WHERE user_id=? ORDER BY id DESC LIMIT 1',
                (u['id'],),
            ).fetchone()
            if not row or row['expires_at'] < now:
                error = 'The reset code is invalid or has expired.'
            elif row['attempts'] >= 5:
                c.execute('DELETE FROM password_reset_codes WHERE id=?', (row['id'],))
                error = 'Too many incorrect attempts. Request a new reset code.'
            elif not verify_reset_code(code, row['code_hash']):
                attempts = row['attempts'] + 1
                if attempts >= 5:
                    c.execute('DELETE FROM password_reset_codes WHERE id=?', (row['id'],))
                    error = 'Too many incorrect attempts. Request a new reset code.'
                else:
                    c.execute(
                        'UPDATE password_reset_codes SET attempts=? WHERE id=?',
                        (attempts, row['id']),
                    )
                    error = 'The reset code is invalid.'
            else:
                c.execute('UPDATE users SET password_hash=? WHERE id=?', (hashpw(x.password), u['id']))
                c.execute('DELETE FROM password_reset_codes WHERE user_id=?', (u['id'],))
                c.execute('DELETE FROM sessions WHERE user_id=?', (u['id'],))
                password_changed = True

    if error:
        raise HTTPException(400, error)
    clear_session_cookies(response)
    return {'ok': True, 'message': 'Password changed successfully. Please log in again.'}


@app.post('/api/session/exchange')
def exchange_browser_session(
    response: Response,
    request: Request,
    authorization: Optional[str] = Header(default=None),
):
    if not authorization or not authorization.startswith('Bearer '):
        raise HTTPException(401, 'Please log in again.')
    token = authorization[7:].strip()
    auth(request, authorization)
    set_session_cookies(response, token)
    return {'ok': True}


@app.post('/api/logout')
def logout(
    response: Response,
    request: Request,
    user=Depends(auth),
    authorization: Optional[str] = Header(default=None),
):
    token = (
        authorization[7:].strip()
        if authorization and authorization.startswith('Bearer ')
        else request.cookies.get(SESSION_COOKIE, '')
    )
    with db() as c:
        if user.get('is_guest'):
            delete_guest_user(c, user['id'])
        else:
            c.execute('DELETE FROM sessions WHERE token=?', (token,))
    clear_session_cookies(response, keep_csrf=bool(request.cookies.get(OWNER_COOKIE)))
    return {'ok': True}


@app.get('/api/me')
def me(user=Depends(auth)):
    with db() as c:
        banner = get_site_banner(c)
        free_pass = get_free_pass(c)
    if user.get('is_guest'):
        if user.get('leave_at'):
            with db() as c:
                c.execute('UPDATE users SET leave_at=NULL WHERE id=?', (user['id'],))
        return {
            'id': user['id'],
            'name': user.get('name') or 'Guest',
            'student_id': 'FREE PASS',
            'department': 'Temporary Free Pass',
            'phone': user.get('phone') or '',
            'is_guest': True,
            'is_quick': True,
            'permanent_match_opt_in': 0,
            'banner': banner,
            'free_pass': free_pass,
        }
    is_quick = bool(user.get('is_quick'))
    return {
        'id': user['id'],
        'name': user['name'],
        'email': user.get('email') or '',
        'student_id': 'GUEST ACCOUNT' if is_quick else user['student_id'],
        'department': (user.get('department') or 'Community member') if is_quick else (user.get('department') or ''),
        'section': user.get('section') or '',
        'phone': user.get('phone') or '',
        'created_at': user.get('created_at') or '',
        'permanent_match_opt_in': int(user.get('permanent_match_opt_in', 1)),
        'is_guest': False,
        'is_quick': is_quick,
        'banner': banner,
        'free_pass': free_pass,
    }


@app.get('/api/public/notice')
def public_notice():
    with db() as c:
        data = get_site_banner(c)
        data['free_pass'] = get_free_pass(c)
        data['maintenance'] = get_maintenance_mode(c)
        return data


@app.post('/api/free-pass/enter')
def enter_free_pass(response: Response, x: Optional[FreePassEnterBody] = None):
    display_name = (x.name.strip() if x and x.name else '') or 'Free Pass Guest'
    with db() as c:
        fp = get_free_pass(c)
        if not fp.get('enabled'):
            raise HTTPException(403, 'Free Pass is currently disabled by the owner.')
        sid = f"FP-{secrets.token_hex(4).upper()}"
        email = f"fp_{secrets.token_hex(5)}@guest.unilift.local"
        cur = c.execute(
            'INSERT INTO users(name,email,password_hash,student_id,phone,department,created_at,permanent_match_opt_in,is_guest,is_quick) '
            'VALUES(?,?,?,?,?,?,?,0,1,1)',
            (display_name[:60], email, DUMMY_PASSWORD_HASH, sid, '', 'Temporary Free Pass', stamp()),
        )
        uid = cur.lastrowid
        tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, uid, stamp()))
        set_session_cookies(response, tok)
    return {'ok': True, 'user': {'id': uid, 'name': display_name[:60], 'is_guest': True, 'is_quick': True}}


@app.post('/api/account/delete')
def delete_own_account(x: DeleteAccountBody, request: Request, response: Response, user=Depends(auth)):
    enforce_rate_limit('account-delete-user', str(user['id']), 5, 900, 900)
    if user.get('is_guest'):
        raise HTTPException(400, 'Temporary guests can use Log out to clear their session.')
    if x.confirm_text.strip().upper() != 'DELETE':
        raise HTTPException(400, 'Type DELETE to confirm permanent account deletion.')
    if not verify_password(x.password, user['password_hash'])[0]:
        raise HTTPException(403, 'Incorrect password. Your account was not deleted.')
    with db() as c:
        purge_user_records(c, user['id'], only_guest=False)
    clear_session_cookies(response, keep_csrf=bool(request.cookies.get(OWNER_COOKIE)))
    security_log.info('User id=%s permanently deleted their own account from %s.', user['id'], client_ip(request))
    return {'ok': True, 'message': 'Your account and all associated data have been permanently deleted.'}


@app.post('/api/profile')
def update_profile(x: ProfileUpdate, user=Depends(auth)):
    phone_digits = re.sub(r'\D', '', x.phone)
    if not (phone_digits.startswith('92') and len(phone_digits) == 12 or phone_digits.startswith('0') and len(phone_digits) == 11):
        raise HTTPException(400, 'Enter a valid Pakistan phone number (03XXXXXXXXX or +923XXXXXXXXX).')
    email = x.email.strip().lower()
    current_email = str(user.get('email') or '').strip().lower()
    email_changed = bool(email and email != current_email)
    if email_changed:
        if not is_valid_email_address(email):
            raise HTTPException(400, 'Enter a valid email.')
    with db() as c:
        c.execute('UPDATE users SET phone=? WHERE id=?', (x.phone.strip(), user['id']))
        if email_changed:
            if c.execute('SELECT 1 FROM users WHERE lower(email)=? AND id<>?', (email, user['id'])).fetchone():
                raise HTTPException(409, 'Unable to update email with that address.')
            c.execute('UPDATE users SET email=? WHERE id=?', (email, user['id']))
    return {'ok': True}


@app.get('/api/timetable')
def get_tt(user=Depends(auth)):
    if user.get('is_guest'):
        return {'term': 'Guest Session', 'schedule': {}, 'message': 'Guest users do not have a university timetable.', 'roll_number': 'GUEST', 'is_guest': True}
    rec = student_timetables().get(user['student_id'])
    if not rec:
        return {'term': 'Fall 2026', 'schedule': {}, 'message': 'No timetable found for this exact roll number.', 'roll_number': user['student_id']}
    schedule = normalize_timetable(rec.get('days', {}))
    with db() as c:
        sync_user_timetable(c, user['id'], schedule)
    return {'term': 'Fall 2026', 'schedule': schedule, 'source': 'Exact roll-number lookup in FAST Fall 2026 PDF', 'roll_number': user['student_id']}


@app.post('/api/permanent-match-preference')
def preference(x: Preference, user=Depends(auth)):
    with db() as c:
        c.execute('UPDATE users SET permanent_match_opt_in=? WHERE id=?', (int(x.enabled), user['id']))
    return {'enabled': x.enabled}


@app.get('/api/permanent-match-preference')
def get_preference(user=Depends(auth)):
    return {'enabled': bool(user.get('permanent_match_opt_in', 1))}


@app.post('/api/rides')
def create_ride(x: Ride, user=Depends(auth)):
    enforce_rate_limit('create-ride-user', str(user['id']), 10, 3600, 1800)
    if x.kind not in ('Permanent', 'Instant'):
        raise HTTPException(400, 'Choose Permanent or Instant.')
    if any(day not in WEEKDAYS for day in x.days) or len(set(x.days)) != len(x.days):
        raise HTTPException(400, 'Choose valid recurring days.')
    if x.kind == 'Permanent' and user.get('is_quick'):
        raise HTTPException(403, 'Permanent rides are available to verified FASTian accounts only.')
    if x.kind == 'Permanent' and (not x.days):
        raise HTTPException(400, 'Select recurring days.')
    if x.kind == 'Instant':
        if not x.travel_date:
            raise HTTPException(400, 'Select the ride date.')
        try:
            d = date.fromisoformat(x.travel_date)
        except Exception:
            raise HTTPException(400, 'Invalid ride date.')
        if d < date.today():
            raise HTTPException(400, 'Choose today or a future travel date.')
    stops = [str(v).strip() for v in x.route_stops if str(v).strip()]
    if any(len(v) > 150 for v in stops) or len({v.casefold() for v in stops}) != len(stops):
        raise HTTPException(400, 'Intermediate stops must be unique locations (max 150 characters each).')
    if any(v.casefold() in {x.origin.strip().casefold(), x.destination.strip().casefold()} for v in stops):
        raise HTTPException(400, 'A stop cannot duplicate the start or destination.')
    with db() as c:
        stop_prices = clean_stop_prices(stops, x.stop_prices, x.price)
        cur = c.execute('INSERT INTO rides(owner_id,kind,origin,destination,departure_time,travel_date,days_json,seats_total,price,vehicle,notes,created_at,return_time,route_stops_json,stop_prices_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (user['id'], x.kind, x.origin.strip(), x.destination.strip(), x.departure_time, x.travel_date, json.dumps(x.days), x.seats_total, x.price, x.vehicle.strip(), x.notes.strip(), stamp(), x.return_time, json.dumps(stops), json.dumps(stop_prices)))
        rid = cur.lastrowid
        ride_record = {
            'kind': x.kind,
            'origin': x.origin.strip(),
            'destination': x.destination.strip(),
            'departure_time': x.departure_time,
            'travel_date': x.travel_date,
            'days': x.days,
            'seats_total': x.seats_total,
            'price': x.price,
            'vehicle': x.vehicle.strip(),
            'notes': x.notes.strip(),
        }
        broadcast_email(
            c,
            'New ride offer on UniLift',
            'A community member is offering a ride on UniLift. Review the route and fare details below.',
            details=offered_ride_details(user['name'], ride_record, stops, stop_prices),
            exclude_user_id=user['id'],
            email_body='Someone in your community is offering a ride. Route, time, and fare details are below.',
        )
    return {'ok': True, 'ride_id': rid}


def ride_dict(c, r, viewer):
    x = dict(r)
    x['days'] = json.loads(x.pop('days_json') or '[]')
    x['route_stops'] = json.loads(x.pop('route_stops_json', '[]') or '[]')
    x['stop_prices'] = json.loads(x.pop('stop_prices_json', '{}') or '{}')
    x['route'] = [x['origin'], *x['route_stops'], x['destination']]
    x['available_seats'] = max(0, x['seats_total'] - (min([taken(c, x['id'], [d]) for d in x['days']] or [taken(c, x['id'])]) if x['kind'] == 'Permanent' else taken(c, x['id'])))
    x['max_day_seats'] = max([x['seats_total'] - taken(c, x['id'], [d]) for d in x['days']] or [x['available_seats']]) if x['kind'] == 'Permanent' else x['available_seats']
    owner = safe_user(c.execute('SELECT * FROM users WHERE id=?', (x['owner_id'],)).fetchone())
    x['owner'] = owner
    x['owner_name'] = owner['name']
    x.pop('owner_is_guest', None)
    x['is_connected'] = bool(c.execute('SELECT 1 FROM connections WHERE ride_id=? AND student_id=? AND active=1', (x['id'], viewer)).fetchone())
    return x


@app.get('/api/rides')
def list_rides(kind: Optional[str] = None, travel_date: Optional[str] = None,
               departure_time: Optional[str] = None, user=Depends(auth)):
    if kind not in (None, 'All', 'Permanent', 'Instant'):
        raise HTTPException(400, 'Ride type must be All, Instant or Permanent.')
    if travel_date:
        try:
            date.fromisoformat(travel_date)
        except ValueError:
            raise HTTPException(400, 'Travel date must use YYYY-MM-DD.')
    if departure_time and not re.match(r'^([01]\d|2[0-3]):[0-5]\d$', departure_time):
        raise HTTPException(400, 'Departure time must use HH:MM.')
    with db() as c:
        auto_archive_expired_rides(c)
        today_str = date.today().isoformat()
        sql = "SELECT r.*,u.name AS owner_name,u.is_guest AS owner_is_guest FROM rides r JOIN users u ON u.id=r.owner_id WHERE r.active=1 AND r.owner_id<>? AND (r.kind='Permanent' OR r.travel_date >= ?)"
        p = [user['id'], today_str]
        if kind in ('Permanent', 'Instant'):
            sql += ' AND r.kind=?'
            p.append(kind)
        if travel_date:
            sql += " AND r.kind='Instant' AND r.travel_date=?"
            p.append(travel_date)
        if departure_time:
            sql += ' AND r.departure_time=?'
            p.append(departure_time)
        rows = c.execute(sql + ' ORDER BY r.created_at DESC', p).fetchall()
        return [ride_dict(c, r, user['id']) for r in rows]


@app.get('/api/rides/recommended')
def recommended_rides(user=Depends(auth)):
    if user.get('is_guest') or not user.get('permanent_match_opt_in', 1):
        return []
    with db() as c:
        t = c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1', (user['id'],)).fetchone()
        if not t:
            return []
        schedule = json.loads(t['schedule_json'])
        first = {}
        for day, classes in schedule.items():
            valid = [z for z in classes if z.get('start')]
            if valid:
                first[day] = min(valid, key=lambda z: z['start'])['start']
        rows = c.execute("SELECT * FROM rides WHERE active=1 AND kind='Permanent' AND owner_id<>? ORDER BY created_at DESC", (user['id'],)).fetchall()
        out = []
        for row in rows:
            rd = json.loads(row['days_json'])
            fit = []
            try:
                dep = int(row['departure_time'].split(':')[0]) * 60 + int(row['departure_time'].split(':')[1])
            except Exception:
                continue
            for day in rd:
                if day not in first:
                    continue
                try:
                    cls = int(first[day].split(':')[0]) * 60 + int(first[day].split(':')[1])
                except Exception:
                    continue
                gap = cls - dep
                if 20 <= gap <= 180 and row['seats_total'] - taken(c, row['id'], [day]) > 0:
                    fit.append(day)
            if not fit:
                continue
            score = round(100 * len(fit) / max(1, len([d for d in rd if d in first])))
            item = ride_dict(c, row, user['id'])
            item['match_score'] = score
            item['match_days'] = fit
            item['match_note'] = 'Your class start is 20–180 minutes after this ride departure on these days.'
            out.append(item)
        return sorted(out, key=lambda z: (z['match_score'], z['created_at']), reverse=True)


@app.get('/api/my/rides')
def my_rides(user=Depends(auth)):
    with db() as c:
        auto_archive_expired_rides(c)
        rows = c.execute('SELECT * FROM rides WHERE owner_id=? ORDER BY created_at DESC', (user['id'],)).fetchall()
        out = []
        for r in rows:
            x = ride_dict(c, r, user['id'])
            x['requests'] = [
                mask_guest_fields(dict(q), 'sender_is_guest', 'name', 'student_id')
                for q in c.execute('SELECT q.*,u.name,u.student_id,u.is_guest AS sender_is_guest FROM requests q JOIN users u ON u.id=q.sender_id WHERE q.ride_id=? ORDER BY q.created_at DESC', (r['id'],)).fetchall()
            ]
            x['passengers'] = [
                mask_guest_fields(dict(cn), 'student_is_guest', 'name', 'student_id', 'department')
                for cn in c.execute('SELECT cn.*,u.id AS student_uid,u.name,u.student_id,u.phone,u.department,u.is_guest AS student_is_guest FROM connections cn JOIN users u ON u.id=cn.student_id WHERE cn.ride_id=? AND cn.active=1', (r['id'],)).fetchall()
            ]
            out.append(x)
        return out


@app.put('/api/rides/{rid}/route')
def update_ride_route(rid: int, x: RouteUpdate, user=Depends(auth)):
    stops = [str(v).strip() for v in x.route_stops if str(v).strip()]
    if len(stops) > 12 or any(len(v) > 150 for v in stops):
        raise HTTPException(400, 'Use up to 12 intermediate stops, each no longer than 150 characters.')
    if len({v.casefold() for v in stops}) != len(stops):
        raise HTTPException(400, 'Intermediate stops must be unique.')
    with db() as c:
        ride = c.execute('SELECT * FROM rides WHERE id=? AND owner_id=? AND active=1', (rid, user['id'])).fetchone()
        if not ride:
            raise HTTPException(404, 'Active ride not found or not owned by you.')
        if any(v.casefold() in {ride['origin'].casefold(), ride['destination'].casefold()} for v in stops):
            raise HTTPException(400, 'A stop cannot duplicate the start or destination.')
        new_route=[ride['origin'],*stops,ride['destination']]
        pending_or_confirmed=c.execute("SELECT pickup,dropoff FROM requests WHERE ride_id=? AND status IN ('Pending','Accepted') AND (pickup<>'' OR dropoff<>'')",(rid,)).fetchall()
        if any(q['pickup'] not in new_route or q['dropoff'] not in new_route or new_route.index(q['pickup'])>=new_route.index(q['dropoff']) for q in pending_or_confirmed):
            raise HTTPException(409,'This route change would invalidate an existing passenger pickup/drop-off. Resolve those requests first.')
        stop_prices = clean_stop_prices(stops, x.stop_prices, int(ride['price']))
        c.execute('UPDATE rides SET route_stops_json=?,stop_prices_json=? WHERE id=?', (json.dumps(stops), json.dumps(stop_prices), rid))
    return {'ok': True, 'route_stops': stops}


@app.post('/api/rides/{rid}/close')
def close_ride(rid: int, user=Depends(auth)):
    with db() as c:
        r = c.execute('SELECT * FROM rides WHERE id=? AND owner_id=?', (rid, user['id'])).fetchone()
        if not r:
            raise HTTPException(404, 'Ride not found or not owned by you.')
        if r['active']:
            c.execute('UPDATE rides SET active=0 WHERE id=?', (rid,))
            people = c.execute("""SELECT student_id AS uid FROM connections WHERE ride_id=? AND active=1
                UNION SELECT CASE WHEN request_type='Join' THEN sender_id ELSE recipient_id END
                FROM requests WHERE ride_id=? AND status='Pending'""", (rid, rid)).fetchall()
            for p in people:
                notify(c, p['uid'], 'Ride closed', f"The ride {r['origin']} → {r['destination']} has been closed by its owner.", email=True)
    return {'ok': True, 'message': 'Ride offer closed successfully.'}


@app.post('/api/rides/{rid}/request')
def request_join(rid: int, x: RequestBody, user=Depends(auth)):
    enforce_rate_limit('ride-action-user', str(user['id']), 30, 3600, 900)
    with db() as c:
        r = c.execute('SELECT * FROM rides WHERE id=? AND active=1', (rid,)).fetchone()
        if not r:
            raise HTTPException(404, 'Ride not found')
        if r['owner_id'] == user['id']:
            raise HTTPException(400, 'You own this ride.')
        if r['kind'] == 'Permanent':
            raise HTTPException(400, 'Permanent carpool requests are sent from a student profile after timetable matching. Use instant requests here.')
        if c.execute('SELECT 1 FROM connections WHERE ride_id=? AND student_id=? AND active=1', (rid, user['id'])).fetchone():
            raise HTTPException(409, 'You are already connected to this ride.')
        if r['kind'] == 'Instant' and r['travel_date'] < date.today().isoformat():
            raise HTTPException(400, 'Ride date has passed.')
        route = [r['origin'], *(json.loads(r['route_stops_json'] or '[]') if 'route_stops_json' in r.keys() else []), r['destination']]
        if x.pickup or x.dropoff:
            if not x.pickup or not x.dropoff or x.pickup not in route or x.dropoff not in route:
                raise HTTPException(400, 'Choose pickup and drop-off locations from this ride route.')
            if route.index(x.pickup) >= route.index(x.dropoff):
                raise HTTPException(400, 'Pickup must come before drop-off on the route.')
        elif len(route) > 2:
            raise HTTPException(400, 'Select your pickup and drop-off stops.')
        fare = fare_for(r, x.dropoff)
        requested_days = x.days or json.loads(r['days_json'])
        if any(day not in WEEKDAYS for day in requested_days):
            raise HTTPException(400, 'Choose valid recurring days.')
        if r['kind'] == 'Permanent' and (not set(requested_days).issubset(set(json.loads(r['days_json'])))):
            raise HTTPException(400, 'Requested days must be among the ride days.')
        if x.seats > r['seats_total'] - taken(c, rid, requested_days if r['kind'] == 'Permanent' else None):
            raise HTTPException(409, 'Not enough seats remain for the selected days.')
        if c.execute("SELECT 1 FROM requests WHERE ride_id=? AND sender_id=? AND status='Pending'", (rid, user['id'])).fetchone():
            raise HTTPException(409, 'You already have a pending request.')
        cur = c.execute("INSERT INTO requests(ride_id,sender_id,recipient_id,request_type,seats,message,days_json,status,created_at,updated_at,pickup,dropoff,fare) VALUES(?,?,?,?,?,?,?, 'Pending',?,?,?,?,?)", (rid, user['id'], r['owner_id'], 'Join', x.seats, x.message, json.dumps(requested_days), stamp(), stamp(), x.pickup, x.dropoff, fare))
        sender_label = 'Guest' if user.get('is_guest') else user['name']
        notify(c, r['owner_id'], 'New ride request', f"{sender_label} requested {x.pickup or r['origin']} → {x.dropoff or r['destination']} on your {r['kind'].lower()} ride. Estimated contribution: Rs {fare} per seat.", email=True, details=ride_details(sender_label, r, x.pickup, x.dropoff, requested_days, x.seats, fare), email_actions=email_request_actions(cur.lastrowid, r['owner_id']))
    return {'ok': True, 'request_id': cur.lastrowid, 'fare': fare, 'message': 'Request sent to the ride owner.'}


@app.post('/api/rides/{rid}/invite/{student_id}')
def invite(rid: int, student_id: int, x: RequestBody, user=Depends(auth)):
    enforce_rate_limit('ride-action-user', str(user['id']), 30, 3600, 900)
    with db() as c:
        r = c.execute('SELECT * FROM rides WHERE id=? AND owner_id=? AND active=1', (rid, user['id'])).fetchone()
        if not r:
            raise HTTPException(404, 'Your active ride was not found.')
        if r['kind'] == 'Permanent' and user.get('is_quick'):
            raise HTTPException(403, 'Permanent matching is available to verified FASTian accounts only.')
        if student_id == user['id']:
            raise HTTPException(400, 'You cannot invite yourself.')
        if c.execute('SELECT 1 FROM connections WHERE ride_id=? AND student_id=? AND active=1', (rid, student_id)).fetchone():
            raise HTTPException(409, 'This student is already connected to this ride.')
        s = c.execute('SELECT * FROM users WHERE id=?', (student_id,)).fetchone()
        if not s:
            raise HTTPException(404, 'Student not found.')
        if r['kind'] == 'Permanent' and s['is_quick']:
            raise HTTPException(400, 'Permanent matching is available to verified FASTian accounts only.')
        route = [r['origin'], *(json.loads(r['route_stops_json'] or '[]') if 'route_stops_json' in r.keys() else []), r['destination']]
        if x.pickup or x.dropoff:
            if not x.pickup or not x.dropoff or x.pickup not in route or x.dropoff not in route:
                raise HTTPException(400, 'Choose pickup and drop-off locations from this ride route.')
            if route.index(x.pickup) >= route.index(x.dropoff):
                raise HTTPException(400, 'Pickup must come before drop-off on the route.')
        elif len(route) > 2:
            raise HTTPException(400, 'Select your pickup and drop-off stops.')
        requested_days = x.days or json.loads(r['days_json'])
        if r['kind'] == 'Permanent' and (not set(requested_days).issubset(set(json.loads(r['days_json'])))):
            raise HTTPException(400, 'Choose days within the recurring ride schedule.')
        if x.seats > r['seats_total'] - taken(c, rid, requested_days if r['kind'] == 'Permanent' else None):
            raise HTTPException(409, 'Not enough unreserved seats for those days.')
        if c.execute("SELECT 1 FROM requests WHERE ride_id=? AND sender_id=? AND recipient_id=? AND request_type='Invite' AND status='Pending'", (rid, user['id'], student_id)).fetchone():
            raise HTTPException(409, 'You already have a pending invitation for this student on this ride.')
        fare = fare_for(r, x.dropoff)
        cur = c.execute("INSERT INTO requests(ride_id,sender_id,recipient_id,request_type,seats,message,days_json,status,created_at,updated_at,pickup,dropoff,fare) VALUES(?,?,?,?,?,?,?, 'Pending',?,?,?,?,?)", (rid, user['id'], student_id, 'Invite', x.seats, x.message, json.dumps(requested_days), stamp(), stamp(), x.pickup, x.dropoff, fare))
        sender_label = 'Guest' if user.get('is_guest') else user['name']
        notify(c, student_id, 'UniLift ride invitation', f"{sender_label} invited you to join a ride.", email=True, details=ride_details(sender_label, r, x.pickup, x.dropoff, requested_days, x.seats, fare))
    return {'ok': True, 'request_id': cur.lastrowid}


@app.post('/api/passenger-requests')
def create_passenger_request(x: PassengerRequestBody, user=Depends(auth)):
    enforce_rate_limit('create-preq-user', str(user['id']), 10, 3600, 1800)
    try:
        d = date.fromisoformat(x.travel_date)
    except ValueError:
        raise HTTPException(400, 'Choose a valid travel date.')
    if d < date.today():
        raise HTTPException(400, 'Choose today or a future travel date.')
    if x.origin.strip().lower() == x.destination.strip().lower():
        raise HTTPException(400, 'Pickup and destination must be different.')
    with db() as c:
        cur = c.execute('INSERT INTO passenger_requests(requester_id,origin,destination,travel_date,departure_time,seats,budget,message,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)', (user['id'], x.origin.strip(), x.destination.strip(), x.travel_date, x.departure_time, x.seats, x.budget, x.message.strip(), 'Open', stamp()))
        broadcast_email(
            c,
            'Passenger ride request published',
            'A student published a ride request on UniLift.',
            details=[
                ('Posted by', user['name']),
                ('Pickup', x.origin.strip()),
                ('Destination', x.destination.strip()),
                ('Travel date', x.travel_date),
                ('Departure time', x.departure_time),
                ('Seats needed', x.seats),
                ('Budget per seat', f'Rs {x.budget}' if x.budget > 0 else 'Flexible'),
                ('Message', x.message.strip() or 'No extra message'),
            ],
            exclude_user_id=user['id'],
            email_body='A new passenger ride request has been published. Trip details are below.',
        )
    return {'ok': True, 'request_id': cur.lastrowid, 'message': 'Your passenger request is visible to UniLift students.'}


@app.get('/api/passenger-requests')
def list_passenger_requests(user=Depends(auth)):
    with db() as c:
        cleanup_stale_guests(c)
        rows = c.execute("SELECT p.*,u.name AS requester_name,u.student_id AS requester_roll,u.department AS requester_department,u.is_guest AS requester_is_guest FROM passenger_requests p JOIN users u ON u.id=p.requester_id WHERE p.status='Open' OR p.requester_id=? ORDER BY p.created_at DESC", (user['id'],)).fetchall()
        return [
            mask_guest_fields({**dict(r), 'is_mine': r['requester_id'] == user['id']}, 'requester_is_guest', 'requester_name', 'requester_roll', 'requester_department')
            for r in rows
        ]


@app.post('/api/passenger-requests/{request_id}/cancel')
def cancel_passenger_request(request_id: int, user=Depends(auth)):
    with db() as c:
        row = c.execute('SELECT * FROM passenger_requests WHERE id=?', (request_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Passenger request not found.')
        if row['requester_id'] != user['id']:
            raise HTTPException(403, 'Only the student who posted this request can cancel it.')
        if row['status'] != 'Open':
            raise HTTPException(409, 'This request is no longer open.')
        c.execute("UPDATE passenger_requests SET status='Cancelled' WHERE id=?", (request_id,))
    return {'ok': True, 'status': 'Cancelled'}


def format_request_row(q, user_id):
    x = dict(q)
    x['requested_days'] = json.loads(x.pop('days_json') or '[]')
    x['days'] = json.loads(x.pop('ride_days_json') or '[]')
    mask_guest_fields(x, 'sender_is_guest', 'sender_name', 'sender_roll')
    mask_guest_fields(x, 'recipient_is_guest', 'recipient_name', 'recipient_roll')
    x['box'] = 'sent' if x['sender_id'] == user_id and x['request_type'] == 'Join' else 'received' if x['recipient_id'] == user_id and x['request_type'] == 'Join' else 'invitations' if x['recipient_id'] == user_id else 'sent'
    x['partner_suggestion'] = None
    if x['kind'] == 'Instant' and x['recipient_id'] == user_id and not x.get('sender_is_guest') and not x.get('recipient_is_guest'):
        with db() as c:
            profiles=c.execute('SELECT id,is_quick,permanent_match_opt_in FROM users WHERE id IN (?,?)',(x['sender_id'],x['recipient_id'])).fetchall()
            eligible={z['id']:z for z in profiles}
            if len(eligible)==2 and all(not z['is_quick'] and z['permanent_match_opt_in'] for z in eligible.values()):
                schedules={}
                for uid in (x['sender_id'],x['recipient_id']):
                    tr=c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1',(uid,)).fetchone()
                    if tr:schedules[uid]=json.loads(tr['schedule_json'] or '{}')
                if len(schedules)==2:
                    score,shared=_partner_compatibility(schedules[x['sender_id']],schedules[x['recipient_id']])
                    if shared:x['partner_suggestion']={'compatibility':score,'shared_days':shared}
    return x


@app.get('/api/requests')
def requests(user=Depends(auth)):
    with db() as c:
        cleanup_stale_guests(c)
        rows = c.execute('SELECT q.*,r.kind,r.origin,r.destination,r.departure_time,r.travel_date,r.days_json AS ride_days_json,r.seats_total,r.price,r.return_time, su.name sender_name,su.student_id sender_roll,su.is_guest sender_is_guest,ru.name recipient_name,ru.student_id recipient_roll,ru.is_guest recipient_is_guest FROM requests q JOIN rides r ON r.id=q.ride_id JOIN users su ON su.id=q.sender_id JOIN users ru ON ru.id=q.recipient_id WHERE q.sender_id=? OR q.recipient_id=? ORDER BY q.created_at DESC', (user['id'], user['id'])).fetchall()
        return [format_request_row(q, user['id']) for q in rows]


@app.post('/api/requests/{qid}/decision')
def decision(qid: int, x: Decision, user=Depends(auth)):
    if x.decision not in ('Accepted', 'Declined', 'Cancelled'):
        raise HTTPException(400, 'Invalid decision.')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        q = c.execute('SELECT * FROM requests WHERE id=?', (qid,)).fetchone()
        if not q:
            raise HTTPException(404, 'Request not found.')
        allowed = q['recipient_id'] == user['id'] and x.decision in ('Accepted', 'Declined') or (q['sender_id'] == user['id'] and x.decision == 'Cancelled')
        if not allowed:
            raise HTTPException(403, 'You cannot take this action.')
        if q['status'] != 'Pending':
            raise HTTPException(409, 'This request is no longer pending.')
        if x.decision == 'Accepted':
            r = c.execute('SELECT * FROM rides WHERE id=?', (q['ride_id'],)).fetchone()
            reqdays = json.loads(q['days_json'] or '[]')
            if q['seats'] > r['seats_total'] - taken(c, q['ride_id'], reqdays if r['kind'] == 'Permanent' else None):
                raise HTTPException(409, 'Not enough seats remain for those days. Another request may have taken them.')
            owner = r['owner_id']
            student = q['sender_id'] if q['request_type'] == 'Join' else q['recipient_id']
            c.execute('UPDATE requests SET status=?,updated_at=? WHERE id=?', ('Accepted', stamp(), qid))
            c.execute('INSERT OR IGNORE INTO connections(ride_id,owner_id,student_id,request_id,seats,kind,days_json,created_at,fare) VALUES(?,?,?,?,?,?,?,?,?)', (q['ride_id'], owner, student, qid, q['seats'], r['kind'], json.dumps(reqdays or json.loads(r['days_json'])), stamp(), int(q['fare'] or r['price'])))
            contact = c.execute('SELECT name,phone FROM users WHERE id=?', (user['id'],)).fetchone()
            number = f" Contact {contact['name']}: {contact['phone']}" if contact['phone'] else ''
            notify(c, q['sender_id'], 'Ride confirmed', 'Your UniLift ride is approved. Your profiles are now connected for this booking.' + number, email=True,
                   details=ride_details(contact['name'], r, q['pickup'], q['dropoff'], reqdays or json.loads(r['days_json']), q['seats'], int(q['fare'] or r['price'])),
                   phone=contact['phone'] or '', email_body='Your UniLift ride is approved. Your booking details are below.')
        else:
            c.execute('UPDATE requests SET status=?,updated_at=? WHERE id=?', (x.decision, stamp(), qid))
            if x.decision == 'Cancelled':
                notify(c, q['recipient_id'], 'Ride request update', f"{user['name']} cancelled their ride {'invitation' if q['request_type'] == 'Invite' else 'request'}.", email=True)
            else:
                what = 'invitation' if q['request_type'] == 'Invite' else 'request'
                notify(c, q['sender_id'], 'Ride request update', f'Your {what} was {x.decision.lower()}.', email=True)
    return {'ok': True, 'status': x.decision, 'connected': x.decision == 'Accepted'}


@app.get('/email/request/{token}')
def email_request_confirmation(token: str):
    payload = verify_email_request_token(token)
    if not payload:
        return HTMLResponse('<h2>This link is invalid or has expired.</h2><p>Please open UniLift to manage the request.</p>', status_code=400)

    decision = 'approve' if payload['decision'] == 'Accepted' else 'decline'
    response = (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>Confirm ride request</title></head>'
        '<body><main><h2>Confirm ride request</h2>'
        f'<p>Click below to {decision} this ride request.</p>'
        f'<form method="post" action="/email/request/{escape(token, quote=True)}">'
        f'<button type="submit">{escape(payload["decision"])}</button></form></main></body></html>'
    )
    return HTMLResponse(
        response,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
    )


@app.post('/email/request/{token}')
def email_request_decision(token: str):
    payload = verify_email_request_token(token)
    if not payload:
        return HTMLResponse('<h2>This link is invalid or has expired.</h2><p>Please open UniLift to manage the request.</p>', status_code=400)

    qid = int(payload['request_id'])
    owner_id = int(payload['owner_id'])
    action = payload['decision']

    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        q = c.execute('SELECT * FROM requests WHERE id=?', (qid,)).fetchone()
        if not q:
            return HTMLResponse('<h2>Request not found.</h2>', status_code=404)
        if q['recipient_id'] != owner_id:
            return HTMLResponse('<h2>This link is not valid for this request.</h2>', status_code=403)
        if q['status'] != 'Pending':
            status = escape(q['status'])
            return HTMLResponse(
                f'<h2>This request is already {status.lower()}.</h2>'
                '<p>No further changes were made.</p>',
                status_code=409,
            )

        if action == 'Accepted':
            r = c.execute('SELECT * FROM rides WHERE id=?', (q['ride_id'],)).fetchone()
            if not r:
                return HTMLResponse('<h2>The ride is no longer available.</h2>', status_code=404)
            reqdays = json.loads(q['days_json'] or '[]')
            if q['seats'] > r['seats_total'] - taken(c, q['ride_id'], reqdays if r['kind'] == 'Permanent' else None):
                c.execute('UPDATE requests SET status=?,updated_at=? WHERE id=?', ('Declined', stamp(), qid))
                notify(c, q['sender_id'], 'Ride request declined', 'Your ride request could not be approved because no seats remain.', email=True)
                return HTMLResponse('<h2>No seats remain.</h2><p>The request was declined automatically.</p>', status_code=409)

            owner = r['owner_id']
            student = q['sender_id'] if q['request_type'] == 'Join' else q['recipient_id']
            c.execute('UPDATE requests SET status=?,updated_at=? WHERE id=?', ('Accepted', stamp(), qid))
            c.execute(
                'INSERT OR IGNORE INTO connections(ride_id,owner_id,student_id,request_id,seats,kind,days_json,created_at,fare) '
                'VALUES(?,?,?,?,?,?,?,?,?)',
                (q['ride_id'], owner, student, qid, q['seats'], r['kind'],
                 json.dumps(reqdays or json.loads(r['days_json'])), stamp(),
                 int(q['fare'] or r['price'])),
            )
            contact = c.execute('SELECT name,phone FROM users WHERE id=?', (owner_id,)).fetchone()
            number = f" Contact {contact['name']}: {contact['phone']}" if contact and contact['phone'] else ''
            notify(
                c, q['sender_id'], 'Ride confirmed',
                'Your UniLift ride is approved. Your profiles are now connected for this booking.' + number,
                email=True,
                details=ride_details(contact['name'] if contact else 'Ride owner', r, q['pickup'], q['dropoff'],
                                     reqdays or json.loads(r['days_json']), q['seats'],
                                     int(q['fare'] or r['price'])),
                phone=contact['phone'] if contact and contact['phone'] else '',
                email_body='Your UniLift ride is approved. Your booking details are below.',
            )
            title = 'Ride approved'
            message = 'The passenger has been notified and the ride is now confirmed.'
        else:
            c.execute('UPDATE requests SET status=?,updated_at=? WHERE id=?', ('Declined', stamp(), qid))
            what = 'invitation' if q['request_type'] == 'Invite' else 'request'
            notify(c, q['sender_id'], 'Ride request update', f'Your {what} was declined.', email=True)
            title = 'Ride request declined'
            message = 'The passenger has been notified.'

    page = (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>UniLift</title></head>'
        '<body style="margin:0;background:#eef2ef;font-family:Arial,sans-serif;color:#17231c">'
        '<div style="max-width:520px;margin:48px auto;padding:28px;background:white;'
        'border-radius:16px;border:1px solid #e3e9e3;text-align:center">'
        '<div style="font-size:24px;font-weight:800;color:#276b22">UniLift</div>'
        f'<h2 style="margin-top:24px">{escape(title)}</h2>'
        f'<p style="line-height:1.6;color:#435047">{escape(message)}</p>'
        '</div></body></html>'
    )
    return HTMLResponse(page)


@app.get('/api/connections')
def connections(user=Depends(auth)):
    with db() as c:
        auto_archive_expired_rides(c)
        rows = c.execute('SELECT cn.*,r.origin,r.destination,r.departure_time,r.travel_date,r.return_time,r.price,COALESCE(cn.fare,r.price) AS fare,r.kind,r.seats_total,cn.days_json,u.name,u.student_id,u.department,u.phone,u.is_guest AS other_is_guest,u.id AS other_id FROM connections cn JOIN rides r ON r.id=cn.ride_id JOIN users u ON u.id=CASE WHEN cn.owner_id=? THEN cn.student_id ELSE cn.owner_id END WHERE (cn.owner_id=? OR cn.student_id=?) AND cn.active=1 ORDER BY cn.created_at DESC', (user['id'], user['id'], user['id'])).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item['is_guest'] = bool(item.get('other_is_guest', 0))
            mask_guest_fields(item, 'other_is_guest', 'name', 'student_id', 'department')
            item['days'] = json.loads(item.get('days_json') or '[]')
            item['phone'] = item.get('phone') or ''
            item['department'] = item.get('department') or ''
            item['my_role'] = 'Host (Driver)' if r['owner_id'] == user['id'] else 'Passenger'
            out.append(item)
        return out


@app.post('/api/connections/{cn_id}/complete')
def complete_connection(cn_id: int, user=Depends(auth)):
    with db() as c:
        cn = c.execute('SELECT * FROM connections WHERE id=?', (cn_id,)).fetchone()
        if not cn:
            raise HTTPException(404, 'Connection not found.')
        if cn['owner_id'] != user['id'] and cn['student_id'] != user['id']:
            raise HTTPException(403, 'Not authorized.')
        c.execute('UPDATE connections SET active=0 WHERE id=?', (cn_id,))
        other_active = c.execute('SELECT 1 FROM connections WHERE ride_id=? AND active=1', (cn['ride_id'],)).fetchone()
        if not other_active:
            c.execute('UPDATE rides SET active=0 WHERE id=?', (cn['ride_id'],))
        other_user = cn['owner_id'] if user['id'] == cn['student_id'] else cn['student_id']
        notify(c, other_user, 'Ride Completed', 'Your ride has been marked as completed and moved to history.', email=True)
    return {'ok': True, 'message': 'Ride completed and moved to history!'}


@app.get('/api/students/{student_id}')
def student_profile(student_id: int, user=Depends(auth)):
    viewer_unverified = bool(user.get('is_guest') or user.get('is_quick'))
    with db() as c:
        cleanup_stale_guests(c)
        u = c.execute(
            'SELECT id,name,student_id,department,phone,COALESCE(permanent_match_opt_in,1) AS permanent_match_opt_in,'
            'COALESCE(is_guest,0) AS is_guest,COALESCE(is_quick,0) AS is_quick FROM users WHERE id=?',
            (student_id,),
        ).fetchone()
        if not u:
            raise HTTPException(404, 'Student not found.')
        is_connected = _has_active_relationship(c, user['id'], student_id)
        phone = u['phone'] if is_connected else ''
        if u['is_guest']:
            return {
                'id': u['id'],
                'name': 'Guest',
                'student_id': 'GUEST',
                'department': 'Temporary Guest',
                'phone': phone,
                'is_connected': is_connected,
                'is_guest': True,
                'schedule': {},
                'today': datetime.now().strftime('%A'),
            }
        if u['is_quick']:
            return {'id':u['id'],'name':u['name'],'student_id':'COMMUNITY ACCOUNT','department':u['department'] or 'Community member','phone':phone,'is_connected':is_connected,'is_guest':False,'is_quick':True,'schedule':{},'today':datetime.now().strftime('%A')}
        can_view_schedule = (
            user['id'] == student_id
            or (
                not viewer_unverified
                and (bool(u['permanent_match_opt_in']) or _has_pending_or_active_relationship(c, user['id'], student_id))
            )
        )
        schedule = {}
        compatibility = None
        shared_days = []
        if can_view_schedule:
            rec = student_timetables().get(u['student_id'], {})
            schedule = normalize_timetable(rec.get('days', {}))
            own_row = c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1', (user['id'],)).fetchone()
            if own_row and schedule:
                compatibility, shared_days = _partner_compatibility(json.loads(own_row['schedule_json'] or '{}'), schedule)
        visible_sid = u['student_id'] if (user['id'] == student_id or not viewer_unverified or is_connected) else 'VERIFIED MEMBER'
    return {
        'id': u['id'],
        'name': u['name'],
        'student_id': visible_sid,
        'department': u['department'],
        'is_quick': False,
        'is_guest': False,
        'phone': phone,
        'is_connected': is_connected,
        'schedule': schedule,
        'today': datetime.now().strftime('%A'),
        'compatibility': compatibility,
        'shared_days': shared_days,
    }


@app.get('/api/discover/students')
def discover(q: str = '', user=Depends(auth)):
    viewer_unverified = bool(user.get('is_guest') or user.get('is_quick'))
    with db() as c:
        cleanup_stale_guests(c)
        if viewer_unverified:
            rows = c.execute(
                "SELECT id,name,CASE WHEN COALESCE(is_quick,0)=1 THEN 'COMMUNITY ACCOUNT' ELSE 'VERIFIED MEMBER' END AS student_id,"
                "department,COALESCE(is_quick,0) AS is_quick FROM users "
                "WHERE id<>? AND COALESCE(is_guest,0)=0 AND (name LIKE ? OR department LIKE ?) ORDER BY name LIMIT 50",
                (user['id'], f'%{q}%', f'%{q}%'),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id,name,CASE WHEN COALESCE(is_quick,0)=1 THEN 'COMMUNITY ACCOUNT' ELSE student_id END AS student_id,"
                "department,COALESCE(is_quick,0) AS is_quick FROM users "
                "WHERE id<>? AND COALESCE(is_guest,0)=0 AND (name LIKE ? OR student_id LIKE ? OR department LIKE ?) ORDER BY name LIMIT 50",
                (user['id'], f'%{q}%', f'%{q}%', f'%{q}%'),
            ).fetchall()
        return [dict(r) for r in rows]


@app.get('/api/notifications')
def notifications(user=Depends(auth)):
    with db() as c:
        return [dict(r) for r in c.execute('SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 30', (user['id'],)).fetchall()]


@app.post('/api/notifications/{notification_id}/read')
def mark_notification_read(notification_id:int,user=Depends(auth)):
    with db() as c:
        cur=c.execute('UPDATE notifications SET read=1 WHERE id=? AND user_id=?',(notification_id,user['id']))
        if cur.rowcount==0: raise HTTPException(404,'Notification not found.')
    return {'ok':True}


@app.post('/api/notifications/read-all')
def mark_all_notifications_read(user=Depends(auth)):
    with db() as c: c.execute('UPDATE notifications SET read=1 WHERE user_id=?',(user['id'],))
    return {'ok':True}


@app.get('/api/sync')
def sync_updates(user=Depends(auth)):
    """Small consolidated refresh payload for near-real-time inbox updates."""
    with db() as c:
        cleanup_stale_guests(c)
        ride_rows = c.execute('''SELECT q.*,r.kind,r.origin,r.destination,r.departure_time,r.travel_date,
            r.days_json AS ride_days_json,r.seats_total,r.price,r.return_time,
            su.name AS sender_name,su.student_id AS sender_roll,su.is_guest AS sender_is_guest,
            ru.name AS recipient_name,ru.student_id AS recipient_roll,ru.is_guest AS recipient_is_guest
            FROM requests q JOIN rides r ON r.id=q.ride_id
            JOIN users su ON su.id=q.sender_id JOIN users ru ON ru.id=q.recipient_id
            WHERE q.sender_id=? OR q.recipient_id=? ORDER BY q.created_at DESC LIMIT 100''',
            (user['id'], user['id'])).fetchall()
        request_items = [format_request_row(row, user['id']) for row in ride_rows]
        passenger_rows = c.execute('''SELECT p.*,u.name AS requester_name,u.student_id AS requester_roll,
            u.department AS requester_department,u.is_guest AS requester_is_guest FROM passenger_requests p JOIN users u ON u.id=p.requester_id
            WHERE p.status='Open' OR p.requester_id=? ORDER BY p.created_at DESC LIMIT 100''', (user['id'],)).fetchall()
        passenger_items = [
            mask_guest_fields({**dict(r), 'is_mine': r['requester_id'] == user['id']}, 'requester_is_guest', 'requester_name', 'requester_roll', 'requester_department')
            for r in passenger_rows
        ]
        notice_rows = c.execute('SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 20', (user['id'],)).fetchall()
        banner = get_site_banner(c)
    return {'requests': request_items, 'passenger_requests': passenger_items, 'notifications': [dict(n) for n in notice_rows], 'banner': banner, 'server_time': stamp()}


@app.get('/api/public/rides')
def public_rides(kind: Optional[str] = None, user=Depends(auth)):
    with db() as c:
        auto_archive_expired_rides(c)
        today_str = date.today().isoformat()
        sql = "SELECT r.*,u.name AS owner_name,u.is_guest AS owner_is_guest FROM rides r JOIN users u ON u.id=r.owner_id WHERE r.active=1 AND (r.kind='Permanent' OR r.travel_date >= ?)"
        params = [today_str]
        if kind in ('Permanent', 'Instant'):
            sql += ' AND r.kind=?'
            params.append(kind)
        rows = c.execute(sql + ' ORDER BY r.created_at DESC LIMIT 60', params).fetchall()
        result = []
        for row in rows:
            days_list = json.loads(row['days_json'] or '[]')
            avail = max(0, row['seats_total'] - (min([taken(c, row['id'], [d]) for d in days_list] or [taken(c, row['id'])]) if row['kind'] == 'Permanent' else taken(c, row['id'])))
            max_day = max([row['seats_total'] - taken(c, row['id'], [d]) for d in days_list] or [avail]) if row['kind'] == 'Permanent' else avail
            result.append({
                'id': row['id'], 'kind': row['kind'], 'origin': row['origin'],
                'destination': row['destination'], 'route_stops': json.loads(row['route_stops_json'] or '[]') if 'route_stops_json' in row.keys() else [], 'route': [row['origin'], *(json.loads(row['route_stops_json'] or '[]') if 'route_stops_json' in row.keys() else []), row['destination']], 'departure_time': row['departure_time'],
                'return_time': row['return_time'] or '',
                'travel_date': row['travel_date'], 'days': days_list,
                'seats_total': row['seats_total'],
                'available_seats': avail,
                'max_day_seats': max_day,
                'price': row['price'],
                'vehicle': row['vehicle'] or '', 'notes': row['notes'] or '',
                'owner_name': 'Guest' if row['owner_is_guest'] else row['owner_name']
            })
        return result


@app.get('/api/public/passenger-requests')
def public_passenger_requests(user=Depends(auth)):
    with db() as c:
        cleanup_stale_guests(c)
        rows = c.execute("SELECT p.id,p.origin,p.destination,p.travel_date,p.departure_time,p.seats,p.budget,p.message,p.status,u.name AS requester_name,u.department AS requester_department,u.is_guest AS requester_is_guest FROM passenger_requests p JOIN users u ON u.id=p.requester_id WHERE p.status='Open' ORDER BY p.created_at DESC LIMIT 60").fetchall()
        return [
            mask_guest_fields(dict(r), 'requester_is_guest', 'requester_name', dept_key='requester_department')
            for r in rows
        ]


@app.get('/api/health')
def health():
    return {'status': 'ok', 'app': 'UniLift', 'version': '3.0.3'}


@app.get('/api/my/offers')
def my_offers(user=Depends(auth)):
    with db() as c:
        cleanup_stale_guests(c)
        rows = c.execute('SELECT * FROM rides WHERE owner_id=? AND active=1 ORDER BY created_at DESC', (user['id'],)).fetchall()
        return [ride_dict(c, r, user['id']) for r in rows]


@app.get('/api/rides/history')
def ride_history(user=Depends(auth)):
    with db() as c:
        auto_archive_expired_rides(c)
        today_str = date.today().isoformat()
        rows = c.execute("""
            SELECT DISTINCT r.*, u.name AS owner_name, u.phone AS owner_phone, u.is_guest AS owner_is_guest,
            CASE WHEN r.owner_id=? THEN 'Offered' ELSE 'Joined' END AS relation
            FROM rides r
            JOIN users u ON u.id=r.owner_id
            LEFT JOIN connections cn ON cn.ride_id=r.id
            WHERE (r.owner_id=? OR cn.student_id=?)
              AND (r.active=0 OR (r.kind='Instant' AND r.travel_date < ?) OR (cn.id IS NOT NULL AND cn.active=0))
            ORDER BY r.travel_date DESC, r.created_at DESC
        """, (user['id'], user['id'], user['id'], today_str)).fetchall()
        out = []
        for r in rows:
            item = ride_dict(c, r, user['id'])
            item['relation'] = r['relation']
            item['owner_phone'] = None
            if r['owner_id'] == user['id']:
                parts = c.execute('SELECT u.id,u.name,u.student_id,u.department,u.phone,u.is_guest,cn.seats FROM connections cn JOIN users u ON u.id=cn.student_id WHERE cn.ride_id=?', (r['id'],)).fetchall()
                sanitized_parts = []
                for p in parts:
                    pd = dict(p)
                    if not _has_active_relationship(c, user['id'], int(pd['id'])):
                        pd['phone'] = ''
                    sanitized_parts.append(mask_guest_fields(pd, 'is_guest', 'name', 'student_id', 'department'))
                item['participants'] = sanitized_parts
            else:
                cn = c.execute('SELECT * FROM connections WHERE ride_id=? AND student_id=?', (r['id'], user['id'])).fetchone()
                item['reserved_seats'] = cn['seats'] if cn else 0
                item['owner_phone'] = r['owner_phone'] if (cn and _has_active_relationship(c, user['id'], int(r['owner_id']))) else None
            out.append(item)
        return out


def _schedule_summary(schedule):
    summary = {}
    for day, classes in (schedule or {}).items():
        valid = [x for x in classes if x.get('start') and x.get('end')]
        if not valid:
            continue
        try:
            first = min(valid, key=lambda x: x['start'])['start']
            last = max(valid, key=lambda x: x['end'])['end']
            summary[day] = (first, last)
        except Exception:
            continue
    return summary


def _partner_compatibility(a, b):
    sa, sb = _schedule_summary(a), _schedule_summary(b)
    shared = sorted(set(sa).intersection(sb), key=lambda d: ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'].index(d) if d in ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'] else 99)
    if not shared:
        return 0, []
    def mins(v):
        h, m = v.split(':')[:2]
        return int(h)*60+int(m)
    compatible=[]
    for day in shared:
        try:
            # Broad commute overlap: first-class starts within 120 minutes and last-class ends within 180 minutes.
            if abs(mins(sa[day][0])-mins(sb[day][0])) <= 120 and abs(mins(sa[day][1])-mins(sb[day][1])) <= 180:
                compatible.append(day)
        except Exception:
            pass
    score = round(100*len(compatible)/max(1,len(set(sa).union(sb))))
    return score, compatible


@app.get('/api/permanent-partners/matches')
def permanent_partner_matches(user=Depends(auth)):
    if user.get('is_guest') or user.get('is_quick'):
        raise HTTPException(403, 'Permanent partner matching is available to verified FASTian accounts only.')
    if not user.get('permanent_match_opt_in', 1):
        return []
    with db() as c:
        own = c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1',(user['id'],)).fetchone()
        if not own:
            return []
        own_schedule=json.loads(own['schedule_json'] or '{}')
        rows=c.execute('''SELECT u.id,u.name,u.student_id,u.department,t.schedule_json
            FROM users u JOIN timetable t ON t.user_id=u.id
            WHERE u.id<>? AND COALESCE(u.is_guest,0)=0 AND COALESCE(u.is_quick,0)=0
            AND COALESCE(u.permanent_match_opt_in,1)=1
            AND t.id=(SELECT MAX(t2.id) FROM timetable t2 WHERE t2.user_id=u.id)''',(user['id'],)).fetchall()
        out=[]
        for r in rows:
            score, shared=_partner_compatibility(own_schedule,json.loads(r['schedule_json'] or '{}'))
            if not shared:
                continue
            sent=c.execute('SELECT status FROM permanent_partner_requests WHERE sender_id=? AND recipient_id=?',(user['id'],r['id'])).fetchone()
            received=c.execute('SELECT status FROM permanent_partner_requests WHERE sender_id=? AND recipient_id=?',(r['id'],user['id'])).fetchone()
            connected=c.execute('SELECT 1 FROM permanent_partners WHERE active=1 AND ((user_one=? AND user_two=?) OR (user_one=? AND user_two=?))',(user['id'],r['id'],r['id'],user['id'])).fetchone()
            out.append({'id':r['id'],'name':r['name'],'student_id':r['student_id'],'department':r['department'],'compatibility':score,'shared_days':shared,'request_status':sent['status'] if sent else (('Incoming '+received['status']) if received else ''),'connected':bool(connected)})
        return sorted(out,key=lambda x:(x['compatibility'],len(x['shared_days'])),reverse=True)


@app.post('/api/permanent-partners/requests/{student_id}')
def create_permanent_partner_request(student_id:int,x:PartnerRequestBody,user=Depends(auth)):
    enforce_rate_limit('ride-action-user', str(user['id']), 30, 3600, 900)
    if user.get('is_guest') or user.get('is_quick'):
        raise HTTPException(403,'Permanent partner matching is available to verified FASTian accounts only.')
    if student_id==user['id']:
        raise HTTPException(400,'You cannot send a partner request to yourself.')
    with db() as c:
        target=c.execute('SELECT id,name,is_guest,is_quick,permanent_match_opt_in FROM users WHERE id=?',(student_id,)).fetchone()
        if not target or target['is_guest'] or target['is_quick']:
            raise HTTPException(404,'Verified student not found.')
        if not target['permanent_match_opt_in']:
            raise HTTPException(409,'This student is not currently visible for permanent matching.')
        a=c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1',(user['id'],)).fetchone()
        b=c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1',(student_id,)).fetchone()
        if not a or not b:
            raise HTTPException(400,'Both students need an available timetable for matching.')
        score,shared=_partner_compatibility(json.loads(a['schedule_json'] or '{}'),json.loads(b['schedule_json'] or '{}'))
        if not shared:
            raise HTTPException(409,'No compatible shared university days were found.')
        existing=c.execute('SELECT id,status FROM permanent_partner_requests WHERE sender_id=? AND recipient_id=?',(user['id'],student_id)).fetchone()
        if existing and existing['status']=='Pending':
            raise HTTPException(409,'You already have a pending request with this student.')
        if existing:
            active=c.execute('SELECT 1 FROM permanent_partners WHERE active=1 AND ((user_one=? AND user_two=?) OR (user_one=? AND user_two=?))',(user['id'],student_id,student_id,user['id'])).fetchone()
            if active:
                raise HTTPException(409,'You are already permanent partners.')
            c.execute("UPDATE permanent_partner_requests SET message=?,shared_days_json=?,compatibility=?,status='Pending',created_at=?,updated_at=? WHERE id=?",(x.message,json.dumps(shared),score,stamp(),stamp(),existing['id']))
            request_id=existing['id']
        else:
            cur=c.execute("INSERT INTO permanent_partner_requests(sender_id,recipient_id,message,shared_days_json,compatibility,status,created_at,updated_at) VALUES(?,?,?,?,?,'Pending',?,?)",(user['id'],student_id,x.message,json.dumps(shared),score,stamp(),stamp()))
            request_id=cur.lastrowid
        notify(c,student_id,'Permanent partner request',f"{user['name']} sent you a permanent partner request ({score}% compatibility). Shared days: {', '.join(shared)}.",email=True)
        return {'ok':True,'request_id':request_id,'compatibility':score,'shared_days':shared}


@app.get('/api/permanent-partners/requests')
def list_permanent_partner_requests(user=Depends(auth)):
    if user.get('is_guest') or user.get('is_quick'):
        return {'incoming':[],'outgoing':[],'partners':[]}
    with db() as c:
        rows=c.execute('''SELECT q.*,s.name AS sender_name,s.student_id AS sender_roll,r.name AS recipient_name,r.student_id AS recipient_roll
            FROM permanent_partner_requests q JOIN users s ON s.id=q.sender_id JOIN users r ON r.id=q.recipient_id
            WHERE q.sender_id=? OR q.recipient_id=? ORDER BY q.created_at DESC''',(user['id'],user['id'])).fetchall()
        items=[]
        for row in rows:
            d=dict(row); d['shared_days']=json.loads(d.pop('shared_days_json') or '[]'); d['incoming']=d['recipient_id']==user['id']; items.append(d)
        partners=c.execute('''SELECT p.*,u.id AS partner_id,u.name,u.student_id,u.department,u.phone
            FROM permanent_partners p JOIN users u ON u.id=CASE WHEN p.user_one=? THEN p.user_two ELSE p.user_one END
            WHERE (p.user_one=? OR p.user_two=?) AND p.active=1 ORDER BY p.created_at DESC''',(user['id'],user['id'],user['id'])).fetchall()
        pitems=[{**dict(z),'shared_days':json.loads(z['shared_days_json'] or '[]')} for z in partners]
    return {'incoming':[x for x in items if x['incoming'] and x['status']=='Pending'],'outgoing':[x for x in items if not x['incoming'] and x['status']=='Pending'],'partners':pitems}


@app.post('/api/permanent-partners/requests/{request_id}/decision')
def decide_permanent_partner_request(request_id:int,x:PartnerDecision,user=Depends(auth)):
    if x.decision not in ('Accept','Decline'):
        raise HTTPException(400,'Decision must be Accept or Decline.')
    with db() as c:
        q=c.execute('SELECT * FROM permanent_partner_requests WHERE id=?',(request_id,)).fetchone()
        if not q: raise HTTPException(404,'Partner request not found.')
        if q['recipient_id']!=user['id']: raise HTTPException(403,'Only the recipient can decide this request.')
        if q['status']!='Pending': raise HTTPException(409,'This request has already been processed.')
        status='Accepted' if x.decision=='Accept' else 'Declined'
        c.execute('UPDATE permanent_partner_requests SET status=?,updated_at=? WHERE id=?',(status,stamp(),request_id))
        notify(c,q['sender_id'],'Permanent partner request '+status.lower(),f"{user['name']} {status.lower()} your permanent partner request.",email=True)
        if x.decision=='Accept':
            one,two=sorted((q['sender_id'],q['recipient_id']))
            c.execute('INSERT OR IGNORE INTO permanent_partners(user_one,user_two,request_id,shared_days_json,created_at,active) VALUES(?,?,?,?,?,1)',(one,two,request_id,q['shared_days_json'],stamp()))
            c.execute("UPDATE permanent_partner_requests SET status='Declined',updated_at=? WHERE sender_id=? AND recipient_id=? AND status='Pending'",(stamp(),q['recipient_id'],q['sender_id']))
            notify(c,q['sender_id'],'Permanent partnership confirmed',f"You and {user['name']} are now connected as permanent partners.")
            notify(c,q['recipient_id'],'Permanent partnership confirmed',f"You and the sender are now connected as permanent partners.")
    return {'ok':True,'status':status}


@app.delete('/api/permanent-partners/{partner_id}')
def end_permanent_partnership(partner_id:int,user=Depends(auth)):
    with db() as c:
        row=c.execute('SELECT * FROM permanent_partners WHERE id=?',(partner_id,)).fetchone()
        if not row: raise HTTPException(404,'Permanent partnership not found.')
        if user['id'] not in (row['user_one'],row['user_two']): raise HTTPException(403,'Not authorized.')
        c.execute('UPDATE permanent_partners SET active=0 WHERE id=?',(partner_id,))
        other=row['user_two'] if user['id']==row['user_one'] else row['user_one']
        notify(c,other,'Permanent partnership ended','Your permanent partner connection has been ended.', email=True)
    return {'ok':True}


@app.get('/api/students/{student_id}/permanent-rides')
def student_permanent_rides(student_id: int, user=Depends(auth)):
    if user.get('is_guest') or user.get('is_quick'):
        raise HTTPException(403, 'Permanent rides are available to verified FASTian accounts only.')
    with db() as c:
        rows = c.execute("SELECT * FROM rides WHERE owner_id=? AND kind='Permanent' AND active=1 ORDER BY created_at DESC", (student_id,)).fetchall()
        return [ride_dict(c, r, user['id']) for r in rows]


@app.post('/api/rides/{rid}/permanent-request')
def permanent_request(rid: int, x: RequestBody, user=Depends(auth)):
    enforce_rate_limit('ride-action-user', str(user['id']), 30, 3600, 900)
    if user.get('is_quick'):
        raise HTTPException(403, 'Permanent matching is available to verified FASTian accounts only.')
    with db() as c:
        r = c.execute("SELECT * FROM rides WHERE id=? AND kind='Permanent' AND active=1", (rid,)).fetchone()
        if not r:
            raise HTTPException(404, 'Permanent ride not found.')
        if r['owner_id'] == user['id']:
            raise HTTPException(400, 'You own this ride.')
        owner_record = c.execute('SELECT is_quick FROM users WHERE id=?', (r['owner_id'],)).fetchone()
        if owner_record and owner_record['is_quick']:
            raise HTTPException(400, 'Permanent matching is available to verified FASTian accounts only.')
        passenger_tt = c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1', (user['id'],)).fetchone()
        owner_tt = c.execute('SELECT schedule_json FROM timetable WHERE user_id=? ORDER BY id DESC LIMIT 1', (r['owner_id'],)).fetchone()
        if not passenger_tt or not owner_tt:
            raise HTTPException(400, 'Both accounts must have a verified FAST timetable for permanent ride requests.')
        compatibility, shared_days = _partner_compatibility(json.loads(passenger_tt['schedule_json'] or '{}'), json.loads(owner_tt['schedule_json'] or '{}'))
        if not shared_days:
            raise HTTPException(409, 'No compatible timetable days were found for this permanent ride.')
        if c.execute('SELECT 1 FROM connections WHERE ride_id=? AND student_id=? AND active=1', (rid, user['id'])).fetchone():
            raise HTTPException(409, 'You are already connected to this ride.')
        route = [r['origin'], *(json.loads(r['route_stops_json'] or '[]') if 'route_stops_json' in r.keys() else []), r['destination']]
        if x.pickup or x.dropoff:
            if not x.pickup or not x.dropoff or x.pickup not in route or x.dropoff not in route:
                raise HTTPException(400, 'Choose pickup and drop-off locations from this ride route.')
            if route.index(x.pickup) >= route.index(x.dropoff):
                raise HTTPException(400, 'Pickup must come before drop-off on the route.')
        elif len(route) > 2:
            raise HTTPException(400, 'Select your pickup and drop-off stops.')
        fare = fare_for(r, x.dropoff)
        days = x.days or json.loads(r['days_json'])
        if any(day not in WEEKDAYS for day in days) or len(set(days)) != len(days):
            raise HTTPException(400, 'Choose valid recurring days.')
        if not days or not set(days).issubset(set(json.loads(r['days_json']))):
            raise HTTPException(400, 'Choose valid recurring days.')
        if not set(days).issubset(set(shared_days)):
            raise HTTPException(409, 'Choose only days when both timetables are compatible.')
        if x.seats > r['seats_total'] - taken(c, rid, days):
            raise HTTPException(409, 'Not enough seats remain on those days.')
        if c.execute("SELECT 1 FROM requests WHERE ride_id=? AND sender_id=? AND status='Pending'", (rid, user['id'])).fetchone():
            raise HTTPException(409, 'You already have a pending request for this ride.')
        cur = c.execute("INSERT INTO requests(ride_id,sender_id,recipient_id,request_type,seats,message,days_json,status,created_at,updated_at,pickup,dropoff,fare) VALUES(?,?,?,?,?,?,?,'Pending',?,?,?,?,?)", (rid, user['id'], r['owner_id'], 'Join', x.seats, x.message, json.dumps(days), stamp(), stamp(), x.pickup, x.dropoff, fare))
        sender_label = 'Guest' if user.get('is_guest') else user['name']
        notify(c, r['owner_id'], 'Permanent carpool request', f"{sender_label} wants to connect for {', '.join(days)} ({compatibility}% timetable match). Estimated contribution: Rs {fare} per seat.", email=True, details=ride_details(sender_label, r, x.pickup, x.dropoff, days, x.seats, fare), email_actions=email_request_actions(cur.lastrowid, r['owner_id']))
    return {'ok': True, 'request_id': cur.lastrowid, 'fare': fare, 'message': 'Permanent carpool request sent.'}


@app.post('/api/_sys/unlock', include_in_schema=False)
def sys_unlock(x: OwnerUnlockBody, request: Request, response: Response):
    expected = owner_password()
    if not expected:
        raise HTTPException(404, 'Not found.')
    ip = client_ip(request)
    if not hmac.compare_digest(x.password.encode('utf-8'), expected.encode('utf-8')):
        security_log.warning('Failed owner unlock attempt from %s.', ip)
        raise HTTPException(401, 'Invalid passcode.')
    tok = secrets.token_urlsafe(36)
    now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    exp = (now_dt + timedelta(seconds=OWNER_SESSION_TTL_SECONDS)).isoformat(timespec='seconds')
    ip_hash = hashlib.sha256(ip.encode()).hexdigest()[:16]
    with db() as c:
        c.execute("DELETE FROM request_rate_limits WHERE bucket='owner-unlock-ip'")
        c.execute('DELETE FROM owner_sessions WHERE expires_at<?', (stamp(),))
        c.execute('INSERT INTO owner_sessions(token,created_at,expires_at,ip_hash) VALUES(?,?,?,?)', (tok, stamp(), exp, ip_hash))
    set_owner_cookies(response, request, tok)
    security_log.info('Owner console unlocked from %s.', ip)
    return {'ok': True}


@app.post('/api/_sys/lock', include_in_schema=False)
def sys_lock(request: Request, response: Response):
    tok = request.cookies.get(OWNER_COOKIE, '')
    if tok:
        with db() as c:
            c.execute('DELETE FROM owner_sessions WHERE token=?', (tok,))
    clear_owner_cookie(response)
    return {'ok': True}


@app.get('/api/_sys/status', include_in_schema=False)
def sys_status(_=Depends(require_owner)):
    return {'ok': True}


@app.get('/api/_sys/overview', include_in_schema=False)
def sys_overview(_=Depends(require_owner)):
    with db() as c:
        users_rows = c.execute(
            'SELECT u.id,u.name,u.email,u.student_id,u.department,u.section,u.phone,u.created_at,'
            'COALESCE(u.permanent_match_opt_in,1) AS permanent_match_opt_in,'
            'COALESCE(u.is_guest,0) AS is_guest,COALESCE(u.is_quick,0) AS is_quick,'
            'COALESCE(u.is_banned,0) AS is_banned,'
            'COALESCE(u.is_verified_driver,0) AS is_verified_driver,'
            "COALESCE(u.signup_location,'') AS signup_location,"
            "COALESCE(u.signup_ip,'') AS signup_ip,"
            'u.signup_lat,u.signup_lng,'
            '(SELECT COUNT(*) FROM rides r WHERE r.owner_id=u.id) AS rides_count,'
            '(SELECT COUNT(*) FROM connections cn WHERE (cn.owner_id=u.id OR cn.student_id=u.id) AND cn.active=1) AS connections_count,'
            '(SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id) AS sessions_count '
            'FROM users u ORDER BY u.id DESC'
        ).fetchall()
        rides_rows = c.execute(
            'SELECT r.*,u.name AS owner_name,u.phone AS owner_phone,u.email AS owner_email,u.student_id AS owner_roll '
            'FROM rides r JOIN users u ON u.id=r.owner_id ORDER BY r.id DESC'
        ).fetchall()
        req_rows = c.execute(
            'SELECT q.*,r.origin,r.destination,r.kind,r.departure_time,'
            'su.name AS sender_name,su.phone AS sender_phone,'
            'ru.name AS recipient_name,ru.phone AS recipient_phone '
            'FROM requests q JOIN rides r ON r.id=q.ride_id '
            'JOIN users su ON su.id=q.sender_id JOIN users ru ON ru.id=q.recipient_id '
            'ORDER BY q.id DESC'
        ).fetchall()
        conn_rows = c.execute(
            'SELECT cn.*,r.origin,r.destination,r.departure_time,'
            'ou.name AS owner_name,ou.phone AS owner_phone,'
            'su.name AS student_name,su.phone AS student_phone '
            'FROM connections cn JOIN rides r ON r.id=cn.ride_id '
            'JOIN users ou ON ou.id=cn.owner_id JOIN users su ON su.id=cn.student_id '
            'ORDER BY cn.id DESC'
        ).fetchall()
        pr_rows = c.execute(
            'SELECT p.*,u.name AS requester_name,u.phone AS requester_phone,u.student_id AS requester_roll '
            'FROM passenger_requests p JOIN users u ON u.id=p.requester_id ORDER BY p.id DESC'
        ).fetchall()
        preq_rows = c.execute(
            'SELECT pq.*,su.name AS sender_name,ru.name AS recipient_name '
            'FROM permanent_partner_requests pq JOIN users su ON su.id=pq.sender_id JOIN users ru ON ru.id=pq.recipient_id '
            'ORDER BY pq.id DESC'
        ).fetchall()
        partner_rows = c.execute(
            'SELECT pp.*,u1.name AS user_one_name,u2.name AS user_two_name '
            'FROM permanent_partners pp JOIN users u1 ON u1.id=pp.user_one JOIN users u2 ON u2.id=pp.user_two '
            'ORDER BY pp.id DESC'
        ).fetchall()
        notif_rows = c.execute(
            'SELECT n.*,u.name AS user_name,u.email AS user_email '
            'FROM notifications n JOIN users u ON u.id=n.user_id ORDER BY n.id DESC LIMIT 150'
        ).fetchall()
        rate_rows = c.execute(
            'SELECT bucket,subject_hash,window_started,attempts,blocked_until '
            'FROM request_rate_limits ORDER BY blocked_until DESC, window_started DESC LIMIT 100'
        ).fetchall()
        banner = get_site_banner(c)
        free_pass = get_free_pass(c)
        users_list = [dict(r) for r in users_rows]
        rides_list = []
        for r in rides_rows:
            rd = dict(r)
            rd['taken'] = taken(c, r['id'])
            rd['days'] = json.loads(rd.get('days_json') or '[]')
            rd['route_stops'] = json.loads(rd.get('route_stops_json') or '[]')
            rd['stop_prices'] = json.loads(rd.get('stop_prices_json') or '{}')
            rides_list.append(rd)
        reqs_list = [dict(r) for r in req_rows]
        conns_list = [dict(r) for r in conn_rows]
        pr_list = [dict(r) for r in pr_rows]
        preq_list = [dict(r) for r in preq_rows]
        partner_list = [dict(r) for r in partner_rows]
        notifs_list = [dict(r) for r in notif_rows]
        rates_list = [dict(r) for r in rate_rows]
        audit_rows = c.execute('SELECT * FROM audit_logs ORDER BY id DESC LIMIT 80').fetchall()
        audit_list = [dict(r) for r in audit_rows]
        maintenance = get_maintenance_mode(c)

    stats = {
        'total_users': len([u for u in users_list if not u['is_guest']]),
        'student_users': len([u for u in users_list if not u['is_guest'] and not u['is_quick']]),
        'community_users': len([u for u in users_list if not u['is_guest'] and u['is_quick']]),
        'banned_users': len([u for u in users_list if u['is_banned']]),
        'guest_users': len([u for u in users_list if u['is_guest']]),
        'active_sessions': sum(int(u.get('sessions_count') or 0) for u in users_list),
        'total_rides': len(rides_list),
        'active_rides': len([r for r in rides_list if r['active']]),
        'pending_requests': len([q for q in reqs_list if q['status'] == 'Pending']),
        'total_requests': len(reqs_list),
        'active_connections': len([cn for cn in conns_list if cn['active']]),
        'total_connections': len(conns_list),
        'open_passenger_requests': len([p for p in pr_list if p['status'] == 'Open']),
        'total_passenger_requests': len(pr_list),
        'active_partners': len([pp for pp in partner_list if pp['active']]),
        'rate_limit_entries': len(rates_list),
        'smtp_configured': is_configured(),
        'timetables_loaded': len(student_timetables()),
        'audit_count': len(audit_list),
    }
    return {
        'stats': stats,
        'banner': banner,
        'free_pass': free_pass,
        'maintenance': maintenance,
        'audit_logs': audit_list,
        'users': users_list,
        'rides': rides_list,
        'requests': reqs_list,
        'connections': conns_list,
        'passenger_requests': pr_list,
        'partner_requests': preq_list,
        'partners': partner_list,
        'notifications': notifs_list,
        'rate_limits': rates_list,
    }


@app.post('/api/_sys/maintenance', include_in_schema=False)
async def sys_set_maintenance(request: Request, _=Depends(require_owner)):
    body = await request.json()
    enabled = bool(body.get('enabled'))
    message = str(body.get('message') or 'UniLift is under quick maintenance. Please check back shortly.').strip()[:240]
    with db() as c:
        c.execute(
            "INSERT INTO site_settings(key,value,updated_at) VALUES('maintenance_mode',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (json.dumps({'enabled': enabled, 'message': message}), stamp()),
        )
        log_audit(c, 'maintenance_toggle', 'OWNER', f'Maintenance mode {"ENABLED" if enabled else "DISABLED"}', client_ip(request))
    return {'ok': True, 'enabled': enabled, 'message': message}


@app.post('/api/_sys/sessions/logout-all', include_in_schema=False)
def sys_logout_all_sessions(request: Request, _=Depends(require_owner)):
    with db() as c:
        count = c.execute('SELECT COUNT(*) AS n FROM sessions').fetchone()['n']
        c.execute('DELETE FROM sessions')
        log_audit(c, 'force_logout_all', 'OWNER', f'Expired {count} active user session(s)', client_ip(request))
    return {'ok': True, 'cleared': int(count)}


@app.post('/api/_sys/users/{uid}/verify-driver', include_in_schema=False)
async def sys_verify_driver(uid: int, request: Request, _=Depends(require_owner)):
    body = await request.json()
    verified = 1 if body.get('verified') else 0
    with db() as c:
        u = c.execute('SELECT name FROM users WHERE id=?', (uid,)).fetchone()
        if not u:
            raise HTTPException(404, 'User not found.')
        c.execute('UPDATE users SET is_verified_driver=? WHERE id=?', (verified, uid))
        log_audit(c, 'badge_toggle', 'OWNER', f'{"Verified" if verified else "Unverified"} driver badge for #{uid} {u["name"]}', client_ip(request))
    return {'ok': True, 'is_verified_driver': bool(verified)}


@app.post('/api/_sys/banner', include_in_schema=False)
def sys_update_banner(x: OwnerBannerBody, _=Depends(require_owner)):
    tone = x.tone if x.tone in ('info', 'warn', 'success') else 'info'
    payload = json.dumps({
        'enabled': bool(x.enabled),
        'title': x.title.strip(),
        'message': x.message.strip(),
        'tone': tone,
    })
    with db() as c:
        c.execute(
            'INSERT INTO site_settings(key,value,updated_at) VALUES(?,?,?) '
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
            ('banner', payload, stamp()),
        )
    return {'ok': True}


@app.delete('/api/_sys/banner', include_in_schema=False)
def sys_delete_banner(_=Depends(require_owner)):
    with db() as c:
        c.execute("DELETE FROM site_settings WHERE key='banner'")
    return {'ok': True}


@app.post('/api/_sys/free-pass', include_in_schema=False)
def sys_update_free_pass(x: OwnerFreePassBody, _=Depends(require_owner)):
    payload = json.dumps({
        'enabled': bool(x.enabled),
        'label': (x.label.strip() or 'Continue with Free Pass (No Login)'),
        'note': x.note.strip(),
    })
    with db() as c:
        c.execute(
            'INSERT INTO site_settings(key,value,updated_at) VALUES(?,?,?) '
            'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
            ('free_pass', payload, stamp()),
        )
        if not x.enabled:
            cleanup_all_guests(c)
    return {'ok': True}


@app.post('/api/_sys/guests/cleanup', include_in_schema=False)
def sys_cleanup_guests(_=Depends(require_owner)):
    with db() as c:
        cleanup_all_guests(c)
    return {'ok': True}


@app.post('/api/_sys/users', include_in_schema=False)
def sys_create_user(x: OwnerCreateUserBody, _=Depends(require_owner)):
    sid = x.student_id.strip().upper() or f"ADMIN-{secrets.token_hex(4).upper()}"
    em = x.email.strip().lower() or f"user_{secrets.token_hex(4)}@quick.unilift.local"
    with db() as c:
        if c.execute('SELECT 1 FROM users WHERE lower(email)=?', (em,)).fetchone():
            raise HTTPException(409, 'Email is already in use.')
        if c.execute('SELECT 1 FROM users WHERE student_id=?', (sid,)).fetchone():
            raise HTTPException(409, 'Student ID already exists.')
        cur = c.execute(
            'INSERT INTO users(name,email,password_hash,student_id,phone,department,section,created_at,permanent_match_opt_in,is_guest,is_quick) '
            'VALUES(?,?,?,?,?,?,?,?,?,0,?)',
            (x.name.strip(), em, hashpw(x.password), sid, x.phone.strip(), x.department.strip(), x.section.strip().upper(), stamp(), 0 if x.is_quick else 1, 1 if x.is_quick else 0),
        )
        uid = cur.lastrowid
        rec = student_timetables().get(sid)
        if rec and not x.is_quick:
            sync_user_timetable(c, uid, rec.get('days', {}))
    return {'ok': True, 'id': uid}


@app.post('/api/_sys/broadcast', include_in_schema=False)
def sys_broadcast(x: OwnerBroadcastBody, _=Depends(require_owner)):
    count = 0
    with db() as c:
        if x.user_id is not None:
            u = c.execute('SELECT id,email FROM users WHERE id=?', (x.user_id,)).fetchone()
            if not u:
                raise HTTPException(404, 'User not found.')
            can_email = bool(x.send_email and is_valid_email_address(str(u['email'] or '')) and not str(u['email']).endswith('.local'))
            notify(c, u['id'], x.title.strip(), x.body.strip(), email=can_email, owner_sender=True)
            count = 1
        else:
            rows = c.execute("SELECT id,email FROM users WHERE COALESCE(is_guest,0)=0 AND COALESCE(is_banned,0)=0").fetchall()
            for r in rows:
                can_email = bool(x.send_email and is_valid_email_address(str(r['email'] or '')) and not str(r['email']).endswith('.local'))
                notify(c, r['id'], x.title.strip(), x.body.strip(), email=can_email, owner_sender=True)
                count += 1
    return {'ok': True, 'recipients': count}


@app.patch('/api/_sys/users/{uid}', include_in_schema=False)
def sys_patch_user(uid: int, x: OwnerUserPatch, _=Depends(require_owner)):
    with db() as c:
        u = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        if not u:
            raise HTTPException(404, 'User not found.')
        updates = {}
        if x.name is not None:
            updates['name'] = x.name.strip()
        if x.email is not None:
            em = x.email.strip().lower()
            if em and c.execute('SELECT 1 FROM users WHERE lower(email)=? AND id<>?', (em, uid)).fetchone():
                raise HTTPException(409, 'Email is already in use by another account.')
            updates['email'] = em
        if x.phone is not None:
            updates['phone'] = x.phone.strip()
        if x.student_id is not None:
            sid = x.student_id.strip().upper()
            if c.execute('SELECT 1 FROM users WHERE student_id=? AND id<>?', (sid, uid)).fetchone():
                raise HTTPException(409, 'Roll number / Student ID already exists.')
            updates['student_id'] = sid
        if x.department is not None:
            updates['department'] = x.department.strip()
        if x.section is not None:
            updates['section'] = x.section.strip().upper()
        if x.is_quick is not None:
            updates['is_quick'] = 1 if x.is_quick else 0
        if x.permanent_match_opt_in is not None:
            updates['permanent_match_opt_in'] = 1 if x.permanent_match_opt_in else 0
        if x.is_banned is not None:
            updates['is_banned'] = 1 if x.is_banned else 0
        if x.new_password is not None and x.new_password.strip():
            updates['password_hash'] = hashpw(x.new_password)
        if updates:
            cols_sql = ', '.join(f'{k}=?' for k in updates.keys())
            try:
                c.execute(f'UPDATE users SET {cols_sql} WHERE id=?', [*updates.values(), uid])
            except sqlite3.IntegrityError:
                raise HTTPException(409, 'Unique constraint conflict while updating user.')
            if updates.get('is_banned') == 1 or 'password_hash' in updates:
                c.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
            if 'student_id' in updates:
                rec = student_timetables().get(updates['student_id'])
                if rec:
                    sync_user_timetable(c, uid, rec.get('days', {}))
    return {'ok': True}


@app.post('/api/_sys/users/{uid}/logout', include_in_schema=False)
def sys_force_logout_user(uid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
    return {'ok': True}


@app.post('/api/_sys/users/{uid}/impersonate', include_in_schema=False)
def sys_impersonate_user(uid: int, response: Response, _=Depends(require_owner)):
    with db() as c:
        u = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
        if not u:
            raise HTTPException(404, 'User not found.')
        tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, uid, stamp()))
    set_session_cookies(response, tok)
    return {'ok': True, 'user_id': uid, 'name': u['name']}


@app.delete('/api/_sys/users/{uid}', include_in_schema=False)
def sys_delete_user(uid: int, _=Depends(require_owner)):
    with db() as c:
        if not c.execute('SELECT 1 FROM users WHERE id=?', (uid,)).fetchone():
            raise HTTPException(404, 'User not found.')
        purge_user_records(c, uid, only_guest=False)
    return {'ok': True}


@app.patch('/api/_sys/rides/{rid}', include_in_schema=False)
def sys_patch_ride(rid: int, x: OwnerRidePatch, _=Depends(require_owner)):
    with db() as c:
        if not c.execute('SELECT 1 FROM rides WHERE id=?', (rid,)).fetchone():
            raise HTTPException(404, 'Ride not found.')
        updates = {}
        if x.kind is not None and x.kind in ('Instant', 'Permanent'):
            updates['kind'] = x.kind
        if x.origin is not None:
            updates['origin'] = x.origin.strip()
        if x.destination is not None:
            updates['destination'] = x.destination.strip()
        if x.departure_time is not None:
            updates['departure_time'] = x.departure_time.strip()
        if x.return_time is not None:
            updates['return_time'] = x.return_time.strip()
        if x.travel_date is not None:
            updates['travel_date'] = x.travel_date.strip() or None
        if x.seats_total is not None:
            updates['seats_total'] = int(x.seats_total)
        if x.price is not None:
            updates['price'] = int(x.price)
        if x.vehicle is not None:
            updates['vehicle'] = x.vehicle.strip()
        if x.notes is not None:
            updates['notes'] = x.notes.strip()
        if x.active is not None:
            updates['active'] = 1 if x.active else 0
        if updates:
            cols_sql = ', '.join(f'{k}=?' for k in updates.keys())
            c.execute(f'UPDATE rides SET {cols_sql} WHERE id=?', [*updates.values(), rid])
    return {'ok': True}


@app.delete('/api/_sys/rides/{rid}', include_in_schema=False)
def sys_delete_ride(rid: int, _=Depends(require_owner)):
    with db() as c:
        if not c.execute('SELECT 1 FROM rides WHERE id=?', (rid,)).fetchone():
            raise HTTPException(404, 'Ride not found.')
        c.execute('DELETE FROM connections WHERE ride_id=?', (rid,))
        c.execute('DELETE FROM requests WHERE ride_id=?', (rid,))
        c.execute('DELETE FROM rides WHERE id=?', (rid,))
    return {'ok': True}


@app.post('/api/_sys/requests/{qid}/decision', include_in_schema=False)
def sys_decide_request(qid: int, x: Decision, _=Depends(require_owner)):
    if x.decision not in ('Accepted', 'Declined', 'Cancelled', 'Pending'):
        raise HTTPException(400, 'Invalid status.')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        q = c.execute('SELECT * FROM requests WHERE id=?', (qid,)).fetchone()
        if not q:
            raise HTTPException(404, 'Request not found.')
        r = c.execute('SELECT * FROM rides WHERE id=?', (q['ride_id'],)).fetchone()
        c.execute('UPDATE requests SET status=?,updated_at=? WHERE id=?', (x.decision, stamp(), qid))
        if x.decision == 'Accepted' and r:
            reqdays = json.loads(q['days_json'] or '[]') or json.loads(r['days_json'] or '[]')
            student = q['sender_id'] if q['request_type'] == 'Join' else q['recipient_id']
            c.execute(
                'INSERT OR IGNORE INTO connections(ride_id,owner_id,student_id,request_id,seats,kind,days_json,created_at,active,fare) VALUES(?,?,?,?,?,?,?,?,1,?)',
                (q['ride_id'], r['owner_id'], student, qid, q['seats'], r['kind'], json.dumps(reqdays), stamp(), int(q['fare'] or r['price'])),
            )
        elif x.decision in ('Declined', 'Cancelled'):
            c.execute('DELETE FROM connections WHERE request_id=?', (qid,))
    return {'ok': True}


@app.delete('/api/_sys/requests/{qid}', include_in_schema=False)
def sys_delete_request(qid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM connections WHERE request_id=?', (qid,))
        c.execute('DELETE FROM requests WHERE id=?', (qid,))
    return {'ok': True}


@app.post('/api/_sys/connections/{cid}/toggle', include_in_schema=False)
def sys_toggle_connection(cid: int, _=Depends(require_owner)):
    with db() as c:
        row = c.execute('SELECT active FROM connections WHERE id=?', (cid,)).fetchone()
        if not row:
            raise HTTPException(404, 'Connection not found.')
        c.execute('UPDATE connections SET active=? WHERE id=?', (0 if row['active'] else 1, cid))
    return {'ok': True}


@app.delete('/api/_sys/connections/{cid}', include_in_schema=False)
def sys_delete_connection(cid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM connections WHERE id=?', (cid,))
    return {'ok': True}


@app.patch('/api/_sys/passenger-requests/{pid}', include_in_schema=False)
def sys_patch_passenger_request(pid: int, x: OwnerPassengerStatusPatch, _=Depends(require_owner)):
    if x.status not in ('Open', 'Closed', 'Cancelled'):
        raise HTTPException(400, 'Invalid status.')
    with db() as c:
        c.execute('UPDATE passenger_requests SET status=? WHERE id=?', (x.status, pid))
    return {'ok': True}


@app.delete('/api/_sys/passenger-requests/{pid}', include_in_schema=False)
def sys_delete_passenger_request(pid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM passenger_requests WHERE id=?', (pid,))
    return {'ok': True}


@app.delete('/api/_sys/partners/{pid}', include_in_schema=False)
def sys_delete_partner(pid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM permanent_partners WHERE id=?', (pid,))
    return {'ok': True}


@app.delete('/api/_sys/partner-requests/{pqid}', include_in_schema=False)
def sys_delete_partner_request(pqid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM permanent_partners WHERE request_id=?', (pqid,))
        c.execute('DELETE FROM permanent_partner_requests WHERE id=?', (pqid,))
    return {'ok': True}


@app.delete('/api/_sys/notifications/{nid}', include_in_schema=False)
def sys_delete_notification(nid: int, _=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM notifications WHERE id=?', (nid,))
    return {'ok': True}


@app.delete('/api/_sys/rate-limits', include_in_schema=False)
def sys_clear_rate_limits(_=Depends(require_owner)):
    with db() as c:
        c.execute('DELETE FROM request_rate_limits')
    return {'ok': True}


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8000)
