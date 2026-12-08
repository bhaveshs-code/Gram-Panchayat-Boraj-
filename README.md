# Gram Panchayat Boraj – website + backend

Needs only **Python 3.9 or newer**. Nothing to install. Data is stored in one file: `data/panchayat.db`.

## Run it

```
python3 server.py
```

Open http://127.0.0.1:8000

On the **very first start** the server creates the admin account and prints a random password **once**. Write it down.
(Or choose your own: `ADMIN_PASSWORD="your-password" python3 server.py` on the first start.)
Forgot it? Stop the server and run `python3 server.py set-password`.

Admin page: click **🔐 एडमिन लॉगिन** at the top right of the website.

## Make it reachable from villagers' phones

Villagers must reach it over the internet, so run it on a small server (VPS) or any hosting that runs Python, then put HTTPS in front.
Simplest on a Linux VPS with Caddy (free automatic HTTPS), after pointing your domain to the server:

```
# Caddyfile
boraj.example.in {
    reverse_proxy 127.0.0.1:8000
}
```

and start the server with `TRUST_PROXY=1 python3 server.py` (so rate limits see each visitor's real IP; set this **only** when behind Caddy/nginx).
To keep it running after reboot, use a systemd service (`ExecStart=/usr/bin/python3 /path/boraj-panchayat/server.py`, `Restart=always`).

Inside the office network only: `HOST=0.0.0.0 python3 server.py`, then use the computer's IP, e.g. http://192.168.1.20:8000.

Settings (environment variables): `HOST`, `PORT`, `DB_PATH`, `ADMIN_PASSWORD`, `TRUST_PROXY`, plus the SMS variables below.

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
- Security headers (CSP, no framing) are sent with the page.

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
- `tests/` – automated tests (API, photos, SMS)
