"""End-to-end API tests. Run:  python3 -m unittest discover -s tests -v"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8791
URL = f"http://127.0.0.1:{PORT}"
PW = "test-password-1"


def call(method, path, body=None, token=None):
    req = urllib.request.Request(URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, DB_PATH=os.path.join(cls.tmp.name, "t.db"), PORT=str(PORT), ADMIN_PASSWORD=PW)
        cls.proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                if call("GET", "/healthz")[0] == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.tmp.cleanup()

    def login(self):
        code, d = call("POST", "/api/login", {"password": PW})
        self.assertEqual(code, 200)
        return d["token"]

    # ---- public side
    def test_01_public_has_no_private_data(self):
        code, d = call("GET", "/api/public")
        self.assertEqual(code, 200)
        self.assertEqual(len(d["villages"]), 7)
        self.assertNotIn("complaints", d)
        self.assertNotIn("enquiries", d)
        self.assertFalse(any(k.startswith("_") or k == "pass" for k in d["settings"]))
        self.assertEqual(d["settings"]["sarpanch"], "Devilal Gayri")

    def test_02_index_served_with_security_headers(self):
        with urllib.request.urlopen(URL + "/") as r:
            self.assertIn("text/html", r.headers["Content-Type"])
            self.assertIn("Content-Security-Policy", r.headers)
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")
            self.assertIn("Gram Panchayat", r.read().decode())

    def test_03_complaint_flow(self):
        good = {"name": "Ramesh", "mobile": "98290 12345", "village": "Kerdi", "category": "Water", "details": "No water for 3 days"}
        code, d = call("POST", "/api/complaints", good)
        self.assertEqual(code, 201)
        cid = d["id"]
        self.assertRegex(cid, r"^BRJ-[A-Z0-9]{6}$")
        # tracking needs the right mobile
        self.assertEqual(call("POST", "/api/complaints/track", {"id": cid, "mobile": "9999999999"})[0], 404)
        self.assertEqual(call("POST", "/api/complaints/track", {"id": "BRJ-NOPE00", "mobile": "9829012345"})[0], 404)
        code, c = call("POST", "/api/complaints/track", {"id": cid.lower(), "mobile": "9829012345"})
        self.assertEqual(code, 200)
        self.assertEqual(c["status"], "open")
        self.assertNotIn("mobile", c)
        # admin replies, villager sees it
        tok = self.login()
        code, _ = call("PUT", f"/api/admin/complaints/{cid}", {"status": "resolved", "reply": "Pipe repaired"}, tok)
        self.assertEqual(code, 200)
        _, c = call("POST", "/api/complaints/track", {"id": cid, "mobile": "98290 12345"})
        self.assertEqual((c["status"], c["reply"]), ("resolved", "Pipe repaired"))
        # the villager cannot change status through the public endpoint
        _, d2 = call("POST", "/api/complaints", {**good, "status": "resolved", "reply": "hacked"})
        _, a = call("GET", "/api/admin/data", token=tok)
        mine = [x for x in a["complaints"] if x["id"] == d2["id"]][0]
        self.assertEqual((mine["status"], mine["reply"]), ("open", ""))

    def test_04_validation(self):
        bad = [
            {"name": "", "mobile": "9829012345", "village": "Kerdi", "category": "Water", "details": "x"},
            {"name": "A", "mobile": "abc", "village": "Kerdi", "category": "Water", "details": "x"},
            {"name": "A", "mobile": "9829012345", "village": "Kerdi", "category": "Nope", "details": "x"},
            {"name": "A", "mobile": "9829012345", "village": "Kerdi", "category": "Water", "details": "x" * 2001},
        ]
        for b in bad:
            self.assertEqual(call("POST", "/api/complaints", b)[0], 400, b)

    def test_05_enquiry(self):
        code, _ = call("POST", "/api/enquiries", {"name": "Sita", "mobile": "9829012345", "subject": "Pension", "details": "How to apply?"})
        self.assertEqual(code, 201)
        tok = self.login()
        _, a = call("GET", "/api/admin/data", token=tok)
        self.assertTrue(any(e["subject"] == "Pension" for e in a["enquiries"]))

    def test_06_site_works_without_sms_provider(self):
        tok = self.login()
        d = call("GET", "/api/admin/sms", token=tok)[1]
        self.assertFalse(d["configured"])
        call("PUT", "/api/admin/sms", {"alertPhone": "9876500001"}, tok)
        code, _ = call("POST", "/api/complaints", {"name": "A", "mobile": "9829012345", "village": "Kerdi", "category": "Road", "details": "pothole"})
        self.assertEqual(code, 201)  # filing a complaint never fails because SMS is off
        for _ in range(40):
            log = call("GET", "/api/admin/sms", token=tok)[1]["log"]
            if log:
                break
            time.sleep(0.05)
        self.assertTrue(log and all(l["status"] == "skipped" for l in log))
        self.assertIn("not configured", log[0]["error"])

    # ---- admin side
    def test_10_admin_requires_login(self):
        for m, p in [("GET", "/api/admin/data"), ("GET", "/api/admin/backup"), ("POST", "/api/admin/notices"),
                     ("PUT", "/api/admin/settings"), ("POST", "/api/admin/password"), ("POST", "/api/admin/restore")]:
            self.assertEqual(call(m, p, {})[0], 401, p)
        self.assertEqual(call("GET", "/api/admin/data", token="forged")[0], 401)

    def test_11_crud_cycle_all_kinds(self):
        tok = self.login()
        samples = {
            "notices": {"title": "Gram Sabha", "category": "Gram Sabha", "body": "Sunday 10 AM", "pinned": True},
            "works": {"title": "CC road", "village": "Odeya", "category": "Road", "status": "ongoing", "cost": 250000, "progress": 40},
            "villages": {"name": "Eighth Village", "nameHi": "आठवाँ", "pop": 1200},
            "members": {"name": "Ward Panch", "role": "Ward Panch", "village": "Maal", "ward": "3", "phone": "98290 11111"},
            "meetings": {"title": "Gram Sabha", "place": "Panchayat Bhawan", "agenda": "Plan"},
            "budget": {"year": "2026-27", "head": "Grant", "type": "income", "amount": 500000},
        }
        for kind, body in samples.items():
            code, created = call("POST", f"/api/admin/{kind}", body, tok)
            self.assertEqual(code, 201, kind)
            iid = created["id"]
            _, pub = call("GET", "/api/public")
            self.assertTrue(any(x["id"] == iid for x in pub[kind]), f"{kind} visible publicly")
            key = next(iter(body))
            code, upd = call("PUT", f"/api/admin/{kind}/{iid}", {key: body[key] + " edited" if isinstance(body[key], str) else body[key]}, tok)
            self.assertEqual(code, 200, kind)
            # untouched fields survive a partial update
            for k, v in body.items():
                if k != key:
                    self.assertEqual(upd[k], v, f"{kind}.{k}")
            self.assertEqual(call("DELETE", f"/api/admin/{kind}/{iid}", token=tok)[0], 200)
            self.assertEqual(call("DELETE", f"/api/admin/{kind}/{iid}", token=tok)[0], 404)

    def test_12_admin_input_validation(self):
        tok = self.login()
        self.assertEqual(call("POST", "/api/admin/works", {"title": "x", "progress": 500}, tok)[0], 400)
        self.assertEqual(call("POST", "/api/admin/works", {"title": "x", "status": "bogus"}, tok)[0], 400)
        self.assertEqual(call("POST", "/api/admin/works", {"title": "", "village": "Kerdi"}, tok)[0], 400)
        self.assertEqual(call("POST", "/api/admin/notices", {"title": "ok", "date": "07-12-2026"}, tok)[0], 400)

    def test_13_settings_and_unknown_fields(self):
        tok = self.login()
        code, s = call("PUT", "/api/admin/settings", {"sPhone": "98290 00000", "sampleBanner": False, "_pw": "x", "evil": 1}, tok)
        self.assertEqual(code, 200)
        self.assertEqual(s["sPhone"], "98290 00000")
        self.assertNotIn("evil", s)
        self.assertEqual(call("POST", "/api/login", {"password": PW})[0], 200)  # password untouched by "_pw"

    def test_14_backup_restore_roundtrip(self):
        tok = self.login()
        call("POST", "/api/admin/notices", {"title": "Keep me"}, tok)
        code, backup = call("GET", "/api/admin/backup", token=tok)
        self.assertEqual(code, 200)
        self.assertNotIn("_pw", json.dumps(backup))
        n_before = len(backup["notices"])
        call("POST", "/api/admin/notices", {"title": "Temp"}, tok)
        code, r = call("POST", "/api/admin/restore", backup, tok)
        self.assertEqual(code, 200)
        _, a = call("GET", "/api/admin/data", token=tok)
        self.assertEqual(len(a["notices"]), n_before)
        self.assertEqual(len(a["complaints"]), len(backup["complaints"]))
        # a broken file changes nothing
        self.assertEqual(call("POST", "/api/admin/restore", {"settings": {}, "notices": [{"title": ""}]}, tok)[0], 400)
        _, a2 = call("GET", "/api/admin/data", token=tok)
        self.assertEqual(len(a2["notices"]), n_before)

    def test_20_password_change_and_logout(self):
        global PW
        tok, other = self.login(), self.login()
        self.assertEqual(call("POST", "/api/admin/password", {"password": "short"}, tok)[0], 400)
        self.assertEqual(call("POST", "/api/admin/password", {"password": "brand-new-pass-2"}, tok)[0], 200)
        old = PW
        PW = "brand-new-pass-2"
        self.assertEqual(call("GET", "/api/admin/data", token=other)[0], 401)  # other sessions dropped
        self.assertEqual(call("GET", "/api/admin/data", token=tok)[0], 200)
        self.assertEqual(call("POST", "/api/login", {"password": old})[0], 401)
        self.assertEqual(call("POST", "/api/admin/logout", {}, tok)[0], 200)
        self.assertEqual(call("GET", "/api/admin/data", token=tok)[0], 401)

    def test_99_login_lockout(self):
        # earlier tests may already have used up a failed attempt from this IP, so count from whatever is left
        codes = [call("POST", "/api/login", {"password": "wrong-wrong"})[0] for _ in range(6)]
        self.assertEqual(codes[0], 401)
        self.assertEqual(codes[-1], 429)
        self.assertLessEqual(codes.count(401), 5)
        self.assertEqual(call("POST", "/api/login", {"password": PW})[0], 429)  # even the right one is blocked


if __name__ == "__main__":
    unittest.main()
