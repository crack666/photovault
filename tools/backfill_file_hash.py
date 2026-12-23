"""`file_sha256` nachtragen, wo PhotoVault frueher ins EXIF geschrieben hat (#84).

Eine Beschreibung oder ein Datum im EXIF aendert die Bytes, `content_sha256`
bleibt aber der Stand beim Einlesen. Verschiebt jemand so eine Datei ausserhalb
von PhotoVault, erkennt `ingest/relocate.py: recognize_moved` sie nicht wieder,
und sie kommt als neues Foto ohne Namen und Notizen in den Index. Seit dem
23.12.2026 merkt sich jedes Schreiben mit Index den neuen Hash
(`ingest/identity.py: remember_file_hash`). Dieser Lauf holt es nach fuer

- Dateien, die davor geschrieben wurden, und
- Dateien, die `tools/exif_tz_fix.py` korrigiert hat: das arbeitet ohne Index.

Er hasht jede vorhandene Datei, deren Format PhotoVault beschreiben kann (JPEG,
TIFF), und setzt `file_sha256`, wo der Hash von dem abweicht, was die
Wiedererkennung heute benutzt. `content_sha256` bleibt: daran haengen die
Vorschaubilder. Dateien schreibt er nie. **Vor** einem Umzug laufen lassen --
liegt die Datei schon woanders, ist hier nichts mehr zu hashen.

Fotos ohne `content_sha256` ueberspringt er; dafuer ist `tools/backfill_hash.py`
da. Der Lauf ist unterbrechbar, liest beim naechsten Mal aber wieder alles:
dass eine Datei passt, steht nirgends.

    python -m tools.backfill_file_hash                # Trockenlauf, zaehlen
    python -m tools.backfill_file_hash --limit 500    # Stichprobe
    python -m tools.backfill_file_hash --apply        # in den Index schreiben
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections import Counter

from api.qdrant_util import PHOTOS, client
from ingest.exif_writer import WRITABLE_SUFFIXES
from ingest.identity import content_hash

FELDER = ["file_path", "content_sha256", "file_sha256"]

GLEICH = "Hash stimmt"
WEICHT_AB = "weicht ab"
NACHGETRAGEN = "nachgetragen"
INZWISCHEN = "inzwischen geaendert, uebersprungen"
FEHLT = "Datei nicht da"
UNLESBAR = "Datei nicht lesbar"
OHNE_HASH = "ohne content_sha256 (erst backfill_hash)"
FORMAT = "anderes Format (schreibt PhotoVault nie)"


def load(q, collection: str = PHOTOS) -> list[tuple[object, dict]]:
    """(Punkt-ID, Payload mit `FELDER`) fuer alle Fotos."""
    out, offset = [], None
    while True:
        batch, offset = q.scroll(collection_name=collection, limit=1024, offset=offset,
                                 with_payload=FELDER, with_vectors=False)
        out.extend((p.id, p.payload or {}) for p in batch)
        if offset is None:
            return out


def _ungeprueft(payload: dict) -> str | None:
    """Grund, diese Datei gar nicht erst zu lesen."""
    if os.path.splitext(payload.get("file_path") or "")[1].lower() not in WRITABLE_SUFFIXES:
        return FORMAT
    if not payload.get("content_sha256"):
        return OHNE_HASH
    return None


def _nachtragen(q, collection: str, punkt_id, payload: dict, h: str) -> str:
    """Nur schreiben, wenn der Punkt noch so aussieht wie beim Laden.

    Zwischen Laden und Schreiben liegen Minuten. Verschiebt oder beschreibt die
    laufende App das Foto in der Zeit, ist ihr Eintrag der neuere.
    """
    jetzt = q.retrieve(collection_name=collection, ids=[punkt_id],
                       with_payload=FELDER, with_vectors=False)
    if not jetzt or any((jetzt[0].payload or {}).get(f) != payload.get(f) for f in FELDER):
        return INZWISCHEN
    q.set_payload(collection_name=collection, payload={"file_sha256": h},
                  points=[punkt_id], wait=True)
    return NACHGETRAGEN


def run(q, apply: bool = False, limit: int = 0, sample: int = 5,
        collection: str = PHOTOS) -> Counter:
    tally: Counter = Counter()
    beispiele: list[str] = []
    offen = []
    for punkt_id, payload in load(q, collection):
        grund = _ungeprueft(payload)
        if grund:
            tally[grund] += 1
        else:
            offen.append((punkt_id, payload))
    if limit:
        offen = offen[:limit]

    print(f"{len(offen)} Dateien zu hashen", flush=True)
    t0 = time.time()
    for i, (punkt_id, payload) in enumerate(offen, 1):
        pfad = payload["file_path"]
        h = content_hash(pfad)
        if h is None:
            befund = UNLESBAR if os.path.exists(pfad) else FEHLT
        elif h == (payload.get("file_sha256") or payload["content_sha256"]):
            befund = GLEICH
        else:
            befund = _nachtragen(q, collection, punkt_id, payload, h) if apply else WEICHT_AB
            if len(beispiele) < sample:
                beispiele.append(pfad)
        tally[befund] += 1
        if i % 1000 == 0:
            rate = i / max(time.time() - t0, 0.001)
            print(f"  {i}/{len(offen)}  ({rate:.0f}/s, noch {(len(offen) - i) / rate / 60:.1f} min)",
                  flush=True)

    print("Angewandt:" if apply else "Trockenlauf:")
    for befund, n in tally.most_common():
        print(f"  {befund:<42} {n:6d}")
    for pfad in beispiele:
        print(f"    z. B. {pfad}")
    if not apply and tally[WEICHT_AB]:
        print(f"Mit --apply bekommen diese {tally[WEICHT_AB]} Fotos `file_sha256`.")
    return tally


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="file_sha256 in den Index schreiben. Ohne das nur zaehlen.")
    ap.add_argument("--limit", type=int, default=0, help="hoechstens so viele Dateien hashen")
    ap.add_argument("--sample", type=int, default=5, help="so viele abweichende Pfade nennen")
    args = ap.parse_args(argv)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    tally = run(client(), apply=args.apply, limit=args.limit, sample=args.sample)
    gelesen = tally[GLEICH] + tally[WEICHT_AB] + tally[NACHGETRAGEN] + tally[INZWISCHEN]
    if tally[FEHLT] and not gelesen:
        print("Keine einzige Datei gefunden -- ist das Archiv eingehaengt?")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
