"""Photo-upload and SMS tests. SMS goes to a fake provider running inside the test.
Run:  python3 -m unittest discover -s tests -v"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402  (only used for provider_send format tests)

APP_PORT, FAKE_PORT = 8794, 8793
APP = f"http://127.0.0.1:{APP_PORT}"
FAKE = f"http://127.0.0.1:{FAKE_PORT}"
PW = "feature-test-pass"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 200

RECEIVED = []  # what the fake SMS provider got


class FakeProvider(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        RECEIVED.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": raw.decode()})
        if self.path == "/fail":
            code, out = 500, b"{}"
        elif self.path.startswith("/twilio"):
            code, out = 201, b'{"sid":"SM1"}'
        elif self.path == "/f2s":
            code, out = 200, b'{"return":true,"message":["ok"]}'
        else:
            code, out = 200, b"{}"
        self.send_response(code)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def call(method, path, body=None, token=None, raw=None, ctype=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(APP + path, method=method, data=data)
    if raw is not None:
        req.add_header("Content-Type", ctype or "application/octet-stream")
    elif body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            b = r.read()
            return r.status, (json.loads(b) if r.headers.get_content_type() == "application/json" else b), r.headers
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            return e.code, json.loads(b), e.headers
        except ValueError:
            return e.code, b, e.headers


def wait_for(cond, secs=4):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeProvider)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, DB_PATH=os.path.join(cls.tmp.name, "f.db"), PORT=str(APP_PORT), ADMIN_PASSWORD=PW,
                   SMS_PROVIDER="webhook", SMS_WEBHOOK_URL=FAKE + "/hook", SMS_WEBHOOK_SECRET="s3cret")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                if call("GET", "/healthz")[0] == 200:
                    break
            except Exception:
                time.sleep(0.1)
        cls.uploads = os.path.join(cls.tmp.name, "uploads")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.fake.shutdown()
        cls.tmp.cleanup()

    def tok(self):
        return call("POST", "/api/login", {"password": PW})[1]["token"]

    def new_work(self, tok):
        return call("POST", "/api/admin/works", {"title": "Road", "village": "Boraj"}, tok)[1]["id"]

    # ------------------------------------------------------------------ photos
    def test_photo_lifecycle(self):
        tok = self.tok()
        wid = self.new_work(tok)
        code, r, _ = call("POST", f"/api/admin/works/{wid}/photos", token=tok, raw=PNG, ctype="image/png")
        self.assertEqual(code, 201)
        name = r["photo"]
        self.assertRegex(name, r"^[a-f0-9]{16}\.png$")
        code, body, h = call("GET", "/uploads/" + name)  # public, no login
        self.assertEqual((code, body), (200, PNG))
        self.assertEqual(h["Content-Type"], "image/png")
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        _, pub, _ = call("GET", "/api/public")
        self.assertEqual([w for w in pub["works"] if w["id"] == wid][0]["photos"], [name])
        # editing the work's text must not lose its photos
        call("PUT", f"/api/admin/works/{wid}", {"title": "Road renamed", "progress": 50}, tok)
        _, pub, _ = call("GET", "/api/public")
        w = [w for w in pub["works"] if w["id"] == wid][0]
        self.assertEqual((w["title"], w["photos"]), ("Road renamed", [name]))
        # a client cannot inject photo names through a normal save
        call("PUT", f"/api/admin/works/{wid}", {"photos": ["../../server.py"]}, tok)
        _, pub, _ = call("GET", "/api/public")
        self.assertEqual([w for w in pub["works"] if w["id"] == wid][0]["photos"], [name])
        # delete one photo
        self.assertEqual(call("DELETE", f"/api/admin/works/{wid}/photos/{name}", token=tok)[0], 200)
        self.assertEqual(call("GET", "/uploads/" + name)[0], 404)
        self.assertFalse(os.path.exists(os.path.join(self.uploads, name)))

    def test_deleting_work_removes_files(self):
        tok = self.tok()
        wid = self.new_work(tok)
        name = call("POST", f"/api/admin/works/{wid}/photos", token=tok, raw=JPG, ctype="image/jpeg")[1]["photo"]
        self.assertTrue(os.path.exists(os.path.join(self.uploads, name)))
        call("DELETE", f"/api/admin/works/{wid}", token=tok)
        self.assertFalse(os.path.exists(os.path.join(self.uploads, name)))

    def test_photo_rules(self):
        tok = self.tok()
        wid = self.new_work(tok)
        up = lambda raw, ct="image/png", t=tok: call("POST", f"/api/admin/works/{wid}/photos", token=t, raw=raw, ctype=ct)[0]
        self.assertEqual(up(PNG, t=None), 401)                       # must be logged in
        self.assertEqual(up(b"<script>alert(1)</script>"), 400)       # html pretending to be a png
        self.assertEqual(up(b"GIF89a" + b"\0" * 50, "image/gif"), 400)
        self.assertEqual(up(JPG + b"\0" * (5 * 1024 * 1024)), 413)    # over 5 MB
        for _ in range(6):
            self.assertEqual(up(PNG), 201)
        self.assertEqual(up(PNG), 400)                                # 7th refused
        self.assertEqual(call("POST", "/api/admin/works/nope/photos", token=tok, raw=PNG)[0], 404)

    def test_uploads_path_safety(self):
        for p in ("/uploads/../server.py", "/uploads/..%2fserver.py", "/uploads/zzzz.png", "/uploads/"):
            self.assertEqual(call("GET", p)[0], 404, p)

    def test_restore_keeps_photos(self):
        tok = self.tok()
        wid = self.new_work(tok)
        name = call("POST", f"/api/admin/works/{wid}/photos", token=tok, raw=PNG)[1]["photo"]
        backup = call("GET", "/api/admin/backup", token=tok)[1]
        self.assertEqual(call("POST", "/api/admin/restore", backup, tok)[0], 200)
        _, pub, _ = call("GET", "/api/public")
        self.assertIn(name, [p for w in pub["works"] for p in w["photos"]])

    # ------------------------------------------------------------------ SMS flow
    def test_sms_flow(self):
        tok = self.tok()
        self.assertEqual(call("PUT", "/api/admin/sms", {"alertPhone": "98765 00001"}, tok)[0], 200)
        RECEIVED.clear()
        complaint = {"name": "Ramesh", "mobile": "9829012345", "village": "Kerdi", "category": "Water", "details": "Handpump broken"}
        cid = call("POST", "/api/complaints", complaint)[1]["id"]
        self.assertTrue(wait_for(lambda: len(RECEIVED) >= 2), "expected 2 SMS (sarpanch alert + villager receipt)")
        msgs = {json.loads(r["body"])["number"]: json.loads(r["body"])["message"] for r in RECEIVED}
        self.assertIn(cid, msgs["9876500001"])                       # Sarpanch alert
        self.assertIn("Kerdi", msgs["9876500001"])
        self.assertIn(cid, msgs["9829012345"])                       # villager receipt
        self.assertEqual(RECEIVED[0]["headers"]["x-webhook-secret"], "s3cret")
        self.assertEqual(json.loads(RECEIVED[0]["body"])["to"][:3], "+91")
        # status change -> villager told; saving the same thing again -> silence
        RECEIVED.clear()
        call("PUT", f"/api/admin/complaints/{cid}", {"status": "resolved", "reply": "Fixed today"}, tok)
        self.assertTrue(wait_for(lambda: len(RECEIVED) == 1))
        m = json.loads(RECEIVED[0]["body"])
        self.assertEqual(m["number"], "9829012345")
        self.assertIn("resolved", m["message"])
        self.assertIn("Fixed today", m["message"])
        call("PUT", f"/api/admin/complaints/{cid}", {"status": "resolved", "reply": "Fixed today"}, tok)
        time.sleep(0.5)
        self.assertEqual(len(RECEIVED), 1)

    def test_sms_per_number_limit_and_toggles(self):
        tok = self.tok()
        call("PUT", "/api/admin/sms", {"alertPhone": "", "notifyFile": True}, tok)
        RECEIVED.clear()
        victim = {"name": "X", "mobile": "9000011111", "village": "Kerdi", "category": "Water", "details": "spam test"}
        for _ in range(5):
            self.assertEqual(call("POST", "/api/complaints", victim)[0], 201)
        self.assertTrue(wait_for(lambda: len(RECEIVED) >= 3))
        time.sleep(0.6)
        self.assertEqual(len(RECEIVED), 3, "a single number may get only 3 receipts per day")
        log = call("GET", "/api/admin/sms", token=tok)[1]["log"]
        self.assertGreaterEqual(len([l for l in log if l["status"] == "skipped" and "limit" in l["error"]]), 2)
        # turning receipts off stops them
        call("PUT", "/api/admin/sms", {"notifyFile": False}, tok)
        RECEIVED.clear()
        call("POST", "/api/complaints", {**victim, "mobile": "9000022222"})
        time.sleep(0.6)
        self.assertEqual(len(RECEIVED), 0)

    def test_sms_admin_endpoints(self):
        tok = self.tok()
        for m, p in [("GET", "/api/admin/sms"), ("PUT", "/api/admin/sms"), ("POST", "/api/admin/sms/test")]:
            self.assertEqual(call(m, p, {})[0], 401)
        self.assertEqual(call("PUT", "/api/admin/sms", {"alertPhone": "not a number"}, tok)[0], 400)
        call("PUT", "/api/admin/sms", {"alertPhone": ""}, tok)
        self.assertEqual(call("POST", "/api/admin/sms/test", {}, tok)[0], 400)   # nothing to send to
        call("PUT", "/api/admin/sms", {"alertPhone": "9876500009"}, tok)
        RECEIVED.clear()
        code, r, _ = call("POST", "/api/admin/sms/test", {}, tok)
        self.assertEqual((code, r["status"]), (200, "sent"))
        d = call("GET", "/api/admin/sms", token=tok)[1]
        self.assertTrue(d["configured"])
        self.assertEqual(d["provider"], "webhook")

    def test_sms_settings_are_private(self):
        pub = json.dumps(call("GET", "/api/public")[1])
        self.assertNotIn("alertPhone", pub)
        self.assertNotIn("9876500009", pub)

    # ------------------------------------------------------------------ provider request formats (in-process)
    def test_provider_twilio_format(self):
        RECEIVED.clear()
        env = {"SMS_PROVIDER": "twilio", "TWILIO_SID": "ACtest", "TWILIO_TOKEN": "tok", "TWILIO_FROM": "+15550001",
               "TWILIO_API_BASE": FAKE + "/twilio"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(server.provider_send("9829012345", "Hello"), (True, ""))
        r = RECEIVED[-1]
        self.assertEqual(r["path"], "/twilio/2010-04-01/Accounts/ACtest/Messages.json")
        self.assertEqual(urllib.parse.parse_qs(r["body"]), {"To": ["+919829012345"], "From": ["+15550001"], "Body": ["Hello"]})
        self.assertEqual(r["headers"]["authorization"], "Basic " + base64.b64encode(b"ACtest:tok").decode())

    def test_provider_fast2sms_format(self):
        RECEIVED.clear()
        env = {"SMS_PROVIDER": "fast2sms", "FAST2SMS_KEY": "KEY123", "FAST2SMS_URL": FAKE + "/f2s"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(server.provider_send("9829012345", "Hello"), (True, ""))
        r = RECEIVED[-1]
        self.assertEqual(r["headers"]["authorization"], "KEY123")
        self.assertEqual(json.loads(r["body"]), {"route": "q", "message": "Hello", "numbers": "9829012345", "language": "english"})
        with mock.patch.dict(os.environ, env):
            server.provider_send("9829012345", "नमस्ते")
        self.assertEqual(json.loads(RECEIVED[-1]["body"])["language"], "unicode")

    def test_provider_failure_is_reported_not_raised(self):
        with mock.patch.dict(os.environ, {"SMS_PROVIDER": "webhook", "SMS_WEBHOOK_URL": FAKE + "/fail"}):
            self.assertEqual(server.provider_send("9829012345", "x"), (False, "HTTP 500"))
        with mock.patch.dict(os.environ, {"SMS_PROVIDER": "webhook", "SMS_WEBHOOK_URL": "http://127.0.0.1:9/nothing"}):
            ok, err = server.provider_send("9829012345", "x")
            self.assertFalse(ok)
            self.assertTrue(err)

    def test_mobile_normalising(self):
        n = server.norm_mobile
        self.assertEqual(n("98290 12345"), "9829012345")
        self.assertEqual(n("+91 98290 12345"), "9829012345")
        self.assertEqual(n("098290 12345"), "9829012345")
        self.assertIsNone(n("12345"))
        self.assertIsNone(n(""))


if __name__ == "__main__":
    unittest.main()
