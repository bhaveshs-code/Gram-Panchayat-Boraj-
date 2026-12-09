"""HTTPS, redirect and self-check tests. Needs the `openssl` command to make a throw-away certificate
(tests are skipped if it is missing).   Run:  python3 -m unittest discover -s tests -v"""
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server.py")
PW = "https-test-pass-1"


def start(env_extra, port, tmp):
    env = dict(os.environ, DB_PATH=os.path.join(tmp, f"db{port}.db"), PORT=str(port), ADMIN_PASSWORD=PW, **env_extra)
    p = subprocess.Popen([sys.executable, SERVER], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.1)
    p.kill()
    raise RuntimeError("server did not start")


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class Https(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.cert, cls.key = os.path.join(t, "cert.pem"), os.path.join(t, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-keyout", cls.key, "-out", cls.cert],
                       check=True, capture_output=True)
        cls.procs = [
            start({"CERT_FILE": cls.cert, "KEY_FILE": cls.key}, 8797, t),                 # speaks HTTPS itself
            start({"TRUST_PROXY": "1", "REQUIRE_HTTPS": "1"}, 8798, t),                    # behind a proxy, forces https
        ]
        # the client VERIFIES the certificate (we trust only our own test certificate)
        cls.ctx = ssl.create_default_context(cafile=cls.cert)

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            p.terminate()
            p.wait()
        cls.tmp.cleanup()

    def https(self, method, path, body=None, headers=None):
        c = http.client.HTTPSConnection("localhost", 8797, context=self.ctx, timeout=10)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json", **(headers or {})})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r

    def plain(self, method, path, headers=None, port=8798):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, body=b"{}" if method == "POST" else None, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r

    # ---- the server itself speaks HTTPS
    def test_site_and_login_over_https(self):
        code, body, r = self.https("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("Strict-Transport-Security", r.headers)
        self.assertIn(b"Gram Panchayat", body)
        code, body, _ = self.https("POST", "/api/login", {"password": PW})
        self.assertEqual(code, 200)
        token = json.loads(body)["token"]
        code, body, _ = self.https("GET", "/api/admin/data", headers={"Authorization": "Bearer " + token})
        self.assertEqual(code, 200)
        self.assertEqual(self.https("POST", "/api/login", {"password": "wrong-one"})[0], 401)

    def test_plain_http_to_https_port_does_not_work_or_leak(self):
        try:
            code, body, _ = self.plain("GET", "/", port=8797)
            self.assertNotIn(b"Gram Panchayat", body)
        except (http.client.HTTPException, OSError):
            pass  # connection refused / reset is the expected outcome

    def test_a_stalled_visitor_does_not_block_others(self):
        stalled = socket.create_connection(("127.0.0.1", 8797))  # opens TCP, never says hello
        try:
            self.assertEqual(self.https("GET", "/healthz")[0], 200)
        finally:
            stalled.close()

    # ---- behind a proxy with REQUIRE_HTTPS
    def test_redirects_http_to_https(self):
        code, _, r = self.plain("GET", "/api/public", {"Host": "boraj.example.in", "X-Forwarded-Proto": "http"})
        self.assertEqual(code, 301)
        self.assertEqual(r.headers["Location"], "https://boraj.example.in/api/public")
        code, _, r = self.plain("POST", "/api/login", {"Host": "boraj.example.in", "X-Forwarded-Proto": "http"})
        self.assertEqual(code, 308)  # keeps POST as POST
        code, _, r = self.plain("GET", "/api/public", {"Host": "boraj.example.in", "X-Forwarded-Proto": "https"})
        self.assertEqual(code, 200)
        self.assertIn("Strict-Transport-Security", r.headers)

    def test_redirect_cannot_be_abused(self):
        code, _, _ = self.plain("GET", "/", {"Host": "evil.com/steal?", "X-Forwarded-Proto": "http"})
        self.assertEqual(code, 400)

    def test_health_check_exempt_and_reports_db(self):
        code, body, _ = self.plain("GET", "/healthz", {"X-Forwarded-Proto": "http"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True, "db_writable": True})

    # ---- python3 server.py check
    def run_check(self, **env):
        e = dict(os.environ, DB_PATH=os.path.join(self.tmp.name, "check.db"), PORT="8799")
        e.update(env)
        r = subprocess.run([sys.executable, SERVER, "check"], env=e, capture_output=True, text=True, timeout=30)
        return r.returncode, r.stdout

    def test_check_command_passes_on_healthy_setup(self):
        code, out = self.run_check(CERT_FILE=self.cert, KEY_FILE=self.key)
        self.assertEqual(code, 0, out)
        self.assertIn("HTTPS certificate and key load correctly", out)
        self.assertNotIn("FAIL", out)

    def test_check_command_explains_problems(self):
        code, out = self.run_check(CERT_FILE="/nonexistent/cert.pem", KEY_FILE=self.key)
        self.assertEqual(code, 1)
        self.assertIn("FAIL  HTTPS certificate problem", out)
        code, out = self.run_check(PORT="8797")  # that port is in use by the test server above
        self.assertEqual(code, 1)
        self.assertIn("Cannot use", out)
        code, out = self.run_check(CERT_FILE=self.cert)  # only one of the two
        self.assertEqual(code, 1)
        self.assertIn("BOTH", out)


if __name__ == "__main__":
    unittest.main()
