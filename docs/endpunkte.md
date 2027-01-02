# Endpunkte: was sie auslösen und was sie schützt

Stand 24.12.2026, am Code eingeordnet. `tests/test_endpunkte.py` hält die Liste vollständig: Ein neuer Weg ohne Zeile
macht den Test rot, eine Zeile ohne Weg auch. Einordnen muss ihn, wer ihn baut.

**Am Rechner selbst gibt es keine Anmeldung.** Von jedem anderen Gerät verlangt jeder Weg eine (seit 24.12.2026,
`api/heimnetz.py`), außer den vier mit `offen` in der Spalte Schutz und den drei Symbolen für den Startbildschirm.
`tests/test_heimnetz.py` ruft dafür jeden Weg der App ohne Anmeldung auf. Die Spalte Schutz nennt, was darüber hinaus
bremst:

- `Netz`: Antwort nur unter Adressen des eigenen Netzes (`host_allowed` in `api/main.py`), sonst 403. Ein schreibender
  Aufruf, den der Browser von einer fremden Webseite schickt (`Origin`), endet ebenfalls mit 403, auch ohne Rumpf.
- `JSON`: FastAPI nimmt den Rumpf nur als `application/json` an, sonst 422. Gemessen mit FastAPI 0.141.
- `Preflight`: `DELETE` braucht aus fremden Webseiten ebenfalls die Voranfrage.
- `PC`: nur am Rechner selbst, auf dem PhotoVault läuft; auch ein angemeldetes Handy bekommt 403.

**Die drei gefährlichsten Wege:** `POST /api/trash/empty` löscht Fotos endgültig. `POST /api/setup/llm` lenkt um, wohin
Bilder zur Beschreibung geschickt werden. `POST /api/photos/relocate` verschiebt beliebig viele Dateien auf einmal.

## API

Reihenfolge: erst die Wege, die etwas auslösen, dann die nur lesenden.

| Methode | Pfad | Löst aus | Schutz |
|---|---|---|---|
| POST | `/api/trash/empty` | **Löscht Fotodateien endgültig**, dazu Indexpunkt, Gesichter und Vorschau; ohne `photo_ids` den ganzen Papierkorb | Netz, `JSON`, `confirm: true`, nur Vorgemerktes, nur unter der Bibliothekswurzel, mit `expected` nicht mehr als bestätigt; die Datei bleibt, wenn ein sichtbarer Eintrag sie auch zeigt oder inzwischen eine andere dort liegt; Protokoll in `logs/` |
| POST | `/api/setup/llm` | **Legt fest, wohin Bilder für die Beschreibungen gehen**: Anbieter, freie Adresse, Schlüssel; der nächste Lauf schickt sie dorthin | Netz, `JSON`; die Adresse wird nur auf `http(s)://` geprüft, der Schlüssel nie zurückgegeben und bei neuem Anbieter verworfen |
| POST | `/api/photos/relocate` | **Verschiebt Fotodateien** in einen anderen Ordner und zieht den Index nach | Netz, `JSON`, ohne `confirm: true` Trockenlauf, Ziel nur in der Bibliothek, nie Kopie |
| POST | `/api/events/shelve` | Verschiebt die Fotodateien einer Serie in einen eigenen Ordner | Netz, `JSON`, Ziel nur in der Bibliothek |
| POST | `/api/albums/rename` | Benennt einen Albumordner auf der Platte um und zieht Index und Quellenliste nach | Netz, `JSON`, `dry_run`, nur in der Bibliothek, nie über ein vorhandenes Ziel |
| POST | `/api/photos/{point_id}/date` | Setzt das Aufnahmedatum im Index und im EXIF der Datei | Netz, `JSON`, Datum geprüft |
| POST | `/api/photos/{point_id}/accept-date` | Schreibt das geschätzte Datum in Index und EXIF | Netz, echte Kameradaten bleiben; ohne Rumpf, also kein `JSON`-Schutz |
| POST | `/api/jobs/run` | Startet einen Lauf als eigenen Prozess (Ingest, Captions, Reparaturen); mancher schreibt Dateien | Netz, `JSON`, nur Läufe aus der festen Liste, je Art einer, `dry_run` wo vorhanden |
| POST | `/api/jobs/{job_id}/abort` | Beendet einen laufenden Lauf samt Kindprozessen | Netz, nur eigene Läufe; ohne Rumpf, also kein `JSON`-Schutz |
| DELETE | `/api/jobs/{job_id}` | Nimmt einen Eintrag aus der Laufliste | Netz, Preflight, laufende nicht (409) |
| POST | `/api/jobs/prune` | Räumt beendete Einträge aus der Laufliste | Netz, `JSON` |
| POST | `/api/heimnetz/passwort` | **Setzt das Passwort für das Heimnetz** und meldet alle Geräte ab | Netz, `JSON`, PC |
| DELETE | `/api/heimnetz/passwort` | Löscht das Passwort; aus dem Heimnetz kommt niemand mehr herein | Netz, Preflight, PC |
| POST | `/api/heimnetz/alle-abmelden` | Meldet alle Geräte ab | Netz, PC; ohne Rumpf, also kein `JSON`-Schutz |
| POST | `/api/heimnetz/anmelden` | Meldet dieses Gerät mit dem Passwort an | offen, Netz, `JSON`, nach fünf Fehlversuchen wachsende Wartezeit |
| POST | `/api/heimnetz/abmelden` | Meldet dieses Gerät ab | Netz; ohne Rumpf, also kein `JSON`-Schutz |
| POST | `/api/setup/nas` | Trägt eine Netzfreigabe mit Benutzer und Passwort ein; eingebunden nach dem Neustart | Netz, `JSON`, Passwort wird nie zurückgegeben |
| DELETE | `/api/setup/nas/{name}` | Entfernt eine eingetragene Netzfreigabe | Netz, Preflight |
| POST | `/api/setup/llm/pull` | Lädt ein Modell über Ollama, mehrere GB | Netz, `JSON`, nur im Ollama-Modus |
| POST | `/api/setup/llm/test` | Schickt ein Foto zur Probe an das eingestellte Modell | Netz, `JSON`, Pfad nur in der Bibliothek |
| POST | `/api/setup/llm/embed` | Misst das Embedding-Modell und merkt sich die Größe | Netz, `JSON` |
| POST | `/api/setup/done` | Merkt sich, dass die Einrichtung fertig ist | Netz; ohne Rumpf, also kein `JSON`-Schutz |
| POST | `/api/setup/step` | Merkt sich den Schritt des Assistenten | Netz, `JSON` |
| POST | `/api/sources/add` | Nimmt einen Ordner in `sources.txt` auf; der nächste Lauf liest ihn ein | Netz, `JSON`, nur in der Bibliothek |
| POST | `/api/sources/remove` | Streicht eine Zeile aus `sources.txt` | Netz, `JSON` |
| POST | `/api/sources/toggle` | Schaltet eine Zeile in `sources.txt` an oder ab | Netz, `JSON` |
| POST | `/api/upload` | **Legt eine neue Foto- oder Videodatei** unter der Handy-Quelle ab (`Vom Handy`), überschreibt nie | Netz, nur `application/octet-stream` (Preflight), nur bekannte Endungen, Größe und freier Platz begrenzt, nur unter einer eingetragenen Quelle |
| POST | `/api/trash` | Merkt Fotos für den Papierkorb vor oder holt sie zurück; Dateien bleiben. `copies_only` nimmt nur, was jetzt noch eine doppelte Datei ist | Netz, `JSON`, umkehrbar |
| POST | `/api/photos/annotate` | Ändert Notizen und Tags an Fotos im Index | Netz, `JSON` |
| POST | `/api/photos/{point_id}/caption` | Setzt eine Bildbeschreibung von Hand | Netz, `JSON` |
| POST | `/api/photos/caption/bulk` | Setzt dieselbe Beschreibung auf viele Fotos | Netz, `JSON` |
| POST | `/api/photos/reembed` | Rechnet Textvektoren neu, braucht das Embedding-Modell | Netz, `JSON`, Obergrenze `limit` |
| POST | `/api/events/name` | Benennt eine Serie, der Name steht an jedem Foto | Netz, `JSON` |
| POST | `/api/events/forget` | Nimmt einer Serie den Namen | Netz, `JSON` |
| POST | `/api/events/members` | Legt Fotos in eine Serie oder nimmt sie heraus | Netz, `JSON` |
| POST | `/api/events/merge` | Führt zwei Serien unter einem Namen zusammen | Netz, `JSON` |
| POST | `/api/events/reject` | Merkt sich einen abgelehnten Vorschlag | Netz, `JSON` |
| POST | `/api/persons` | Legt eine Person an und ordnet Gesichter zu | Netz, `JSON` |
| DELETE | `/api/persons/{person_id}` | Löst eine Person auf, ihre Gesichter werden wieder unbenannt | Netz, Preflight |
| POST | `/api/persons/{person_id}/rename` | Benennt eine Person um, an allen Fotos | Netz, `JSON` |
| POST | `/api/persons/{person_id}/assign` | Ordnet Gesichter einer Person zu | Netz, `JSON` |
| POST | `/api/persons/{person_id}/aliases` | Setzt Spitznamen einer Person | Netz, `JSON` |
| POST | `/api/persons/{person_id}/pin` | Favorit oder ausgeblendet in der Personenliste | Netz, `JSON` |
| POST | `/api/persons/faces/move` | Ordnet Gesichter einer anderen Person zu | Netz, `JSON` |
| POST | `/api/persons/faces/unassign` | Löst Gesichter von ihrer Person | Netz, `JSON` |
| POST | `/api/persons/candidates/confirm` | Bestätigt alle Vorschläge zu einer Person auf einmal | Netz, `JSON`, Vorschläge werden neu gerechnet |
| POST | `/api/persons/ignore` | Nimmt Gesichter dauerhaft aus der Warteschlange | Netz, `JSON` |
| POST | `/api/persons/skip` | Überspringt Gesichter in der Warteschlange | Netz, `JSON` |
| POST | `/api/persons/gallery` | Liest nur: Fotos und Gesichter zu einer Auswahl | Netz, `JSON` |
| POST | `/api/photos/similar` | Liest nur: ähnliche Fotos zu einer Auswahl | Netz, `JSON` |
| POST | `/api/search` | Liest nur: Freitextsuche; ohne Embedding-Modell vergleicht sie nur die Wörter | Netz, `JSON` |
| POST | `/api/search/query` | Liest nur: Suche nach Kriterien | Netz, `JSON` |
| POST | `/api/ingest/start` | Tut nichts mehr, verweist auf `/api/jobs/run` | Netz, `JSON` |
| GET | `/api/photos/{point_id}/media` | Gibt die Originaldatei heraus | Netz |
| GET | `/api/photos/{point_id}/media/{name}` | Gibt die Originaldatei unter ihrem Namen heraus | Netz |
| GET | `/api/photos/{point_id}/thumb` | Vorschaubild; vermerkt eine fehlende oder kaputte Datei im Index | Netz |
| GET | `/api/photos/{point_id}` | nur lesend | Netz |
| GET | `/api/faces` | nur lesend | Netz |
| GET | `/api/faces/{face_id}/crop` | nur lesend | Netz |
| GET | `/api/faces/{face_id}/lookalikes` | nur lesend | Netz |
| GET | `/api/faces/{face_id}/photo` | nur lesend | Netz |
| GET | `/api/persons` | nur lesend | Netz |
| GET | `/api/persons/candidates` | nur lesend | Netz |
| GET | `/api/persons/unknown` | nur lesend | Netz |
| GET | `/api/persons/unlabeled` | nur lesend | Netz |
| GET | `/api/persons/{person_id}/faces` | nur lesend | Netz |
| GET | `/api/persons/{person_id}/photos` | nur lesend | Netz |
| GET | `/api/albums` | nur lesend | Netz |
| GET | `/api/library/timeline` | nur lesend | Netz |
| GET | `/api/library/albums` | nur lesend | Netz |
| GET | `/api/library/duplicates` | nur lesend, sieht je Kopie auf der Platte nach | Netz |
| GET | `/api/library/download` | Gibt Originaldateien als ZIP heraus, ein Album oder bis zu 200 Fotos | Netz, nur in der Bibliothek |
| GET | `/api/upload` | nur lesend | Netz |
| GET | `/api/events/named` | nur lesend | Netz |
| GET | `/api/events/suggestions` | nur lesend | Netz |
| GET | `/api/events/unnamed` | nur lesend | Netz |
| GET | `/api/search/spaces` | nur lesend | Netz |
| GET | `/api/trash` | nur lesend | Netz |
| GET | `/api/atlas/gone` | nur lesend | Netz |
| GET | `/api/sources` | nur lesend | Netz |
| GET | `/api/sources/browse` | Listet Ordner auf der Platte | Netz, nur in der Bibliothek |
| GET | `/api/sources/preview` | Zählt alle Dateien der Quellen, über ein Netzlaufwerk Minuten | Netz |
| GET | `/api/jobs` | nur lesend | Netz |
| GET | `/api/jobs/{job_id}` | nur lesend | Netz |
| GET | `/api/jobs/cost/thumbs` | nur lesend | Netz |
| GET | `/api/ingest/progress` | nur lesend | Netz |
| GET | `/api/ingest/stats` | nur lesend | Netz |
| GET | `/api/ingest/state` | nur lesend | Netz |
| GET | `/api/ingest/gaps/{vector}` | nur lesend | Netz |
| GET | `/api/setup/state` | nur lesend | Netz |
| GET | `/api/setup/llm/models` | Fragt den eingestellten Anbieter nach seinen Modellen | Netz |
| GET | `/api/capabilities` | nur lesend | Netz |
| GET | `/api/heimnetz` | nur lesend; Adresse und Geräteliste nur am PC | Netz |
| GET | `/heimnetz` | nur lesend | Netz |
| GET | `/anmelden` | nur lesend | offen, Netz |
| GET | `/manifest.webmanifest` | nur lesend | offen, Netz |
| GET | `/api/health` | nur lesend | offen, Netz |
| GET | `/` | nur lesend | Netz |
| GET | `/setup` | nur lesend | Netz |
| GET | `/jobs.html` | nur lesend | Netz |
| MOUNT | `/static` | nur lesend | Netz |
| GET | `/docs` | nur lesend | Netz |
| GET | `/docs/oauth2-redirect` | nur lesend | Netz |
| GET | `/redoc` | nur lesend | Netz |
| GET | `/openapi.json` | nur lesend | Netz |
