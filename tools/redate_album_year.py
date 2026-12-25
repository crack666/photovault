"""Falsche Aufnahmetage im Index nachziehen: Albumjahr und unmoegliche Tage (#100).

Bis 24.12.2026 schlug das Jahr im Ordnernamen den Tag im Dateinamen: Ein Video
`VID_20260810_140212.mp4` in „Kroatien 2026“ steht am 1. Januar 2026. Seit #99
rechnet der Ingest das richtig, aber nur bei neu eingelesenen Dateien.

Dieses Werkzeug zieht den Bestand nach. Es aendert **nur den Index**: `date`,
`taken_at`, `date_source`, `date_confidence`, `caption_display` und danach den
Textvektor. Keine Datei wird geschrieben, verschoben oder umbenannt. Gerechnet
wird mit `FolderParser` und `Normalizer`, also genau wie im Ingest.

Angefasst wird ein Eintrag nur in zwei Faellen:

- **Albumjahr:** Sein Datum kommt aus dem Ordnernamen (`date_source=folder_name`),
  steht auf dem 1. Januar, und der Dateiname nennt einen anderen Tag desselben Jahres.
- **Unmoeglicher Tag:** `4351-00-01` oder `2025-19-29`, vor #47 aus der Uhrzeit im
  Dateinamen gelesen, oder ein Tag in der Zukunft. Er bekommt, was der Ingest heute
  ermittelt; nennt der Name keinen Tag, ist das das Albumjahr oder die Dateizeit.

Kameradaten (`exif`) und von Hand gesetzte Daten (`accepted`) bleiben immer.

    python -m tools.redate_album_year                      # Trockenlauf, nur Zahlen
    python -m tools.redate_album_year --apply              # Snapshot, Rueckweg-Datei, dann schreiben
    python -m tools.redate_album_year --undo DATEI         # Trockenlauf des Rueckwegs
    python -m tools.redate_album_year --undo DATEI --apply # alte Werte zurueck

Ausgegeben werden nur Zahlen, nie Datei- oder Albumnamen.
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from api.qdrant_util import PHOTOS, client
from ingest.folder_parser import FolderParser
from ingest.grounding import caption_display
from ingest.normalizer import Normalizer
from ingest.reembed import rebuild_text_vectors

QUELLE = "folder_name"
FELDER = ("date", "taken_at", "date_source", "date_confidence", "caption_display")
LESEN = [*FELDER, "file_path", "file_mtime", "file_ctime", "folder_name", "event_name",
         "location", "kind", "caption_de", "trashed_at"]
BATCH = 1024
STAPEL = 64
RUECKWEG = Path("data/rueckweg")


def unmoeglich(tag: str) -> bool:
    """Dieselbe Regel wie in der Ansicht „Fotos“ (#113). Ein blosses Jahr ist erlaubt."""
    if len(tag) == 4 and tag.isdigit():
        tag += "-01-01"
    try:
        return date.fromisoformat(tag[:10]) > date.today() + timedelta(days=1)
    except ValueError:
        return True


def grund(payload: dict) -> str | None:
    """Warum dieser Eintrag in Frage kommt: `unmoeglich`, `albumjahr` oder gar nicht."""
    tag, quelle = str(payload.get("date") or ""), payload.get("date_source")
    if not tag or not payload.get("file_path") or quelle in ("exif", "accepted"):
        return None
    if unmoeglich(tag):
        return "unmoeglich"
    return "albumjahr" if quelle == QUELLE and tag.endswith("-01-01") else None


def neu_gerechnet(payload: dict, parser: FolderParser | None = None) -> dict | None:
    """Die fuenf Felder, wie der heutige Ingest sie setzte -- oder None, wenn nichts zu tun ist."""
    warum = grund(payload)
    if not warum:
        return None
    hinweis = (parser or FolderParser()).parse(payload["file_path"])
    if warum == "albumjahr" and hinweis["date_hint_source"] != "filename":
        return None
    rec = SimpleNamespace(
        date=None, date_source=None, date_confidence=0.0, taken_at=None, exif_datetime=None,
        date_hint=hinweis["date_hint"], date_hint_source=hinweis["date_hint_source"],
        folder_name=payload.get("folder_name"), file_path=payload["file_path"],
        file_mtime=payload.get("file_mtime"), file_ctime=payload.get("file_ctime"))
    n = Normalizer()
    n._normalize_date(rec)
    n._set_taken_at(rec)
    if not rec.date:
        return None
    if warum == "albumjahr" and (rec.date_source != "filename" or rec.date[:4] != payload["date"][:4]
                                 or rec.date == payload["date"]):
        return None
    neu = {"date": rec.date, "taken_at": rec.taken_at, "date_source": rec.date_source,
           "date_confidence": rec.date_confidence}
    neu["caption_display"] = caption_display({**payload, **neu})
    return neu


def plan(qc, collection: str = PHOTOS) -> tuple[list[dict], collections.Counter]:
    """[{id, alt, neu}] und Zahlen. Liest nur."""
    schritte: list[dict] = []
    zahl: collections.Counter = collections.Counter()
    parser = FolderParser()
    offset = None
    while True:
        batch, offset = qc.scroll(collection_name=collection, limit=BATCH, offset=offset,
                                  with_payload=LESEN, with_vectors=False)
        for p in batch:
            pl = p.payload or {}
            zahl["eintraege"] += 1
            warum = grund(pl)
            zahl[warum] += bool(warum)
            neu = neu_gerechnet(pl, parser)
            if neu is None:
                continue
            zahl["umdatieren"] += 1
            zahl[f"neu_{warum}"] += 1
            zahl["tag_aus_namen"] += neu["date_source"] == "filename"
            zahl["videos" if pl.get("kind") == "video" else "fotos"] += 1
            zahl["mit_uhrzeit"] += not neu["taken_at"].endswith("T00:00:00Z")
            zahl["mit_beschreibung"] += bool(pl.get("caption_de"))
            zahl["mit_anlass"] += bool(pl.get("event_name"))
            zahl["im_papierkorb"] += bool(pl.get("trashed_at"))
            schritte.append({"id": str(p.id), "alt": {k: pl.get(k) for k in FELDER}, "neu": neu})
        if offset is None:
            return schritte, zahl


def snapshot(qc, collection: str = PHOTOS) -> str:
    """Sicherung in Qdrant selbst; ohne sie wird nicht geschrieben."""
    s = qc.create_snapshot(collection_name=collection, wait=True)
    liegt = {x.name: x.size for x in qc.list_snapshots(collection)}
    if not s or not liegt.get(s.name):
        raise RuntimeError("Qdrant-Snapshot fehlt oder ist leer, nichts geschrieben")
    return s.name


def rueckweg_schreiben(schritte: list[dict], ordner: Path) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    ziel = ordner / f"redate-{datetime.now():%Y-%m-%d_%H%M%S}.jsonl"
    with open(ziel, "x", encoding="utf-8") as f:
        for s in schritte:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    if rueckweg_lesen(ziel) != schritte:
        raise RuntimeError("Rueckweg-Datei nicht lesbar, nichts geschrieben")
    return ziel


def rueckweg_lesen(datei: Path) -> list[dict]:
    with open(datei, encoding="utf-8") as f:
        return [json.loads(z) for z in f if z.strip()]


def schreibe(qc, schritte: list[dict], von: str, nach: str, collection: str = PHOTOS,
             embedder=None) -> collections.Counter:
    """Setzt `nach`, aber nur wo der Index gerade noch `von` zeigt.

    Zwischen Plan und Schreiben kann ein Ingest laufen oder jemand ein Datum
    von Hand setzen; so ein Eintrag bleibt, wie er ist.
    """
    zahl: collections.Counter = collections.Counter()
    for i in range(0, len(schritte), STAPEL):
        stapel = schritte[i:i + STAPEL]
        jetzt = {str(p.id): p.payload or {} for p in qc.retrieve(
            collection_name=collection, ids=[s["id"] for s in stapel],
            with_payload=["date", "taken_at", "date_source"], with_vectors=False)}
        fertig = []
        for s in stapel:
            ist = jetzt.get(s["id"])
            if ist is None or any(ist.get(k) != s[von].get(k) for k in ("date", "taken_at", "date_source")):
                zahl["inzwischen_anders"] += 1
                continue
            qc.set_payload(collection_name=collection, payload=s[nach], points=[s["id"]], wait=True)
            fertig.append(s["id"])
        zahl["geschrieben"] += len(fertig)
        if fertig:
            v = rebuild_text_vectors(qc, fertig, collection=collection, embedder=embedder)
            zahl["textvektoren"] += v["updated"]
            zahl["textvektor_fehlt"] += v["failed"]
    return zahl


def vektoren_nachholen(qc, schritte: list[dict], collection: str = PHOTOS, embedder=None) -> dict:
    return rebuild_text_vectors(qc, [s["id"] for s in schritte], collection=collection, embedder=embedder)


def main(argv: list[str] | None = None, qc=None, embedder=None, ordner: Path = RUECKWEG) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="schreiben statt nur zaehlen")
    ap.add_argument("--undo", type=Path, metavar="DATEI", help="Rueckweg-Datei eines frueheren Laufs")
    ap.add_argument("--vektoren", type=Path, metavar="DATEI",
                    help="nur die Textvektoren dieser Rueckweg-Datei neu bauen (nach einem Ausfall)")
    ap.add_argument("--collection", default=PHOTOS)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.ERROR)  # Warnungen des Parsers nennen Pfade
    qc = qc or client()

    if args.vektoren:
        v = vektoren_nachholen(qc, rueckweg_lesen(args.vektoren), args.collection, embedder)
        print(f"Textvektoren neu: {v['updated']}, gescheitert: {v['failed']}")
        return 1 if v["failed"] else 0

    if args.undo:
        schritte, von, nach = rueckweg_lesen(args.undo), "neu", "alt"
        print(f"{len(schritte)} Eintraege in der Rueckweg-Datei.")
    else:
        schritte, zahl = plan(qc, args.collection)
        von, nach = "alt", "neu"
        print(f"{zahl['eintraege']} Eintraege im Index, {zahl['albumjahr']} stehen am 1. Januar ihres Albumjahrs, "
              f"{zahl['unmoeglich']} an einem unmoeglichen Tag.")
        print(f"{zahl['umdatieren']} werden umdatiert ({zahl['neu_albumjahr']} Albumjahr, {zahl['neu_unmoeglich']} unmoeglich): "
              f"{zahl['videos']} Videos, {zahl['fotos']} Fotos; {zahl['tag_aus_namen']} mit dem Tag aus dem Dateinamen, "
              f"{zahl['mit_uhrzeit']} mit Uhrzeit aus der Dateizeit.")
        print(f"Darunter {zahl['mit_beschreibung']} mit Beschreibung, {zahl['mit_anlass']} mit benanntem Anlass, "
              f"{zahl['im_papierkorb']} im Papierkorb.")
    if not args.apply:
        print("Trockenlauf, nichts geschrieben. --apply schreibt.")
        return 0
    if not schritte:
        print("Nichts zu tun.")
        return 0
    print(f"Snapshot: {snapshot(qc, args.collection)}")
    if not args.undo:
        print(f"Rueckweg: {rueckweg_schreiben(schritte, ordner)}")
    z = schreibe(qc, schritte, von, nach, args.collection, embedder)
    print(f"{z['geschrieben']} geschrieben, {z['inzwischen_anders']} inzwischen anders und unberuehrt, "
          f"{z['textvektoren']} Textvektoren neu, {z['textvektor_fehlt']} gescheitert.")
    if z["textvektor_fehlt"]:
        print("Textvektoren nachholen: --vektoren mit der Rueckweg-Datei.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
