#!/usr/bin/env python3
"""
Gram Panchayat Boraj - backend server.

Pure Python standard library (no pip install needed). Data lives in one SQLite file.

  python3 server.py                 start the website + API
  python3 server.py set-password    set / reset the Sarpanch admin password
  python3 server.py check           test Python version, folders, database, port and HTTPS files; says what is wrong

Environment variables (all optional):
  HOST            address to listen on        (default 127.0.0.1; use 0.0.0.0 to open to the network)
  PORT            port                        (default 8000)
  DB_PATH         database file               (default data/panchayat.db)
  ADMIN_PASSWORD  password used on the very first start (otherwise a random one is generated and printed)
  TRUST_PROXY     set to 1 only when running behind nginx/Caddy so the real visitor IP is used for rate limits
  CERT_FILE, KEY_FILE   paths of a TLS certificate + private key: the server then speaks HTTPS itself
  REQUIRE_HTTPS   set to 1 to redirect every http:// visit to https:// (behind a proxy also set TRUST_PROXY=1)
  SMS_PROVIDER    twilio | fast2sms | webhook   (leave empty = SMS off). Credentials: see README.
  SMS_LANG        en (default) or hi - language of SMS texts
  SMS_DAILY_CAP   most SMS sent per 24 hours (default 200)
"""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import socket
import sqlite3
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

if sys.version_info < (3, 9):
    sys.exit("This program needs Python 3.9 or newer (this is %d.%d). Please install a newer Python." % sys.version_info[:2])

BASE = Path(__file__).resolve().parent
DB_PATH = os.environ.get("DB_PATH", str(BASE / "data" / "panchayat.db"))
INDEX = BASE / "static" / "index.html"
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
TRUST_PROXY = os.environ.get("TRUST_PROXY") == "1"
CERT_FILE = os.environ.get("CERT_FILE", "")
KEY_FILE = os.environ.get("KEY_FILE", "")
TLS_ON = bool(CERT_FILE and KEY_FILE)
REQUIRE_HTTPS = os.environ.get("REQUIRE_HTTPS") == "1"
SESSION_SECONDS = 12 * 3600
PBKDF2_ROUNDS = 200_000
MAX_BODY = 1 * 1024 * 1024
MAX_RESTORE = 10 * 1024 * 1024
MAX_INBOX = 20000  # complaints / enquiries kept before new ones are refused
IST = timezone(timedelta(hours=5, minutes=30))
UPLOAD_DIR = Path(DB_PATH).parent / "uploads"
MAX_PHOTO = 5 * 1024 * 1024
MAX_PHOTOS_PER_WORK = 6
SMS_DAILY_CAP = int(os.environ.get("SMS_DAILY_CAP", "200"))


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def bad(k):
    return ApiError(400, f"Invalid '{k}' / '{k}' सही नहीं है")


def _s(mx=200, req=False, rx=None):
    return {"t": "str", "max": mx, "req": req, "rx": rx}


def _n(lo=0, hi=10 ** 12):
    return {"t": "num", "lo": lo, "hi": hi}


def _b():
    return {"t": "bool"}


def _d():
    return {"t": "date"}


def _e(opts):
    return {"t": "enum", "opts": opts}


PHONE_RX = re.compile(r"^[0-9+\-() ]{5,20}$")
MOBILE_RX = re.compile(r"^\+?[0-9 ]{10,14}$")
CTRL_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

NCAT = ["General", "Gram Sabha", "Scheme", "Tender", "Urgent"]
WCAT = ["Road", "Water", "Sanitation", "Education", "Health", "Electricity", "Agriculture", "Housing", "Other"]
WST = ["completed", "ongoing", "planned"]
CCAT = ["Water", "Road", "Electricity", "Sanitation", "Street light", "Ration/Pension", "Encroachment", "Other"]
CSTATUS = ["open", "inprogress", "resolved"]

SCHEMAS = {
    "notices": {
        "title": _s(200, True), "date": _d(), "category": _e(NCAT), "body": _s(5000), "pinned": _b(),
    },
    "works": {
        "title": _s(200, True), "village": _s(100, True), "category": _e(WCAT), "status": _e(WST),
        "cost": _n(0, 10 ** 11), "progress": _n(0, 100), "date": _d(), "desc": _s(3000),
        "photos": {"t": "files"},
    },
    "villages": {
        "name": _s(100, True), "nameHi": _s(100), "pop": _n(0, 10 ** 7), "hh": _n(0, 10 ** 6),
        "water": _n(0, 100), "road": _n(0, 100), "elec": _n(0, 100), "sanit": _n(0, 100),
        "school": _s(300), "health": _s(300), "note": _s(2000),
    },
    "members": {
        "name": _s(100, True), "role": _s(100), "village": _s(100), "ward": _s(20),
        "phone": _s(20, False, PHONE_RX), "forWork": _s(500), "timing": _s(100),
    },
    "meetings": {
        "title": _s(200, True), "date": _d(), "place": _s(200), "agenda": _s(2000),
    },
    "budget": {
        "year": _s(20), "head": _s(200, True), "type": _e(["income", "expense"]),
        "amount": _n(0, 10 ** 12), "note": _s(300),
    },
}
CRUD_KINDS = tuple(SCHEMAS)

# what a villager may send
COMPLAINT_NEW = {
    "name": _s(100, True), "mobile": _s(15, True, MOBILE_RX), "village": _s(100, True),
    "category": _e(CCAT), "details": _s(2000, True),
}
ENQUIRY_NEW = {
    "name": _s(100, True), "mobile": _s(15, True, MOBILE_RX), "village": _s(100),
    "subject": _s(200, True), "details": _s(2000, True),
}
# full stored shape (used by backup/restore)
COMPLAINT_FULL = {**COMPLAINT_NEW, "date": _d(), "status": _e(CSTATUS), "reply": _s(2000)}
ENQUIRY_FULL = {**ENQUIRY_NEW, "date": _d(), "reply": _s(2000)}
# what the Sarpanch may change
INBOX_EDIT = {
    "complaints": {"status": _e(CSTATUS), "reply": _s(2000)},
    "enquiries": {"reply": _s(2000)},
}
FULL_SCHEMAS = {**SCHEMAS, "complaints": COMPLAINT_FULL, "enquiries": ENQUIRY_FULL}

SETTINGS_SCHEMA = {
    "name": _s(120), "nameHi": _s(120), "sub": _s(160), "sarpanch": _s(100), "sarpanchHi": _s(100),
    "sPhone": _s(20, False, PHONE_RX), "address": _s(300), "email": _s(120), "sampleBanner": _b(),
}


def today():
    return datetime.now(IST).strftime("%Y-%m-%d")


def check(k, v, spec):
    t = spec["t"]
    if t == "str":
        if v is None:
            v = ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        if not isinstance(v, str):
            raise bad(k)
        v = CTRL_RX.sub("", v).strip()
        if len(v) > spec["max"]:
            raise ApiError(400, f"'{k}' is too long / '{k}' बहुत लंबा है")
        if not v and spec["req"]:
            raise ApiError(400, f"'{k}' is required / '{k}' आवश्यक है")
        if v and spec["rx"] and not spec["rx"].match(v):
            raise bad(k)
        return v
    if t == "num":
        if v is None or v == "":
            v = 0
        if isinstance(v, bool):
            raise bad(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise bad(k)
        if not math.isfinite(v) or v < spec["lo"] or v > spec["hi"]:
            raise bad(k)
        return int(v) if v == int(v) else round(v, 2)
    if t == "bool":
        if isinstance(v, bool):
            return v
        if v in (0, 1, None):
            return bool(v)
        raise bad(k)
    if t == "date":
        if v in (None, ""):
            return today()
        try:
            datetime.strptime(str(v), "%Y-%m-%d")
        except ValueError:
            raise bad(k)
        return str(v)
    if t == "enum":
        if v in (None, ""):
            return spec["opts"][0]
        if v not in spec["opts"]:
            raise bad(k)
        return v
    raise bad(k)


def clean(schema, data, base=None):
    """Validate `data` against `schema`, filling gaps from `base` (existing record) or defaults."""
    if not isinstance(data, dict):
        raise ApiError(400, "Invalid data")
    base = base or {}
    out = {}
    for k, spec in schema.items():
        if spec["t"] == "files":  # changed only through the photo endpoints, never by a normal save
            out[k] = list(base.get(k) or [])
            continue
        out[k] = check(k, data[k] if k in data else base.get(k), spec)
    return out


def clean_present(schema, data):
    if not isinstance(data, dict):
        raise ApiError(400, "Invalid data")
    return {k: check(k, data[k], spec) for k, spec in schema.items() if k in data}


# --------------------------------------------------------------------------
# passwords, sessions, rate limiting
# --------------------------------------------------------------------------
def hash_pw(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PBKDF2_ROUNDS)
    return salt.hex() + "$" + dk.hex()


def check_pw(pw, stored):
    try:
        salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt_hex), PBKDF2_ROUNDS)
    except ValueError:
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


class Limiter:
    def __init__(self):
        self.h = {}
        self.lock = threading.Lock()

    def recent(self, key, window):
        now = time.time()
        with self.lock:
            q = [t for t in self.h.get(key, []) if now - t < window]
            self.h[key] = q
            return len(q)

    def record(self, key):
        with self.lock:
            if len(self.h) > 20000:
                self.h.clear()
            self.h.setdefault(key, []).append(time.time())

    def allow(self, key, limit, window):
        if self.recent(key, window) >= limit:
            return False
        self.record(key)
        return True

    def clear(self, key):
        with self.lock:
            self.h.pop(key, None)


limiter = Limiter()


# --------------------------------------------------------------------------
# database
# --------------------------------------------------------------------------
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def new_id():
    return secrets.token_hex(4)


COMPLAINT_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_complaint_id():
    return "BRJ-" + "".join(secrets.choice(COMPLAINT_ALPHABET) for _ in range(6))


SEED_VILLAGES = [
    ("Boraj", "बोराज"), ("Boraj Kheda", "बोराज खेड़ा"), ("Kerdi", "केरडी"), ("Odeya", "ओड़ेया"),
    ("Kharandiya", "खरंदिया"), ("Nizarjna", "निजारजना"), ("Maal", "माल"),
]


def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))


def init_db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS items(
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS items_kind ON items(kind);
            CREATE TABLE IF NOT EXISTS sessions(h TEXT PRIMARY KEY, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sms_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, ts TEXT NOT NULL,
                to_num TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '');
        """)
        with conn:
            if conn.execute("SELECT 1 FROM settings WHERE key='_pw'").fetchone() is None:
                pw = os.environ.get("ADMIN_PASSWORD") or ""
                generated = False
                if len(pw) < 8:
                    pw = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
                    generated = True
                set_setting(conn, "_pw", hash_pw(pw))
                defaults = {
                    "name": "Gram Panchayat Boraj", "nameHi": "ग्राम पंचायत बोराज", "sub": "Rajsamand, Rajasthan",
                    "sarpanch": "Devilal Gayri", "sarpanchHi": "देवीलाल गायरी", "sPhone": "",
                    "address": "Panchayat Bhawan, Boraj, Rajsamand, Rajasthan", "email": "", "sampleBanner": True,
                }
                for k, v in defaults.items():
                    set_setting(conn, k, v)
                for name, hi in SEED_VILLAGES:
                    insert_item(conn, "villages", {**clean(SCHEMAS["villages"], {"name": name, "nameHi": hi})})
                insert_item(conn, "members", {
                    "name": "Devilal Gayri", "role": "Sarpanch", "village": "Boraj", "ward": "", "phone": "",
                    "forWork": "Overall panchayat work, approvals, village development", "timing": ""})
                print("=" * 62)
                print(" First start: admin account created.")
                if generated:
                    print(f" ADMIN PASSWORD (shown once, write it down): {pw}")
                else:
                    print(" Admin password = the ADMIN_PASSWORD you provided.")
                print(" Change it any time: Admin panel > Settings, or `python3 server.py set-password`")
                print("=" * 62)


def insert_item(conn, kind, data, item_id=None):
    for _ in range(10):
        iid = item_id or (new_complaint_id() if kind == "complaints" else new_id())
        try:
            conn.execute("INSERT INTO items(id,kind,data,created) VALUES(?,?,?,?)",
                         (iid, kind, json.dumps(data, ensure_ascii=False), datetime.now(IST).isoformat(timespec="seconds")))
            return iid
        except sqlite3.IntegrityError:
            if item_id:  # caller-supplied id collided: fall back to a generated one
                item_id = None
                continue
    raise ApiError(500, "Could not save")


def list_items(conn, kind):
    return [{**json.loads(r["data"]), "id": r["id"]}
            for r in conn.execute("SELECT id,data FROM items WHERE kind=? ORDER BY rowid", (kind,))]


def get_settings(conn):
    return {r["key"]: json.loads(r["value"]) for r in conn.execute("SELECT key,value FROM settings")
            if not r["key"].startswith("_")}


def public_data(conn):
    out = {"settings": get_settings(conn)}
    for k in CRUD_KINDS:
        out[k] = list_items(conn, k)
    return out


def admin_data(conn):
    out = public_data(conn)
    out["complaints"] = list_items(conn, "complaints")
    out["enquiries"] = list_items(conn, "enquiries")
    return out


def count_inbox(conn):
    return conn.execute("SELECT COUNT(*) FROM items WHERE kind IN ('complaints','enquiries')").fetchone()[0]


# --------------------------------------------------------------------------
# photos
# --------------------------------------------------------------------------
PHOTO_RX = re.compile(r"[a-f0-9]{16}\.(?:jpg|png|webp)")
PHOTO_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def sniff_image(b):
    """Decide the file type from its first bytes (never trust the name or Content-Type sent by the browser)."""
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    return None


def remove_photo_file(name):
    if isinstance(name, str) and PHOTO_RX.fullmatch(name):
        try:
            (UPLOAD_DIR / name).unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------
# SMS
# --------------------------------------------------------------------------
SMS_SCHEMA = {"alertPhone": _s(20, False, PHONE_RX), "notifyAdmin": _b(), "notifyFile": _b(), "notifyUpdate": _b()}
SMS_DEFAULTS = {"alertPhone": "", "notifyAdmin": True, "notifyFile": True, "notifyUpdate": True}


def sms_provider():
    return os.environ.get("SMS_PROVIDER", "").strip().lower()


def sms_configured():
    p, env = sms_provider(), os.environ.get
    if p == "twilio":
        return all(env(k) for k in ("TWILIO_SID", "TWILIO_TOKEN", "TWILIO_FROM"))
    if p == "fast2sms":
        return bool(env("FAST2SMS_KEY"))
    if p == "webhook":
        return bool(env("SMS_WEBHOOK_URL"))
    return False


def norm_mobile(raw):
    """Indian mobile -> 10 digits, or None if it does not look like one."""
    d = re.sub(r"\D", "", str(raw or ""))
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    elif len(d) == 11 and d.startswith("0"):
        d = d[1:]
    return d if len(d) == 10 else None


def sms_cfg(conn):
    row = conn.execute("SELECT value FROM settings WHERE key='_sms'").fetchone()
    return {**SMS_DEFAULTS, **(json.loads(row["value"]) if row else {})}


def _http_post(url, data=None, json_body=None, headers=None, basic=None):
    hdrs = dict(headers or {})
    payload = None
    if json_body is not None:
        payload = json.dumps(json_body).encode()
        hdrs["Content-Type"] = "application/json"
    elif data is not None:
        payload = urllib.parse.urlencode(data).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    if basic:
        hdrs["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    req = urllib.request.Request(url, data=payload, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.read(4000)


def provider_send(num10, body):
    """Send one SMS through the configured provider. Returns (ok, error_text)."""
    p, env = sms_provider(), os.environ.get
    try:
        if p == "twilio":
            base = env("TWILIO_API_BASE", "https://api.twilio.com")
            st, _ = _http_post(f"{base}/2010-04-01/Accounts/{env('TWILIO_SID')}/Messages.json",
                               data={"To": "+91" + num10, "From": env("TWILIO_FROM"), "Body": body},
                               basic=(env("TWILIO_SID"), env("TWILIO_TOKEN")))
            return (st in (200, 201)), "" if st in (200, 201) else f"HTTP {st}"
        if p == "fast2sms":
            st, raw = _http_post(env("FAST2SMS_URL", "https://www.fast2sms.com/dev/bulkV2"),
                                 json_body={"route": env("FAST2SMS_ROUTE", "q"), "message": body, "numbers": num10,
                                            "language": "english" if body.isascii() else "unicode"},
                                 headers={"authorization": env("FAST2SMS_KEY")})
            try:
                ok = json.loads(raw).get("return") is True
            except ValueError:
                ok = False
            return ok, "" if ok else ("Fast2SMS: " + raw.decode("utf-8", "replace")[:200])
        if p == "webhook":
            hdrs = {"X-Webhook-Secret": env("SMS_WEBHOOK_SECRET")} if env("SMS_WEBHOOK_SECRET") else {}
            st, _ = _http_post(env("SMS_WEBHOOK_URL"), json_body={"to": "+91" + num10, "number": num10, "message": body},
                               headers=hdrs)
            return (200 <= st < 300), "" if 200 <= st < 300 else f"HTTP {st}"
        return False, "no provider"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:  # network down, DNS, timeout ...
        return False, type(e).__name__ + ": " + str(e)[:120]


SMS_LOCK = threading.Lock()


def deliver_sms(to_raw, body, kind):
    """Apply safety limits, send, and write the result to sms_log. Returns (status, error).

    The limit check and the reservation of a log row happen together under a lock, so several complaints
    arriving at the same moment cannot all slip past the per-number / daily limits."""
    num = norm_mobile(to_raw)
    now_ts = datetime.now(IST).isoformat(timespec="seconds")
    with closing(connect()) as conn:
        skip = None
        row_id = None
        if not num:
            skip = "invalid mobile number"
        elif not sms_configured():
            skip = "SMS provider not configured"
        else:
            with SMS_LOCK:
                since = time.time() - 86400
                total = conn.execute("SELECT COUNT(*) FROM sms_log WHERE status IN ('sent','sending') AND t>?", (since,)).fetchone()[0]
                per = conn.execute("SELECT COUNT(*) FROM sms_log WHERE status IN ('sent','sending') AND to_num=? AND kind=? AND t>?",
                                   (num, kind, since)).fetchone()[0]
                if total >= SMS_DAILY_CAP:
                    skip = "daily SMS limit reached"
                elif per >= (3 if kind == "file" else 10):
                    skip = "limit for this number reached today"
                else:
                    with conn:
                        row_id = conn.execute("INSERT INTO sms_log(t,ts,to_num,kind,status,error) VALUES(?,?,?,?,'sending','')",
                                              (time.time(), now_ts, num, kind)).lastrowid
        if skip:
            status, err = "skipped", skip
            with conn:
                conn.execute("INSERT INTO sms_log(t,ts,to_num,kind,status,error) VALUES(?,?,?,?,?,?)",
                             (time.time(), now_ts, num or str(to_raw)[:20], kind, status, err))
        else:
            ok, err = provider_send(num, body)
            status = "sent" if ok else "failed"
            with conn:
                conn.execute("UPDATE sms_log SET status=?, error=? WHERE id=?", (status, err, row_id))
        with conn:
            conn.execute("DELETE FROM sms_log WHERE id <= (SELECT MAX(id) FROM sms_log) - 500")
    return status, err


def queue_sms(to_raw, body, kind):
    threading.Thread(target=lambda: _safe_deliver(to_raw, body, kind), daemon=True).start()


def _safe_deliver(to_raw, body, kind):
    try:
        deliver_sms(to_raw, body, kind)
    except Exception:
        traceback.print_exc()


def sms_text(kind, name, **v):
    hi = os.environ.get("SMS_LANG", "en").lower() == "hi"
    if kind == "file":
        return (f"{name}: आपकी शिकायत दर्ज हुई। शिकायत संख्या {v['id']}। स्थिति वेबसाइट पर देखें।" if hi else
                f"{name}: Your complaint is registered. Complaint no. {v['id']}. Check status on the panchayat website.")
    if kind == "admin":
        return (f"नई शिकायत {v['id']} ({v['village']}, {v['category']}): {v['details'][:70]}" if hi else
                f"New complaint {v['id']} ({v['village']}, {v['category']}): {v['details'][:70]}")
    status = {"open": "खुली", "inprogress": "कार्यवाही में", "resolved": "निस्तारित"}[v["status"]] if hi else v["status"]
    reply = v["reply"][:80]
    return (f"{name}: शिकायत {v['id']} स्थिति: {status}।" + (f" जवाब: {reply}" if reply else "") if hi else
            f"{name}: Complaint {v['id']} status: {status}." + (f" Reply: {reply}" if reply else ""))


def panchayat_name(conn):
    hi = os.environ.get("SMS_LANG", "en").lower() == "hi"
    st = get_settings(conn)
    return (st.get("nameHi") if hi else st.get("name")) or "Gram Panchayat"


def notify_new_complaint(conn, cid, c):
    cfg, name = sms_cfg(conn), panchayat_name(conn)
    if cfg["notifyAdmin"] and cfg["alertPhone"]:
        queue_sms(cfg["alertPhone"], sms_text("admin", name, id=cid, village=c["village"], category=c["category"], details=c["details"]), "admin")
    if cfg["notifyFile"]:
        queue_sms(c["mobile"], sms_text("file", name, id=cid), "file")


def notify_complaint_update(conn, cid, old, new):
    if not sms_cfg(conn)["notifyUpdate"]:
        return
    if old["status"] != new["status"] or (new["reply"] and old["reply"] != new["reply"]):
        queue_sms(new["mobile"], sms_text("update", panchayat_name(conn), id=cid, status=new["status"], reply=new["reply"]), "update")


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
    server_version = "BorajPanchayat/1.0"
    timeout = 30

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.client_ip(), fmt % args))

    # ---- helpers
    def client_ip(self):
        if TRUST_PROXY:
            xff = self.headers.get("X-Forwarded-For", "")
            if xff:
                return xff.split(",")[-1].strip()
        return self.client_address[0]

    def is_secure(self):
        if TLS_ON:
            return True
        return TRUST_PROXY and self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() == "https"

    def _common_headers(self):
        if self.is_secure():
            self.send_header("Strict-Transport-Security", "max-age=15552000")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")

    def send_json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._common_headers()
        self.end_headers()
        self.wfile.write(raw)

    def serve_index(self):
        try:
            raw = INDEX.read_bytes()
        except OSError:
            raise ApiError(404, "static/index.html missing")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy", CSP)
        self._common_headers()
        self.end_headers()
        self.wfile.write(raw)

    def drain(self, n):
        """Read and discard an oversize upload (up to 25 MB) so the browser can receive our error message."""
        if n <= 25 * 1024 * 1024:
            while n > 0:
                chunk = self.rfile.read(min(n, 65536))
                if not chunk:
                    break
                n -= len(chunk)

    def read_json(self, limit=MAX_BODY):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Bad request")
        if n <= 0:
            return {}
        if n > limit:
            self.drain(n)
            raise ApiError(413, "Request too large")
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "Invalid JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "Invalid JSON")
        return data

    def read_raw(self, limit):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Bad request")
        if n <= 0:
            raise ApiError(400, "Empty file")
        if n > limit:
            self.drain(n)
            raise ApiError(413, "File too large (max 5 MB) / फाइल बहुत बड़ी है (अधिकतम 5 MB)")
        return self.rfile.read(n)

    def serve_photo(self, name):
        try:
            raw = (UPLOAD_DIR / name).read_bytes()
        except OSError:
            raise ApiError(404, "Not found")
        self.send_response(200)
        self.send_header("Content-Type", PHOTO_TYPES[name.rsplit(".", 1)[1]])
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self._common_headers()
        self.end_headers()
        self.wfile.write(raw)

    def photos(self, method, seg, conn):
        row = conn.execute("SELECT data FROM items WHERE id=? AND kind='works'", (seg[1],)).fetchone()
        if not row:
            raise ApiError(404, "Not found")
        data = json.loads(row["data"])
        photos = list(data.get("photos") or [])
        if method == "POST" and len(seg) == 3:
            blob = self.read_raw(MAX_PHOTO)
            ext = sniff_image(blob)
            if not ext:
                raise ApiError(400, "Only JPG, PNG or WEBP photos / केवल JPG, PNG या WEBP फोटो")
            if len(photos) >= MAX_PHOTOS_PER_WORK:
                raise ApiError(400, f"At most {MAX_PHOTOS_PER_WORK} photos per work / एक कार्य में अधिकतम {MAX_PHOTOS_PER_WORK} फोटो")
            name = secrets.token_hex(8) + "." + ext
            (UPLOAD_DIR / name).write_bytes(blob)
            photos.append(name)
            data["photos"] = photos
            with conn:
                conn.execute("UPDATE items SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), seg[1]))
            return self.send_json(201, {"photo": name, "photos": photos})
        if method == "DELETE" and len(seg) == 4:
            if seg[3] not in photos:
                raise ApiError(404, "Not found")
            photos.remove(seg[3])
            data["photos"] = photos
            with conn:
                conn.execute("UPDATE items SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), seg[1]))
            remove_photo_file(seg[3])
            return self.send_json(200, {"photos": photos})
        raise ApiError(404, "Not found")

    def auth(self, conn):
        hdr = self.headers.get("Authorization", "")
        tok = hdr[7:].strip() if hdr.startswith("Bearer ") else ""
        if tok:
            h = hashlib.sha256(tok.encode()).hexdigest()
            row = conn.execute("SELECT expires FROM sessions WHERE h=?", (h,)).fetchone()
            if row and row["expires"] > time.time():
                return h
        raise ApiError(401, "Please log in again / कृपया फिर से लॉगिन करें")

    # ---- entry points
    def do_GET(self):
        self.handle_any("GET")

    def do_POST(self):
        self.handle_any("POST")

    def do_PUT(self):
        self.handle_any("PUT")

    def do_DELETE(self):
        self.handle_any("DELETE")

    def handle_any(self, method):
        try:
            path = urlparse(self.path).path
            if len(path) > 1:
                path = path.rstrip("/")
            if REQUIRE_HTTPS and not self.is_secure() and path != "/healthz":
                host = self.headers.get("Host", "")
                if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?", host):
                    raise ApiError(400, "Bad request")
                self.send_response(301 if method in ("GET", "HEAD") else 308)
                self.send_header("Location", "https://" + host + self.path)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if method == "GET" and path in ("/", "/index.html"):
                return self.serve_index()
            if method == "GET" and path == "/healthz":
                try:
                    with closing(connect()) as c:
                        c.execute("BEGIN IMMEDIATE")
                        c.execute("ROLLBACK")
                except sqlite3.Error:
                    return self.send_json(500, {"ok": False, "db_writable": False})
                return self.send_json(200, {"ok": True, "db_writable": True})
            if method == "GET" and path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            pm = re.fullmatch(r"/uploads/([a-f0-9]{16}\.(?:jpg|png|webp))", path)
            if method == "GET" and pm:
                return self.serve_photo(pm.group(1))
            if not path.startswith("/api/"):
                raise ApiError(404, "Not found")
            with closing(connect()) as conn:
                self.api(method, path[5:].split("/"), conn)
        except ApiError as e:
            self.send_json(e.code, {"error": e.msg})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            ref = secrets.token_hex(3).upper()
            sys.stderr.write(f"[ERROR {ref}] {self.command} {self.path}\n")
            traceback.print_exc()
            try:
                self.send_json(500, {"error": f"Server error / सर्वर में त्रुटि (code {ref}) — see the server window / सर्वर की विंडो देखें"})
            except Exception:
                pass

    # ---- API
    def api(self, method, seg, conn):
        ip = self.client_ip()
        head = seg[0]

        if method == "GET" and seg == ["public"]:
            return self.send_json(200, public_data(conn))

        if method == "POST" and seg == ["complaints"]:
            data = clean(COMPLAINT_NEW, self.read_json())
            if not limiter.allow("submit:" + ip, 10, 3600):
                raise ApiError(429, "Too many submissions. Try later. / बहुत अधिक प्रयास, बाद में करें।")
            if count_inbox(conn) >= MAX_INBOX:
                raise ApiError(503, "Inbox full, please contact the panchayat office")
            data.update(date=today(), status="open", reply="")
            with conn:
                cid = insert_item(conn, "complaints", data)
            notify_new_complaint(conn, cid, data)
            return self.send_json(201, {"id": cid})

        if method == "POST" and seg == ["complaints", "track"]:
            if not limiter.allow("track:" + ip, 30, 600):
                raise ApiError(429, "Too many attempts. Try later. / बहुत अधिक प्रयास, बाद में करें।")
            d = self.read_json()
            cid = str(d.get("id", "")).strip().upper()
            mob = re.sub(r"\s", "", str(d.get("mobile", "")))
            row = conn.execute("SELECT data FROM items WHERE id=? AND kind='complaints'", (cid,)).fetchone()
            if row:
                c = json.loads(row["data"])
                if hmac.compare_digest(re.sub(r"\s", "", c["mobile"]), mob):
                    return self.send_json(200, {k: c[k] for k in ("date", "category", "village", "details", "status", "reply")} | {"id": cid})
            raise ApiError(404, "Not found / नहीं मिली")

        if method == "POST" and seg == ["enquiries"]:
            data = clean(ENQUIRY_NEW, self.read_json())
            if not limiter.allow("submit:" + ip, 10, 3600):
                raise ApiError(429, "Too many submissions. Try later. / बहुत अधिक प्रयास, बाद में करें।")
            if count_inbox(conn) >= MAX_INBOX:
                raise ApiError(503, "Inbox full, please contact the panchayat office")
            data.update(date=today(), reply="")
            with conn:
                insert_item(conn, "enquiries", data)
            return self.send_json(201, {"ok": True})

        if method == "POST" and seg == ["login"]:
            key = "login:" + ip
            if limiter.recent(key, 900) >= 5:
                raise ApiError(429, "Too many wrong attempts. Try again after 15 minutes. / बहुत गलत प्रयास, 15 मिनट बाद कोशिश करें।")
            pw = self.read_json().get("password")
            stored = json.loads(conn.execute("SELECT value FROM settings WHERE key='_pw'").fetchone()["value"])
            if not isinstance(pw, str) or len(pw) > 200 or not check_pw(pw, stored):
                limiter.record(key)
                raise ApiError(401, "Wrong password / गलत पासवर्ड")
            limiter.clear(key)
            tok = secrets.token_urlsafe(32)
            with conn:
                conn.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
                conn.execute("INSERT INTO sessions(h,expires) VALUES(?,?)",
                             (hashlib.sha256(tok.encode()).hexdigest(), time.time() + SESSION_SECONDS))
            return self.send_json(200, {"token": tok})

        if head == "admin" and len(seg) >= 2:
            return self.admin(method, seg[1:], conn)

        raise ApiError(404, "Not found")

    def admin(self, method, seg, conn):
        sid = self.auth(conn)
        head = seg[0]

        if method == "GET" and seg == ["data"]:
            return self.send_json(200, admin_data(conn))

        if method == "GET" and seg == ["backup"]:
            return self.send_json(200, {"format": "boraj-panchayat-backup", "version": 1, **admin_data(conn)})

        if method == "POST" and seg == ["logout"]:
            with conn:
                conn.execute("DELETE FROM sessions WHERE h=?", (sid,))
            return self.send_json(200, {"ok": True})

        if method == "PUT" and seg == ["settings"]:
            upd = clean_present(SETTINGS_SCHEMA, self.read_json())
            with conn:
                for k, v in upd.items():
                    set_setting(conn, k, v)
            return self.send_json(200, get_settings(conn))

        if method == "POST" and seg == ["password"]:
            pw = self.read_json().get("password")
            if not isinstance(pw, str) or not 8 <= len(pw) <= 200:
                raise ApiError(400, "Password must be 8 or more characters / पासवर्ड कम से कम 8 अक्षर का हो")
            with conn:
                set_setting(conn, "_pw", hash_pw(pw))
                conn.execute("DELETE FROM sessions WHERE h<>?", (sid,))  # log out everyone else
            return self.send_json(200, {"ok": True})

        if method == "POST" and seg == ["restore"]:
            return self.restore(conn, self.read_json(MAX_RESTORE))

        if head == "works" and len(seg) >= 3 and seg[2] == "photos":
            return self.photos(method, seg, conn)

        if head == "sms":
            if method == "GET" and len(seg) == 1:
                since = time.time() - 86400
                log = [{"ts": r["ts"], "to": r["to_num"], "kind": r["kind"], "status": r["status"], "error": r["error"]}
                       for r in conn.execute("SELECT ts,to_num,kind,status,error FROM sms_log ORDER BY id DESC LIMIT 30")]
                sent = conn.execute("SELECT COUNT(*) FROM sms_log WHERE status='sent' AND t>?", (since,)).fetchone()[0]
                return self.send_json(200, {"provider": sms_provider(), "configured": sms_configured(), "config": sms_cfg(conn),
                                            "log": log, "sentToday": sent, "cap": SMS_DAILY_CAP})
            if method == "PUT" and len(seg) == 1:
                cfg = {**sms_cfg(conn), **clean_present(SMS_SCHEMA, self.read_json())}
                with conn:
                    set_setting(conn, "_sms", cfg)
                return self.send_json(200, cfg)
            if method == "POST" and seg == ["sms", "test"]:
                to = sms_cfg(conn)["alertPhone"]
                if not norm_mobile(to):
                    raise ApiError(400, "Save your alert mobile number first / पहले अलर्ट मोबाइल नंबर सहेजें")
                status, err = deliver_sms(to, f"Test SMS from {panchayat_name(conn)} website.", "test")
                return self.send_json(200, {"status": status, "error": err})
            raise ApiError(404, "Not found")

        if head in CRUD_KINDS:
            schema = SCHEMAS[head]
            if method == "POST" and len(seg) == 1:
                data = clean(schema, self.read_json())
                with conn:
                    iid = insert_item(conn, head, data)
                return self.send_json(201, {**data, "id": iid})
            if len(seg) == 2:
                row = conn.execute("SELECT data FROM items WHERE id=? AND kind=?", (seg[1], head)).fetchone()
                if not row:
                    raise ApiError(404, "Not found")
                if method == "PUT":
                    data = clean(schema, self.read_json(), json.loads(row["data"]))
                    with conn:
                        conn.execute("UPDATE items SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), seg[1]))
                    return self.send_json(200, {**data, "id": seg[1]})
                if method == "DELETE":
                    with conn:
                        conn.execute("DELETE FROM items WHERE id=?", (seg[1],))
                    for ph in json.loads(row["data"]).get("photos", []):
                        remove_photo_file(ph)
                    return self.send_json(200, {"ok": True})

        if head in INBOX_EDIT and len(seg) == 2:
            row = conn.execute("SELECT data FROM items WHERE id=? AND kind=?", (seg[1], head)).fetchone()
            if not row:
                raise ApiError(404, "Not found")
            if method == "PUT":
                old = json.loads(row["data"])
                data = {**old, **clean_present(INBOX_EDIT[head], self.read_json())}
                with conn:
                    conn.execute("UPDATE items SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), seg[1]))
                if head == "complaints":
                    notify_complaint_update(conn, seg[1], old, data)
                return self.send_json(200, {**data, "id": seg[1]})
            if method == "DELETE":
                with conn:
                    conn.execute("DELETE FROM items WHERE id=?", (seg[1],))
                return self.send_json(200, {"ok": True})

        raise ApiError(404, "Not found")

    def restore(self, conn, payload):
        if not isinstance(payload.get("settings"), dict):
            raise ApiError(400, "Not a valid backup file")
        kinds = [k for k in FULL_SCHEMAS if isinstance(payload.get(k), list)]
        if not kinds:
            raise ApiError(400, "Not a valid backup file")
        parsed = {}
        for k in kinds:  # validate everything first so a bad file changes nothing
            rows = payload[k]
            if len(rows) > MAX_INBOX:
                raise ApiError(400, "Backup too large")
            parsed[k] = []
            for r in rows:
                rid = r.get("id") if isinstance(r, dict) else None
                rid = rid if isinstance(rid, str) and re.fullmatch(r"[A-Za-z0-9-]{3,20}", rid) else None
                item = clean(FULL_SCHEMAS[k], r)
                if k == "works":
                    item["photos"] = [p for p in (r.get("photos") or [])
                                      if isinstance(p, str) and PHOTO_RX.fullmatch(p) and (UPLOAD_DIR / p).exists()][:MAX_PHOTOS_PER_WORK]
                parsed[k].append((rid, item))
        settings = clean_present(SETTINGS_SCHEMA, payload["settings"])
        with conn:
            for k in kinds:
                conn.execute("DELETE FROM items WHERE kind=?", (k,))
                for rid, data in parsed[k]:
                    insert_item(conn, k, data, rid)
            for k, v in settings.items():
                set_setting(conn, k, v)
        return self.send_json(200, {"ok": True, "restored": {k: len(parsed[k]) for k in kinds}})


# --------------------------------------------------------------------------
def cmd_set_password():
    import getpass
    init_db()
    pw = getpass.getpass("New admin password (8+ characters): ")
    if len(pw) < 8 or pw != getpass.getpass("Type it again: "):
        sys.exit("Passwords differ or are shorter than 8 characters. Nothing changed.")
    with closing(connect()) as conn, conn:
        set_setting(conn, "_pw", hash_pw(pw))
        conn.execute("DELETE FROM sessions")
    print("Password updated. All admin sessions were logged out.")


def cmd_check():
    """Plain-language self test: says what is wrong instead of leaving the user guessing."""
    ok = True

    def line(good, msg):
        nonlocal ok
        ok = ok and good
        print(("OK    " if good else "FAIL  ") + msg)

    line(sys.version_info >= (3, 9), f"Python {sys.version.split()[0]} (3.9 or newer is needed)")
    folder = Path(DB_PATH).parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        probe = folder / ".write-test"
        probe.write_text("x")
        probe.unlink()
        line(True, f"Folder {folder} can be written")
    except OSError as e:
        line(False, f"Cannot write to {folder}: {e}  (move the program to a folder you own, or set DB_PATH)")
    try:
        with closing(connect()) as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("ROLLBACK")
            has_pw = False
            try:
                has_pw = c.execute("SELECT 1 FROM settings WHERE key='_pw'").fetchone() is not None
            except sqlite3.Error:
                pass
        line(True, f"Database {DB_PATH} opens and can be written")
        print("      " + ("Admin account exists (forgot the password? run: python3 server.py set-password)"
                          if has_pw else "No admin account yet - it is created with a random password on the first start"))
    except sqlite3.Error as e:
        line(False, f"Database problem: {e}")
    try:
        with socket.socket() as sk:
            sk.bind((HOST, PORT))
        line(True, f"Port {PORT} is free")
    except OSError as e:
        line(False, f"Cannot use {HOST}:{PORT}: {e}  (another copy still running? try PORT=8080; ports below 1024 need admin rights)")
    if CERT_FILE or KEY_FILE:
        try:
            if not TLS_ON:
                raise ValueError("set BOTH CERT_FILE and KEY_FILE")
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(CERT_FILE, KEY_FILE)
            line(True, "HTTPS certificate and key load correctly")
        except (OSError, ssl.SSLError, ValueError) as e:
            line(False, f"HTTPS certificate problem: {e}")
    else:
        print("INFO  HTTPS is not enabled in this program (fine if a proxy such as Caddy provides it - see README)")
    print("INFO  SMS: " + (f"provider '{sms_provider()}' is configured" if sms_configured() else "not configured (optional)"))
    print("\n" + ("Everything needed is fine." if ok else "Fix the FAIL lines above, then start again."))
    sys.exit(0 if ok else 1)


def lan_ip():
    """This computer's address on the local network (no data is sent; used only to pick the right network card)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))
            return sk.getsockname()[0]
    except OSError:
        return None


def make_server():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    if TLS_ON:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(CERT_FILE, KEY_FILE)
        # handshake happens in each connection's own thread, so one slow visitor cannot block everybody
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    return srv


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "set-password":
        return cmd_set_password()
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        return cmd_check()
    init_db()
    try:
        srv = make_server()
    except (OSError, ssl.SSLError) as e:
        sys.exit(f"Could not start: {e}\nRun  python3 server.py check  to see what is wrong.")
    scheme = "https" if TLS_ON else "http"
    print(f"Gram Panchayat Boraj running at {scheme}://{HOST}:{PORT}  (Ctrl+C to stop)")
    if HOST in ("0.0.0.0", "::"):
        ip = lan_ip()
        print(f"Phones on the SAME Wi-Fi can open:  {scheme}://{ip}:{PORT}" if ip else
              "Phones on the same Wi-Fi: open http://<this computer's IP address>:%d" % PORT)
    if not TLS_ON and not TRUST_PROXY and HOST not in ("127.0.0.1", "localhost"):
        print("WARNING: this address is open to the network without HTTPS. Put HTTPS in front before real use (see README).")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
