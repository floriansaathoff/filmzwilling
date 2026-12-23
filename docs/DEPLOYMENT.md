# Filmzwilling auf einem eigenen Server

Diese Anleitung bringt Filmzwilling auf einen Linux-Server, erreichbar unter
`https://filmzwilling.llotan.de` mit Passwort. Lokal (`filmzwilling serve`) ändert sich nichts:
ohne Passwort-Hash gibt es keinen Login.

## Aufbau

```
Internet ──443/80──> nginx (TLS von certbot, HSTS) ──127.0.0.1:3001──> filmzwilling serve
                                                                       (PM2, Nutzer filmzwilling)
```

- **Ort:** `/var/www/apps/filmzwilling`, wie die anderen Apps. Code und `.env` gehören root, die
  App darf nur `data/` beschreiben.
- **Prozess:** PM2 startet die App als eigenen Nutzer `filmzwilling` ohne Login-Shell, nicht als
  root. Sie lauscht nur auf `127.0.0.1:3001`, von außen ist nur nginx erreichbar.
- **nginx** beendet TLS, leitet HTTP auf HTTPS um und begrenzt Anfragen auf 10 MB
  (`deploy/nginx/filmzwilling.conf`).
- **Secrets** (TMDB-Token, Passwort-Hash) stehen nur in `.env` auf dem Server, nie im Repository.

## Was abgesichert ist

| Bereich | Umsetzung |
|---|---|
| Transport | HTTPS mit Let's-Encrypt-Zertifikat (certbot), HTTP leitet um, HSTS ein Jahr |
| Zugang | Passwort-Login (PBKDF2-SHA256, 600.000 Runden), signiertes Sitzungs-Cookie für 90 Tage (`HttpOnly`, `Secure`, `SameSite=Lax`) |
| Raten | höchstens 5 Fehlversuche pro IP-Adresse in 15 Minuten, danach 429 |
| CSRF | ändernde Anfragen von fremden Seiten (Origin, `Sec-Fetch-Site`) werden mit 403 abgelehnt |
| Header | Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff`, Referrer- und Permissions-Policy, kein `Server`-Header |
| API-Doku | `/api/docs` und `/openapi.json` sind im Servermodus aus |
| Prozess | eigener Nutzer ohne Shell, Code schreibgeschützt, `.env` nur für root und die App lesbar |
| Netz | App nur auf `127.0.0.1`, nginx setzt `X-Forwarded-For` neu statt anzuhängen |
| Server | ufw (22, 80, 443), optional `deploy/harden.sh` für SSH nur mit Schlüssel, fail2ban, automatische Updates |

Bewusst offen: Es gibt nur ein gemeinsames Passwort. Es schützt die Seite nach außen; dahinter
trennen Profile mit vierstelliger PIN die Leute im Haushalt. Eine PIN allein wäre im Internet zu
schwach (10.000 Möglichkeiten), auch mit der Sperre nach 5 Fehlversuchen. Ein neuer `FILMZWILLING_SECRET_KEY` (oder das Löschen von `data/secret_key`) meldet
alle Geräte ab.

## Voraussetzungen

- Debian 12 oder Ubuntu 24.04 mit Python 3.11 oder neuer (`python3 --version`), **mindestens
  4 GB RAM** (die Aufbereitung von MovieLens braucht in der Spitze 2,5 GB) und etwa 2 GB freiem
  Platz.
- nginx, certbot (`python3-certbot-nginx`) und PM2 laufen schon.
- `filmzwilling.llotan.de` zeigt per DNS auf den Server.
- Port 3001 ist frei (`sudo ss -tlnp | grep 3001` gibt nichts aus). Sonst unten in PM2 und nginx
  einen anderen Port eintragen.

## 1. Code und Python-Umgebung

```bash
sudo apt install -y python3-venv git
sudo useradd --system --home-dir /var/www/apps/filmzwilling --shell /usr/sbin/nologin filmzwilling
sudo git clone https://github.com/floriansaathoff/filmzwilling.git /var/www/apps/filmzwilling
cd /var/www/apps/filmzwilling
sudo python3 -m venv .venv
sudo .venv/bin/pip install --upgrade pip
sudo .venv/bin/pip install .
sudo mkdir -p data
sudo chown filmzwilling:filmzwilling data
sudo chmod 750 data
```

## 2. Secrets

```bash
sudo cp .env.example .env
sudo chown root:filmzwilling .env
sudo chmod 640 .env
sudo .venv/bin/filmzwilling hash-password
```

Das Passwort braucht mindestens 12 Zeichen und wird nirgends gespeichert. Dann mit
`sudo nano .env` eintragen:

```
TMDB_READ_TOKEN=…
FILMZWILLING_PASSWORD_HASH=pbkdf2_sha256:600000:…
```

## 3. Daten vom eigenen Rechner übertragen

Dort liegen die aufbereiteten MovieLens-Daten und alle Bewertungen. Die lokale App vorher beenden,
dann in PowerShell im Projektordner (`SERVER` durch den eigenen SSH-Zugang ersetzen):

```powershell
ssh SERVER mkdir -p /tmp/filmzwilling-data
scp -r data/processed data/filmzwilling.sqlite SERVER:/tmp/filmzwilling-data/
```

Auf dem Server:

```bash
sudo mv /tmp/filmzwilling-data/* /var/www/apps/filmzwilling/data/
sudo rmdir /tmp/filmzwilling-data
sudo chown -R filmzwilling:filmzwilling /var/www/apps/filmzwilling/data
```

Alternativ auf dem Server neu aufbereiten (dann fehlen die bisherigen Bewertungen):
`sudo -u filmzwilling .venv/bin/filmzwilling setup`. Scheitert der Download am Zertifikat, siehe
README, „Fehlerbehebung“.

## 4. Mit PM2 starten

```bash
cd /var/www/apps/filmzwilling
sudo pm2 start deploy/pm2/ecosystem.config.cjs
sudo pm2 save
curl -s http://127.0.0.1:3001/healthz     # {"status":"ok"}
sudo pm2 logs filmzwilling --lines 20
```

`pm2 save` sorgt dafür, dass die App nach einem Neustart des Servers wieder läuft (wie bei den
anderen Apps über `pm2 startup`).

**Alternative systemd** (engere Sandbox, unabhängig von PM2), statt `pm2 start`:

```bash
sudo cp deploy/systemd/filmzwilling.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now filmzwilling
```

Nur einen der beiden Wege nutzen, sonst ist der Port doppelt belegt.

## 5. nginx und Zertifikat

```bash
sudo cp deploy/nginx/filmzwilling.conf /etc/nginx/sites-available/filmzwilling
sudo ln -s /etc/nginx/sites-available/filmzwilling /etc/nginx/sites-enabled/filmzwilling
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d filmzwilling.llotan.de --redirect
```

Dann `https://filmzwilling.llotan.de` öffnen und anmelden. Auf einem Gerät reicht das einmal für
90 Tage. Abmelden über den Link „Abmelden“ unten auf jeder Seite.

## 6. Server-Härtung (optional)

ufw lässt schon nur 22, 80 und 443 durch. `sudo bash deploy/harden.sh` ergänzt fail2ban,
automatische Sicherheitsupdates und SSH nur mit Schlüssel ohne Root-Login. Bestehende
Firewall-Regeln bleiben. Wer sich bisher als root per SSH anmeldet, legt vorher einen sudo-Nutzer
mit Schlüssel an und ruft das Skript als dieser auf; ohne hinterlegten Schlüssel überspringt es den
SSH-Schritt. Danach in einem zweiten Terminal prüfen, dass die Anmeldung noch klappt.

## Betrieb

**Update der App:**

```bash
cd /var/www/apps/filmzwilling
sudo git pull
sudo .venv/bin/pip install .
sudo pm2 restart filmzwilling          # bzw. sudo systemctl restart filmzwilling
```

**Befehle der App** laufen als Nutzer `filmzwilling` im App-Ordner:

```bash
cd /var/www/apps/filmzwilling
sudo -u filmzwilling .venv/bin/filmzwilling tmdb-sync
sudo -u filmzwilling .venv/bin/filmzwilling import netflix data/imports/NetflixViewingHistory.csv
```

Importdateien vorher nach `data/imports/` kopieren und mit
`sudo chown -R filmzwilling:filmzwilling data/imports` übergeben.

**Backups.** Bei jedem Start legt die App `data/backups/ratings-DATUM.csv` an. Zusätzlich
`data/filmzwilling.sqlite` regelmäßig vom Server holen: auf dem Server mit `sudo cp` nach `/tmp`
kopieren, dann vom eigenen Rechner aus per `scp`.

**Profile (Datenbank-Umstellung).** Beim ersten Start mit Profilen baut die App die Datenbank um und
legt vorher die Kopie `data/filmzwilling-schema-v2.sqlite.bak` an. Zurück zur alten Version: App
stoppen, `filmzwilling.sqlite` samt `-wal` und `-shm` weglegen, die Kopie in `filmzwilling.sqlite`
umbenennen, alten Stand auschecken. Läuft alles, kann die Kopie weg.

**PIN vergessen:** `sudo -u filmzwilling .venv/bin/filmzwilling reset-pin NAME`

**Passwort ändern:** neuen Hash erzeugen, in `.env` eintragen, App neu starten.
**Alle Geräte abmelden:** `data/secret_key` löschen und App neu starten.

## Fehlersuche

- *502 Bad Gateway:* `sudo pm2 status`, `sudo pm2 logs filmzwilling`. Stimmt der Port in der
  nginx-Datei?
- *Kein Zertifikat:* `dig +short filmzwilling.llotan.de` muss die Server-IP zeigen, Port 80 muss
  offen sein.
- *„Permission denied“ unter `data/`:* `sudo chown -R filmzwilling:filmzwilling data`.
- *App wird ständig neu gestartet:* `free -h` und `sudo pm2 logs`; PM2 startet sie ab 4 GB
  Speicher neu.
- *„Zu viele Fehlversuche“:* 15 Minuten warten oder die App neu starten.

## Anhang: mit Docker

Für Server mit Docker liegen `Dockerfile` und `docker-compose.yml` bei. Die App lauscht dann auf
`127.0.0.1:${FILMZWILLING_PORT:-8010}` (Port in der nginx-Datei anpassen), die Daten liegen in
`./data` (Besitzer UID 10001). Ohne vorhandenes nginx startet `docker compose --profile caddy up -d`
zusätzlich Caddy, das sich das Zertifikat für `FILMZWILLING_DOMAIN` selbst holt.

```bash
docker compose run --rm --no-deps app filmzwilling hash-password
docker compose up -d --build
```
