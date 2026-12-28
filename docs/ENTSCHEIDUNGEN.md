# Entscheidungen

Hier steht alles, was der Auftrag offen ließ, mit der jeweiligen Begründung. Die Reihenfolge folgt
grob den Phasen.

## Netzwerk (Phase 0, 15.11.2026)

**api.themoviedb.org ist erreichbar.** `GET /3/configuration` ohne eigenen Auth-Header liefert
HTTP 401 („Invalid API key“). Der Host antwortet also, aber in dieser Cloud-Umgebung ist kein
Proxy-Secret für TMDB hinterlegt und `TMDB_READ_TOKEN` ist nicht gesetzt. Am 16.11. wurde der
Token als Netzwerk-Secret der Umgebung gespeichert; danach lief der TMDB-Teil von Phase 3.

**files.grouplens.org ist erreichbar, hat aber ein Zertifikatsproblem.** Der Server liefert eine
Kette bis „emSign Root CA - G1“ (eMudhra). Dieses Root-Zertifikat fehlt im aktuellen
certifi-Bundle (2026.10.18) und im System-Store des Containers, ältere certifi-Versionen
(2024.8.30) enthalten es noch. Für den Download hier habe ich ein CA-Bundle aus System-Store plus
diesem einen Root-Zertifikat (aus dem certifi-Wheel von PyPI) gebaut. Die TLS-Prüfung blieb aktiv,
die MD5-Summe stimmt (`d472be332d4daa821edc399621853b57`).

Folgen für die App:

- `filmzwilling setup` probiert nacheinander eine Datei aus `FILMZWILLING_CA_BUNDLE`, das
  certifi-Bundle und den Zertifikatsspeicher des Betriebssystems. Klappt nichts, erscheint eine
  deutsche Anleitung: ZIP im Browser laden, als `data/raw/ml-32m.zip` ablegen oder mit
  `setup --zip PFAD` angeben. Die TLS-Prüfung wird nie abgeschaltet.
- Die MD5-Summe steht zusätzlich im Code. Sie wird benutzt, wenn die `.md5`-Datei selbst nicht
  geladen werden kann (gleiches Zertifikatsproblem). Mit `--md5` lässt sie sich überschreiben.

## Tests

- `test_missing_metadata_and_offers` erwartete, dass auch ein Film ohne tmdbId als „Metadaten
  fehlen“ gemeldet wird. Für so einen Film kann TMDB nichts liefern, und die Funktion bestimmt
  genau die abzufragenden Filme. Der Test prüft jetzt nur Filme mit tmdbId. Das war die einzige
  Testkorrektur.
- `node --test tests/js/` mit einem Ordner als Argument versteht Node 22 nicht (es erwartet
  Dateien oder Glob-Muster). Damit der Befehl aus dem Auftrag trotzdem funktioniert, liegen in
  `tests/js/` eine `package.json` mit `"main": "index.js"` und eine `index.js`, die alle
  Testdateien importiert. Die `package.json` im Projektordner setzt `"type": "module"` und hat
  keine Abhängigkeiten.
- Der E2E-Test braucht Playwright für Node (nicht für Python). Ist es nicht installiert, wird der
  Test übersprungen.
- `mypy src` muss mit dem mypy aus der Projektumgebung laufen. Ein global installiertes mypy (zum
  Beispiel als uv-Tool) sieht die Pakete nicht und meldet Folgefehler. Im Zweifel
  `python -m mypy src`.

## MovieLens

- Filme ohne eine einzige Bewertung bleiben als Spalte in der Matrix (Anzahl 0, Rang ganz hinten).
  So bleiben die Spaltenindizes stabil.
- Kommt eine tmdbId in `links.csv` mehrfach vor, behält sie nur der Film mit den meisten
  Bewertungen. In der App-Datenbank ist die tmdbId eindeutig.
- Der Popularitätsrang sortiert nach Anzahl Bewertungen absteigend, bei Gleichstand nach movieId.
- `ratings.csv` ist nach userId sortiert. Dann baut die Aufbereitung die CSR-Matrix direkt aus den
  Zeilenzeigern, ohne Umweg über COO. Das hält den Speicherbedarf bei etwa 2,5 GB.
- Nach der Aufbereitung werden die entpackten CSV-Dateien gelöscht, das ZIP bleibt liegen.

## Empfehlungen

- Die Formeln und Standardwerte stammen unverändert aus dem Auftrag (min_overlap 10,
  shrinkage 25, k 50, min_support 5, prior_weight 3) und stehen in `RecommenderConfig`.
- Die Nachbarschaft eines Films sind die k ähnlichsten Zwillinge, die ihn bewertet haben. Dafür
  werden die Zeilen aller Zwillinge in Ähnlichkeitsreihenfolge als CSC-Matrix abgelegt, und pro
  Spalte zählen die ersten k Einträge. Es gibt keine Python-Schleife über Nutzer oder Filme.
- Filme mit support unter min_support erscheinen nicht in der Liste. Beim Selbsttest bekommen sie
  trotzdem eine Vorhersage, nämlich den Prior (eigener Mittelwert plus Filmabweichung). Die
  Abdeckung (Anteil mit genug Zwillingen) wird mit ausgegeben.
- „Die drei Filme mit der größten Übereinstimmung“ auf der Zwillingsseite sind die gemeinsamen
  Filme mit dem größten Produkt der zentrierten Noten. Das sind Filme, bei denen beide in dieselbe
  Richtung deutlich vom eigenen Schnitt abweichen. Diese Filme tragen am meisten zur Ähnlichkeit bei.
- Automatische Neuberechnung: Die erste startet im Hintergrund, sobald 30 eigene Bewertungen da
  sind, danach jeweils nach 25 neuen. Es läuft nie mehr als eine Berechnung gleichzeitig.
- Mit echten Daten landen oben auch wenig bekannte Filme mit 5 bis 9 Zwillingen (siehe Bericht).
  Die Standardwerte bleiben trotzdem wie vorgegeben. Wer das nicht will, setzt den Filter
  „Mindestens Zwillinge“ auf 20 oder 30.

## Anbieter und Filter

- Die Voreinstellung „meine Anbieter“ prüft lange Namen als Teilstring („Netflix basic with Ads“
  enthält „Netflix“). Kurze Namen müssen am Wortanfang stehen (`\bzdf`, `\barte\b`, `\b3sat\b`,
  `\bjoyn`), sonst würde zum Beispiel „Smartes Kino“ als Arte zählen. „Joyn Plus“ zählt als Joyn,
  so wie der Auftrag es verlangt.
- Namen mit „Channel“ zählen nicht zur Voreinstellung. Die echte TMDB-Liste für Deutschland
  (197 Anbieter) enthält etwa „ZDF Herzkino Amazon Channel“ oder „ZDFtivi Amazon channel“. Das
  sind eigene, kostenpflichtige Zusatzabos bei Amazon oder Apple und keine Variante von ZDF. Wer
  sie hat, wählt sie in den Einstellungen aus.
- Ist noch keine Anbieterliste geladen (offline, vor dem ersten `tmdb-sync`), filtern die
  Empfehlungen standardmäßig nicht nach Anbietern. Sonst wäre die Liste leer.
- Wählt man in der URL ausdrücklich keinen Anbieter (`providers=`), passt kein Film. `providers=any`
  schaltet den Filter ab.
- Filme ohne Laufzeit oder Jahr fallen heraus, sobald ein Laufzeit- oder Jahresfilter gesetzt ist.
- Anbieterdaten holt die App für die besten 3000 Kandidaten: nach jeder Neuberechnung im
  Hintergrund nur die veralteten (älter als 7 Tage), mit dem Knopf „Verfügbarkeit aktualisieren“
  alle 3000. Fehlen einem Kandidaten die Metadaten (Poster, deutscher Titel), holt dieselbe Abfrage
  die vollständigen Details, die die Anbieter schon enthalten.
- Der Abschnitt „Neu seit Ende 2023“ ist immer nach TMDB-Note sortiert, egal welche Sortierung
  gewählt ist. Mindest-Match und Mindestzahl Zwillinge gelten dort nicht, weil es keine Vorhersage
  gibt. Discover lädt 3 Seiten (bis zu 60 Filme).

## Warteschlange und Bewerten

- Sind in den Einstellungen keine eigenen Profile gewählt, gelten alle importierten Profile als
  eigene. Für einen einzelnen Nutzer ist das die naheliegende Annahme.
- Hat ein Film Ereignisse aus einem eigenen und einem Familienprofil, zählt das eigene Profil.
  Die Hinweis-Chips zeigen beide.
- Quelle 2 enthält neben „abgebrochen“ und „unklar“ auch „unbekannt“ (keine Laufzeit), sortiert
  nach letzter Sichtung. Quelle 3 ist ebenfalls nach letzter Sichtung sortiert.
- Importierte Filme ohne MovieLens-ID kommen in die Quellen 1 bis 3. Die Einschränkung auf Filme
  mit beiden IDs gilt laut Auftrag nur für Quelle 4. Für die Empfehlungen zählen sie nicht.
- Bewertete und als „nicht gesehen“ markierte Filme zählen zur festen Menge aus Quelle 4 (daraus
  ergibt sich der Fortschritt „412 bewertet · 380 nicht gesehen · 208 übrig“). Filme mit „Kein
  Interesse“ fallen ganz heraus, dafür rückt ein anderer Film nach.
- Die Fortschrittsleiste zählt alle Bewertungen und alle „nicht gesehen“, „übrig“ bezieht sich auf
  die Warteschlange.
- Eine Bewertung entfernt die Markierung „nicht gesehen“.
- „Rückgängig“ gilt nur für Aktionen auf der Bewertungsseite. Bewertungen über die Kachel
  („Schon gesehen, bewerten“) oder auf „Meine Bewertungen“ landen nicht im Rückgängig-Stapel.
- Die Hinweis-Chips zeigen Quelle und Profil, Abbruch oder „unklar“ und Netflix-Daumen. „Zu Ende
  geschaut“ bekommt keinen eigenen Chip, um die Karte ruhig zu halten.
- Die Buttons 0 bis 4 werden hervorgehoben, wenn ein eigenes Profil abgebrochen hat und keines zu
  Ende geschaut hat.

**Keine verlorenen Aktionen.** Der E2E-Test hat gezeigt, dass Aktionen verloren gingen, wenn man
direkt nach dem Bewerten die Seite verlässt (die Retry-Queue lebte nur im Browser). Jetzt bekommt
jede Aktion eine `client_id`, die der Server nur einmal ausführt. Aktionen laufen serverseitig
nacheinander. Die Requests nutzen `keepalive`, und beim Verlassen oder Verstecken der Seite
schickt der Browser alle noch offenen Aktionen in Reihenfolge als einen Batch per `sendBeacon` an
`POST /api/actions`. Doppelte Zustellung schadet dank `client_id` nicht.

## Importe

**Serienfolgen.** Ein Titel wird an „: “ (Doppelpunkt mit Leerzeichen) in Abschnitte geteilt.

- Folge sicher: ein Abschnitt wie „Staffel 2“, „Season 1“, „Series 3“; Marker wie „Limitierte
  Serie“, „Miniserie“, „Limited Series“; ein Abschnitt, der mit „Folge 3“, „Episode 4“,
  „Kapitel eins“ beginnt; „S01E02“ oder „ - Staffel 1“ irgendwo im Titel.
- „Teil 1“, „Part 2“, „Volume 1“ gelten nur dann als Staffel, wenn danach noch ein Abschnitt
  folgt. So bleiben „Kill Bill: Volume 1“ und „Dune: Part Two“ Filme, „Haus des Geldes: Teil 1:
  Folge 1“ ist eine Folge.
- „Episode IV“ mit römischer Zahl ist kein Folgenmarker (Star Wars).
- Drei oder mehr Abschnitte ohne Marker gelten als „unklar“. Dann entscheidet TMDB: Ein
  Filmtreffer über der Schwelle gewinnt, sonst wird der Titel als Serie verworfen und taucht nicht
  auf der Seite „Zuordnung“ auf.

**Netflix.** `Bookmark` ist die Position am Ende einer Sitzung, `Latest Bookmark` wird ignoriert.
Die 120-Sekunden-Grenze gilt für die Summe aller Sitzungen eines Titels pro Profil. Enthält ein
Ordner sowohl den Datenexport als auch den einfachen Export, wird nur der Datenexport gelesen. Der
einfache Export ohne `--profile` bekommt das Profil „Netflix“.

**Netflix-Ratings.csv** (Format angenommen, nicht an einer echten Datei geprüft): Spalten werden
über den Namen erkannt (Profil: „Profile Name“ oder „Profile“, Titel: „Title Name“ oder „Title“,
Daumen: „Thumbs Value“). Werte: 1 = Daumen runter, 2 = Daumen hoch, 3 = zwei Daumen hoch, alles
andere wird ignoriert (auch alte Sternbewertungen). Gibt es zu einem Daumen keinen Sehverlauf,
entsteht ein Ereignis mit 0 Sitzungen, damit der Film trotzdem in die Warteschlange kommt.

**Prime Video** (Format unbekannt): Spalten werden über die Liste in `header_aliases.py` erkannt.
Exakte Treffer gehen vor Treffern am Wortanfang, diese vor Teilstrings, damit zum Beispiel
„Minutes Watched“ als Dauer und nicht als Datum zählt. Einheiten erkennt der Importer am Namen
(„ms“, „Millis“ = Millisekunden, „Minuten“/„min“ = Minuten, sonst Sekunden), `HH:MM:SS` geht
immer. Zeilen, deren Typ-Spalte „Episode“, „Series“, „Folge“ und ähnliches enthält oder deren
Folgentitel gefüllt ist, gelten als Serie. Die 120-Sekunden-Regel gilt wie bei Netflix. Ohne
Profilspalte heißt das Profil „Prime Video“.

Für das Skript „watch-history-exporter-for-amazon-prime-video“ konnte ich die Ausgabe nicht
nachsehen (GitHub ist aus dieser Umgebung nicht erreichbar). Angenommen sind CSV-Spalten wie
`Date Watched, Type, Title, Episode Title, …` und JSON als Liste von Objekten mit Schlüsseln wie
`dateWatched`, `type`, `title`, `episodeTitle` oder als Objekt mit Listen (`movies`, `episodes`).
Listen, deren Name nach Serien klingt, gelten als Folgen. Passt das echte Format nicht, hilft
`import inspect` plus eine Mapping-Datei.

**Generische CSV.** Die Titelspalte muss `title` oder `Titel` heißen. `watched_fraction` versteht
0,85, 0.85, „85 %“ und 85 (Werte über 1 gelten als Prozent). Ohne Profil heißt das Profil
„Manuell“. Komma, Semikolon und Tabulator als Trennzeichen sowie UTF-8 mit und ohne BOM und
Windows-1252 werden erkannt.

**Zuordnung.** Bewertung eines TMDB-Treffers: höchste rapidfuzz-Ähnlichkeit (`ratio` oder
`token_sort_ratio`) von normalisiertem Titel oder Originaltitel, plus 5 Punkte bei gleichem Jahr,
2 bei einem Jahr Abstand, sonst bis zu 25 Punkte Abzug, plus höchstens 3 Punkte für viele Stimmen
auf TMDB. Ohne Jahresangabe dient das Jahr der letzten Sichtung als Obergrenze: Ein Film, der
erst danach erschienen ist, verliert 30 Punkte. Steht eine Jahreszahl in Klammern im Titel, wird
sie als Jahr benutzt. Findet die Suche mit Jahr nichts, sucht sie ohne Jahr. Zusätze wie „(OmU)“
oder „[4K UHD]“ werden vor der Suche entfernt. TMDB-Ergebnisse mit `media_type` „tv“ werden
übersprungen.

## TMDB

- Die rohen Antworten liegen in der Tabelle `tmdb_cache` (Metadaten und Suchen 30 Tage, Anbieter
  7 Tage). Die Tabelle `films` enthält die daraus gelesenen Felder. Sind nur die Anbieter veraltet,
  wird nur `/movie/{id}/watch/providers` abgefragt.
- Ein 404 für eine Film-ID wird ebenfalls 30 Tage gemerkt.
- Neben 429 werden auch 5xx-Antworten und Netzwerkfehler wiederholt (höchstens 5 Versuche,
  Backoff 0,5 s, 1 s, 2 s, 4 s). Das Rate-Limit ist ein gleitendes Fenster von 20 Requests pro
  Sekunde plus eine Semaphore mit 20 gleichzeitigen Requests.
- MovieLens-Genres werden auf die deutschen TMDB-Namen abgebildet (Children = Familie,
  Film-Noir = Krimi, IMAX entfällt), damit der Genrefilter für alle Filme dieselben Namen hat.

## Sonstiges

- `filmzwilling check` sucht zuerst über TMDB (deutscher Titel), dann lokal in den
  MovieLens-Titeln inklusive der Alternativtitel in Klammern. Deutsche Titel, die MovieLens nicht
  als Alternativtitel führt („Der Pate“, „Der Schuh des Manitu“), findet nur die TMDB-Suche.
- Ein Demo-Datenordner ist in der Datenbank als Demo markiert. Die App fragt für ihn nie TMDB an,
  auch wenn ein Token gesetzt ist, weil die tmdbIds der Demo erfunden sind.
- Das Backup beim Start von `serve` überschreibt eine Datei vom selben Tag. Andere Dateien im
  Backup-Ordner bleiben unberührt.
- Zeitstempel in der Datenbank sind UTC.
- Die Starlette-Warnung, dass der TestClient lieber das Paket `httpx2` hätte, ist in der
  pytest-Konfiguration ausgeblendet. Die App selbst nutzt `httpx`.

## Oberfläche im Abyss-Design, Trailer, Controller

- Das Design folgt [Abyss for Jellyfin](https://github.com/AumGupta/abyss-jellyfin) von Om Gupta
  (MIT-Lizenz, erlaubt Kopieren und Ändern mit Lizenzhinweis). Abyss ist ein Stylesheet für
  Jellyfin-Klassen, die es hier nicht gibt. Übernommen sind deshalb die Gestaltung und die Werte
  (Farben, Glas mit `backdrop-filter`, Radien, Easing-Kurven, Pill-Tabs, Spotlight-Banner mit
  Maske, Meta-Pills, Karten mit Fokusrahmen, Player-OSD), die Selektoren sind für das eigene Markup
  neu geschrieben. Lizenztext: `web/static/css/ABYSS-LICENSE.txt`, Hinweis im Footer. Schrift wie
  bei Abyss: Google Sans über Google Fonts (ohne Netz fällt sie auf die Systemschrift zurück).
  Icons: Material Icons (Apache 2.0) als SVG-Sprite `web/static/icons.svg`, kein Icon-Font.
- Trailer: `GET /api/films/{id}/media` liefert Backdrop, Handlung und YouTube-Trailer
  (TMDB `/movie/{id}/videos`, `include_video_language=de,en,null`, 14 Tage im Cache). Sortierung:
  Trailer vor Teaser, Deutsch vor anderen Sprachen, offiziell vor Fan-Uploads, höhere Auflösung.
  Offline kommt nur, was schon im Cache liegt. TMDB-Fehler machen nur die Trailerliste leer.
- Player: YouTube IFrame API mit `controls=0` über youtube-nocookie.com, eigene Bedienung. Über
  dem iframe liegt eine Fläche, die Klicks abfängt (Pause/Abspielen) und im Pausenzustand die
  YouTube-Vorschläge verdeckt. Blockiert der Browser Autoplay mit Ton (z. B. beim Öffnen mit dem
  Controller, der nicht als Nutzeraktion zählt), startet der Trailer stumm mit Hinweis.
- Controller: Gamepad API mit Standard-Belegung, Abfrage per `requestAnimationFrame` nur solange
  ein Gamepad verbunden ist. Logik ohne DOM in `pad.js` (Tastenflanken, Wiederholung beim
  Halten, räumliche Navigation über Rechtecke) mit `node --test` getestet. Seiten können Tasten über
  das abbrechbare Event `fz:pad` übernehmen; der Rest ist Fokus-Navigation.
- Der Browsertest `tests/e2e/player_pad.mjs` ersetzt die YouTube-API und `navigator.getGamepads`
  durch Attrappen, weil Tests ohne Netz und ohne echtes Gamepad laufen müssen.
- Test geändert: Die Attrappe hält eine Taste jetzt 250 statt 100 ms. Headless-Chromium lässt in
  der Cloud-Umgebung zeitweise 100 bis 275 ms lang keinen Frame aus, ein kürzerer Druck fiel dann
  zwischen zwei Abfragen durch und der Test schlug zufällig fehl. 250 ms liegt unter der
  Wiederholverzögerung (380 ms), Richtungen werden also weiterhin nur einmal ausgelöst.
- Poster-Kacheln haben keine Play/Info-Knöpfe mehr: Klick oder A öffnet die Detailansicht, von dort
  startet der Trailer. Das spart am Controller einen Schritt und eine Fokusebene.
- Soundeffekte (`sfx.js`) werden mit Web Audio aus Oszillatoren erzeugt, damit es keine Audiodateien
  und keine Lizenzfragen gibt. Der AudioContext entsteht erst nach der ersten Nutzeraktion, sonst
  warnt der Browser. Ein/Aus steht in `localStorage` (`fz-sound`).
- Controller ohne Standard-Belegung: Anlernen speichert `{Name: Tastenindex}` pro `pad.id` in
  `localStorage` (`fz-pad-remap`), `PadReader` nutzt dann diese Zuordnung. Das Steuerkreuz kommt
  bei solchen Pads oft als Hat-Achse (ein Wert für acht Richtungen), die `pad.js` auswertet.
- Geht der Fokus verloren (Liste neu geladen, Element entfernt), setzt die Navigation beim
  Element fort, das der letzten Fokusposition am nächsten liegt, statt oben auf der Seite.
- Der Toast „Controller verbunden“ war im Player sichtbar, weil er dort höher sitzt und das
  Ausblenden nur über eine Verschiebung lief. Er wird jetzt zusätzlich unsichtbar geschaltet.


## Einstellungen und Data-Science-Seite

- Die Einstellungen nutzen dieselben Bausteine wie die Filter: Chips statt Checkboxen, ein
  −/+-Stepper für die Warteschlange (50er-Schritte), keine Dropdowns. Änderungen werden sofort
  gespeichert (kurz verzögert, beim Verlassen der Seite nachgeholt), damit kein „Speichern“-Knopf
  am Controller gesucht werden muss.
- Die Data-Science-Seite (`/data-science`) ist absichtlich nicht in der Tab-Leiste, sondern nur
  über die große Karte in den Einstellungen erreichbar. Sie läuft im Vollbild ohne Kopfzeile.
- Punktwolken: eine abgeschnittene SVD (k = 3, `scipy.sparse.linalg.svds`) der mittelwert-
  zentrierten Bewertungsmatrix, beschränkt auf eine Stichprobe (alle Top-400-Zwillinge plus
  6000 zufällige Nutzer, Startwert fest) und die 3000 meistbewerteten Filme plus alle eigenen und
  empfohlenen. Nutzer liegen bei U·S, Filme bei V·S; Florian wird wie eine neue Zeile projiziert
  (x·V). Die volle Matrix mit 32 Mio. Bewertungen zu zerlegen wäre langsam und brächte für die
  Ansicht nichts. Ausgeliefert werden höchstens 2200 Nutzer und 1800 Filme, das bleibt im Browser
  flüssig. Ergebnis im Speicher, bis sich Bewertungen oder Empfehlungen ändern.
- Darstellung mit eigenem kleinen WebGL-Renderer (Punkte mit additivem Glühen) statt three.js,
  weil das Projekt keine Abhängigkeiten und keinen Build-Schritt hat. Kamera- und Projektionsmathe
  ohne DOM in `orbit.js`, mit `node --test` getestet.
- Farben aus einer CVD-geprüften Palette (Blau, Orange, Türkis für dunklen Hintergrund). Eigene
  Noten laufen rot über grau nach blau, Empfehlungen sind türkis, alles andere grau.
- MovieLens-Notenverteilung: halbe Sterne treffen keine ganze Note auf der Skala 0 bis 10, deshalb
  wird jede Bewertung anteilig auf die beiden Nachbarnoten verteilt (sonst bliebe Note 5 leer).
- Controller: `gamepad.js` bekommt `setAnalogHandler`, damit eine Seite die Sticks analog nutzen
  kann (linker Stick dreht, rechter zoomt), ohne dass der linke Stick gleichzeitig den Fokus
  bewegt. Steuerkreuz ←/→ springt zum nächsten Punkt der Gruppe, ↑/↓ wechselt die Gruppe, A öffnet
  den Film (bewertbar), LT/RT wählt ein Genre, LB/RB die Ansicht. In der Statistik öffnet A an
  einem Diagramm den Prüfmodus, ←/→ geht dann die Werte mit Tooltip durch.


## Server-Betrieb (06.12.2026)

- **Caddy statt nginx + certbot.** Caddy holt und erneuert Let's-Encrypt-Zertifikate ohne eigene
  Cronjobs und leitet HTTP von selbst um. Eine Konfigurationsdatei mit zehn Zeilen.
- **Login in der App statt Basic Auth im Proxy.** Basic Auth fragt in jedem Browser-Fenster neu
  und lässt sich am Controller schlecht bedienen. Die Login-Seite hat ein Feld mit Autofokus und
  `data-pad-default`, das signierte Cookie hält 90 Tage. Ohne Passwort-Hash (lokal) gibt es keinen
  Login, alle bestehenden Tests laufen unverändert.
- **PBKDF2 aus der Standardbibliothek** statt bcrypt/argon2: keine neue Abhängigkeit, 600.000
  Runden nach OWASP-Empfehlung. Trenner `:` statt `$`, weil Docker Compose `$` in `.env`
  interpoliert.
- **Sitzungen ohne Server-Speicher:** Token `Ablauf.HMAC`. Der Schlüssel liegt in
  `data/secret_key` (einmalig erzeugt, 0600) oder in `FILMZWILLING_SECRET_KEY`.
- **Login-Limit im Speicher** (5 Fehlversuche pro IP in 15 Minuten). Die echte Client-IP kommt
  über `X-Forwarded-For` von Caddy; uvicorn vertraut dem Header (`FORWARDED_ALLOW_IPS=*`), weil der
  App-Port nur im internen Docker-Netz erreichbar ist.
- **CSRF:** `SameSite=Lax` plus Prüfung von `Origin` und `Sec-Fetch-Site` bei POST/PUT/PATCH/
  DELETE. Kein Token nötig, weil die Oberfläche nur `fetch` mit JSON und ein Login-Formular nutzt.
- **CSP ohne `unsafe-inline` für Skripte.** Dafür flog das einzige Inline-Attribut
  (`onsubmit="return false"` in den Einstellungen) raus, `settings.js` verhindert das Absenden
  jetzt selbst. Styles brauchen weiter `unsafe-inline` (Balken in den Zwillings-Histogrammen).
  Erlaubt sind YouTube (IFrame-API, nocookie-Player), TMDB-Bilder und Google Fonts. Referrer-Policy
  `strict-origin-when-cross-origin`, weil YouTube-Einbettungen einen Referrer verlangen. Im Browser
  gegen die Demo geprüft: alle Seiten ohne CSP-Verletzung.
- **Container:** Nicht-Root (UID 10001), `read_only` mit tmpfs für `/tmp`, `cap_drop: ALL`,
  `no-new-privileges`, 4 GB Speichergrenze (Spitze 2,5 GB beim Setup). Daten als Bind-Mount
  `./data`, damit sie sich per `scp` übertragen lassen.
- `/api/docs` ist im Servermodus aus: Swagger lädt Skripte von einem CDN, das die CSP verbietet.
## Handy-Layout

- Kein eigenes Mobil-Template: dieselben Seiten, nur CSS ab 640 px Breite und `pointer: coarse`
  für Touch-Ziele ab 44 px. So bleibt die Controller-Navigation (räumlich über die Rechtecke)
  auf allen Größen dieselbe.
- Die Seiten-Tabs bleiben eine waagerecht wischbare Leiste (sechs Ziele passen in keine
  Tab-Leiste unten). Der aktive Tab wird beim Laden in die Mitte gescrollt, ein Verlauf am Rand
  zeigt, dass es weitergeht.
- Filmkarte als Bottom-Sheet mit fast deckendem Hintergrund, Filter mit am unteren Rand
  klebenden Knöpfen „Zurücksetzen“/„Fertig“, „Meine Bewertungen“ als Karten statt Tabelle.
- Diagramme der Statistik nutzen auf dem Handy eine schmalere viewBox (380 statt 560), damit die
  Beschriftung nicht auf 7 px schrumpft.
- Notenknöpfe brechen auf dem Handy in zwei Reihen um. Steuerkreuz ←/→ folgt dort der
  Zahlenreihenfolge (5 → 6 springt in die zweite Reihe), sonst landete der Fokus außerhalb.
- Geprüft mit `tests/e2e/phone_layout.mjs` (390 × 844, Touch): kein seitliches Scrollen auf
  allen Seiten, Bottom-Sheet, Filterknöpfe sichtbar, Controller auf dem Handy-Layout.
- **nginx statt Caddy als Standard (06.12.2026).** Auf Florians Server hängen schon mehrere
  Container hinter einem nginx auf dem Host. Die App bindet deshalb nur `127.0.0.1:8010`, nginx
  (Datei in `deploy/nginx/`) macht TLS über certbot. Caddy bleibt als Compose-Profil `caddy` für
  Server ohne Proxy. nginx setzt `X-Forwarded-For` auf `$remote_addr`, statt anzuhängen, sonst
  könnte ein Client das Login-Limit mit einer erfundenen IP umgehen. `harden.sh` setzt die Firewall
  nicht mehr zurück und fragt vor dem Einschalten von ufw, damit die anderen Dienste erreichbar
  bleiben.
- **PM2 ohne Docker (06.12.2026).** Florians Server betreibt seine Apps mit PM2 (als root) unter
  `/var/www/apps/<name>`, ohne Docker. Filmzwilling läuft dort in einem venv,
  `deploy/pm2/ecosystem.config.cjs` startet es aber über `uid`/`gid` als Nutzer `filmzwilling`,
  damit ein Fehler in der App keine root-Rechte hat. Code und `.env` gehören root, die App schreibt
  nur in `data/`. Port 3001 (3000 ist belegt), nur `127.0.0.1`; uvicorn vertraut `X-Forwarded-For`
  ohnehin nur von `127.0.0.1`. Endung `.cjs`, weil `package.json` `"type": "module"` setzt und PM2
  die Datei per `require` lädt. `deploy/systemd/` ist die Alternative mit engerer Sandbox. Docker
  bleibt als Anhang in der Anleitung.

## Suche mit Prognose (08.12.2026)

- **Gleiche Rechnung wie die Empfehlungen.** `predict_all` nimmt optional die Spalten der
  gesuchten Filme und rechnet nur diese (Untermatrix der Zwillinge), das Ergebnis ist für diese
  Spalten identisch mit der vollen Rechnung (Test `test_predict_all_columns_match_full`). Die
  Zwillinge der letzten Berechnung hält der Service im Speicher; nach einem Neustart baut er sie
  aus den gespeicherten Bewertungen neu (im Hintergrund beim Öffnen der Suchseite), damit die
  erste Suche nicht wartet.
- **Auch unsichere Werte zeigen.** Die Empfehlungsliste blendet Filme mit weniger als
  `min_support` Zwillingen aus. In der Suche fragt Florian gezielt nach einem Film, also gibt es
  immer einen Wert, aber gestrichelt und mit „unsicher“ markiert. Ohne Zwillinge ist es die
  geschrumpfte Schätzung (eigener Schnitt plus Film-Bias).
- **TMDB-Treffer zuerst.** Die lokale Suche kennt deutsche Titel nur für Filme mit geladenen
  Metadaten. TMDB-Treffer, die noch nicht in `films` stehen, legt die Suche per `ensure_film` an,
  damit man sie bewerten kann; Metadaten kommen im Hintergrund nach.
- **Bildschirmtastatur statt Systemtastatur.** Mit dem Controller gibt es im Browser keine
  Texteingabe. Die Tastatur ist ein Raster aus Knöpfen mit 11 gleich breiten Spalten, so läuft die
  bestehende räumliche Fokussteuerung gerade nach oben und unten. Logik ohne DOM in `keyboard.js`.


## Filter brauchen TMDB-Daten auch jenseits der Top 3000

- **Alles vorladen statt beim Filtern nachladen.** Nach einer Neuberechnung frischt der Service
  wie bisher die Anbieter der besten `provider_candidates` (3000) auf und lädt danach im selben
  Hintergrundjob Details und Anbieter für alle übrigen Empfehlungen, die noch nie bei TMDB
  abgefragt wurden, in Runden zu 500, beste zuerst. Bei rund 40.000 Kandidaten und 20 Anfragen
  pro Sekunde dauert das einmalig etwa eine halbe Stunde; danach beantwortet jeder Filter alles
  aus der Datenbank. Die erste Version (PR 13) lud erst beim Filtern in Runden zu 200 nach; die
  Seite fragte alle 2,5 s nach und Filme tröpfelten herein. Das war zu langsam.
- **Schlanke Filterliste.** Die Liste für die Filter kommt aus einer einzigen SQL-Abfrage (nur
  Jahr, Laufzeit, Genres, Anbieter, Note), die Karten mit Titel, Poster und Anbietern entstehen
  nur für die angezeigte Seite. Vorher baute `recommendation_items` für alle 40.000 Filme volle
  Karten (rund 3,4 s) und das nach jeder TMDB-Aktualisierung neu, auch nach dem Vorladen auf der
  Bewerten-Seite. Jetzt rund 0,4 s, und nach TMDB-Updates wird höchstens alle 15 s im Hintergrund
  neu gebaut, die Seite benutzt solange die alte Liste.
- **Ehrlich zählen.** Passen Filme ohne TMDB-Daten zu allen übrigen Filtern, sagt die Seite, wie
  viele es sind, statt sie still wegzulassen. Filme, die TMDB nicht kennt, merkt sich der Service
  bis zum Neustart.

## Filme beim Anbieter öffnen (23.12.2026)

- **Streaming Availability API statt TMDB-Links.** TMDB liefert nur, wer einen Film zeigt, keine
  Links zum Film. Die API hat sie, auch für Deutschland, und erlaubt im Gratistarif 1000 Abfragen
  im Monat samt lokalem Zwischenspeichern. Watchmode gibt Deeplinks nur im Bezahltarif heraus.
- **Erst beim Klick fragen.** Der Knopf zeigt auf `/api/films/{id}/watch/{anbieter}`, der Server
  schlägt nach und leitet weiter. So kostet das bloße Öffnen der Filmansicht nichts vom Kontingent.
  Antworten gelten 14 Tage.
- **Immer ein Ziel.** Ohne Schlüssel, bei Fehlern oder ohne Treffer geht es zur
  Anbieterübersicht von TMDB.
- **Controller.** Nicht jeder Browser wertet einen Controller-Knopf als Klick, dann blockiert er
  neue Tabs. In dem Fall öffnet sich der Anbieter im selben Tab.

## Profile mit PIN (23.12.2026)

- **Eine Datenbank, Spalte `profile_id`.** Bewertungen, Status, „Später“, Aktionen, Empfehlungen,
  Zwillinge, Neuerscheinungen und Einstellungen hängen am Profil. Filme, Anbieter, TMDB-Cache und
  Importe bleiben gemeinsam, sonst müsste jedes Profil Tausende Filme neu bei TMDB laden. Ein
  `Repository` gehört genau einem Profil, kein Aufrufer reicht eine Id durch. `settings` enthält nur
  noch gemeinsame Werte (`GLOBAL_SETTINGS`), alles andere liegt in `profile_settings`.
- **Ein `FilmService` pro Profil** über `for_profile()`. MovieLens-Matrix und Rechensperre teilen
  sich alle, damit der Speicherbedarf nicht mit den Profilen wächst und nie zwei Neuberechnungen
  gleichzeitig laufen. Routen bekommen ihn als `svc: Svc`; in `create_app` gibt es absichtlich
  keine Variable `service` mehr, damit keine Route aus Versehen das erste Profil benutzt.
- **Migration in einer Transaktion**, vorher eine Kopie der Datei. Bricht sie ab, bleibt Version 2
  unverändert.
- **Ein einzelnes Profil ohne PIN wird nicht gefragt.** So ändert sich lokal und direkt nach dem
  Update nichts. Weitere Profile gehen erst, wenn jedes vorhandene eine PIN hat, sonst könnte jemand
  Florians Profil mit einer eigenen PIN übernehmen.
- **PIN ist kein Ersatz für das Passwort.** Gespeichert als PBKDF2-Hash; ein Fehlversuch zählt vor der
  Prüfung, damit parallele Anfragen das Limit (5 in 5 Minuten, pro Profil) nicht umgehen. Das Cookie
  gilt 12 Stunden und hängt am PIN-Hash: Eine neue PIN meldet das Profil auf anderen Geräten ab.
- **Keine Taste vorausgewählt** (28.12.2026). Die 5 war beim Öffnen der PIN-Eingabe markiert und sah
  aus wie schon getippt. Jetzt ist nichts markiert, erst der erste Druck auf Steuerkreuz oder A setzt
  die Auswahl auf die 5. Der E2E-Test `profiles_pad.mjs` erwartete das alte Verhalten und ist angepasst.
- **Offene Tabs.** Jede Seite schickt ihre Profil-Id mit (`X-Profile`). Nach einem Wechsel in einem
  anderen Tab lehnt der Server ab (409) und die Seite lädt neu, statt ins falsche Profil zu schreiben.
- **Importe sind für neue Profile aus**, bis sie ihr eigenes Netflix- oder Prime-Profil wählen. Sonst
  finge jedes neue Profil mit Florians Sehverlauf an.

## Lernendes Modell statt reinem Zwillingsschnitt (23.12.2026)

Die Note kommt jetzt aus `taste.py`, einem Gauß-Prozess über Filme. Zwei Filme gelten als verwandt,
wenn MovieLens-Nutzer bei beiden in dieselbe Richtung vom eigenen Schnitt abweichen (geschrumpfte
Kovarianz) und wenn dieselben Leute sie schauen. Die Zwillinge bleiben für die Zwillingsseite, die
Mindestzahl (`min_support`) und den Begründungstext.

5-fache Kreuzvalidierung auf 272 eigenen Noten (Skala 0 bis 10, Mittel über 5 Aufteilungen):

| Modell | RMSE | Spearman |
|---|---|---|
| eigener Schnitt für alle Filme | 1,36 | – |
| Zwillinge (bisher) | 1,14 | 0,48 |
| Gauß-Prozess (neu) | 1,01 | 0,62 |

- Der Gewinn gegenüber den Zwillingen liegt bei 0,13 (95-%-Bootstrap-Intervall 0,08 bis 0,19).
- Die Parameter sind auf 240 zufälligen MovieLens-Nutzern mit 150 bis 450 Bewertungen eingestellt,
  die dafür aus den Trainingsdaten entfernt wurden, nicht auf den eigenen Noten. Dort sinkt der RMSE
  von 1,72 auf 1,57, und 90 % der Nutzer bekommen bessere Prognosen.
- **Nicht eingebaut, weil ohne Gewinn:** Beimischen der Zwillinge, Genres, Regie, Drehbuch, Cast,
  TMDB-Schlagwörter, Studios und TMDB-Note. Alle ändern den RMSE um höchstens 0,01. Filmreihen lagen
  bei 0,005 und damit im Rauschen. Was diese Angaben verraten, steckt schon in den Bewertungen.
- Die Schrumpfung hat einen festen Sockel (200 Nutzer), sonst überwiegt bei kleinen Datensätzen wie
  der Demo das Rauschen.
- Eine Neuberechnung mit MovieLens 32M dauert rund 10 statt 2 Sekunden und läuft im Hintergrund.
  Ergebnisse eines älteren Modells (`model` in `recs_meta`) ersetzt die App beim nächsten Aufruf von
  allein.

**Fragen, die viel verraten.** Die beliebten Filme der Warteschlange kommen in der Reihenfolge
„Chance, dass du ihn gesehen hast“ mal „wie viel die Note über alle offenen Filme verrät“. Die Chance
lernt die App aus „bewertet“ und „nicht gesehen“ (Kreuzvalidierung: AUC 0,92, reine Beliebtheit 0,67).
In der Simulation mit 100 Nutzern (40 Startnoten) brachten 20 gezielte Fragen so viel wie rund 40 in
der Reihenfolge der Beliebtheit. Die ersten 25 tragen den Hinweis „Verrät viel über deinen
Geschmack“. Importierte Filme und „Später“ behalten ihren Platz. Neu sortiert wird bei jeder
Neuberechnung.

## Anbieter und Themen auf der Zwillingsseite (23.12.2026)

- **Alle Filme der 20 Zwillinge vorladen.** Zusammen sind das nur rund 2000 verschiedene Filme,
  Details, Anbieter und Schlagwörter dafür kosten einmalig wenige Minuten. Der Job startet mit
  `filmzwilling serve`, nach jeder Neuberechnung und beim Öffnen eines Zwillings; dessen Filme
  kommen dann zuerst. Fehlt noch etwas, nennt die Seite die Zahl und ergänzt die Liste genau
  einmal am Ende, statt Filme einzeln hereintröpfeln zu lassen (siehe Filter der Empfehlungen).
  Mehrere Profile laden nacheinander, damit das TMDB-Limit hält. Nach einem Fehler gibt es fünf
  Minuten Pause.
- **Schlagwörter im TMDB-Cache.** Sie liegen als `keywords:<tmdb_id>` in `tmdb_cache`, eine eigene
  Tabelle ist für höchstens einige hundert Filme pro Abfrage nicht nötig.
- **Deutsche Begriffe übersetzen.** TMDB-Schlagwörter sind englisch. `themes.py` ordnet rund 30
  gängigen Themen deutsche Wortanfänge („weihnacht“) und englische Schlagwörter zu. Alles andere
  sucht direkt in Titel, deutscher Beschreibung, Genres und Schlagwörtern. Mehrere Begriffe müssen
  alle passen („Weihnachten Komödie“). Schlagwörter zählen nur als ganze Wörter, sonst fände
  „war“ auch „warehouse“.
- **Steuerkreuz und breite Felder.** `pickNeighbor` misst den seitlichen Abstand zu einem breiten
  Element ab dessen Rand statt ab der Mitte, sonst übersprang der Controller das Suchfeld.

## Datenbasis-Balken und Jahresfilter beim Bewerten (28.12.2026)

- **Faustregel statt Messwert.** Der Balken (`quality.py`) ist eine Orientierung, kein gemessener
  Fehler; den misst der Selbsttest in den Einstellungen. Die Anzahl zählt am meisten (30 Noten 40 %,
  150 Noten 80 %, 300 Noten 100 %). Gleichförmige Noten und wenige Genres kosten zusammen höchstens
  40 %. Gelb beginnt bei 33, Grün bei 67 Punkten. Unter 30 Noten bleibt er rot, weil es dann noch
  keine Empfehlungen gibt. Es zählen nur Filme mit MovieLens-ID, nur damit rechnet das Modell.
- **Jahresfilter gilt für alle Quellen der Warteschlange,** auch für importierte und verschobene
  Filme. Die beliebten Filme füllen sich mit neueren auf, die Größe bleibt also gleich. Filme ohne
  bekanntes Jahr bleiben drin. Bewertungen und Empfehlungen ändert der Filter nicht.

## Gehaltene Controller-Tasten beim Seitenwechsel (28.12.2026)

- **Die alte Seite übergibt, was gedrückt ist.** Jede Seite liest den Controller neu ein und hielt
  eine noch gedrückte Taste für einen neuen Druck: A markierte auf der neuen Seite gleich etwas,
  LB/RB konnten Seiten überspringen. Jetzt merkt sich die Seite beim Verlassen die gehaltenen Tasten
  (`sessionStorage`), und sie wirken erst nach dem Loslassen wieder. Alles beim ersten Einlesen zu
  ignorieren ginge nicht: Browser melden den Controller oft erst mit einem Tastendruck, und der
  soll sofort wirken. Deshalb gilt die Übergabe nur in den ersten 300 ms der neuen Seite.
- **Hat-Achse genau 0 ist keine Richtung.** Manche Controller melden 0, bis das Steuerkreuz zum
  ersten Mal bewegt wurde; das zählte bisher als „runter“.
