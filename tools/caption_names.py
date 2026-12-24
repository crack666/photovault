"""Welche Beschreibungen nennen jemanden, der auf keinem Gesicht des Fotos steht?

Ab 24.12.2026 merkt sich das jede Namensaenderung selbst (`caption_stale`,
siehe `ingest/caption_names.py`). Dieses Werkzeug zaehlt, was vorher entstanden
ist. Ausgegeben werden nur Zahlen; `--beispiele` schreibt Einzelfaelle mit Namen
in eine lokale Datei, die nicht ins Git gehoert.

    python -m tools.caption_names                          nur zaehlen
    python -m tools.caption_names --beispiele data/x.json
    python -m tools.caption_names --apply                  als veraltet markieren

`--apply` aendert keinen Satz. Es markiert ihn; der naechste Lauf von
`ingest.caption_pass` beschreibt die Fotos neu (ausser von Hand geschriebene).

Ein Name im Ordner oder in der Serie ("Majas Geburtstag") darf im Satz stehen,
ohne dass die Person zu sehen ist. Solche Faelle zaehlen getrennt und werden
nicht markiert. Ebenso Bilder ohne erkanntes Gesicht: dort steht der Name meist
im Bild selbst, auf einem Brief oder in einem Chat. Gezaehlt werden volle Namen; ein Vorname allein kann auch ein
anderer Mensch sein und steht als eigene, schwaechere Zahl daneben.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from api.qdrant_util import FACES, PHOTOS, client
from ingest.caption_names import STALE, _muster, _vorname, nennt
from ingest.reembed import rebuild_text_vectors

FALSCH, ANLASS = "voller Name", "Name steht in Ordner oder Serie"
OHNE_GESICHT, VORNAME = "Bild ohne Gesicht (Brief, Chat)", "nur ein Vorname"
FELDER = ["caption_de", "caption_locked", "caption_source", STALE, "person_names",
          "folder_name", "event_name", "folder_people", "file_path",
          "face_count"]


def _scroll(q, collection: str, felder: list[str]):
    offset = None
    while True:
        batch, offset = q.scroll(collection_name=collection, limit=1024, offset=offset,
                                 with_payload=felder, with_vectors=False)
        for p in batch:
            yield p.id, p.payload or {}
        if offset is None:
            return


def alle_namen(q) -> list[str]:
    return sorted({pl["person_name"] for _, pl in _scroll(q, FACES, ["person_id", "person_name"])
                   if pl.get("person_name") and not str(pl.get("person_id") or "_").startswith("_")})


def pruefe(payload: dict, namen: list[str]) -> tuple[str, list[str]] | None:
    """(Art, Namen) fuer einen Satz, der jemanden nennt, der nicht drauf ist."""
    text = payload.get("caption_de")
    if not text:
        return None
    da = payload.get("person_names") or []
    fremd = [n for n in namen if n not in da and _muster(n).search(text)]
    anlass = " ".join([str(payload.get("folder_name") or ""), str(payload.get("event_name") or ""),
                       *map(str, payload.get("folder_people") or [])])
    if fremd:
        falsch = [n for n in fremd if not _muster(n).search(anlass)
                  and not (_vorname(n) and _muster(_vorname(n)).search(anlass))]
        if falsch and not payload.get("face_count"):
            return OHNE_GESICHT, falsch
        return (FALSCH, falsch) if falsch else (ANLASS, fremd)
    vorn = [n for n in namen if n not in da and nennt(text, n, da)
            and not _muster(_vorname(n)).search(anlass)]
    return (VORNAME, vorn) if vorn else None


def run(q, apply: bool = False, beispiele: Path | None = None, n: int = 10) -> Counter:
    namen = alle_namen(q)
    zahl: Counter = Counter()
    faelle, muster = [], []
    for pid, pl in _scroll(q, PHOTOS, FELDER):
        zahl["Beschreibungen"] += bool(pl.get("caption_de"))
        fund = pruefe(pl, namen)
        if not fund:
            continue
        art, wer = fund
        zahl[art] += 1
        if art != FALSCH:
            continue
        zahl["  davon von Hand geschrieben"] += bool(pl.get("caption_locked"))
        zahl["  davon ohne jeden Namen am Foto"] += not pl.get("person_names")
        faelle.append((pid, wer, pl))
    # Quer durch den Bestand, nicht zehnmal dasselbe Album.
    for pid, wer, pl in faelle[::max(1, len(faelle) // max(1, n))][:n]:
        muster.append({"id": str(pid), "datei": pl.get("file_path"), "im_satz": wer,
                       "am_foto": pl.get("person_names") or [], "satz": pl["caption_de"]})
    if beispiele:
        beispiele.parent.mkdir(parents=True, exist_ok=True)
        beispiele.write_text(json.dumps({"zahlen": zahl, "beispiele": muster},
                                        ensure_ascii=False, indent=1), encoding="utf-8")
    if apply:
        offen = [(pid, wer) for pid, wer, pl in faelle if pl.get(STALE) != wer]
        for pid, wer in offen:
            q.set_payload(collection_name=PHOTOS, payload={STALE: wer}, points=[pid], wait=True)
        # Damit die Suche den alten Namen nicht mehr findet.
        rebuild_text_vectors(q, [pid for pid, _ in offen], collection=PHOTOS)
        zahl["markiert"] = len(offen)
    return zahl


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="als veraltet markieren")
    ap.add_argument("--beispiele", type=Path, help="Einzelfaelle hierhin (enthaelt Namen)")
    args = ap.parse_args(argv)
    for was, k in run(client(), apply=args.apply, beispiele=args.beispiele).items():
        print(f"{was:<36} {k:6d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
