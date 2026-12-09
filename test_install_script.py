"""Tests the server installer script (deploy/install_on_server.sh) in a sandbox: system commands such as
apt-get / systemctl / useradd are replaced by harmless stand-ins, everything else (files, passwords, the
real website process, the backup script) runs for real.   Run:  python3 -m unittest discover -s tests -v"""
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "install_on_server.sh")
PORT = 8805


@unittest.skipUnless(shutil.which("bash") and shutil.which("curl"), "bash and curl are needed")
class Installer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.mkdtemp()
        t = cls.t
        cls.bin = os.path.join(t, "bin")
        os.makedirs(cls.bin)
        real_curl = shutil.which("curl")
        fakes = {
            "apt-get": "exit 0",
            "useradd": 'echo "useradd $*" >> "$LOGF"',
            "chown": "exit 0",
            "caddy": "exit 0",  # present, so the installer skips the real Caddy download
            "ufw": "exit 0",
            "systemctl": 'echo "systemctl $*" >> "$LOGF"\n'
                         'if [ "$1" = enable ] && [ "$2" = "--now" ] && [ "$3" = boraj ]; then\n'
                         '  if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; then exit 0; fi\n'
                         '  ( set -a; . "$ENV_FILE"; set +a; cd "$APP_DIR"; nohup python3 "$APP_DIR/server.py" >"$SRV_LOG" 2>&1 & echo $! > "$PIDF" )\n'
                         'fi',
            "curl": f'case "$*" in *api.ipify.org*) echo 203.0.113.9;; *) exec {real_curl} "$@";; esac',
        }
        for name, body in fakes.items():
            p = os.path.join(cls.bin, name)
            with open(p, "w") as f:
                f.write("#!/bin/sh\n" + body + "\n")
            os.chmod(p, 0o755)
        cls.env = dict(
            os.environ, PATH=cls.bin + os.pathsep + os.environ["PATH"], SKIP_ROOT_CHECK="1", PORT=str(PORT),
            APP_DIR=os.path.join(t, "opt"), ENV_FILE=os.path.join(t, "boraj.env"), UNIT=os.path.join(t, "boraj.service"),
            CADDYFILE=os.path.join(t, "caddy", "Caddyfile"), CRON_FILE=os.path.join(t, "cron", "boraj-backup"),
            BACKUP_DIR=os.path.join(t, "backups"), LOGF=os.path.join(t, "calls.log"), PIDF=os.path.join(t, "pid"),
            SRV_LOG=os.path.join(t, "server.log"))
        cls.first = cls.run_script(["boraj-panchayat.in"])
        cls.pw = next((l.split(":")[-1].strip() for l in cls.first.stdout.splitlines() if "ADMIN PASSWORD" in l), None)

    @classmethod
    def run_script(cls, args):
        return subprocess.run(["bash", SCRIPT] + args, env=cls.env, capture_output=True, text=True, timeout=120)

    @classmethod
    def tearDownClass(cls):
        try:
            with open(cls.env["PIDF"]) as f:
                os.kill(int(f.read()), 15)
        except Exception:
            pass
        shutil.rmtree(cls.t, ignore_errors=True)

    def login(self, pw):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/login", method="POST",
                                     data=json.dumps({"password": pw}).encode(),
                                     headers={"Content-Type": "application/json", "X-Forwarded-Proto": "https"})  # what Caddy adds
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code

    def read(self, key):
        with open(self.env[key]) as f:
            return f.read()

    def test_script_is_valid_bash(self):
        self.assertEqual(subprocess.run(["bash", "-n", SCRIPT]).returncode, 0)

    def test_first_install_succeeds_and_prints_password_once(self):
        self.assertEqual(self.first.returncode, 0, self.first.stdout + self.first.stderr)
        self.assertIn("https://boraj-panchayat.in", self.first.stdout)
        self.assertRegex(self.pw or "", r"^[a-z2-9]{12}$")
        self.assertEqual(self.login(self.pw), 200)          # the printed password really logs in
        self.assertEqual(self.login("wrong-password-1"), 401)

    def test_installed_site_forces_https(self):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        c.request("GET", "/", headers={"Host": "boraj-panchayat.in"})
        r = c.getresponse()
        self.assertEqual((r.status, r.getheader("Location")), (301, "https://boraj-panchayat.in/"))
        c.close()

    def test_password_is_not_left_in_settings_file(self):
        env = self.read("ENV_FILE")
        self.assertNotIn("ADMIN_PASSWORD=", env)
        self.assertNotIn(self.pw, env)
        self.assertIn("TRUST_PROXY=1", env)
        self.assertIn("REQUIRE_HTTPS=1", env)
        self.assertEqual(stat.S_IMODE(os.stat(self.env["ENV_FILE"]).st_mode), 0o600)

    def test_files_service_and_caddy_config(self):
        app = self.env["APP_DIR"]
        self.assertTrue(os.path.exists(f"{app}/server.py") and os.path.exists(f"{app}/static/index.html"))
        unit = self.read("UNIT")
        for need in ("User=boraj", "Restart=always", f"EnvironmentFile={self.env['ENV_FILE']}", f"ReadWritePaths={app}/data", "ProtectSystem=strict"):
            self.assertIn(need, unit)
        caddy = self.read("CADDYFILE")
        self.assertIn("boraj-panchayat.in {", caddy)
        self.assertIn(f"reverse_proxy 127.0.0.1:{PORT}", caddy)
        calls = self.read("LOGF")
        self.assertIn("systemctl enable --now boraj", calls)
        self.assertIn("systemctl restart caddy", calls)
        self.assertIn("useradd --system", calls)
        self.assertEqual(stat.S_IMODE(os.stat(f"{app}/data").st_mode), 0o700)

    def test_dns_hint_when_domain_does_not_point_here(self):
        self.assertIn("A  record", self.first.stdout)
        self.assertIn("203.0.113.9", self.first.stdout)

    def test_daily_backup_script_really_works(self):
        cron = self.env["CRON_FILE"]
        self.assertTrue(os.access(cron, os.X_OK))
        self.assertEqual(subprocess.run(["sh", "-n", cron]).returncode, 0)
        r = subprocess.run(["sh", cron], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        dbs = [f for f in os.listdir(self.env["BACKUP_DIR"]) if f.startswith("panchayat-")]
        self.assertEqual(len(dbs), 1)
        con = sqlite3.connect(os.path.join(self.env["BACKUP_DIR"], dbs[0]))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM items WHERE kind='villages'").fetchone()[0], 7)
        con.close()

    def test_zz_rerun_updates_without_touching_data_or_password(self):
        before = self.read("ENV_FILE")
        r = self.run_script(["boraj-panchayat.in"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("ADMIN PASSWORD", r.stdout)               # no new password on an update
        self.assertEqual(self.read("ENV_FILE"), before)
        self.assertEqual(self.login(self.pw), 200)                 # the old password still works

    def test_rejects_bad_input(self):
        for args in ([], ["not a domain"], ["localhost"], ["evil.com; rm -rf /"]):
            r = self.run_script(args)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn("ERROR", r.stderr)


if __name__ == "__main__":
    unittest.main()
