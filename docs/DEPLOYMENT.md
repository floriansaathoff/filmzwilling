# Filmzwilling auf einem eigenen Server

Diese Anleitung bringt Filmzwilling auf einen Linux-Server, erreichbar über eine eigene Domain mit
HTTPS und Passwort. Lokal (`filmzwilling serve`) ändert sich nichts: ohne Passwort-Hash gibt es
keinen Login.

## Aufbau

```
Internet ──443/80──> nginx auf dem Server (TLS von certbot, HSTS) ──127.0.0.1:8010──> App-Container
                                                                                     └─ ./data
```

- **nginx** (schon auf dem Server, wie für die anderen Container) beendet TLS, leitet HTTP auf
  HTTPS um und begrenzt Anfragen auf 10 MB. Die Site-Datei liegt in `deploy/nginx/`.
- **App** läuft als eigener Nutzer (UID 10001) ohne Root-Rechte, mit schreibgeschütztem
  Dateisystem, ohne Linux-Capabilities und mit 4 GB Speichergrenze. Ihr Port hängt nur an
  `127.0.0.1`, ist also von außen nicht erreichbar. Ein anderer Port als 8010:
  `FILMZWILLING_PORT=…` in `.env` und in der nginx-Datei anpassen.
- **Ohne vorhandenes nginx** startet `docker compose --profile caddy up -d` zusätzlich Caddy auf
  80/443, das sich das Zertifikat selbst holt (Domain in `FILMZWILLING_DOMAIN`).
- **Daten** (MovieLens, SQLite, Backups) liegen in `./data` auf dem Server, nie im Image.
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
| Container | Nicht-Root, `read_only`, `cap_drop: ALL`, `no-new-privileges`, Speicher- und Prozessgrenze |
| Netz | App-Port nur auf `127.0.0.1`, nginx setzt `X-Forwarded-For` neu statt anzuhängen |
| Server | Firewall (SSH, 80, 443), SSH nur mit Schlüssel, fail2ban, automatische Sicherheitsupdates (`deploy/harden.sh`) |

Offen gelassen, bewusst: Es gibt nur ein Passwort und keine Nutzerverwaltung, weil die App für eine
Person gedacht ist. Ein neuer `FILMZWILLING_SECRET_KEY` (oder das Löschen von `data/secret_key`)
meldet alle Geräte ab.

## Voraussetzungen

- Linux-Server mit Debian 12 oder Ubuntu 24.04, **mindestens 4 GB RAM** (die Aufbereitung von
  MovieLens braucht in der Spitze 2,5 GB) und etwa 2 GB freiem Platz.
- Die Subdomain `filmzwilling.llotan.de` zeigt per A-Eintrag (und AAAA, falls IPv6) auf den
  Server.
- nginx und certbot (`sudo apt install certbot python3-certbot-nginx`) auf dem Server.
- SSH-Zugang mit Schlüssel für einen Nutzer mit `sudo`.

## 1. Server härten

Als Nutzer mit sudo-Rechten (nicht als root einloggen), im geklonten Repository:

```bash
sudo bash deploy/harden.sh
```

Das Skript installiert Updates, `ufw`, `fail2ban` und `unattended-upgrades` und erlaubt SSH, 80 und
443. Bestehende Firewall-Regeln bleiben. Ist ufw noch aus, zeigt es die Dienste, die gerade
lauschen, und fragt, bevor es ufw einschaltet (danach sind von außen nur noch SSH, 80 und 443
offen). Außerdem schaltet es die SSH-Passwortanmeldung und den Root-Login ab. Letzteres nur, wenn für den
aufrufenden Nutzer ein Schlüssel in `~/.ssh/authorized_keys` liegt; sonst bricht es den Schritt mit
einem Hinweis ab, damit niemand ausgesperrt wird. Läuft SSH auf einem anderen Port:
`sudo SSH_PORT=2222 bash deploy/harden.sh`.

Vor dem Ausloggen in einem zweiten Terminal prüfen, dass die SSH-Anmeldung noch klappt.

Hinweis zu Docker und ufw: Von Docker veröffentlichte Ports umgehen ufw. Deshalb bindet
`docker-compose.yml` die App nur an `127.0.0.1`. Bei den anderen Containern lohnt sich ein Blick
auf `docker ps`: Steht dort `0.0.0.0:PORT->…`, ist der Port trotz ufw aus dem Internet erreichbar.

## 2. Docker installieren

Docker Engine und das Compose-Plugin aus dem offiziellen Docker-Repository installieren:
<https://docs.docker.com/engine/install/debian/> bzw.
<https://docs.docker.com/engine/install/ubuntu/>. Danach `docker compose version` prüfen.

## 3. Projekt und Secrets

```bash
git clone https://github.com/floriansaathoff/filmzwilling.git ~/filmzwilling
cd ~/filmzwilling
cp .env.example .env
chmod 600 .env
```

In `.env` eintragen:

```
TMDB_READ_TOKEN=…
FILMZWILLING_PASSWORD_HASH=…
```

Den Passwort-Hash erzeugt die App selbst (mindestens 12 Zeichen, das Passwort wird nirgends
gespeichert):

```bash
docker compose build
docker compose run --rm --no-deps app filmzwilling hash-password
```

Die ausgegebene Zeile (`pbkdf2_sha256:600000:…`) als `FILMZWILLING_PASSWORD_HASH` eintragen.

## 4. Daten übertragen

**Empfohlen: vom eigenen Rechner kopieren.** Dort liegen schon die aufbereiteten MovieLens-Daten
und alle Bewertungen. Vorher die lokale App beenden, dann unter Windows in PowerShell im
Projektordner:

```powershell
ssh nutzer@filmzwilling.llotan.de "mkdir -p ~/filmzwilling/data"
scp -r data/processed data/filmzwilling.sqlite nutzer@filmzwilling.llotan.de:~/filmzwilling/data/
```

Auf dem Server dem Container-Nutzer die Daten geben:

```bash
sudo chown -R 10001:10001 ~/filmzwilling/data
```

**Alternativ auf dem Server neu aufbereiten.** Dann fehlen die bisherigen Bewertungen, denn die
stehen in `data/filmzwilling.sqlite` auf dem eigenen Rechner.

```bash
mkdir -p data && sudo chown 10001:10001 data
docker compose run --rm --no-deps app filmzwilling setup
```

Scheitert der Download am Zertifikat (siehe README, „Fehlerbehebung“), das ZIP nach `data/` legen
und `filmzwilling setup --zip /data/ml-32m.zip` aufrufen.

## 5. Starten

```bash
docker compose up -d --build
docker compose ps                      # app sollte "healthy" sein
curl -s http://127.0.0.1:8010/healthz  # {"status":"ok"}
```

## 6. nginx und Zertifikat

```bash
sudo cp deploy/nginx/filmzwilling.conf /etc/nginx/sites-available/filmzwilling
sudo ln -s /etc/nginx/sites-available/filmzwilling /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d filmzwilling.llotan.de --redirect
```

certbot trägt das Zertifikat und die Umleitung auf HTTPS in die Datei ein und erneuert es von
selbst. Liegen die anderen Sites in `/etc/nginx/conf.d/`, die Datei dorthin als
`filmzwilling.conf` kopieren (ohne Link).

Dann `https://filmzwilling.llotan.de` öffnen und anmelden. Auf einem Gerät reicht das einmal für 90 Tage.
Abmelden über den Link „Abmelden“ unten auf jeder Seite.

## Betrieb

**Updates der App:**

```bash
cd ~/filmzwilling && git pull && docker compose up -d --build
```

**Updates des Basis-Images** (Python) etwa monatlich:

```bash
docker compose build --pull && docker compose up -d
docker image prune -f
```

**Befehle der App** laufen im Container, Dateien unter `./data` heißen dort `/data/…`:

```bash
docker compose exec app filmzwilling tmdb-sync
docker compose exec app filmzwilling import netflix /data/imports/NetflixViewingHistory.csv
docker compose exec app filmzwilling export-ratings /data/backups/bewertungen.csv
```

Importdateien vorher mit `scp` nach `~/filmzwilling/data/imports/` kopieren und
`sudo chown -R 10001:10001 data/imports` ausführen.

**Backups.** Bei jedem Start legt die App `data/backups/ratings-DATUM.csv` an. Zusätzlich sollte
`data/filmzwilling.sqlite` regelmäßig vom Server weg kopiert werden, zum Beispiel per Cronjob
oder vom eigenen Rechner aus:

```powershell
scp nutzer@filmzwilling.llotan.de:~/filmzwilling/data/filmzwilling.sqlite backup/
```

**Passwort ändern:** neuen Hash erzeugen, in `.env` eintragen, `docker compose up -d`.
**Alle Geräte abmelden:** `data/secret_key` löschen und `docker compose restart app`.


## Fehlersuche

- *Kein Zertifikat:* DNS-Eintrag prüfen (`dig +short filmzwilling.llotan.de`), Ports 80 und 443
  müssen von außen erreichbar sein (auch in der Firewall des Hosters), `sudo nginx -t`.
- *502 Bad Gateway:* Läuft der Container (`docker compose ps`)? Stimmt der Port in der
  nginx-Datei mit `FILMZWILLING_PORT` überein?
- *App nicht „healthy“:* `docker compose logs app`. Fehlt `data/processed`, startet die App ohne
  Empfehlungen und meldet das.
- *„Permission denied“ unter `/data`:* `sudo chown -R 10001:10001 data`.
- *„Zu viele Fehlversuche“:* 15 Minuten warten oder `docker compose restart app`.
