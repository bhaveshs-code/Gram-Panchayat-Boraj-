# Gram Panchayat Boraj – website + backend

Needs only **Python 3.9 or newer**. Nothing to install. Data is stored in one file: `data/panchayat.db`.

## Quick start (no technical knowledge needed)

**Do not double-click `index.html`.** That only shows an empty page that says it cannot connect, because the website's brain is the `server.py` program, which must be running.

**Windows**
1. Install Python once: open https://www.python.org/downloads/ , download it, and in the installer **tick "Add python.exe to PATH"**, then Install.
2. Unzip this folder (right-click the zip → *Extract All*).
3. Double-click **`START_WINDOWS.bat`**. A black window opens and your browser opens the website.
4. The first time, the black window shows an **ADMIN PASSWORD**. Write it down.
5. Keep the black window open while the website is in use. Closing it stops the website.

**Mac / Linux:** run `START_MAC_LINUX.sh` (or `python3 server.py` in a terminal).

This runs the website on your own computer only (http://127.0.0.1:8000).

### Using it on mobile phones

**A. Try it on your phone (same Wi-Fi, no internet needed).** Double-click **`START_WINDOWS_PHONES_ON_WIFI.bat`** (Mac/Linux: `HOST=0.0.0.0 ./START_MAC_LINUX.sh`). The black window prints a line like `Phones on the SAME Wi-Fi can open: http://192.168.1.20:8000`. Connect the phone to the same Wi-Fi and type that address in the phone's browser. If Windows asks about the firewall, click *Allow*. The computer must stay on. This is not encrypted, so use it only on your own trusted Wi-Fi.

**B. For all villagers (anywhere, on their own mobile data).** The website must run on an internet server with a domain name and HTTPS; follow *Put it on the internet with HTTPS* below. The page already fits phone screens, and photos are shrunk on the phone before upload.

## Run it (other ways)

```
python3 server.py
```
(on Windows the command is `python server.py` or `py server.py`)

Open http://127.0.0.1:8000

On the **very first start** the server creates the admin account and prints a random password **once**. Write it down.
(Or choose your own: `ADMIN_PASSWORD="your-password" python3 server.py` on the first start.)
Forgot it? Stop the server and run `python3 server.py set-password`.

Admin page: click **🔐 एडमिन लॉगिन** at the top right of the website.

## Put it on the internet with HTTPS (the padlock)

> **Easiest way:** follow **`GO_ONLINE.md`** (Hindi + English). It uses `deploy/install_on_server.sh`, which does all of the steps below with one command on a fresh Ubuntu server. The manual options below are for people who want to understand or customise it.

HTTPS needs the server program running on a computer that has a public address and a domain name. It cannot come from just opening or uploading the HTML file.

**Option 1 – real website (recommended).** You need a small Linux server (a VPS) and a domain name (for example `boraj-panchayat.in`) whose DNS *A record* points to the server's IP address.

1. Copy this folder to the server and start it: `TRUST_PROXY=1 REQUIRE_HTTPS=1 python3 server.py`
2. Install Caddy (https://caddyserver.com/docs/install) and put this in `/etc/caddy/Caddyfile`:
   ```
   boraj-panchayat.in {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   then run `sudo systemctl reload caddy`. Caddy fetches and renews the free HTTPS certificate by itself. Ports 80 and 443 must be open in the server's firewall.
3. Open `https://boraj-panchayat.in`.

To keep the server running after a reboot, create `/etc/systemd/system/boraj.service`:
```
[Unit]
Description=Gram Panchayat Boraj
After=network.target
[Service]
WorkingDirectory=/home/YOURUSER/boraj-panchayat
Environment=TRUST_PROXY=1 REQUIRE_HTTPS=1
ExecStart=/usr/bin/python3 /home/YOURUSER/boraj-panchayat/server.py
Restart=always
User=YOURUSER
[Install]
WantedBy=multi-user.target
```
and run `sudo systemctl enable --now boraj`. (Set `ADMIN_PASSWORD=...` in an `Environment=` line **before the first start**, or read the generated password with `journalctl -u boraj`.)

**Option 2 – the server program does HTTPS itself.** If you already have a certificate and key (for example from certbot):
`CERT_FILE=/path/fullchain.pem KEY_FILE=/path/privkey.pem PORT=443 python3 server.py`
(port 443 needs administrator rights; restart the program after each certificate renewal).

**Option 3 – quick demo from your own computer.** Start `python3 server.py`, then use a tunnel such as Cloudflare Tunnel: `cloudflared tunnel --url http://localhost:8000`. It prints a temporary `https://…` address you can open on any phone. Good for trying it out; the address changes and works only while your computer and the tunnel are running.

Inside the office network only (no HTTPS): `HOST=0.0.0.0 python3 server.py`, then use the computer's IP, e.g. http://192.168.1.20:8000.

Settings (environment variables): `HOST`, `PORT`, `DB_PATH`, `ADMIN_PASSWORD`, `TRUST_PROXY`, `CERT_FILE`, `KEY_FILE`, `REQUIRE_HTTPS`, plus the SMS variables below.

## If the admin login shows an error

First run **`python3 server.py check`**: it tests Python, folders, database, port and certificate files and tells you what is wrong. Also, `/healthz` on your address should show `{"ok": true, "db_writable": true}`.

| What you see | What it means | What to do |
|---|---|---|
| "This page was opened as a file" | `index.html` was double-clicked | Start `server.py` and open the address it prints |
| "The server did not answer correctly (HTTP 404 / 405 / 501)" | Only the HTML was uploaded to a normal web host, or the address points somewhere else | Run the whole folder with `server.py`; the website and API must come from the same address |
| "Could not reach the server" | `server.py` is stopped, the address is wrong, or a firewall blocks it | Start it, run `check`, open the port |
| "Server error (code A1B2C3)" | A problem inside the server | In the window/log where `server.py` runs, find `[ERROR A1B2C3]` and the lines under it |
| "Wrong password" | The password differs from the one set at first start | `python3 server.py set-password` |
| "Too many wrong attempts" | 5 wrong tries | Wait 15 minutes |

## What the backend does

| Who | What |
|---|---|
| Everyone | Reads notices, works, villages, members, meetings, budget. Files complaints and enquiries. Tracks a complaint with its number + mobile. |
| Sarpanch (login) | Adds / edits / deletes notices, works, villages (you can add the 8th village), members, meetings, budget. Replies to complaints and enquiries. Changes settings and password. Downloads and restores backups. |

Complaints and enquiries (with mobile numbers) are **never** sent to the public pages; only the logged-in admin can read them.

## Photos

In **Admin → Works → Add / Edit** use the *Photos* box to attach up to 6 photos per work (JPG, PNG or WEBP).
Photos are shrunk on the phone before upload (so they use little mobile data) and shown on the public *Works* cards.
They are stored in `data/uploads/`. **Back up that folder together with `data/panchayat.db`** (the *Download backup* button saves the text data only, not the image files).

## SMS alerts

Admin → **SMS** tab: enter your mobile number and choose what to send:
- SMS to the Sarpanch when a new complaint arrives
- SMS to the villager with the complaint number when they file
- SMS to the villager when you change the status or write a reply

SMS is sent only after you add a provider's keys on the server (the site works normally without them; the SMS tab then shows "not set up").
Pick **one** provider and set its variables before starting `server.py`:

| Provider | Variables |
|---|---|
| Fast2SMS (India) | `SMS_PROVIDER=fast2sms` `FAST2SMS_KEY=...` (optional `FAST2SMS_ROUTE`, default `q`) |
| Twilio | `SMS_PROVIDER=twilio` `TWILIO_SID=...` `TWILIO_TOKEN=...` `TWILIO_FROM=+1...` |
| Any other service (MSG91, a WhatsApp bridge, your own gateway) | `SMS_PROVIDER=webhook` `SMS_WEBHOOK_URL=https://...` (optional `SMS_WEBHOOK_SECRET`). The server POSTs JSON `{"to":"+91XXXXXXXXXX","number":"XXXXXXXXXX","message":"..."}` |

Other options: `SMS_LANG=hi` (Hindi texts), `SMS_DAILY_CAP=200` (most SMS per 24 h).
Use the **Send test SMS** button in the SMS tab to check it works. The "Recent SMS" table shows sent / failed / skipped and why.

**Important for India:** operators require SMS to use DLT-registered sender IDs and templates. Fast2SMS and MSG91 explain how to register; until that is done, messages may be blocked or sent through a costlier route.
Safety limits: one mobile number can receive at most 3 "complaint registered" SMS per day (so nobody can use the form to spam another person's phone), and the daily cap above protects your SMS balance.
The provider code was tested against a simulated provider, **not** against the real services, so always run the test SMS first.

## Safety built in

- Admin password stored as a salted PBKDF2 hash; sessions expire after 12 hours; changing the password logs out all other sessions.
- 5 wrong passwords from one address → locked for 15 minutes. Complaint / enquiry / tracking requests are rate-limited.
- All input is checked and size-limited on the server; the page escapes all text (no script injection).
- Security headers (CSP, no framing, and HSTS once HTTPS is used) are sent with the page.

**Still your job:** use HTTPS (without it the password travels in clear text), keep backups (Admin → Settings → Download backup, weekly; or copy `data/panchayat.db`), and keep the admin password private.

## Tests

```
python3 -m unittest discover -s tests -v
```

## Files

- `server.py` – the whole backend
- `static/index.html` – the website (public pages + admin panel)
- `data/` – the database appears here
- `data/uploads/` – work photos appear here
- `GO_ONLINE.md`, `deploy/install_on_server.sh` – one-command setup on an internet server
- `tests/` – automated tests (API, photos, SMS, HTTPS, installer)
