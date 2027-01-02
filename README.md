# PhotoVault

**Finde die Fotos, die zählen — in einem Archiv, das über zwanzig Jahre
gewachsen ist. Alles auf dem eigenen Rechner.**

Kein Cloud-Dienst, kein Upload, keine Gesichtserkennung bei einem Anbieter,
dem du deine Familie anvertrauen müsstest.

---

## Das Problem

Die Fotos liegen längst irgendwo. Auf der NAS, in Handy-Backups, in
WhatsApp-Ordnern, in Verzeichnissen mit Namen wie `Neuer Ordner (3)`. In
diesem Archiv waren es **43 000 Bilder** — und darin verstreut:

- Alben von echten Anlässen, gut benannt
- Handy-Dumps mit Kamera, Screenshots, Memes und Weiterleitungen durcheinander
- ein Thumbnail-Cache mit 5 119 Miniaturbildern, die aussehen wie Fotos
- Kameras, deren Uhr beim Batteriewechsel auf 2005 zurücksprang
- WhatsApp-Bilder ganz ohne EXIF, deren Datum nur im Dateinamen steht

„Zeig mir die Fotos von Papas 60. Geburtstag" ist damit von Hand nicht zu
beantworten. Und Google Fotos kann es, will dafür aber alles haben.

## Was PhotoVault daraus macht

| | |
|---|---|
| **Fotos** | Aufgeht PhotoVault mit allen Fotos, die neuesten zuerst, darüber die Alben. Ein Album oder eine Auswahl gibt es als ZIP, neue Handyfotos kommen über „Vom Handy hereinholen“ dazu. |
| **Personen** | Gesichter werden gruppiert, du benennst sie einmal — der Rest ordnet sich zu. Spitznamen inklusive: „Niki" findet „Annika Wolf". |
| **Ereignisse** | Aufnahmen derselben Gelegenheit werden zu Serien zusammengefasst. Eine Serie benennen heißt 150 Fotos benennen. |
| **Zeit** | Zeitstrahl nach Jahr, Monat und Ereignis — mit echter Uhrzeit, auch wo EXIF fehlt. |
| **Herkunft** | Eigene Aufnahmen, Empfangenes, Screenshots: sauber getrennt, filterbar. Die Bibliothek bleibt frei von Memes. |
| **Suche** | Kriterien zusammenklicken statt Suchsyntax lernen — „Niki **und** Jonas, 2015, Griechenland". |
| **Beschreibungen** | Optional deutsche Bildunterschriften per lokalem Sprachmodell, mit Album und Namen als Kontext. |
| **Reparatur** | Kopierzeit von Aufnahmezeit trennen, falsche Kamera-Uhren finden, abgeleitete Zeiten ins EXIF zurückschreiben — das Archiv wird besser, nicht nur der Index. |
| **Atlas** | Das ganze Archiv als eine Karte: Ähnliches liegt beieinander, Kontinente tragen Namen aus den Bildbeschreibungen. Ein Lasso um einen Haufen markiert tausend Fotos auf einmal. |

## Voraussetzungen

**Mindestens — damit läuft alles außer den Bildbeschreibungen:**

| | |
|---|---|
| Docker | mit Compose (Docker Desktop oder Engine) |
| Speicher | ~8 GB RAM (für Bildbeschreibungen ohne Grafikkarte 16), ~10 GB Plattenplatz: Programm 4 GB, Modelle 2 GB, dazu Index und Vorschaubilder |
| Download | beim ersten Start rund 1 GB, beim ersten Einlesen 2 GB Modelle |
| mit Bildbeschreibungen | zusätzlich 3,4 GB Download für Ollama und 5 bis 20 GB für ein Modell; mit NVIDIA-Karte ist das Programm 4 GB statt 1 GB groß |
| Fotos | ein Verzeichnis oder eine gemountete Freigabe; JPEG, PNG, HEIC (iPhone), TIFF, WebP, BMP und Videos |

Gesichtserkennung, Szenenerkennung, Datum, Ereignisse und die Suche brauchen
keine GPU und kein Sprachmodell.

**Optional — Grafikkarte.** Nicht nötig. Der Unterschied ist deutlich, aber
kleiner als man denkt. Im Docker-Verbund wählt `start.bat` bei einer
NVIDIA-Karte (Treiber ab 580) von selbst die Image-Variante `cuda` und
reicht die Karte an Ollama *und* an PhotoVault durch — gemessen 19.09.2026
im Container auf einer RTX 5090: Gesichter 42 ms, CLIP 32 ms je Foto. Wer
das nicht will: `PHOTOVAULT_GPU=0` in der `.env`. Gemessen an derselben
Maschine, je Foto:

| | GPU | CPU, 4 Kerne | CPU, 8 | CPU, 24 |
|---|---|---|---|---|
| Lesen und Dekodieren | — | 64 ms | 57 ms | 89 ms |
| Gesichter (insightface) | ~30 ms | 150 ms | 154 ms | 149 ms |
| Szene (CLIP ViT-L/14) | ~40 ms | 401 ms | 245 ms | 153 ms |
| **zusammen** | **~26 Fotos/s** | **1,6/s** | **2,2/s** | **2,6/s** |
| 5 000 Fotos | ~3 min | 51 min | 38 min | 33 min |
| 43 000 Fotos | ~30 min | 7,3 h | 5,4 h | 4,7 h |

Die Gesichtserkennung kostet auf der CPU **150 ms**, nicht die 860 ms, die
hier früher standen: `buffalo_l` bringt fünf Modelle mit, gebraucht werden
zwei, und `allowed_modules` schaltet die anderen drei ab (siehe
`ingest/face_embedder.py`). Sie ist auch fast unabhängig von der Kernzahl —
skalieren tut CLIP, und das ist auf vier Kernen der Engpass.

Für ein paar tausend Fotos ist das also ein Kaffee, für ein großes Archiv ein
Abend. Der Ingest läuft wiederaufsetzbar (`--resume` ist Standard), man kann
ihn abbrechen und fortsetzen. Wer eine NVIDIA-Karte hat, braucht ~4 GB VRAM
und `onnxruntime-gpu` passend zur CUDA-Version — siehe [Ohne Docker
entwickeln](#ohne-docker-entwickeln).

**Was ohne Grafikkarte alles funktioniert:** Datum und Herkunft, Gesichter
finden und benennen, Serien, die Suche nach Personen, Jahr, Ort, Album und
Tags — und der **Atlas**, denn UMAP rechnet ohnehin auf der CPU. Nur die
Bildbeschreibungen und die Rangfolge nach Sinn brauchen ein Sprachmodell. Das
Suchfeld geht auch so und vergleicht dann die Wörter selbst (Namen, Alben, Orte,
Tags, Monat und Jahr; bis 25.12.2026 war es ohne Sprachmodell gesperrt); ohne es tragen die Kontinente ihre Szenen-Tags als Namen statt der Captions. Was fehlt, sagt die
Jobs-Seite: Läufe, deren Voraussetzung nicht da ist, sind dort gesperrt und
nennen den Grund, statt „gestartet" zu melden und still zu sterben.

**Optional — [Ollama](https://ollama.com) für deutsche Bildbeschreibungen**,
hinter [LiteLLM](https://docs.litellm.ai) oder direkt; hinter LiteLLM geht auch
ein anderer Server, etwa llama-server. Der Docker-Verbund des
Setup-Wizards bringt eines mit (Profil `ollama`, `start.bat` schaltet es ein; mit
NVIDIA-Karte reicht das Skript die GPU durch, sonst rechnet der Prozessor). Wer
schon ein Ollama hat, trägt im Wizard dessen Adresse ein. Docker Desktop (Windows, macOS) erreicht es
auch, wenn es nur auf `127.0.0.1` lauscht (unter Windows gemessen 25.12.2026 an einem
Testdienst; vorher stand hier `OLLAMA_HOST=0.0.0.0`, das öffnet es im ganzen
Heimnetz). Unter Linux `OLLAMA_HOST=172.17.0.1`, die Adresse der Docker-Brücke.
Unter macOS ist ein natives Ollama die bessere Wahl: Docker Desktop reicht dort
keine GPU durch. Zwei Wege, und welcher gilt, entscheidet `llm_mode()`
(`ingest/ollama_client.py`):

- **LiteLLM** (Vorgabe): Pool `local` für Captions, `embedder` für Textvektoren,
  Adresse `LITELLM_URL`. In LiteLLM sitzt das GPU-Tor, das lokale Modelle während
  eines Spiels oder eines Renders sperrt (siehe [Fortschritt](#fortschritt)). Ein im
  Wizard eingetragener OpenAI-kompatibler Anbieter geht denselben Weg.
- **Ollama direkt** (`PHOTOVAULT_LLM=ollama`, Adresse `OLLAMA_URL`, Vorgabe
  `http://127.0.0.1:11434`): für Rechner ohne LiteLLM. Die Wahl „Ollama“ im
  Setup-Wizard ist dasselbe wie `PHOTOVAULT_LLM=ollama`, nur in
  `data/settings.json` statt in der Umgebung. Modelle sind dann Ollama-Tags (im
  Wizard gewählt, sonst `qwen3.8:27b` und `qwen3-embedding:4b`). Ein GPU-Tor gibt
  es auf diesem Weg nicht.

Es gibt keinen stillen Rückfall: ein gesetztes `OLLAMA_URL` allein schaltet nicht
um ([photovault#26](https://github.com/crack666/photovault/issues/26)). Ohne beides
fehlen nur Captions und die Suche nach dem Sinn; alles andere funktioniert.

| Zweck | Empfehlung | VRAM | gemessen |
|---|---|---|---|
| Bildbeschreibung | `qwen3.8:27b` | ~17 GB | 2,7 s/Foto · folgt Namensregeln zuverlässig |
| Alternative | `gemma4:26b` | ~18 GB | 1,3 s/Foto · kürzere Ergebnisse, Namensregeln ungeprüft |
| Textvektor | `qwen3-embedding:4b` | ~4 GB | 20 ms je Foto im Stapel |

Beide Vision-Modelle brauchen viel VRAM. Mit weniger als 24 GB passt keines
davon — `qwen3.8` gibt es nur als 27B. Der Setup-Wizard schlägt deshalb nach
gemessenem Speicher vor (Stand der Ollama-Bibliothek 19.09.2026): ab 12 GB
`gemma4:12b` (7,6 GB), ab 8 GB `gemma4:e4b-it-qat` (6,1 GB) mit dem kleinen
Embedder `qwen3-embedding:0.6b`, darunter oder ohne Grafikkarte
`gemma4:e2b-it-qat` (4,3 GB) auf dem Prozessor — mit einer Test-Caption und
Stoppuhr, bevor ein Lauf über Tage startet. Getestet an diesem Archiv sind
nur die beiden oben; die Prompt-Regeln gegen erfundene Namen sind auf
`qwen3.8` abgestimmt und sollten mit einem anderen Modell an einer Stichprobe
nachgeprüft werden.

Modelle für Gesichter (insightface) und Szenen (CLIP) lädt PhotoVault beim
ersten Lauf selbst, rund 2 GB (nachgemessen 25.12.2026, vorher stand hier 1,5). Assistent und
Jobs-Seite zeigen dabei geladene und gesamte Größe; ohne Internet endet der Lauf mit einem Satz,
was fehlt, und „Jetzt einlesen“ versucht es erneut (`ingest/model_download.py`). Mit NVIDIA-Karte rechnet ein neues Archiv die
Szenen mit SigLIP 2 statt CLIP (seit 25.11.2026); das sind rund 4,5 GB Gewichte.

**Aktualisieren** heißt: `start.bat`/`start.sh` noch einmal starten. Das holt
das neue Image. Die Startdateien selbst kommen so nicht mit; dafür das ZIP neu
herunterladen und über den alten Ordner entpacken (oder `git pull`). `.env`,
`data/`, Fotos und Index bleiben dabei, wie sie sind. Wechselt dabei die Qdrant-Fassung, kopiert das Startskript den
Index vorher in das Docker-Volume `photovault_qdrant_sicherung`; gelingt die
Kopie nicht, bleibt die alte Fassung. Passt die Datenbank dann nicht mehr zu
PhotoVault (Qdrant 1.18 oder älter, seit 26.12.2026), steht das mit der Abhilfe
oben auf der Seite; PhotoVault läuft so lange weiter. Ein Archiv, das noch mit CLIP gerechnet
ist, läuft unverändert weiter; mit NVIDIA-Karte bietet die Jobs-Seite
„Bildsuche auf SigLIP 2 umstellen“ an. Solange der Lauf nicht fertig ist,
bleibt die Suche bei CLIP.

**Nach dem Aktualisieren klemmt etwas?** `start.bat zurueck` (macOS/Linux:
`bash start.sh zurueck`) startet die vorige Fassung und bleibt dabei, bis du
`start.bat aktuell` ausführst. Fotos, Namen und Alben sind davon nicht betroffen.
Die vorige Fassung wird ab der ersten Aktualisierung mit den Startdateien vom
25.12.2026 aufgehoben. Ohne Internet startet PhotoVault mit der Fassung, die da ist.

> **Neu seit 24.12.2026, bitte einmal lesen, wenn du PhotoVault schon benutzt:**
>
> - **Vom Handy geht es erst wieder mit Passwort.** Bisher konnte jedes Gerät in
>   deinem WLAN alle Fotos sehen und sogar löschen. Jetzt ist PhotoVault nur noch
>   an dem Rechner offen, auf dem es läuft; dort ändert sich nichts. Fürs Handy:
>   neue Fassung über den alten Ordner entpacken, `start.bat lan` (macOS/Linux:
>   `bash start.sh lan`) ausführen, auf der Seite, die sich öffnet, ein Passwort
>   wählen und den QR-Code abfotografieren. Die Adresse fürs Handy ist eine neue.
> - **Auch die Datenbank daneben ist zu** (Qdrant, Ollama). Das gilt erst mit den
>   neuen Startdateien, nicht schon mit dem neuen Image.
> - **Am Handy benutzbar:** Fotos als Startseite, Doppelte finden, Album
>   herunterladen, Handyfotos hereinholen.
> - Namen, Alben, Beschreibungen und Papierkorb bleiben. Es muss nichts neu
>   eingelesen werden, und es braucht kein weiteres Programm.


> **Neu seit 31.12.2026: iPhone-Fotos (HEIC).** Bis dahin zählte PhotoVault sie mit,
> konnte sie aber nicht lesen: kein Vorschaubild, keine Gesichter. Nach dem Aktualisieren
> einmal „Neue Dateien einlesen“ starten, dann holt es sie nach; Namen und Notizen bleiben.
> Ohne Docker vorher `pip install -e .` in der eigenen venv.

> **Neu seit 25.12.2026:** neue Startdateien, also ZIP über den alten Ordner
> entpacken. Damit startet PhotoVault auch ohne Internet, und es gibt den Rückweg
> oben. Am Index ändert sich nichts.

## Loslegen

### Der einfache Weg

Auch ohne Vorkenntnisse. Drei Schritte, danach läuft es.

**1. Docker Desktop installieren.** Docker ist ein Programm, das andere
Programme mitsamt allem, was sie brauchen, in einem Paket startet — damit man
nicht Python, Datenbanken und Bibliotheken einzeln einrichten muss.

* [Download für Windows und macOS](https://www.docker.com/products/docker-desktop/)
* Installieren, Rechner neu starten, Docker Desktop öffnen
* Warten, bis das Wal-Symbol ruhig steht (beim ersten Mal ein, zwei Minuten)

**2. PhotoVault herunterladen.**
[Als ZIP herunterladen](https://github.com/crack666/photovault/archive/refs/heads/master.zip)
und irgendwohin entpacken — auf den Desktop reicht. Unter Windows: Rechtsklick auf die
ZIP, „Alle extrahieren“; aus der ZIP heraus startet `start.bat` nicht.

**3. Starten.**

| | |
|---|---|
| Windows | Doppelklick auf **`start.bat`** |
| macOS / Linux | Terminal im Ordner öffnen, `bash start.sh` eingeben |

Warnt Windows vor einer unbekannten App: „Weitere Informationen“, dann „Trotzdem
ausführen“ (englisch „More info“, „Run anyway“). Das kommt bei jeder Datei aus dem Internet.

Das Skript fragt nichts. Es prüft Docker (und sagt im Klartext, was fehlt —
etwa Virtualisierung im BIOS), wählt freie Ports, misst den Grafikspeicher,
bindet die Laufwerke des Rechners **lesend** in den Verbund ein, lädt beim
ersten Mal einige Gigabyte und öffnet den Browser. Was es festhält, steht in
`.env` und `docker-compose.override.yml` (beides nicht im Git).

Der Rest passiert im Browser, unter `/setup` — und dorthin führt `/` von
selbst, solange noch keine Quelle eingetragen ist: Ordner anhaken (Ordnerliste,
keine Pfade tippen), zählen lassen, einlesen mit Fortschritt, dann das
Sprachmodell: das mitgelieferte Ollama oder ein eigenes, das Modell nach
gemessenem Grafikspeicher vorgeschlagen und mit Balken geladen, und eine
Test-Caption mit Stoppuhr sagt vorher, wie lange der ganze Bestand dauern
würde. Wer lieber einen Anbieter im Netz nimmt, wählt ihn dort aus der
Liste — mit dem Satz, der dazugehört: die Fotos verlassen dann den Rechner.
Die Seite bleibt erreichbar; was sie festlegt, steht in `data/settings.json`.

Das Fenster von `start.bat` bleibt während der Einrichtung offen: sobald die
Ordner gewählt sind, bindet es genau diese **beschreibbar** ein und erstellt
den Container einmal neu — nur dort darf PhotoVault Dateien anfassen
(Papierkorb, Verschieben, EXIF-Reparatur), nirgends sonst. Die Seite wartet
das ab. Ordner, die später dazukommen, werden beim nächsten Start
beschreibbar; einlesen geht sofort.

**Fotos auf einem NAS?** Kein Netzlaufwerk nötig — Docker Desktop könnte es
ohnehin nicht durchreichen. Im Wizard die Freigabe eintragen
(`\\nas\fotos`, Benutzer, Passwort); PhotoVault bindet sie selbst als
CIFS-Volume ein und zeigt sie in der Ordnerliste unter `nas`. Die Zugangsdaten liegen in
`data/settings.json` und `data/nas-volumes.yml` (beides nicht im Git, nur für
dich lesbar) — im Klartext, anders kennt der Mount sie nicht.

Beim nächsten Mal genügt derselbe Doppelklick, auch ohne Internet.

Läuft PhotoVault hier schon **ohne** den Docker-Verbund (venv unter
`~/.venvs/photovault`, oder `RUNTIME=local` in
`~/.config/photovault/runtime`) — dann reicht derselbe Doppelklick trotzdem:
`start.bat` / `start.sh` geben an `start-local` weiter und ziehen **keinen**
zweiten Stack hoch. `start.bat setup` erzwingt den Assistenten.

> **Zwei Betriebsmodi, nicht mischen.** Der Assistent baut einen eigenen
> Docker-Verbund mit eigenem Qdrant und hängt den Fotoordner als `/photos`
> hinein. Die Installation aus [Ohne Docker entwickeln](#ohne-docker-entwickeln)
> benutzt venv, Qdrant aus einem anderen Verbund und echte Host-Pfade. Beide
> gleichzeitig ergeben zwei Indizes, die auf unterschiedliche Pfade zeigen.

> **Nichts verlässt deinen Rechner.** Weder Fotos noch Gesichter noch Namen.
> Es gibt keinen Server, bei dem man sich anmeldet.

### Der Weg für Geübte

```bash
git clone https://github.com/crack666/photovault.git
cd photovault
cp .env.example .env        # Ports; COMPOSE_PROFILES=ollama startet das Ollama aus dem Bündel
```

Die Fotos kommen über eine `docker-compose.override.yml` in den Container, die
sonst das Startskript schreibt. Von Hand genügt:

```yaml
services:
  api:
    volumes:
      - /pfad/zu/den/fotos:/host/fotos    # mit :ro nur lesend, dann ohne Papierkorb und EXIF-Reparatur
```

```bash
docker compose up -d
```

Oberfläche: **http://localhost:8000**

Dann festlegen, was überhaupt indiziert wird — ein Archiv enthält selten nur
Alben. Entweder im Browser unter `/setup`, oder von Hand in `data/sources.txt`
(der Ordner `data/` ist im Container `/app/data`), mit den Pfaden, wie der
Container sie sieht:

```bash
cp sources.example.txt data/sources.txt   # Verzeichnisse eintragen: /host/fotos/…
docker compose exec api python -m ingest.pipeline --sources-file data/sources.txt --dry-run
```

Der Trockenlauf zeigt vor dem Schreiben, was aufgenommen würde — aufgeschlüsselt
bis auf Unterordner. Passt es, ohne `--dry-run` wiederholen:

```bash
docker compose exec api python -m ingest.pipeline --sources-file data/sources.txt --skip-caption
```

*Nachgemessen 11.12.2026 an `docker-compose.yml`, `.dockerignore` und
`.env.example`: hier stand „`PHOTO_DIR` auf dein Fotoverzeichnis setzen“ und
`--sources-file sources.txt`. Die Variable liest die Compose seit dem
Setup-Wizard (#18) nicht mehr, und eine `sources.txt` neben der
`docker-compose.yml` sieht der Container nicht.*

Auf getesteter Hardware (RTX 5090, NAS über SMB) sind das **26 Fotos pro
Sekunde** — 50 000 Bilder in gut einer halben Stunde. `--skip-caption` lässt
die Bildbeschreibungen weg; die kommen später und dauern deutlich länger.

### Von einem anderen Gerät aus

Ab Werk ist PhotoVault **nur an dem Rechner erreichbar, auf dem es läuft**, und
fragt dort nach nichts. Fürs Handy im eigenen WLAN schaltest du das Heimnetz ein:

1. Im PhotoVault-Ordner **`start-handy.bat`** doppelklicken (dasselbe wie
   `start.bat lan`; macOS/Linux: `bash start.sh lan`).
2. Auf der Seite, die sich öffnet (`http://localhost:8000/heimnetz`), ein Passwort wählen.
3. QR-Code mit dem Handy abfotografieren, anmelden, zum Startbildschirm hinzufügen.

Fragt Windows nach der Firewall, „Private Netzwerke“ erlauben. Ausschalten:
`start.bat lan-aus`. Das Handy bleibt angemeldet, bis es 180 Tage niemand benutzt;
„Alle Geräte abmelden“ steht auf derselben Seite. Ohne Browser am Rechner setzt
`docker compose exec api python -m api.zugang` das Passwort.

Was dabei gilt (`api/heimnetz.py`):

- **Zwei Eingänge.** `API_PORT` (Vorgabe 8000) hängt nur an `127.0.0.1`, ohne
  Anmeldung. Das Heimnetz kommt über `PHOTOVAULT_LAN_PORT` (Vorgabe 8044, nur
  IPv4), und dort antwortet ohne Anmeldung nur die Anmeldeseite. Qdrant und Ollama
  hängen immer nur an `127.0.0.1`. (Bis 24.12.2026 standen alle drei im ganzen
  LAN offen, Qdrant sogar beschreibbar.)
- **Passwort** als scrypt-Hash in `data/heimnetz.json`, je Gerät ein eigener
  Schlüssel, auch nur als Hash. Nach fünf Fehlversuchen wächst die Wartezeit.
- **Nur privates Netz.** Aufrufe von öffentlichen Adressen oder unter der
  öffentlichen Adresse des Routers bekommen 403. Hinter Docker Desktop und der
  Windows-Portweiterleitung ist der Absender nicht zu erkennen, dort zählt nur
  die aufgerufene Adresse. Also trotzdem: keine Portfreigabe am Router.
- **Ohne https.** Bilder und Passwort laufen lesbar durch das eigene WLAN; nimm ein
  Passwort, das du sonst nirgends benutzt. Der Knopf „Teilen“ erscheint deshalb am Handy nicht:
  Browser erlauben ihn nur über https, und das gibt es für eine Adresse im Heimnetz
  nicht ohne Warnseiten oder einen fremden Dienst. Stattdessen „Herunterladen“ und
  aus der Galerie teilen.

Was jeder einzelne Weg auslöst und was ihn bremst, steht in [docs/endpunkte.md](docs/endpunkte.md);
ein Test meldet jeden neuen Weg ohne Eintrag.

Ohne Docker heißt es `./start-local.sh lan` und `lan-aus`. Läuft das in WSL2 im
NAT-Modus, erreicht das Handy nur Windows; das Skript nennt dann die zwei Befehle
für Weiterleitung und Firewall, die einmal als Administrator nötig sind.

PhotoVault antwortet nur unter Adressen des eigenen Netzes: IP, Rechnername,
`.local`, `.lan`, `.ts.net` und ähnliche (seit 23.12.2026). So kann
keine fremde Webseite über den Browser zugreifen. Wer eine eigene Domain davorhängt,
trägt sie in `PHOTOVAULT_HOSTS` ein (mehrere mit Komma), sonst kommt ein 403.
Unter diesen Namen fragt der Eingang auf `127.0.0.1` **nicht** nach dem Passwort: Der Vorbau
muss selbst prüfen, wer hineindarf. Im Docker-Verbund steht das in der `.env`, lokal in
`~/.config/photovault/runtime` (dort wirkt es erst seit 24.12.2026).

Mit [Tailscale](https://tailscale.com) wird es ohne Portfreigabe im eigenen
Netz erreichbar, und die Zugangskontrolle übernimmt Tailscale:

```bash
tailscale serve --bg --http=8000 http://127.0.0.1:8000
```

Danach steht die Oberfläche unter `http://<rechnername>.<tailnet>.ts.net:8000`.
Das gilt **nur im eigenen Tailnet** — `serve`, nicht `funnel`; ins offene
Internet geht davon nichts. Wieder abschalten:

```bash
tailscale serve --http=8000 off
```

Läuft der Server in WSL2 im Standard-NAT-Modus, genügt das trotzdem: der
Proxy verbindet sich auf Windows-`localhost`, und WSLs `localhostForwarding`
leitet von dort in die VM.

### Wenn etwas klemmt

| | |
|---|---|
| „Docker laeuft nicht" | Docker Desktop öffnen und warten, bis das Symbol ruhig steht. Startet Docker Desktop selbst nicht: Virtualisierung im BIOS („SVM Mode" / „VT-x"), dann `wsl --update` |
| Port belegt | `start.bat` nimmt selbst den nächsten freien und nennt ihn, auch wenn ein anderes Programm ihn erst später belegt (bis 31.12.2026 nur beim allerersten Start); von Hand: in `.env` `API_PORT=8080` |
| „Docker sieht die Grafikkarte nicht" | Docker Desktop → Settings → General → „Use the WSL 2 based engine"; NVIDIA-Treiber ab 580, `wsl --update`, Neustart. Eine `.wslconfig` braucht es **nicht** — die Durchreichung kommt vom Windows-Treiber (gemessen 20.09.2026: `docker run --gpus all … nvidia-smi -L` ohne jeden Eintrag) |
| Handy erreicht PhotoVault nicht | `start.bat lan` ausgeführt? Gleiches WLAN, kein Gäste-WLAN? Dann die Firewall des Rechners: Port 8044 für private Netze erlauben |
| Nichts wird gefunden | im Wizard oder unter Jobs die Ordner anhaken; in `data/sources.txt` beginnen die Pfade mit `/host/d/…`, nicht mit `D:\` |
| Seit dem Update klemmt etwas | `start.bat zurueck`, später `start.bat aktuell` |
| Seite lädt nicht | `docker compose logs api` zeigt, woran es liegt |
| NAS erscheint nicht in der Ordnerliste | Adresse, Benutzer oder Passwort stimmen nicht, oder das NAS ist aus. PhotoVault startet dann ohne die Freigabe, der Grund steht im Fenster von `start.bat`; unter `/setup` neu eintragen |
| Ein zweiter Lauf fängt „von vorn" an | Er überspringt, was im Index ist, und sagt es. Wirklich von vorn heißt es nur, wenn der Ordner umbenannt wurde (Compose-Projekt) oder der Mount-Pfad ein anderer ist |
| Von vorn anfangen | `docker compose down -v` löscht den Index, und mit ihm die anderen Volumes des Verbunds: Vorschaubilder und geladene Modelle (Ollama 5 bis 20 GB, kommen beim nächsten Start neu). Die Fotos bleiben unberührt. |


## Und dann?

Die Arbeit läuft in dieser Reihenfolge, weil jeder Schritt auf dem vorigen
aufbaut:

1. **Gesichter benennen** — Tab *Wer ist das?*. Das System schlägt Gruppen vor,
   du gibst ihnen Namen. Wer schon benannt ist, wird beim nächsten Mal
   vorgeschlagen: „Diese 700 Gesichter sehen aus wie Annika — stimmt das?"
2. **Serien benennen** — Tab *Serien*. Der Ordnername ist oft schon der
   richtige Name, dann genügt Bestätigen.
3. **Beschreibungen erzeugen** — zuletzt, denn mit benannten Personen im
   Kontext werden sie deutlich besser: „Annika Wolf und eine weitere Person auf
   einer Feier im April 2008" statt „zwei Personen".
4. **Karte rechnen** — Tab *Atlas*. Erst jetzt sinnvoll: die Kontinente werden
   aus den Beschreibungen benannt, und ohne sie heißen sie nach den groben
   Szenen-Tags.

```bash
docker compose exec api python -m ingest.caption_pass --dry-run
```

Der Satz landet im Index **und** in der Datei (`ImageDescription` / Windows-Kommentar), mit Herkunftsnotiz — sonst ist er nach dem nächsten Kopieren weg. `--no-exif` schreibt nur den Index; `--exif-only` holt vorhandene Index-Sätze nach.

## So arbeitet es

```
Verzeichnisse aus sources.txt
   → Scan          nur was ausgewählt ist; Punkt-Verzeichnisse bleiben außen vor
   → Datum         EXIF, sonst Dateiname, sonst Dateizeit — mit Uhrzeit
   → Herkunft      Kamera / empfangen / verschickt / Screenshot
   → Gesichter     insightface: Box, 512d-Vektor, Frontalität
   → Abgleich      gegen bereits benannte Personen → Vorschläge, nie still
   → Szene         SigLIP 2 oder CLIP: Tags und Bildvektor (§ Bildmodell)
   → Beschreibung  optional, mit Album/Datum/Namen als Kontext
   → Textvektor    aus alldem, 2560d
   → Qdrant        benannte Vektoren + Payload-Filter
```

Zwei Entscheidungen prägen das Ergebnis:

**Die Beschreibung kommt nach den Metadaten**, nicht davor. Das Sprachmodell
sieht nicht nur Pixel, sondern Album, Datum und wer erkannt wurde — und
schreibt deshalb „bei einem Junggesellenabschied im Oktober 2018" statt „zwei
Männer".

**Nichts wird still zugeordnet.** Ein erkanntes Gesicht wird zum *Vorschlag*,
nie zur Tatsache. Ein falsch zugeordnetes Gesicht verfälscht danach jede Suche,
und niemand würde es bemerken.

---

## Unter der Haube

Ab hier wird es technisch. Für die Benutzung reicht alles oben.

### Ingest Pipeline

1. **Scan** — NAS-Scan, UNC/Laufwerk
2. **Datei-Zeiten** — mtime + ctime (Windows: Erstellung)
3. **EXIF** — Pillow, optional (darf fehlen); DateTimeOriginal vor DateTime
   (Kopierzeit). Probe vor dem Überschreiben: [docs/dates.md](docs/dates.md)
4. **Folder-Parser** — `_photovault.json` + Ordner-/Datei-Regeln + Sequenz `IMG_0042`
5. **Face** — insightface detect + embed (ndarray)
6. **Face-Match** — ähnliche gelabelte Gesichter → `person_suggestions`
7. **Scene** — SigLIP 2 oder CLIP: zero-shot tags + embedding
8. **Normalize** — `EXIF > Folder-JSON > Filename` (kein CLIP-Datum); Location persistieren
9. **Caption** — Qwen 3.8 Vision, Prompt enthält den Kontext
10. **Text Embed** — grounded Dokument (Ordner, Datum, Sequenz, Personen, Caption) → 2560d
11. **Write** — Qdrant upsert

`--skip-caption` überspringt nur die Bildbeschreibung; Metadaten, Gesichter,
CLIP und Textvektor laufen weiter. Das ist der schnelle Pfad für große Bestände.

### Query-Modell

```
"Jonas & Max, 2015, Griechenland"
  → person_ids CONTAINS [jonas-meyer, max-vogel]
  → taken_at in 2015
  → location_key = griechenland
  → optional text_vec (grounded) / clip_vec
```

### Fotos, Alben, Handyfotos und Doppelte

Seit 24.12.2026 (#99). Vorher ging PhotoVault mit „Wer ist das?“ auf, und eine
Ansicht aller Fotos gab es nicht. Am Handy steht die Leiste unten: Fotos, Suche,
Personen und hinter „Mehr“ der Rest.

- **Reiter Fotos:** der ganze Bestand nach Monaten, bitgleiche Dateien einmal.
  Oben die Alben, das mit dem neuesten Foto vorn. Kommt ein
  Datum nur aus der Dateizeit, zählt es dafür nicht: Solche Bilder stehen am Ende unter
  „Datum unbekannt“ (seit 25.12.2026, vorher im Monat des Kopierens), ebenso Tage, die es
  nicht gibt oder die in der Zukunft liegen (#113). Sammelordner (`Camera`,
  `WhatsApp Images`) und Sicherungen (`Backup`, `alt`, `Kopie`) zählen nicht als Album.
- **Herunterladen:** in der Großansicht das Original, im Album alles als ZIP, dazu
  eine Auswahl bis 200 Fotos. „Teilen“ erscheint nur, wo der Browser Dateien
  weitergeben darf, und das verlangt https.
- **Vom Handy hereinholen:** legt die Dateien unter `Vom Handy` in der ersten
  Quelle ab, deren Ordnername nach Handy klingt (`Handys`, `Smartphone`), sonst in der ersten
  Quelle. Ein anderer Ort geht mit `PHOTOVAULT_UPLOAD_DIR`; er muss unter einer
  Quelle liegen. Überschrieben wird nie: Gleicher Name mit anderem Inhalt bekommt
  „(2)“, und was schon im Archiv liegt, wird nicht noch einmal abgelegt. Danach startet
  „Jetzt einlesen“ denselben Lauf wie Schritt 1 unter Jobs. Android nimmt beim
  Auswählen im Browser oft den Aufnahmeort aus dem Bild; mit Ort kommt es übers Netzlaufwerk.
- **Doppelte Dateien suchen** (im Papierkorb): nur bitgleiche Dateien, die gerade
  wirklich beide daliegen. Es bleibt die mit Namen, Notizen oder eigenem Text, dann die im
  Album. Die übrigen wandern in den Papierkorb. Kopien, an denen etwas hängt, das der anderen
  fehlt, lässt der Sammelknopf liegen: Namen, Notizen, ein eigenes Album, ein anderes
  Datum, ein Live-Video, RAW oder eine Bearbeitungsdatei daneben. Beim Weglegen prüft der
  Server noch einmal, ob das Original da ist. (Bis 24.12.2026 zählten Datum und
  Begleitdateien nicht, und verglichen wurde der Hash vom ersten Einlesen.)
- **Papierkorb leeren** löscht Dateien endgültig, aber nie eine, die noch ein anderes,
  sichtbares Foto im Index zeigt, und keine, die seit dem Einlesen ersetzt wurde (die
  Kamera zählt wieder ab `IMG_0001`). Kommt nach deinem Ja noch etwas in den Papierkorb,
  etwa vom Handy, wird nichts gelöscht und neu gefragt. (Bis 02.01.2027 fehlte das alles.)

### Suche

Der Suchsatz findet Namen und Spitznamen benannter Personen, Album, Ort,
Beschreibung, Szene und Notizen; jedes Wort muss vorkommen. (Bis 24.12.2026 fehlten
die Namen: Wer nach einer Person suchte, bekam nur Fotos, deren Text sie erwähnte.)
Kommen mehrere Wörter nirgends zusammen vor, nennt die Seite, was jedes einzeln findet.

Unter „Genauer suchen“: Personen werden als Gesichts-Bubbles angeklickt, nicht getippt — das Bild zeigt
sofort, ob die richtige Person gemeint ist. Wer doch tippt, kommt mit dem Vornamen
aus: `Jonas` löst auf `jonas-meyer` auf, mehrdeutige Vornamen (zwei Roberts)
treffen alle Kandidaten, unbekannte Namen werden gemeldet statt stillschweigend
ignoriert.

Zwei Verknüpfungen sind umschaltbar:

| Schalter | Wirkung |
|---|---|
| `persons_match` | `all` = gemeinsam auf einem Foto · `any` = jede für sich |
| `match` | `all` = jedes Kriterium muss zutreffen · `any` = eines genügt |

Der Freitext ist **kein Filter, sondern eine Rangfolge** — er sortiert innerhalb
dessen, was die Kriterien übriglassen. `caption_min_score` schneidet schwache
Treffer ab.

**Geltungsbereiche** sind das, was *neben* den Kriterien gilt — sie schränken
jede Suche ein, auch die Rangfolge nach Freitext:

| Bereich | Wirkung | Umschaltbar |
|---|---|---|
| Papierkorb | vorgemerkte Fotos kommen nirgends mehr vor | nein, nur retten |
| `spaces` | erste Ordnerebene: `Handys` der Dump, `Fotos` die Bibliothek | Chips über dem Formular |

Beides sitzt bewusst eine Ebene über den Kriterien. Bei `match=any` würde ein
Bereich in der Kriterienliste zur *Alternative* („zeigt Person X **oder** liegt
in Fotos") und die Auswahl aufweichen, statt sie einzuschränken.

Ein Geltungsbereich, der stillschweigend einschränkt, ist eine Falle — deshalb
nennt der Ergebnissatz ihn mit: „Alle Fotos, nur im Bereich Fotos — 66 Treffer".
Die Wahl bleibt über Sitzungen erhalten; alle Bereiche angehakt ist dasselbe wie
keiner und wird dazu zurückgesetzt.

### Was einen Re-Ingest überlebt — auch bei Gesichtern

Nicht nur am Foto (`caption_de`, `annotations`, `person_ids`, `person_names` und
weitere, vollständig unter [Was einen Re-Ingest überlebt](#was-einen-re-ingest-überlebt)),
sondern auch an jedem Gesicht: `person_id` und `person_name`. Ohne das löscht
ein Routinelauf die gesamte Labeling-Arbeit — bei mehreren tausend von Hand
zugeordneten Gesichtern der teuerste denkbare Datenverlust.

Von Hand geschriebene Captions tragen zusätzlich `caption_locked`; ein
Vision-Lauf überspringt sie.

### Orte

Erkannt werden Länder, deutsche Städte und Regionen aus dem Album- und dessen
Elternnamen. Bewusst nur auf ganze Wörter — „Kastenlauf“ darf nicht als Ort
durchgehen, und „Essen 2010“ bleibt lieber ohne Ort, als in der Stadt Essen zu
landen.

Eigene Orte kommen in eine `places.json` im Projektverzeichnis (oder wohin
`PHOTOVAULT_PLACES` zeigt):

```json
{ "uhrmacherweg": "Alte Wohnung", "nase": "Nases Wohnung" }
```

### Album statt Kameraordner

`Abi 08/100MSDCF/foto.jpg` gehört zum Album **Abi 08**, nicht zu `100MSDCF`.
Der Parser steigt über Kamera- und Sammelordner (`DCIM`, `100MSDCF`, `Bilder`,
`Neuer Ordner`, …) bis zu zwei Ebenen nach oben; der übersprungene Ordner
bleibt als `subfolder` erhalten. Ohne das verlor jedes Foto in einem
Kameraverzeichnis seinen Albumkontext samt Jahreshinweis.

### Profile und Ohren aussortieren

Der Detektor meldet auch Ohren und Hinterköpfe als Gesichter — im Archiv rund
**22 %**. Sie liefern ein Embedding, taugen aber nicht zur Wiedererkennung und
verstopfen die Labeling-Queue.

`frontality` (0–1) trennt sie: Frontal stehen die Augen weit auseinander und die
Nase mittig dazwischen, im Profil kollabiert beides. Der Wert entsteht aus den
fünf Landmarks beim Ingest. Cluster werden danach sortiert, und der Tab
**Unbekannte** kann per „schlechteste zuerst“ ganze Blöcke davon wegräumen —
`POST /api/persons/ignore` nimmt sie dauerhaft aus der Queue.

### Person-Labeling (Google-Fotos-Stil)

UI: `http://127.0.0.1:8000/?tab=label`, Reiter **Wer ist das?** (am Handy unter „Mehr“)

1. Ingest schreibt jedes Gesicht in Collection `faces` (Box + 512d)
2. Unbekannte Gesichter werden geclustert (cosine ≥ 0.4)
3. UI zeigt Crop + ähnliche Treffer; Chips für **bekannte Personen** (Face-Match) oder **neuen Namen**
4. Eine Zuordnung gilt für den ganzen Cluster; `person_ids` am Foto, nie still
5. Überspringen markiert `_skipped`

**Ohne Maus** (seit 06.11.2026, #60; „Tasten: ?“ unter der Karte zeigt die Belegung):
`J`/`Enter` nimmt den ersten Vorschlag an (bei „Noch mehr …?“ das Ja),
`1`–`9` den Vorschlag Nummer n, `N` heißt „anderer Name“ und setzt den
Cursor ins Namensfeld, `S` überspringt, `→`/`←` blättert ohne Entscheidung,
`Esc` führt aus dem Namensfeld heraus. Beim Tippen greift keine Taste
(`isTyping`), ebenso wenig bei offenem Dialog oder offener Großansicht. Das
Namensfeld bekommt den Fokus nur noch, wenn die Karte keinen Vorschlag hat.
Die Belegung steht in `web/static/faces/keys.js`.

### Atlas — die Karte des Archivs

UI: Tab **Atlas**. Alle Fotos auf einer Fläche, Nähe heißt „sieht sich
ähnlich": die Bildvektoren (SigLIP 2, sonst CLIP) werden per UMAP auf zwei Dimensionen gebracht.
Für 17 370 Fotos dauert das 23 Sekunden.

```bash
pip install -e '.[atlas]'   # im Projektordner; umap-learn + scikit-learn, nur hierfür
python -m tools.atlas_build
```

Oder ohne Terminal: **Jobs → Karte neu rechnen**. Der Lauf meldet sich mit
Phase und Anteil in derselben Liste (`laden` 0 % → `umap` 10 % → … → `themen`
54 % → `titel` 87 % → fertig), denn UMAP läuft zweimal und braucht zwei Drittel der Zeit — ein Balken,
der sich gleichmäßig füllt, wäre eine Lüge. Fehlt `umap-learn`, ist der Knopf
gesperrt und nennt den Grund, statt zu starten und still zu sterben.

Das Ergebnis ist eine statische Datei unter `web/static/atlas/atlas.json`
(3,2 MB, gemessen 06.11.2026 am Bau vom 15.09.2026 mit beiden Anordnungen
und Ankern; hier stand vorher 1,3 MB). Sie wird über den vorhandenen StaticFiles-Mount ausgeliefert — die
Karte neu zu rechnen braucht **keinen API-Neustart**.

**Die Ordneransicht wäre an diesem Archiv sinnlos.** 76 % der Fotos liegen in
drei von 68 Ordnern (`WhatsApp Images` 9 617, `HandyPics` 2 844, `Sent`
1 732). Eine Kartenansicht auch: `location` steht bei 24 von 17 429 Fotos.
Was trägt, ist die Ordnung, die aus den Vektoren selbst folgt.

Zwei Linsen auf denselben Punkten, mit weichem Übergang dazwischen:

| Linse | waagerecht | senkrecht |
|---|---|---|
| **Bedeutung** | UMAP | UMAP |
| **Zeit × Bedeutung** | Jahre, dichte-normalisiert | dieselbe Bedeutungsachse |

Die Zeitachse ist bewusst nicht linear. 67 % der Fotos stammen aus den letzten
vier Jahren — linear bekämen zwanzig Jahre Familiengeschichte ein Drittel der
Breite und die WhatsApp-Jahre zwei Drittel. Jedes Jahr bekommt deshalb Platz
nach `Anzahl^0.4`.

**Beschriftung aus Captions, nicht aus Tags.** An denselben Clustern gemessen:

| Captions im Cluster | aus Captions | aus `scene_tags` |
|---|---|---|
| 97 % | `abistreich, juni, schülern` | `gruppenfoto, party, gruppe` |
| 33 % | `brandenburger, fernsehturm, berlin` | `dokument, urlaub, party` |
| 3 % | `apple, store, ipad, pencil` | `kinder, geburtstag, urlaub` |

Die Tags sind nicht nur grob, sie liegen stellenweise daneben. Gewählt wird
per gewichteter PMI: häufig *in diesem* Kontinent und zugleich selten
anderswo. Prompt-Floskeln fallen doppelt heraus — über eine Wortliste und
über eine Obergrenze für die Dokumentfrequenz (`aufgenommen` steht in 24 %
aller Captions). Ein Kontinent ohne Captions bekommt keinen erfundenen Namen,
sondern seine Tags und einen sichtbaren Vorbehalt.

**Titel vom Sprachmodell, Rangwörter als Untertitel.** Vier Rangwörter sind
die Ausgabe eines Rankings, kein Name — `nahaufnahme · gerät · kabel ·
dunklen` beschriftet niemand so eine Schublade. Der Bau zeigt dem Modell
hinter den Captions je Kontinent die Rangwörter und acht Beschreibungen und
lässt es titeln: „Freizeit im Freien", „Klettern in der Halle". Wo ein Haufen
kein Thema hat, sagt es das („Diverse Nahaufnahmen") — ehrlicher als
Rangwörter, die eines vortäuschen. Ohne erreichbares Modell bleiben die
Rangwörter; nach drei Ausfällen in Folge wird nicht weiter gefragt — nicht
nach dem ersten: der erste Aufruf nach der UMAP-Phase lief einmal in einen
Kaltstart, und 76 Kontinente blieben ohne Titel, während die nächsten 70
alle durchkamen. `python -m tools.atlas_build --retitle` rechnet nur die
Titel neu, auf der Karte, die schon da ist — die Titel sind der Teil, den
man am ehesten wiederholt, und sie sollen keine 40 Minuten UMAP kosten.
`PHOTOVAULT_TITLE_MODEL` wählt einen anderen Pool-Alias, wenn das
Caption-Modell dafür zu schwer ist (gemessen 2026-09-12: 27B mit 262k
Kontext, rund eine Minute je Titel bei voller GPU; über den Pool-Alias
`local` am 15.09.2026: 7–11 s).

**Kontinente sind die Inseln, die man sieht.** Bis zum 15.09.2026 kamen sie
aus k-means im 768-dimensionalen Raum, in genau k Stücke. Der Betrachter sieht
aber die 2D-Karte — und dort Inseln, die k-means nicht kannte: gemessen deckten
sich Insel und Kontinent im Median nur zu 56 % (Themen) bzw. 70 % (visuell),
ein Drittel der Inseln lag mehrheitlich unter einem fremden Schild. Seitdem
findet HDBSCAN die Inseln auf den Kartenkoordinaten selbst: variabel viele
(76 bzw. 70 an diesem Bestand), variabel groß, und was zwischen ihnen liegt —
rund 32 % der Fotos auf dünnen Brücken — ist **Streuung**: grau, ohne Schild,
nicht in der Sprungliste. Ein Name dafür wäre eine Behauptung über Fotos, die
nichts verbindet. `--clusters N` rechnet zum Vergleich weiter mit k-means.

**Personennamen stehen nie im Kontinentnamen — Personen sind Anker.** Eine
Schublade hieß nach einer Person, die auf 82 ihrer 259 Fotos bestätigt war;
die anderen zwei Drittel, darunter ein Familienfoto ohne sie, lagen unter
ihrem Namen. Das Ranking behandelte den Namen wie „garten": 32 % der
Beschreibungen, selten im Bestand, hohe PMI. Für ein Thema stimmt das, für
eine Person nicht — sie ist auf einem Foto oder nicht. Eine Schwelle (60 %,
gemessen zwischen 46 und 71 % liegt nichts) schnitte nur das Symptom:
Cluster-Zugehörigkeit ist Nähe, und Nähe kann nie garantieren, dass jemand auf
allen Fotos ist. Deshalb zwei Mechanismen für zwei Sorten Wahrheit: der Titel
beschreibt die Situation („Gartenfeste in Tracht"), und jede Insel trägt
**Anker** aus Tatsachen — Jahre, bestätigte Personen (Gesichter, nicht
Caption-Text), benannte Serien —, jeder am Schwerpunkt genau der Fotos, die
ihn tragen. Sie erscheinen beim Hineinzoomen: von weitem „Tracht", näher
„2016 · 2018 · 2022 · Mira", nah die Bilder. Ein Anker kann nicht auf ein
Foto zeigen, auf dem die Person fehlt; ein Klick darauf wählt genau seine
Fotos. Was bleibt an Schwellen, ist Kartendichte, keine Wahrheit: ab 15 Fotos
ein Anker, höchstens acht Personen je Insel. Die Regel „nie nach einer
Person" steht im Prompt *und* im Code: das Modell hat sie beim ersten Lauf
acht Mal ignoriert, genau dort, wo jemand auf über 90 % der Fotos war. Ein
Vorschlag mit Namensteil wird einmal mit dem Verstoß im Wortlaut zurückgegeben;
kommt wieder einer, fallen die Namensteile weg — und bleibt kein tragendes
Wort, ist es kein Titel.

**Was die Karte nicht weiß: wer zu sehen ist.** CLIP kodiert, wie ein Bild
*aussieht* — nicht, wer darauf ist. Ein Ganzkörper-Spiegelselfie landet neben
anderen Ganzkörper-Spiegelselfies, gleich wer davorsteht: die zwölf nächsten
Nachbarn eines solchen Fotos stammten im Test aus 2016 bis 2025 und zeigten
vier verschiedene Menschen. Identität steckt im 512d-Gesichtsvektor, und der
geht bewusst **nicht** ins Layout ein — sonst zerfielen die inhaltlichen
Kontinente (Strand, Dokumente, Skiurlaub) in Personenhaufen. Wer wissen will,
wo eine Person liegt, wählt sie in der Leiste: ihre Fotos leuchten auf, der
Rest tritt zurück. Beim Überfahren nennt die Karte ohnehin, wer bestätigt ist.

**Zwei Anordnungen, nicht eine gemischte.** Neben „Bedeutung" (Nähe heißt:
sieht ähnlich aus) gibt es „Themen": dieselben Fotos, angeordnet und
geclustert nach dem Textvektor ihrer Beschreibung — Nähe heißt: wird ähnlich
beschrieben. Die visuellen Kontinente sind Bildstile (Nahaufnahmen, dunkle
Innenräume, Himmel); die Themen sind Schubladen (`silvester · nacht · funken`,
`tisch · teller · essen · restaurant`, `pferd · frisst · wiese`). Zur
k-means-Zeit waren es 60 Schubladen statt 40, weil Themen feiner sind als
Stile; seit den Inseln (15.09.2026) ergibt sich die Zahl aus der Karte, siehe
oben. Fotos ohne Beschreibung stehen
dort, wo ihre zehn nächsten *visuellen* Nachbarn mit Beschreibung liegen —
ihr Textvektor bestünde nur aus Metadaten, und ein Probebau ergab daraus
sieben Haufen, die wörtlich nach dem Ordner hießen.

Warum nicht beides in eine Distanz mischen: die 20 nächsten Nachbarn eines
Fotos überlappen sich zwischen den beiden Räumen im Median zu 0,14 (gemessen
2026-09-11 an 400 Fotos). Eine Mischung schärft die visuelle Karte nicht, sie
ersetzt sie — und welche „richtig" ist, misst keine Metrik, die nicht auf
einen der Räume voreingenommen wäre. Zwei Ansichten zeigen die Wahl, statt sie
in Gewichten zu verstecken.

Ein älterer Satz an dieser Stelle behauptete, die Textkarte zeige „eher Alben
als Themen" (Album-Fotos bei Cosinus 0,95–0,997). Das galt, als der Textvektor
fast nur Metadaten enthielt; mit 99,6 % Captions clustert er nach Themen.
`--space text` legt weiterhin die *ganze* Karte auf den Textraum, wer das
will; „Mehr davon" nimmt `using=text`.

**Farbe trägt die Frage.** Umschaltbar auf Kontinent, Herkunft, Jahr — oder
**Zustand**: wie weit ein Foto schon eingeordnet ist (Person, Beschreibung,
EXIF-Datum, benannte Serie). Warm heißt „hier liegt noch Arbeit".

**Nahduplikate werden gestapelt, nicht gelöscht.** Bei Cosinus ≥ 0.95 fallen
4 406 Fotos in 1 750 Stapel — BURST-Serien, Feuerwerk-Salven, und 2 060
Fotos, die es doppelt gibt, weil das eigene Bild per WhatsApp zurückkam. Der
Schalter *Stapel falten* zeigt 14 714 statt 17 370. Obenauf liegt das Bild mit
dem meisten Kontext: bestätigte Person vor Beschreibung vor eigener Aufnahme.
Die Zahlen stammen von der CLIP-Karte des ersten Ingests. Seit die Karte auf
SigLIP 2 rechnet (25.11.2026), gilt dort die Schwelle 0,96
(`tools/atlas_build.py:DUP_THRESHOLDS`), an 19 564 Punkten 5 386 Fotos in
2 096 Stapeln ([docs/performance.md](docs/performance.md), § Stapel-Schwelle);
bis 11.12.2026 stand hier nur 0,95.

**Zwei Ebenen: Fotos oder Gelegenheiten.** 17 370 Einzelbilder sind nicht
stöberbar. Der Umschalter *Serien* zeigt stattdessen eine Kachel je Ereignis —
dieselben Serien wie im Tab *Serien*, über alle Kanäle: 5 239 insgesamt, ab
drei Fotos noch 1 755 über 12 839 Bilder. Größe ∝ √Fotozahl, sonst verdeckt
„Silvester 2012" mit 163 Bildern alles andere.

Jede Serie trägt zusätzlich, **wie weit ihre Fotos im Bedeutungsraum
auseinanderliegen**. Das trennt echte Gelegenheiten von Zeitfenster-Artefakten:

| Serie | Streuung |
|---|---|
| `Abiball` (98 Fotos) | 0,021 |
| `Silvester 2012/13` (163) | 0,141 |
| `Abistreich` (139) | 0,172 — knapp unter der Grenze |
| `WhatsApp Images`, ein Tag im Oktober 2022 (16) | 0,270 |
| `Sent`, ein Tag im November 2022 (24) | 0,325 |

Über 0,18 bekommt die Kachel einen orangen Rahmen und den Satz „hält
inhaltlich nicht zusammen — eher ein Tag als eine Gelegenheit". Bei `whatsapp`
ist die Empfangszeit nicht die Aufnahmezeit, und über einen wachen Tag entsteht
nie eine Drei-Stunden-Lücke (siehe [docs/curation.md](docs/curation.md)) — die
Streuung macht genau das sichtbar.

**„Mehr davon" — die Auswahl wird zur Abfrage.** Das ist die Abfragesprache
eines Vektorraums, und ohne sie ist eine Karte nur ein Poster: man sieht etwas,
kann ihm aber nicht folgen. Strg+Klick auf ein Foto oder der Knopf in der
Auswahl holt die Nachbarn über `POST /api/photos/similar`, die Kamera fährt
hin, und von dort geht es weiter. `← zurück` nimmt den Schritt zurück, damit
man sich traut.

Gefragt wird über die **Punkt-IDs**, nicht über Vektoren — Qdrant holt sie
selbst. Damit kommt weder Ollama noch die GPU ins Spiel: 200 Treffer in 29 ms,
und ein laufender Caption-Lauf merkt nichts davon. Mehrere Beispiele werden zum
Schwerpunkt gemittelt, ein einzelnes ist eine normale Nachbarschaftsabfrage.
Über 64 Beispiele wird gleichmäßig ausgedünnt, nicht vorn abgeschnitten.

**Der Einstieg schlägt Arbeit vor.** Eine Karte, die beim Öffnen nichts sagt,
ist ein Poster. Stattdessen: „3 182 Fotos noch unberührt" plus die fünf
Kontinente mit den meisten offenen Fotos — Klick fliegt hin *und* markiert sie.
Darunter der Weg zur nächsten Arbeit, wenn sie woanders liegt: „3 172 Fotos
zeigen Gesichter ohne Namen".

Sortiert wird nach **Anzahl**, nicht nach Anteil. Ein Anteilsschwellwert lieferte
nach dem Caption-Lauf keinen einzigen Vorschlag mehr — die Karte nannte eine Zahl
und ließ einen stehen.

**Auf der Karte wird gearbeitet.** Ein Lasso (oder Shift+Ziehen) markiert
alles im Umkreis; Alt zieht ab. Die Auswahl bekommt eine Notiz
(`/api/photos/annotate`, danach exakt filterbar) oder eine Beschreibung
(`/api/photos/caption/bulk`), oder läuft als Diaschau. Das Neuberechnen der
Textvektoren ist abschaltbar — es belegt sonst die GPU, die gerade
Beschreibungen erzeugt.

## Ohne Docker entwickeln

Wer am Code arbeitet, will die Pipeline direkt starten. Qdrant und LiteLLM
laufen dann als eigene Dienste (oder aus dem Compose-Verbund oben). Welches
Programm hinter LiteLLM die Modelle rechnet, ist PhotoVault egal: auf crackdesk
ist es seit 23.12.2026 llama-server mit denselben Gewichten (gemessen am selben
Tag: Port 11434 antwortet dort nicht mehr). Vorher stand hier „LiteLLM (mit
Ollama dahinter)“. Die Suchvektoren bleiben gültig (gleiche
Gewichte; ai-stack maß am 22.12.2026 an 200 Punkten einer anderen Collection
Kosinus 0,9997 im Median).

Eigene venv (`~/.venvs/photovault`), **nicht** die globale: PhotoVault braucht
`onnxruntime-gpu`, das `onnxruntime` ersetzt und andere Projekte still auf die GPU
zwingen würde.

```bash
python3 -m venv ~/.venvs/photovault
~/.venvs/photovault/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cu130
~/.venvs/photovault/bin/pip install -e ".[dev,atlas]"
~/.venvs/photovault/bin/pip uninstall -y onnxruntime
~/.venvs/photovault/bin/pip install onnxruntime-gpu
```

Das braucht einen NVIDIA-Treiber ab 580, wie das `cuda`-Image. torch und `onnxruntime-gpu`
müssen dieselbe CUDA-Generation haben: Bei älterem Treiber `cu128` und
`onnxruntime-gpu==1.22.*`. Das CPU-Paket `onnxruntime` kommt mit insightface und belegt
denselben Ordner, deshalb wird es vorher entfernt; `pip check` meldet es danach als fehlend,
das ist in Ordnung. (Bis 29.12.2026 stand hier `cu128` mit `onnxruntime-gpu` ohne Fassung.
Das zieht eine Fassung für CUDA 13, und `pip install -e` brach ganz ab, #122.)

`insightface` steht in `pyproject.toml` auf der Spanne **`>=1.0.1,<2.2`**: die
Gesichtsvektoren im Index sind mit 1.0.1 gerechnet, und 2.0 wie 2.1 liefern
mit `buffalo_l` bitgleiche Kästen und Vektoren (500 Fotos, gemessen
29.10.2026, #30). Eine neuere Version kann einen anderen Einbettungsraum
liefern; vor dem Anheben der Obergrenze den Vergleich wiederholen.

Prüfen, dass die Gesichtserkennung wirklich auf der GPU landet — ohne
`CUDAExecutionProvider` läuft insightface auf der CPU und kostet ~150 ms statt ~30 ms pro Foto
(hier stand bis 06.11.2026 noch ~860 ms, der Wert von vor `allowed_modules`, siehe
[Voraussetzungen](#voraussetzungen)):

```bash
~/.venvs/photovault/bin/python - <<'EOF'
import os
from insightface.data import get_image
from ingest.face_embedder import FaceEmbedder

f = FaceEmbedder(os.path.expanduser("~/.cache/photovault-models"))
print(f.process("Testbild", bgr=get_image("t1"))["count"], "Gesichter")
print(f._app.models["detection"].session.get_providers())
EOF
```

Richtig ist „6 Gesichter“ und eine Liste, die mit `CUDAExecutionProvider` beginnt (gemessen
29.12.2026: torch 2.14.1+cu130, `onnxruntime-gpu` 1.32.0, 27 ms je Bild). Beim ersten Mal lädt das die
Modelle. `onnxruntime.get_available_providers()` genügt nicht: Das nennt CUDA auch dann, wenn die
Bibliotheken nicht passen und die CPU rechnet.

### Tests

```bash
~/.venvs/photovault/bin/python -m pytest -q
```

Ein Einstieg für alles: `pytest` nimmt auch die JavaScript-Tests des Atlas
mit (`tests/js/*.test.mjs`, Nodes eingebauter Testläufer, keine
Abhängigkeit) — über `node` im PATH oder, unter WSL, das Windows-Node per
Interop. Fehlt beides, wird sichtbar übersprungen. Von Hand:
`node --test tests/js/model.test.mjs`.

Die Regel für neue Tests: **ein Warum, oder ein Pfad, der sonst still
bricht.** Wer beides nicht nennen kann, schreibt ihn nicht. Gemessen am
12.09.2026: 1.020 Tests, davon 164 mit einem einzigen `assert` gegen ein
Literal — dünn ist nicht gleich sinnlos (ein 400 auf eine leere Liste ist ein
Vertrag), aber „der Code sagt dasselbe" reicht nicht. Die Suite läuft in
73 s (1.611 Tests, WSL, Repo auf `D:`, gemessen 26.12.2026; am 10.12. waren es 32–37 s);
nicht die Zahl kostet, sondern Tests, die einen Umbau blockieren,
ohne ein Verhalten zu schützen.

**Tests gegen einen echten Qdrant-Server** (seit 26.12.2026, #117): Sonst rechnen sie
mit dem Speicher-Modus des Clients, und der merkt nicht, wenn ein Server anders antwortet.
Vor jeder neuen Client- oder Server-Fassung gegen beide Enden der Spanne laufen lassen. Der
Server muss leer sein, alles darin wird gelöscht; einen gefüllten rührt der Lauf nicht an.

```bash
docker run -d --rm --name pv-test -p 127.0.0.1:16333:6333 qdrant/qdrant:v1.21.0
PHOTOVAULT_TEST_QDRANT=http://127.0.0.1:16333 ~/.venvs/photovault/bin/python -m pytest -q
docker stop pv-test
```

### Starten, ohne etwas zu beantworten

`start-local.sh` ist der Starter für diesen Modus: er prüft, statt zu fragen,
und tut nichts doppelt.

```bash
./start-local.sh            # starten (oder melden, dass es schon läuft)
./start-local.sh status     # nur nachsehen
./start-local.sh restart    # beenden und neu starten
./start-local.sh logs 60    # die letzten Zeilen
./start-local.sh tool reembed_all --dry-run   # ein Werkzeug aus tools/ in der Umgebung des Servers
```

Braucht ein Werkzeug Sprachmodell oder Suchvektoren, dann über `tool`: Von Hand
gestartet kennt es weder den LiteLLM-Zugang noch die Adressen aus
`~/.config/photovault/runtime`. Pfade gelten ab dem Projektordner.

Von Windows aus reicht **`start.bat`** (erkennt die venv) oder direkt
**`start-local.bat`**. Beenden: `stop.bat` bzw. `./start-local.sh stop`.

Geprüft wird der Reihe nach: venv, der Foto-Mount, optional der Windows-SMB-
Share, Qdrant, LiteLLM. Fehlt der Mount (`nofail` in `/etc/fstab`, nach einem
WSL-Neustart ohne NAS also weg), holt das Skript ihn mit `sudo -n mount` nach
— ohne Passwortabfrage, sofern `/etc/sudoers.d/` das erlaubt. Fehlt Qdrant,
versucht es `docker start qdrant` — der Container gehört zum ai-stack, nicht
zu PhotoVault. Fehlt LiteLLM, läuft alles außer Bildbeschreibungen
weiter, die Suche vergleicht dann nur die Wörter (bis 26.12.2026 stand hier, die
Freitextsuche falle aus; seit 25.12.2026 stimmt das nicht mehr).

Lokale Pfade (Foto-Mount, UNC des Shares) gehören nach
`~/.config/photovault/runtime`, Vorlage `runtime.example` — nicht ins
Repository. Abweichende Werte sonst über Umgebungsvariablen: `PHOTO_DIR`,
`API_PORT`, `QDRANT_URL`, `LITELLM_URL`, `VENV`.

Von Hand geht es weiterhin:

```bash
# API
python -m api.server --port 8000

# Ingest ohne Vision (schnell, Metadaten+Face+CLIP)
python -m ingest.pipeline --source /mnt/photo/Fotos --skip-caption

# Ingest mit Qwen-3.8-Captions (think aus, num_ctx 8192)
python -m ingest.pipeline --source /mnt/photo/Fotos
```

Nützliche Flags: `--limit N`, `--include TEXT` (nur passende Pfade), `--no-resume`
(auch bereits Indiziertes neu verarbeiten), `--progress-every N`. Jeder Lauf gibt am
Ende eine Zeitverteilung pro Pipeline-Stufe aus.

Läuft die Pipeline in WSL, muss der Share dort gemountet sein, am besten
nativ per `cifs` statt über den Windows-Durchreicher `drvfs`: `cifs` wartet mit
der Option `hard` bei einem kurzen NAS-Aussetzer, `drvfs` scheitert
([docs/performance.md](docs/performance.md)).
Scheitert das Lesen, versucht der Lauf es bei Fotos und Videos bis zu viermal; danach
steht die Datei als Fehler im Job und kommt beim nächsten Lauf wieder dran. (Bis
27.12.2026 galten Videos dann sofort als unlesbar und blieben ohne Bildvektor.)

```bash
# /etc/fstab -- die Zugangsdaten nicht hier, fstab ist fuer alle lesbar
//192.0.2.10/photo /mnt/photo cifs credentials=/etc/smbcred-photo,vers=3.1.1,hard,uid=1000,gid=1000,iocharset=utf8,noatime,nofail 0 0
# /etc/smbcred-photo (root, 0600): je eine Zeile username=... und password=...
sudo mkdir -p /mnt/photo && sudo mount /mnt/photo
```

Für den Mount ein **eigenes SMB-Konto** nehmen, das nur den Foto-Share
erreicht, und kein Konto, das auch Fernseher, Handys oder Gäste kennen. Es
braucht Lesen, Anlegen und Löschen (der Papierkorb löscht Originale auf dem
Share), aber keine Admin-Rechte auf der NAS.

Env: `LITELLM_URL` (Vorgabe `http://127.0.0.1:4000`), `LITELLM_MASTER_KEY` (sonst aus
`D:/ai/ai-stack/.env`), `QDRANT_URL`, `PHOTOVAULT_CAPTION_MODEL`, `PHOTOVAULT_EMBED_MODEL`.
`PHOTOVAULT_LLM=ollama` mit `OLLAMA_URL` für Ollama direkt (photovault#26); `--ollama-url`
gibt es seit photovault#19 nicht mehr.

**Einstellungen zur Laufzeit.** Was der Setup-Wizard festlegt — Modus
(`ollama`, `openai`-kompatibler Anbieter, `off`), Adresse, Schlüssel,
Modellnamen, gemessene Embedding-Dimension — steht in `data/settings.json`
(`PHOTOVAULT_SETTINGS`), nicht im Repo. Vorrang ist **Umgebung > Datei >
Vorgabe**: eine gesetzte Variable gewinnt immer, eine Installation mit `.env`
oder `start-local` merkt von der Datei nichts. `PHOTOVAULT_LLM` in der Umgebung
schlägt also den Modus aus dem Wizard; ohne beides gilt LiteLLM. Mit Ollama
spricht PhotoVault Ollama-Tags, mit `LITELLM_URL` die Pool-Aliasse
`local`/`embedder`. Der Schlüssel wird nie zurückgegeben und nie protokolliert.

### Was einen Re-Ingest überlebt

`upsert` ersetzt das komplette Payload. Alles, was nicht aus der Datei
rekonstruierbar ist, wird deshalb vorher gelesen und zurückgeschrieben:
`caption_de`, `caption_source`, `caption_locked`, `caption_stale`,
`caption_file_due`, `annotations`, `person_ids`,
`person_names`, `event_name`, `event_excluded` und `trashed_at`
(`IngestPipeline.PRESERVE_FIELDS` in `ingest/pipeline.py`). Ohne das löscht ein
`--skip-caption`-Lauf jede Caption und jede bestätigte Person, und ein Lauf mit
`--no-resume` holte weggeworfene Fotos zurück. *(Nachgemessen 06.11.2026, #61:
hier standen nur die ersten vier Felder.)* Dazu kommt seit 23.12.2026 ein von
Hand gesetztes Datum (`date_source=accepted`), das bei PNG, HEIC und Video nur im
Index steht. Lassen sich diese Felder nicht lesen, bricht der Lauf ab, statt sie zu
überschreiben.

### Beschreibungen folgen den Namen

Wird ein Gesicht gelöst oder umgehängt, nennt der Satz des Modells womöglich
noch den alten Namen. Das Foto trägt ihn dann in `caption_stale`
(`ingest/caption_names.py`): Die Großansicht sagt es an, die Suche findet das
Foto nicht mehr unter dem alten Namen, und „Bildbeschreibungen erzeugen“
beschreibt es neu, samt Datei. Einfach austauschen ginge schief: Aus „A hält ein
Baby“ würde „B hält ein Baby“, auch wenn B das Baby ist. Heißt dagegen dieselbe
Person nur anders, wird der Name im Satz ersetzt; die Datei zieht der nächste
Lauf nach (`caption_file_due`). Von Hand geschriebene Sätze ändert nichts davon,
sie werden nur markiert. Was vor dem 24.12.2026 veraltet ist, zählt
`python -m tools.caption_names`; `--apply` markiert es.

### Werkzeuge

```bash
python -m tools.quality_report --prefix /mnt/photo   # Datum, Gesichter, Tags, Vollständigkeit
python -m tools.acceptance --prefix /mnt/photo       # Szenarien aus docs/spec.md + Latenz
python -m tools.atlas_build                          # Karte fuer den Tab "Atlas"
python -m tools.reembed_all --dry-run                # Text-Vektoren neu bauen
python -m tools.backfill_spaces --check              # Bereiche + Payload-Indizes pruefen
python -m tools.backfill_file_hash                   # Trockenlauf: Datei-Hash nach frueherem EXIF-Schreiben (#84)
python -m tools.thumbs                               # Vorschaubild-Cache: wo, wie gross, wieviel Muell
python -m tools.thumbs --prune                        # verwaiste Kacheln loeschen
python -m tools.thumbs --warm                         # fehlende erzeugen
python -m tools.video_kacheln messen --limit 100      # Video-Gesichter: zeigte die Kachel das falsche Bild? (#90)
python -m tools.faces_reorient --dry-run --limit 50   # gedrehte Fotos neu erkennen (#37), GPU
python -m tools.caption_names                         # Beschreibungen mit Namen, die auf keinem Gesicht stehen
python -m tools.persons_check                         # Person auf dem Foto ohne passendes Gesicht? (#57)
python -m tools.clip_vergleich --video-labels L.json   # CLIP L/14 gegen SigLIP 2 messen (#59), GPU
python -m tools.reembed_image --dry-run               # SigLIP 2 fuer alle Fotos/Videos (#66), GPU
python -m tools.caption_etappen --dry-run             # offene Videos beschreiben, in Etappen hinter dem GPU-Tor (#65)
```

`caption_etappen` nennt dem GPU-Tor 17 GB Speicherbedarf (geschätzt nach der Modelldatei, #97), sonst verlangte
es 45 GB freien Commit; mit der Angabe sind es 27.

**Bildmodell (#66).** Szenen-Tags und Bildvektor rechnet `ingest/scene_tagger.py`
mit `clip` (ViT-L/14, 768 d) oder `siglip2` (ViT-SO400M-14-SigLIP2, 1152 d).
Das Einlesen schreibt den Raum, der gelesen wird: `PHOTOVAULT_IMAGE_MODEL` vor
dem aktiven Raum, ein leerer Index nimmt mit NVIDIA-Karte `siglip2`, sonst
`clip` (seit 25.11.2026; vorher war `clip` die feste Vorgabe). Der SigLIP-Vektor
liegt nicht in `photos`, sondern in der Beistell-Collection `photos_siglip2`
mit denselben Punkt-IDs: Qdrant kann einer bestehenden Collection keinen
Vektor hinzufügen, und `photos` umzukopieren hieße, alle Namen und Notizen
anzufassen. Der CLIP-Vektor bleibt, wo er ist. „Mehr davon“ und der Atlas
lesen SigLIP 2, sobald `photos_siglip2` mindestens 98 % der Punkte mit
CLIP-Vektor abdeckt (`ingest/image_space.py`), sonst CLIP.
`tools.reembed_image` füllt den neuen Raum fortsetzbar in Etappen
(`--minutes`) und fragt das GPU-Tor nicht selbst; `--tags` übernimmt danach
die SigLIP-Tags für Punkte ohne Beschreibung, sichert die alten nach
`scene_tags_clip` und baut deren Textvektoren neu, denn die Tags stehen im
Dokument (`--ohne-text` lässt das weg). `--mit-tags` macht beides in einem Zug;
das startet auch die Jobs-Seite. Zurück auf CLIP: `PHOTOVAULT_IMAGE_MODEL=clip`.
Papierkorb und gelöschte Dateien gelten im neuen Raum wie im alten
(`tests/test_image_space_zugriff.py`).

`tools.clip_vergleich` misst nur lesend, ob ein anderes Bildmodell Szenen-Tags
und deutsche Bildsuche besser macht. Referenz sind die Beschreibungen des
Vision-Modells, nicht die alten CLIP-Tags. Braucht `transformers` in der venv
(Tokenizer von SigLIP 2, seit 25.11.2026 eine normale Abhängigkeit) und rund 4,5 GB Gewichte
im Modell-Cache. Ergebnis und Lesart: [docs/performance.md](docs/performance.md#bildmodell-clip-l14-gegen-siglip-2).

`tools.faces_reorient` erkennt Fotos mit EXIF-Ausrichtung != 1 neu. Ob die
gespeicherten Kästen roh (vor #38) oder schon aufrecht liegen, misst es je
Foto: Beide Lesarten werden gegen die neue Erkennung gepaart, die mit mehr
Paaren gilt. Gemessen am 30.10.2026 lagen alle schon aufrecht: 761 von 945
Fotos werden nur gestempelt, 184 bekommen neu gefundene Gesichter (rund 300),
und von 487 Namen geht keiner verloren. Namen wandern per
Kasten-Überlappung (IoU ≥ 0,3); ein Foto, auf dem ein benanntes Gesicht keinen
Partner fände, wird nur gelistet (schreiben erst mit `--allow-lost-names`).
Trockenlauf ist Standard, `--apply` schreibt; `--limit` zählt dabei nur echte
Schreibvorgänge, nicht die Stempel. Es rechnet auf der Grafikkarte: vorher das
GPU-Tor fragen. Als Sicherung vorher Qdrant-Snapshots von `faces` und
`photos` ziehen und herauskopieren, sie liegen nicht im Volume (#37).

`tools.persons_check` misst nur lesend die Regel, dass jede Person in
`person_ids` auf dem Foto ein Gesicht mit derselben `person_id` hat
(Video-Bilder zählen mit, Pseudo-IDs nicht), und endet mit Exit 1, wenn ein
Foto sie verletzt. Ausgegeben werden Punkt-IDs, keine Namen. Am 03.11.2026
waren es 12 Fotos (#57); am 07.11.2026 auf Entscheid des Menschen je ein
Gesicht mit der genannten Person benannt (`/api/persons/faces/move`-Logik),
seitdem 0 (gemessen 07.11.2026 per `python -m tools.persons_check`). Nach dem Verlauf von #37 entstanden sie, als am 27.10. die alten
Gesichtseinträge gedrehter Fotos gelöscht und mit `ingest.face_pass --kind
photo --paths-file` neu erkannt wurden: dieser Lauf schreibt Gesichter ohne
Namen und lässt `person_ids` stehen. Seitdem überspringt `--kind photo`
Fotos mit bestätigter Person (Namen per Überlappung mitnehmen kann
`tools.faces_reorient`) und stempelt `face_source: photo-rescan` statt
`video-frames`.

`tools.video_kacheln` misst nur lesend, welche alten Kacheln von Video-Gesichtern
das Poster statt des richtigen Frames zeigten (bis 23.12.2026, #90) und bei
welchen davon ein vergebener Name nicht zu den übrigen Gesichtern der Person
passt. Es rechnet auf dem Prozessor und **muss vor `tools.thumbs --prune`
laufen**, denn danach sind die alten Kacheln weg. Bericht und eine Seite mit den
Verdachtsfällen (Bilder und Namen) liegen danach unter `data/`. `reparieren` ist
ohne `--apply` ein Trockenlauf; mit `--apply` legt es die richtige Kachel an und
entfernt erst dann die falsche. Namen löst es nur für Nummern, die der Mensch auf
der Seite als falsch erkannt hat (`--namen-loesen 3,7`), und sichert sie vorher.

### Der Vorschaubild-Cache

Er ist der Grund, warum der Atlas schnell ist: nach dem ersten Ansehen werden
die Originale nicht mehr geholt. Gemessen an diesem Bestand — 14.593 Fotos,
17,5 GB Originale — belegen die beiden Größen, die Karte und Listen brauchen,
**295 MB**. Faktor 61. Die Großansicht zeigt zuerst die 1280-px-Kachel, die bei
Bedarf entsteht (für alle wären das weitere 2,4 GB), und lädt danach das
Original nach — nicht gecacht, es kommt jedes Mal vom Archiv. Ziehen aus der
Großansicht in den Explorer legt die Originaldatei unter ihrem Namen ab.

Wo er liegt, hängt am Betriebsmodus, und das ist gemessen und nicht geraten:

| Modus | Ort | warum |
|---|---|---|
| Container | `/app/data/thumbs` als benanntes Volume | überlebt `--build`; ein Bind-Mount auf den Projektordner läge unter WSL auf NTFS über 9p |
| lokal | `~/.cache/photovault-thumbs` | 0,89 ms je Kachel gegen 3,62 ms auf `/mnt/d` — bei 14.593 Kacheln 13 s gegen 53 s |

Entschieden wird der Ort in `api/thumbs._resolve_cache()`, in dieser
Reihenfolge: `PHOTOVAULT_THUMB_CACHE`, dann der Merkzettel
`data/thumbs.path`, dann ein vorhandener Cache unter `~/.cache`, dann das
Arbeitsverzeichnis. Der Merkzettel ist der Kern davon — ein `export` gilt nur
für die Prozesse, die der Launcher startet, und ein später direkt
aufgerufenes `python -m tools.thumbs` erbt ihn nicht. Genau daran hat ein
Umbenennungslauf 29.083 Kacheln (353 MB) an einen Ort geschoben, an dem der
Server sie nicht mehr fand. Der Ort liegt jetzt neben den Daten, nicht in
einer Shell-Sitzung.

**Der Schlüssel ist der Inhalts-Hash** (`sha256:<content_sha256>`), seit die
Identität pfadunabhängig ist (siehe `ingest/identity.py`). Gleiche Bytes
heißen gleiche Kachel: ein Verschieben macht nichts ungültig, und
bitidentische Dateien teilen sich eine. Der Pfad-Schlüssel bleibt lesbar,
damit die Umstellung keine 295 MB über das Netzlaufwerk kostet —
`tools/thumbs.py --rekey` benennt die vorhandenen Kacheln um. Vorher war der
Schlüssel der Pfad, und jedes Verschieben oder Löschen hinterließ eine Waise:
gemessen 14.858 mit 94 MB.

Was eine Waise ist, rechnet `cache_soll()` aus Fotos **und** Gesichtern.
Gesichtsausschnitte tragen den Kasten im Schlüssel, waren dem Bericht also
nie bekannt und wurden bei jedem `--prune` mitgelöscht.

`backfill_spaces` schreibt das Feld `space` (erste Ordnerebene) und legt die
Indizes fuer `space`, `folder_name` und `trashed_at` an — die beiden letzten
fehlten, die Albumsuche lief als Full Scan. Das Feld ist ein Zwischenspeicher,
keine zweite Wahrheit: weicht es vom Pfad ab, ist das Feld falsch, und ein
erneuter Lauf richtet es. Verschieben zieht es selbst mit, ein Lauf ist also nur
nach Eingriffen von aussen faellig.

### Warum im Text-Vektor das Datum fehlt

Die Caption nennt das Aufnahmedatum absichtlich — der Prompt verlangt es, damit
der Satz für Menschen im Kontext steht. Im eingebetteten Dokument steht es
damit aber **dreimal**: strukturiert im Payload (dort filtert es exakt), in der
Kopfzeile, und ausgeschrieben mitten im Satz. `das foto wurde am` kommt 916 mal
vor, `das foto entstand am` 446 mal.

`grounding.caption_for_vector` nimmt nur die dritte Kopie heraus. `caption_de`
selbst bleibt unberührt. An 200 Fotos über alle 40 Kontinente gemessen, mit
`qwen3-embedding:4b`:

| | mit Datum | ohne |
|---|---|---|
| Cosinus zwischen zwei Fotos (Median) | 0,429 | **0,411** |
| Personen finden (R-Präzision) | 55 % | **57 %** |
| Szenen finden (Präzision unter 20) | 46 % | **47 %** |

Eine nackte Jahreszahl fliegt nur heraus, wenn sie das Jahr *dieses* Fotos ist —
sonst verlöre „Abi 08" oder „WM 2014 Trikot" seinen Sinn.

**Verschlagwortung wäre schlechter, nicht besser.** Dieselbe Messung mit
Komma-Listen statt Sätzen: die Streuung wird deutlich größer (Cosinus 0,329),
das Finden aber schlechter (Szenen 31 % statt 46 %). Streuung ist nicht
Trennschärfe — hier war sie Signalverlust. Das Modell ist auf Sprache
trainiert; „Ada, gestikuliert, Weihnachtsfeier" wirft die Beziehungen weg,
die „Ada Lovelace gestikuliert bei der Weihnachtsfeier" trägt.

Bei der **Anfrage** ist es dagegen fast gleichgültig: „Niki und Jonas trinken
gemeinsam ein Bier" und „Niki, Jonas, Bier" liegen bei Cosinus 0,78 und liefern
16 bis 18 derselben ersten 20 Treffer. Man darf tippen, wie man mag.

### API-Endpunkte

Eine Auswahl: gemessen 06.11.2026 hatte die API 82 Routen unter `/api`
(`grep '@router.' api/routes/*.py` plus `/api/health`), hier steht ein Teil. Die
vollständige Liste zeigt `/docs` der laufenden API. (Am 24.12.2026 kamen sechs dazu:
`/api/library/…` und `/api/upload`.)

| Methode | Pfad | Beschreibung |
|---|---|---|
| GET | `/api/health` | Health-Check |
| POST | `/api/search` | Komposit-Query; `caption_query` nutzt den 2560d-Textvektor |
| GET | `/api/persons` | Bekannte Personen |
| GET | `/api/persons/unlabeled` | Face-Cluster ohne Namen (gecacht, nach Frontalität sortiert) |
| GET | `/api/persons/unknown` | Alle unbenannten Gesichter flach; `sort=quality\|worst` |
| GET | `/api/persons/{id}/photos` | Fotos der Person, nach Jahr und Ereignis gruppiert |
| GET | `/api/persons/{id}/faces` | Gesichter der Person, unähnlichste zuerst (`fit`: Kosinus zum Durchschnitt; bis 24.12.2026 nach Detektorwert) |
| GET | `/api/library/timeline` | Alle Fotos, neueste zuerst; `album`, `media`, `own` |
| GET | `/api/library/albums` | Benannte Alben, neuestes zuerst |
| GET | `/api/library/duplicates` | Bitgleiche Dateien und welche davon bleibt |
| GET | `/api/library/download` | ZIP aus `album` oder bis zu 200 `ids` |
| POST | `/api/upload` | Eine Datei vom Handy annehmen (`name`, Rumpf ist die Datei) |
| POST | `/api/persons` | Neue Person + Cluster zuordnen |
| POST | `/api/persons/{id}/assign` | Cluster einer bekannten Person zuordnen |
| POST | `/api/persons/{id}/rename` | Person umbenennen (Fotos + Vektoren ziehen nach) |
| POST | `/api/persons/{id}/aliases` | Spitznamen pflegen — „Karo“ findet „Annika Wolf“ |
| DELETE | `/api/persons/{id}` | Zuordnung auflösen — Gesichter zurück in die Queue |
| POST | `/api/persons/faces/unassign` | Einzelne Gesichter aus einer Person lösen |
| POST | `/api/persons/faces/move` | Einzelne Gesichter einer anderen Person geben |
| POST | `/api/persons/skip` | Cluster überspringen |
| POST | `/api/persons/ignore` | Gesichter dauerhaft aus der Queue nehmen |
| POST | `/api/search/query` | Zusammengeklickter Ausdruck mit UND/ODER und Klammern |
| GET | `/api/photos/{id}` | Alle Metadaten eines Fotos, inkl. Datumsherkunft |
| POST | `/api/photos/{id}/caption` | Beschreibung von Hand setzen (wird gesperrt) |
| POST | `/api/photos/caption/bulk` | Beschreibung für viele Fotos auf einmal |
| GET | `/api/faces/{id}/crop` | JPEG-Ausschnitt (gecacht) |
| GET | `/api/photos/{id}/thumb` | Vorschaubild, `size` = 160/320/640/1280 |
| POST | `/api/photos/annotate` | Eigene Notizen an markierte Fotos (`add`/`remove`/`replace`) |
| POST | `/api/photos/reembed` | Text-Vektoren neu bauen (IDs oder ganzes Album) |
| POST | `/api/photos/similar` | „Mehr davon" — Nachbarn zu einer Auswahl, `using=clip\|text` |
| GET | `/api/capabilities` | Was diese Installation kann — und was sonst fehlt |
| GET | `/api/ingest/state` | Lücken im Index (Fotos ohne Text-/CLIP-Vektor) |
| GET | `/api/jobs` | Alle Jobs mit Fortschritt |
| GET | `/api/jobs/{id}` | Ein Job |
| POST | `/api/jobs/{id}/abort` | Lauf beenden — SIGTERM an die Prozessgruppe (nativ wie Docker) |
| DELETE | `/api/jobs/{id}` | Einen Eintrag vergessen (nicht den Lauf) |
| POST | `/api/jobs/prune` | Liste aufräumen — `what=aborted\|finished` |
| POST | `/api/jobs/run` | Lauf starten — `ingest\|faces\|caption\|reembed\|thumbs\|atlas\|image_space` |
| POST | `/api/ingest/start` | Ingest starten (Stub) |
| GET | `/api/ingest/progress` | Stand des jüngsten Ingest-Laufs |
| GET | `/api/ingest/stats` | Anzahl indizierter Fotos |

### Fortschritt

`http://127.0.0.1:8000/jobs.html` zeigt alle Läufe mit Balken, Rate, ETA und
aktuellem Ordner; die Seite pollt alle 2 s. Von dort lassen sich die langen
Läufe auch **starten** — Einlesen, Video-Gesichter, Bildbeschreibungen,
Text-Vektoren, Karte — ohne eine Shell auf dem Rechner mit den Fotos.
**Beenden** schickt SIGTERM an die Prozessgruppe des Laufs (ffmpeg-Kinder
inklusive), denselben Weg nativ und im API-Container. `pkill` auf dem Host
würde im Container niemanden finden; PID 1 dort ist uvicorn und bleibt unangetastet.

Was gestartet werden darf, steht in `api.routes.jobs.RUNNABLE` und nirgends
sonst. Am Rechner selbst gibt es keine Anmeldung; diese Liste ist dort die einzige
Schranke. Aufgerufen wird ohne Shell, und jedes Argument entsteht im Server
aus einem getippten Feld. Zwei Läufe, die beide die Grafikkarte brauchen,
startet sie nicht gleichzeitig — das macht beide langsamer, nicht schneller.

Die Liste wächst mit jedem Lauf und jedem Abbruch. Sie ist deshalb seitenweise
(20 je Seite, neueste zuerst), nach Art filterbar, und **Liste aufräumen**
entfernt Einträge — nie einen laufenden, und je Art bleiben die drei jüngsten
stehen. Aufgeräumt wird nach Kategorie („läuft nicht mehr"), nicht nach
Zustandsnamen: im Bestand stehen `done`, `succeeded`, `partial` und
`done-with-errors` aus mehreren Programmgenerationen, eine Namensliste hätte
41 von 47 Einträgen stillschweigend nicht angefasst. Der Tracker schreibt nach
`photovault_jobs` in Qdrant (`PHOTOVAULT_JOBS_COLLECTION`) und ist über das Feld
`kind` generisch — Caption-Nachläufe oder Re-Embeds können dieselbe Anzeige
benutzen. Ein Lauf, dessen Prozess stirbt, erscheint nach 2 Minuten ohne
Aktualisierung als `stale` statt ewig als `running`.

Scheitert eine Datei, steht sie **namentlich** im Eintrag, nicht nur in einem
Zähler: `done-with-errors` und sonst nichts lässt ratlos zurück, und der Grund
stand bisher allein im Terminal dessen, der den Lauf gestartet hat — wer ihn
über die Oberfläche startet, hat keins. Mitgeführt werden höchstens 20 Dateien,
damit ein Lauf über 50.000 den Qdrant-Punkt nicht sprengt; wie viele es
insgesamt waren, sagt weiterhin der Zähler. Ältere Einträge, die noch vor
dieser Änderung entstanden sind, schreiben „ohne Angabe welcher Dateien"
dazu, statt so auszusehen, als gäbe es nichts zu sagen.

Bis 26.10.2026 hieß die Collection `ingest_jobs` — generisch, und das ging
schief: PhotoVault teilt sich das Qdrant mit dem ai-stack, dessen RAG-Ingest
denselben Vorgabenamen benutzt. Von 44 Punkten gehörten 25 dem anderen
Programm; sie tragen `progress.files_total` statt `total`/`processed` und
erschienen deshalb als `0 / 0 (0.0%)`. Schlimmer als die Anzeige war, dass
**Liste aufräumen** sie mitgelöscht hätte — die Ingest-Historie des ai-stack,
die dort `manage.sh rag-status` ausliest. `list_jobs` überspringt seitdem
zusätzlich jede fremde Art, falls jemand die Variable wieder auf eine geteilte
Collection stellt; Einträge *ohne* `kind` gelten als eigene Altlast und bleiben
([photovault#28](https://github.com/crack666/photovault/issues/28)).

**GPU-Tor: Pause statt Fehler** ([photovault#19](https://github.com/crack666/photovault/issues/19)).
LiteLLM fragt vor jeder Anfrage an ein lokales Modell das GPU-Tor (ai-stack
`docs/LITELLM_GPU_TOR.md`). Läuft ein Spiel, rendert ComfyUI oder gilt eine fremde
Reservierung, antwortet es sofort mit HTTP 503, einem Text ab „GPU belegt“ und
`Retry-After`. Captions (Einlesen und Bildbeschreibungen) **pausieren** dann: der Job
bleibt `running`, die Jobs-Seite zeigt „⏸ pausiert: GPU belegt: …“ samt Zeitpunkt des
nächsten Versuchs, und nach `Retry-After` fragt der Lauf erneut — eine Anfrage je
Pause, kein Wiederholsturm, keine Obergrenze. Kein Foto zählt dabei als
fehlgeschlagen. Während einer langen Pause meldet sich der Job jede Minute, damit er
nicht als `stale` erscheint. Eine 503 ohne „GPU belegt“ bleibt ein echter Fehler.
Embeddings (Suche, Text-Vektoren, Re-Embed) lässt das Tor immer durch; die
Atlas-Titel fallen bei belegter Karte auf ihre Szenen-Tags zurück. Code:
`ingest/gpu_tor.py`, Tests `tests/test_gpu_tor.py` (mit einer LiteLLM-Attrappe, kein
echtes Tor).

Wer für einen langen Caption-Lauf selbst reserviert (`gpu-tor.ps1 reservieren -Von X`),
setzt `PHOTOVAULT_GPU_TOR_VON=X`: der Captioner schickt dann `metadata.gpu_tor_von`
mit, und die eigene Reservierung sperrt den Lauf nicht (ohne Kennung ist für LiteLLM
jede Reservierung fremd, [photovault#65](https://github.com/crack666/photovault/issues/65)).

### Wenn eine Änderung nicht ankommt

Die UI besteht aus ES-Modulen, und ein `import "./core/dom.js"` trägt keinen
Cache-Parameter. Der Browser liefert dann beliebig lange die alte Fassung aus,
während `index.html` schon die neue erwartet — eine geänderte Ansicht kommt
nicht an, obwohl die Datei auf der Platte richtig ist. Die Vorkehrung
dagegen (bis 04.09.2026 waren es zwei):

* `/static` antwortet mit `Cache-Control: no-cache` (`api.main.FreshStatic`).
  Das heißt „vorher nachfragen", nicht „nicht speichern": unveränderte Dateien
  werden mit 304 und null Byte beantwortet, auch die 3,2 MB der Karte (hier stand 2,8 MB).
* ~~Jeder Modul-Import trägt zusätzlich `?v=N`~~ — die Stempel sind seit
  04.09.2026 alle entfernt (gemessen 06.11.2026: kein `?v=` mehr unter `web/`),
  weil niemand sie gleich nachzog und sie den Modul-Graphen nie abdeckten; Grund
  in [docs/finish-plan.md](docs/finish-plan.md) § Nachtrag 2026-09-04. Hier
  stand, Header allein hätten nicht gereicht. Heute trägt `FreshStatic` allein.

### Vorschaubilder

Die Originale liegen auf dem NAS — ein Trefferraster mit 48 Bildern wären sonst
48 SMB-Reads pro Seitenaufruf. Thumbnails werden deshalb beim Ingest gleich
miterzeugt (das Bild ist dort ohnehin dekodiert) und im Vorschaubild-Cache
abgelegt — lokal `~/.cache/photovault-thumbs`, im Container das Volume unter
`/app/data/thumbs` ([Der Vorschaubild-Cache](#der-vorschaubild-cache); hier stand
nur der lokale Ort). `--no-thumbs` schaltet das ab.

### Eigene Notizen (`annotations`)

Wissen, das kein Modell aus Pixeln holt — „das war im Stripclub", „Omas Garten".
50 von 200 JGA-Fotos markieren und beschriften:

```bash
curl -X POST localhost:8000/api/photos/annotate -H 'Content-Type: application/json' \
  -d '{"photo_ids":["..."],"annotations":["Stripclub"],"mode":"add"}'
```

`annotations` ist ein Keyword-Index, also exakt filterbar, und fließt zugleich in den
Text-Vektor. Das ist der Hebel gegen ein gemessenes Problem: Fotos desselben Albums
liegen im Text-Vektor bei Cosinus 0.95–0.997, sind also kaum unterscheidbar. Notizen
und Captions machen Teilmengen innerhalb eines Events wieder trennbar — und verknüpfen
gleichartige Abschnitte über Events hinweg.

Nach dem Annotieren oder Labeling wird **nur der Text-Vektor** neu gerechnet
(~130 ms/Foto), nicht die Caption (~3,0 s/Foto).

## Durchsatz

0,86 → **26,2 Fotos/s**; 50 000 Fotos in rund 32 Minuten (NFR: unter 2 Stunden).

Der größte Posten war nicht Rechenzeit, sondern Wartezeit: Lesen, Dekodieren
und Netzwerk brauchten zusammen ~200 ms pro Foto, die GPU-Arbeit nur 79 ms.
Ein nativer `cifs`-Mount statt des WSL-Durchreichers hat davon den größten
Teil beseitigt (66,6 → 10,9 ms je Datei).
Das Fließband in `ingest/parallel.py` überlappt die Stufen; `--workers 1`
schaltet auf den sequenziellen Ablauf zurück, `--gpu-batch` steuert die
CLIP-Stapelgröße.

Messungen, Begründungen und die Fallstricke — von der still auf CPU
zurückfallenden `onnxruntime` über drei umsonst gerechnete insightface-Modelle
bis zu 56 Fotos, die ein defektes Bild aus dem Index riss — stehen in
[docs/performance.md](docs/performance.md).

### Wie lange dauert es? Faustwerte für 1 000 und 10 000 Fotos

Hochgerechnet aus den gemessenen Raten, linear, ohne Anlauf. Alle Messungen
liefen auf crackdesk (RTX 5090), die Fotos lagen auf einer NAS. Liegen die
Fotos auf einer lokalen SSD, wird der Grundindex eher schneller.

| Schritt | Rate | 1 000 Fotos | 10 000 Fotos | gemessen |
|---|---|---|---|---|
| **Grundindex** (Datum, Gesichter, Szene, Suchvektor), GPU | ~26 Fotos/s | < 1 min | ~6,5 min | 19.09.2026, Container |
| Grundindex, nur CPU, 4 Kerne | 1,6 Fotos/s | ~10 min | ~1,7 h | 19.09.2026 |
| Grundindex, nur CPU, 8 Kerne | 2,2 Fotos/s | ~8 min | ~1,3 h | 19.09.2026 |
| Grundindex, nur CPU, 24 Kerne | 2,6 Fotos/s | ~6 min | ~1,1 h | 19.09.2026 |
| **Beschreibungen** (Vision-Modell über Ollama, GPU) | ~3,0 s/Foto | ~50 min | ~8,3 h | 24.08.2026, qwen3.8, 2 162 Fotos |
| Textvektor neu (nach Notizen/Namen) | ~130 ms/Foto | ~2 min | ~22 min | 24.08.2026 |

**Lesart:** Der Grundindex ist der schnelle Teil. Danach kann man schon nach
Personen, Datum, Ort und Szene suchen. Teuer sind die Beschreibungen: Sie
kosten rund 100-mal so viel Zeit wie der Grundindex. Deshalb laufen sie als
eigener Nachlauf (`ingest/caption_pass.py`), über Nacht oder auf Teilmengen
(`--person`, `--album`). Auf der CPU sind die Beschreibungen nicht gemessen.

**Noch nicht drin:**
- **Videos:** Die Beschreibung kostet auf der RTX 5090 mit warmem Modell 4,0–4,2 s je Video ([#65](https://github.com/crack666/photovault/issues/65), letzte Etappen am 08.12.2026, [docs/performance.md](docs/performance.md#videos-probe-und-etappenplan)). Auf anderen Karten ist sie nicht gemessen. Hier stand bis 10.12.2026 „rund 6–8 s je Video“ aus kurzen Proben vom 22. und 25.11.2026.
- **SigLIP 2:** Das Szenenmodell ist seit 25.11.2026 SigLIP 2 statt CLIP ([#66](https://github.com/crack666/photovault/issues/66), geschlossen); im Archiv oben stehen alle 19 564 Punkte auch in `photos_siglip2` (gemessen 07.12.2026 per `points/count`). Hier stand bis 07.12.2026 „Das Szenenmodell wechselt von CLIP auf SigLIP 2“. Was fehlt, ist der Grundindex-Durchsatz mit SigLIP 2. Gemessen am 10.11.2026, nur die Szenenstufe auf der GPU: SigLIP 2 schafft 40 Bilder/s, CLIP 27 Bilder/s ([#59](https://github.com/crack666/photovault/issues/59), [docs/performance.md](docs/performance.md#bildmodell-clip-l14-gegen-siglip-2)). Der Grundindex sollte also nicht langsamer werden. Auf der CPU sind es rund 0,4 s je Bild (gemessen 25.11.2026, 20 Vorschaubilder, 24 Threads). Die Grundindex-Zahlen oben sind weiter mit CLIP gemessen.

## Status

Gegen ein echtes Archiv gemessen (43 000 Bilder auf einer NAS). Stand
**18.12.2026**, gezählt per `points/count` und `facet` auf den Collections
`photos` und `faces` im laufenden Qdrant:

| | |
|---|---|
| indiziert | 19 564 Punkte: 17 227 Fotos und 2 337 Videos · 37 187 Gesichter |
| Kanäle | 9 004 eigene Aufnahmen · 8 858 empfangen · 1 693 verschickt · 9 Rest |
| Gesichter benannt | 18 135 von 37 187, weiter per „Wer ist das?" |
| Captions | 19 563 Punkte, davon 17 227 Fotos (alle) und 2 336 Videos (eine Datei unlesbar) |

Aus dem ersten Ingest (17 453 Fotos, nicht neu gemessen):

| | |
|---|---|
| mit Datum | 100 % · davon 90,7 % mit echter Uhrzeit |
| Ereignisse | 267 Serien ab 5 Fotos, davon 81 mit Namensvorschlag aus dem Ordner |
| Query-Latenz | 3–10 ms |
| Durchsatz | 26,2 Fotos/s |

Offen: Ortserkennung ausbauen. Videos werden seit PR #11 (14.09.2026)
eingelesen, als Poster gezeigt und stehen auf der Karte; Captions haben seit
den Etappen von #65 alle bis auf eine unlesbare Datei (2 336 von 2 337).

*Nachgemessen 18.12.2026 (`points/count` auf `faces` mit `person_id`):
Gesichter benannt 18 135; Punkte, Kanäle, Gesichter, Captions und
`photos_siglip2` unverändert. Bis dahin stand hier „Stand 07.12.2026 (Captions
09.12.2026)“ und „Gesichter benannt 18 047“.*

*Nachgemessen 09.12.2026 (`points/count` mit `caption_de`): Captions 19 563
Punkte, davon 2 336 Videos; Punkte und benannte Gesichter unverändert. Am
07.12.2026 stand hier „Captions 17 263 Punkte, davon 17 227 Fotos (alle) und 36
Videos“ und im Offen-Satz „bisher kaum (36 von 2 337)“.*

*Nachgemessen 07.12.2026: Punkte, Kanäle und Gesichter unverändert. Am
06.11.2026 stand hier „Gesichter benannt 18 035“, Captions „17 178 Punkte,
davon 17 169 Fotos (99,7 % der Fotos) und 9 Videos“ und im Offen-Satz „9 von
2 337“.*

*Korrigiert 06.11.2026 (#61). Vorher stand hier: „17 453 Fotos, 27 968
Gesichter, 0 Fehler“, Kanäle „10 014 empfangen · 5 691 eigene Aufnahmen · 1 732
verschickt · 16 Rest“, Captions „< 1 % — Vision-Lauf steht aus“ und „Offen:
Captions erzeugen, Ortserkennung ausbauen, Videos einbinden (2 904 liegen im
Archiv, siehe docs/curation.md)“. Die Zahl 2 904 steht in docs/curation.md nicht.*

## Privatsphäre

Ein Foto-Archiv ist voller Namen von Menschen, die nie gefragt wurden, ob sie
in einem öffentlichen Repository auftauchen wollen. Beim Schreiben von Tests
und Dokumentation greift man aber genau nach diesen Namen — sie sind die
Beispiele, die zur Hand liegen.

```bash
python -m tools.privacy_check           # alle versionierten Dateien
python -m tools.privacy_check --text F  # beliebiger Text, "-" liest stdin
python -m tools.privacy_check --install # als pre-commit- und commit-msg-Hook einrichten
```

Die Prüfung kennt die echten Namen, weil sie im laufenden Index stehen — eine
handgepflegte Liste veraltet mit jedem neuen Label. Ist Qdrant nicht
erreichbar (oder fehlt dem Python des Hooks `qdrant_client`), nimmt sie die
lokale Kopie `.privacy-denylist`, in einem `git worktree` die des
ursprünglichen Checkouts. Dasselbe gilt für die beiden handgepflegten,
unversionierten Listen `.privacy-terms` (eigene private Begriffe, Vorlage
`.privacy-terms.example`) und `.privacy-allow` (Alltagswörter, die als
Namensbestandteil durchgehen); bis 09.12.2026 fehlten sie in jedem Worktree.
Zusätzlich sucht sie nach Schlüsseln, privaten IP-Adressen
und E-Mail-Adressen. Liefert Git keine Dateiliste (etwa ein unter Windows
angelegter Worktree, in WSL geprüft), endet sie mit Exit 2, statt „Nichts zu
prüfen.“ zu melden. Der Hook liest den Index, nicht den Arbeitsbaum. Bis
10.12.2026 übersprang er still Dateien mit Umlaut im Namen, umbenannte und
zugleich geänderte Dateien und solche mit einem Byte, das kein UTF-8 ist.
Volle Namen findet die Prüfung seit 27.12.2026 auch als Kennung oder klein
geschrieben (`erna-quaestel`, `erna_quästel`), vorher nur in der Schreibweise des Index;
seit 30.12.2026 auch zwischen Unterstrichen (`foto_erna_quaestel_01.jpg`) und Nachnamen
allein mit ae, oe, ue.

### Issues und Pull Requests zählen mit

Der Commit-Hook sieht sie nie: sie gehen per `gh` direkt an GitHub, und bei
einem öffentlichen Repository sind sie öffentlich, sobald sie entstehen. Am
27.10.2026 stand so ein echter Name in einem Issue-Text, während Code und
Commits sauber waren.

**Nachträglich prüfen hilft dort nicht.** Ein einmal veröffentlichter Text
steht auch nach dem Bearbeiten noch in der Versionsgeschichte des Issues, die
jeder lesen kann. Deshalb vorher — oder gar nicht:

```bash
tools/gh-privat issue create --title "…" --body-file text.md
tools/gh-privat pr create --title "…" --body "…"
```

`gh-privat` schickt bei schreibenden `issue`-, `pr`- und `release`-Befehlen alle
Argumente und die Textdatei (`-F`, auch `-F -` für stdin) durch dieselbe Prüfung
und ruft `gh` nur auf, wenn nichts gefunden wurde. Bis 10.12.2026 kannte es nur
`--title`, `--body` und `--body-file` mit Leerzeichen; `--body=…`, `--notes`,
`--comment` und stdin gingen ungeprüft hinaus.
Lesende Befehle (`pr list`, `issue view`) reicht es ungeprüft durch.

Was es **nicht** kann: einen Text abfangen, der über die GitHub-Weboberfläche,
den Editor von `gh` oder `gh api` entsteht. Dort hilft nur, die Namen gar nicht erst zu tippen.

Nicht versioniert werden `sources.txt` (die Ordnernamen eines privaten Archivs
verraten schon viel; Vorlage: `sources.example.txt`) und `.privacy-denylist`.
