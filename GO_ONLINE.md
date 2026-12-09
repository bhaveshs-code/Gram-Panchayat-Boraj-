# Put the Panchayat website online / वेबसाइट को इंटरनेट पर चालू करें

About 30 minutes. Anyone comfortable with a computer (or a local IT person / cyber-café operator) can follow this.
लगभग 30 मिनट। कंप्यूटर जानने वाला कोई भी (या स्थानीय IT व्यक्ति) कर सकता है।

## What you need / क्या चाहिए
1. **A domain name** (e.g. `boraj-panchayat.in`). Buy it from any domain seller. / **डोमेन नाम**, किसी भी डोमेन विक्रेता से।
2. **A small server (VPS)** with **Ubuntu 22.04 or 24.04**, 1 GB memory is enough, with a public IPv4 address. Any provider works (DigitalOcean, Hetzner, AWS Lightsail, Hostinger VPS …). Choose a location near India (Mumbai / Bangalore / Singapore). / **छोटा सर्वर (VPS)**, Ubuntu 22.04 या 24.04।

## Steps / चरण

**1. Point the domain to the server / डोमेन को सर्वर से जोड़ें**
In the domain seller's DNS page add an **A record**: name `@` (or blank) → the server's IP address. Wait 5–30 minutes.
डोमेन के DNS पेज में **A record** जोड़ें: नाम `@` → सर्वर का IP पता।

**2. Open ports 80 and 443 / पोर्ट 80 और 443 खोलें**
In the server provider's *Firewall / Security* page allow **TCP 80** and **TCP 443** (and 22 for yourself).
सर्वर प्रदाता के *Firewall* पेज में TCP 80 और 443 की अनुमति दें।

**3. Copy the zip to the server / ज़िप सर्वर पर भेजें**
On your computer (Windows 10/11 PowerShell, Mac or Linux terminal), replace `SERVER_IP`:
```
scp Boraj_Panchayat_Website_with_Backend.zip root@SERVER_IP:~
ssh root@SERVER_IP
```
(If your provider gives a different login user than `root`, use that and put `sudo` in front of the commands below.)

**4. Install with one command / एक कमांड से इंस्टॉल**
On the server:
```
apt-get update && apt-get install -y unzip
unzip Boraj_Panchayat_Website_with_Backend.zip
cd boraj-panchayat
sudo bash deploy/install_on_server.sh YOUR-DOMAIN.in
```
It installs everything, starts the website, turns on the free HTTPS padlock, and sets up daily backups.
At the end it prints **`ADMIN PASSWORD`** — write it down, it is shown only once.
अंत में **ADMIN PASSWORD** दिखेगा — इसे लिख लें, यह केवल एक बार दिखता है।

**5. Open it / खोलें**
Go to `https://YOUR-DOMAIN.in` on any phone or computer → *Admin Login* → enter the password → **Settings → change the password**, then fill in the Sarpanch phone number, members, notices, works and village figures.

If the padlock does not appear after a few minutes: the DNS (step 1) or the firewall (step 2) is usually the reason. The installer prints a hint when the domain does not point to the server yet.

## Afterwards / बाद में

| Task | How |
|---|---|
| See if the website is running | `sudo systemctl status boraj` |
| See errors | `sudo journalctl -u boraj -n 50 --no-pager` |
| Add SMS (Fast2SMS / Twilio / other) | `sudo nano /etc/boraj.env` → remove the `#` from the SMS lines and fill the key → `sudo systemctl restart boraj` (see README) |
| Forgot the admin password | `sudo -u boraj python3 /opt/boraj-panchayat/server.py set-password` |
| Update to a new version | Copy the new zip, unzip, run the same install command again. Your data is kept. |
| Backups | Made every night in `/var/backups/boraj/` (kept 14 days). **That is on the same server**, so also (a) press *Admin → Settings → Download backup* every week and keep the file on your computer, and (b) turn on your provider's snapshot/backup option. Photos are in `/opt/boraj-panchayat/data/uploads/`. |
| Keep the server safe | Run `sudo apt-get update && sudo apt-get -y upgrade` once a month. Never share the admin password. |
