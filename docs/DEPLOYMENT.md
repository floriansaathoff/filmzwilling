# Filmzwilling auf einem eigenen Server

Diese Anleitung bringt Filmzwilling auf einen Linux-Server, erreichbar über eine eigene Domain mit
HTTPS und Passwort. Lokal (`filmzwilling serve`) ändert sich nichts: ohne Passwort-Hash gibt es
keinen Login.

## Aufbau

```
Internet ──443/80──> Caddy (TLS von Let's Encrypt, HSTS) ──internes Netz──> App (Port 8000)
                                                                            └─ ./data (Volume)
```

- **Caddy** holt und erneuert das Zertifikat selbst, leitet HTTP auf HTTPS um, komprimiert und
  begrenzt Anfragen auf 10 MB.
- **App** läuft als eigener Nutzer (UID 10001) ohne Root-Rechte, mit schreibgeschütztem
  Dateisystem, ohne Linux-Capabilities und mit 4 GB Speichergrenze. Ihr Port ist nur im internen
  Docker-Netz erreichbar.
- **Daten** (MovieLens, SQLite, Backups) liegen in `./data` auf dem Server, nie im Image.
- **Secrets** (TMDB-Token, Passwort-Hash) stehen nur in `.env` auf dem Server, nie im Repository.

## Was abgesichert ist

| Bereich | Umsetzung |
|---|---|
| Transport | HTTPS mit automatischem Zertifikat, HTTP leitet um, HSTS ein Jahr |
| Zugang | Passwort-Login (PBKDF2-SHA256, 600.000 Runden), signiertes Sitzungs-Cookie für 90 Tage (`HttpOnly`, `Secure`, `SameSite=Lax`) |
| Raten | höchstens 5 Fehlversuche pro IP-Adresse in 15 Minuten, danach 429 |
| CSRF | ändernde Anfragen von fremden Seiten (Origin, `Sec-Fetch-Site`) werden mit 403 abgelehnt |
| Header | Content-Security-Policy, `X-Frame-Options: DENY`, `nosniff`, Referrer- und Permissions-Policy, kein `Server`-Header |
| API-Doku | `/api/docs` und `/openapi.json` sind im Servermodus aus |
| Container | Nicht-Root, `read_only`, `cap_drop: ALL`, `no-new-privileges`, Speicher- und Prozessgrenze |
| Server | Firewall (nur SSH, 80, 443), SSH nur mit Schlüssel, fail2ban, automatische Sicherheitsupdates (`deploy/harden.sh`) |

Offen gelassen, bewusst: Es gibt nur ein Passwort und keine Nutzerverwaltung, weil die App für eine
Person gedacht ist. Ein neuer `FILMZWILLING_SECRET_KEY` (oder das Löschen von `data/secret_key`)
meldet alle Geräte ab.

## Voraussetzungen

- Linux-Server mit Debian 12 oder Ubuntu 24.04, **mindestens 4 GB RAM** (die Aufbereitung von
  MovieLens braucht in der Spitze 2,5 GB) und etwa 2 GB freiem Platz.
- Eine Domain oder Subdomain (z. B. `film.example.de`), deren A-Eintrag (und AAAA, falls IPv6) auf
  den Server zeigt. Ohne korrekten DNS-Eintrag bekommt Caddy kein Zertifikat.
- SSH-Zugang mit Schlüssel für einen Nutzer mit `sudo`.

## 1. Server härten

Als Nutzer mit sudo-Rechten (nicht als root einloggen), im geklonten Repository:

```bash
sudo bash deploy/harden.sh
```

Das Skript installiert Updates, `ufw`, `fail2ban` und `unattended-upgrades`, öffnet nur SSH, 80
und 443 und schaltet die SSH-Passwortanmeldung und den Root-Login ab. Letzteres nur, wenn für den
aufrufenden Nutzer ein Schlüssel in `~/.ssh/authorized_keys` liegt; sonst bricht es den Schritt mit
einem Hinweis ab, damit niemand ausgesperrt wird. Läuft SSH auf einem anderen Port:
`sudo SSH_PORT=2222 bash deploy/harden.sh`.

Vor dem Ausloggen in einem zweiten Terminal prüfen, dass die SSH-Anmeldung noch klappt.

Hinweis zu Docker und ufw: Von Docker veröffentlichte Ports umgehen ufw. Deshalb veröffentlicht
`docker-compose.yml` nur 80 und 443 (Caddy), die App selbst keinen Port.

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
FILMZWILLING_DOMAIN=film.example.de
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
ssh nutzer@film.example.de "mkdir -p ~/filmzwilling/data"
scp -r data/processed data/filmzwilling.sqlite nutzer@film.example.de:~/filmzwilling/data/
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
docker compose ps          # app sollte "healthy" sein
docker compose logs -f caddy
```

Dann `https://film.example.de` öffnen und anmelden. Auf einem Gerät reicht das einmal für 90 Tage.
Abmelden über den Link „Abmelden“ unten auf jeder Seite.

## Betrieb

**Updates der App:**

```bash
cd ~/filmzwilling && git pull && docker compose up -d --build
```

**Updates der Basis-Images** (Python, Caddy) etwa monatlich:

```bash
docker compose build --pull && docker compose pull caddy && docker compose up -d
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
scp nutzer@film.example.de:~/filmzwilling/data/filmzwilling.sqlite backup/
```

**Passwort ändern:** neuen Hash erzeugen, in `.env` eintragen, `docker compose up -d`.
**Alle Geräte abmelden:** `data/secret_key` löschen und `docker compose restart app`.

**Caddyfile geändert:** `docker compose restart caddy` (die Admin-Schnittstelle ist aus).

## Fehlersuche

- *Kein Zertifikat:* DNS-Eintrag prüfen (`dig +short film.example.de`), Ports 80 und 443 müssen
  von außen erreichbar sein (auch in der Firewall des Hosters), `docker compose logs caddy`.
- *App nicht „healthy“:* `docker compose logs app`. Fehlt `data/processed`, startet die App ohne
  Empfehlungen und meldet das.
- *„Permission denied“ unter `/data`:* `sudo chown -R 10001:10001 data`.
- *„Zu viele Fehlversuche“:* 15 Minuten warten oder `docker compose restart app`.
