#!/usr/bin/env bash
# Gram Panchayat Boraj - one-command installer for a fresh Ubuntu / Debian server.
#
#   sudo bash deploy/install_on_server.sh your-domain.in
#
# What it does:  installs Caddy (free automatic HTTPS), copies the website to /opt/boraj-panchayat,
#                runs it as a background service that restarts by itself, and makes a daily backup.
# Run it again any time to UPDATE the website; your data (data/ folder) is never overwritten.
set -euo pipefail

DOMAIN="${1:-}"
APP_DIR="${APP_DIR:-/opt/boraj-panchayat}"
ENV_FILE="${ENV_FILE:-/etc/boraj.env}"
UNIT="${UNIT:-/etc/systemd/system/boraj.service}"
CADDYFILE="${CADDYFILE:-/etc/caddy/Caddyfile}"
CRON_FILE="${CRON_FILE:-/etc/cron.daily/boraj-backup}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/boraj}"
PORT="${PORT:-8000}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say() { printf '\n== %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

[ -n "$DOMAIN" ] || die "Please give your domain name, e.g.:  sudo bash deploy/install_on_server.sh boraj-panchayat.in"
[[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$ ]] || die "'$DOMAIN' does not look like a domain name (example: boraj-panchayat.in)"
[ "${SKIP_ROOT_CHECK:-0}" = 1 ] || [ "$(id -u)" = 0 ] || die "Run this with sudo:  sudo bash deploy/install_on_server.sh $DOMAIN"
[ -f "$SRC/server.py" ] && [ -f "$SRC/static/index.html" ] || die "Run this from the unzipped boraj-panchayat folder (server.py not found next to deploy/)."
PYTHON="$(command -v python3)" || die "python3 is not installed (try: apt-get install -y python3)"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || die "Python 3.9 or newer is needed. Use Ubuntu 22.04 or 24.04."

# ---------------------------------------------------------------- Caddy (official repository)
if ! command -v caddy >/dev/null 2>&1; then
  say "Installing Caddy (gives the free HTTPS padlock)"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -y
  apt-get install -y caddy
fi

# ---------------------------------------------------------------- the website
say "Copying the website to $APP_DIR (your data stays untouched)"
id -u boraj >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin boraj
mkdir -p "$APP_DIR/static" "$APP_DIR/data"
install -m 644 "$SRC/server.py" "$APP_DIR/server.py"
install -m 644 "$SRC/static/index.html" "$APP_DIR/static/index.html"
chown -R boraj:boraj "$APP_DIR"
chmod 700 "$APP_DIR/data"

FIRST_RUN=0
[ -f "$APP_DIR/data/panchayat.db" ] || FIRST_RUN=1

if [ ! -f "$ENV_FILE" ]; then
  say "Creating settings file $ENV_FILE"
  {
    echo "HOST=127.0.0.1"
    echo "PORT=$PORT"
    echo "TRUST_PROXY=1"
    echo "REQUIRE_HTTPS=1"
    echo "# SMS (optional) - remove the # and fill in, then run: sudo systemctl restart boraj"
    echo "#SMS_PROVIDER=fast2sms"
    echo "#FAST2SMS_KEY=your-key"
    echo "#SMS_LANG=hi"
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

ADMIN_PW=""
if [ "$FIRST_RUN" = 1 ]; then
  ADMIN_PW="$("$PYTHON" -c 'import secrets; print("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(12)))')"
  grep -v '^ADMIN_PASSWORD=' "$ENV_FILE" > "$ENV_FILE.tmp" || true
  echo "ADMIN_PASSWORD=$ADMIN_PW" >> "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

say "Setting up the background service"
cat > "$UNIT" <<EOF
[Unit]
Description=Gram Panchayat Boraj website
After=network.target

[Service]
User=boraj
Group=boraj
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$PYTHON $APP_DIR/server.py
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$APP_DIR/data

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now boraj
systemctl restart boraj

say "Waiting for the website to start"
ok=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
[ "$ok" = 1 ] || die "The website did not start. See why with:  sudo journalctl -u boraj -n 50 --no-pager"

# the password is needed only for the very first start; do not leave it lying in the settings file
if [ "$FIRST_RUN" = 1 ]; then
  grep -v '^ADMIN_PASSWORD=' "$ENV_FILE" > "$ENV_FILE.tmp" || true
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
fi

# ---------------------------------------------------------------- HTTPS front door
say "Setting up HTTPS for $DOMAIN"
mkdir -p "$(dirname "$CADDYFILE")"
[ -f "$CADDYFILE" ] && [ ! -f "$CADDYFILE.bak" ] && cp "$CADDYFILE" "$CADDYFILE.bak"
cat > "$CADDYFILE" <<EOF
$DOMAIN {
    encode gzip
    reverse_proxy 127.0.0.1:$PORT
}
EOF
systemctl enable caddy >/dev/null 2>&1 || true
systemctl restart caddy

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
fi

# ---------------------------------------------------------------- daily backup
say "Setting up daily backups in $BACKUP_DIR (kept 14 days)"
mkdir -p "$(dirname "$CRON_FILE")"
cat > "$CRON_FILE" <<EOF
#!/bin/sh
set -e
D="$BACKUP_DIR"
mkdir -p "\$D"; chmod 700 "\$D"
S=\$(date +%F)
$PYTHON - "\$D/panchayat-\$S.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("$APP_DIR/data/panchayat.db")
dst = sqlite3.connect(sys.argv[1])
src.backup(dst)
dst.close(); src.close()
PY
tar -czf "\$D/uploads-\$S.tar.gz" -C "$APP_DIR/data" uploads 2>/dev/null || true
find "\$D" -type f -mtime +14 -delete
EOF
chmod 755 "$CRON_FILE"

# ---------------------------------------------------------------- DNS hint
PUBLIC_IP="$(curl -4 -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)"
DOMAIN_IP="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk 'NR==1{print $1}' || true)"
echo
echo "=============================================================="
echo " DONE.  Open:  https://$DOMAIN"
if [ -n "$ADMIN_PW" ]; then
  echo
  echo " ADMIN PASSWORD (shown only once - write it down):  $ADMIN_PW"
  echo " After logging in, change it in Admin > Settings."
fi
echo
if [ -n "$PUBLIC_IP" ] && [ "$DOMAIN_IP" != "$PUBLIC_IP" ]; then
  echo " ATTENTION: $DOMAIN points to '${DOMAIN_IP:-nowhere yet}' but this server is $PUBLIC_IP."
  echo " In your domain's DNS settings create an  A  record:  $DOMAIN  ->  $PUBLIC_IP"
  echo " The padlock appears 1-2 minutes after the DNS is correct."
else
  echo " The padlock certificate is fetched automatically; it can take a minute the first time."
fi
echo " Also make sure ports 80 and 443 are open in your server provider's firewall panel."
echo " Update later: unzip the new version here and run this same command again."
echo " Logs:   sudo journalctl -u boraj -n 50 --no-pager"
echo "=============================================================="
