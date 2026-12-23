"""Video-Gesichter: welche alten Kacheln zeigten den falschen Moment? (#90)

Bis 23.12.2026 legte `tools.thumbs --warm` Zuschnitte von Video-Gesichtern aus
dem Poster an statt aus dem Frame, auf dem das Gesicht sitzt. Wer danach
benannte, sah womoeglich jemand anderen als den, dessen Vektor den Namen bekam.

    python -m tools.video_kacheln messen --limit 100      Stichprobe (Dateien)
    python -m tools.video_kacheln messen                  alle
    python -m tools.video_kacheln reparieren              Trockenlauf
    python -m tools.video_kacheln reparieren --apply      Kacheln ersetzen
    python -m tools.video_kacheln reparieren --namen-loesen 3,7 --apply

`messen` liest nur: Index, Cache und Videos. Geschrieben werden zwei lokale
Dateien unter `data/` (nicht im Git): ein Bericht mit Punkt-IDs und eine
HTML-Seite mit Bildern und Namen der Verdachtsfaelle. Ausgegeben werden nur
Zahlen. Muss vor `tools.thumbs --prune` laufen, danach sind die alten Kacheln weg.

Wie gemessen wird: Ausschnitt aus dem Frame und aus dem Poster werden so
gerechnet wie damals und mit der alten Kachel verglichen. Bei falschen Kacheln
benannter Gesichter sucht der Gesichtsdetektor (Prozessor, nie Grafikkarte),
wer darauf zu sehen war, und der Vektor wird mit den uebrigen Gesichtern der
Person verglichen. Als Vergleich zaehlen nur Gesichter, deren Bild stimmte.

Grenze: Ob die Kachel beim Benennen wirklich auf dem Schirm war, steht
nirgends. Eine Gruppe wird auf einmal benannt; die Zahlen sind Obergrenzen.

`reparieren` benennt nichts um. `--namen-loesen` nimmt die Nummern von der
HTML-Seite, die der Mensch als falsch erkannt hat, und schickt genau diese
Gesichter ohne Namen zurueck zu „Wer ist das?".
"""
from __future__ import annotations

import argparse
import base64
import html
import io
import json
import logging
import os
import random
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from api.qdrant_util import FACES, client
from api.thumbs import CACHE_DIR, LEGACY_CACHE, _rel, _render, cache_keys, face_thumb
from ingest.face_matcher import MATCH_THRESHOLD
from ingest.media import is_video

logger = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
BERICHT = DATA / "video-kacheln.json"
SEITE = DATA / "video-kacheln.html"

PAD = 0.35
SIZE = 160
SIZES = (160, 320, 640, 1280)

#: Mittlere Abweichung je Farbwert (0-255), bis zu der zwei Kacheln dasselbe
#: Bild sind. Derselbe Weg liefert dasselbe JPEG; der Rest ist Spielraum fuer
#: eine andere ffmpeg- oder Pillow-Fassung.
TOLERANZ = 3.0

RICHTIG, GLEICH, POSTER = "richtig", "gleich", "poster"
UNKLAR, OHNE_KACHEL, UNLESBAR = "unklar", "ohne-kachel", "unlesbar"

#: Wer auf der falschen Kachel zu sehen war.
SELBE, ANDERE, NIEMAND = "dieselbe Person", "jemand anderes", "kein Gesicht erkannt"

PASST, AUSREISSER, OHNE_VERGLEICH = "passt", "ausreisser", "ohne-vergleich"


def alte_schluessel(g: dict) -> list[str]:
    """Unter diesen Schluesseln lag der Zuschnitt bis 23.12.2026 (`ss=`)."""
    return cache_keys(g["file_path"], g["box"], PAD, g.get("content_sha256"),
                      extra=f"ss={float(g.get('frame_ss') or 0.0)}")[1]


def alte_kacheln(g: dict, sizes=SIZES) -> list[Path]:
    return [p for basis in dict.fromkeys((CACHE_DIR, LEGACY_CACHE))
            for k in alte_schluessel(g) for s in sizes
            if (p := basis / _rel(k, s)).is_file()]


def lade(q, faces: str = FACES) -> tuple[list[dict], list[dict]]:
    """(Gesichter aus Videos, benannte Gesichter mit Vektor)."""
    videos, benannt, offset = [], [], None
    while True:
        batch, offset = q.scroll(
            collection_name=faces, limit=2048, offset=offset, with_vectors=True,
            with_payload=["file_path", "box", "content_sha256", "frame_ss",
                          "person_id", "person_name", "photo_id"],
        )
        for p in batch:
            g = {**(p.payload or {}), "id": str(p.id)}
            vec = np.asarray(p.vector, dtype=np.float32)
            g["vec"] = vec / (float(np.linalg.norm(vec)) or 1.0)
            pid = g.get("person_id")
            g["benannt"] = bool(pid) and not str(pid).startswith("_")
            if g["benannt"]:
                benannt.append(g)
            if g.get("file_path") and len(g.get("box") or []) == 4 and is_video(g["file_path"]):
                videos.append(g)
        if offset is None:
            return videos, benannt


def _pixel(data: bytes) -> np.ndarray:
    from PIL import Image

    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"), dtype=np.int16)


def abstand(a: np.ndarray, b: np.ndarray) -> float:
    return 255.0 if a.shape != b.shape else float(np.abs(a - b).mean())


def urteil(kachel: bytes, frame: bytes, poster: bytes) -> str:
    """Aus welchem der beiden Bilder stammt die Kachel?"""
    k, f, p = _pixel(kachel), _pixel(frame), _pixel(poster)
    if abstand(f, p) <= TOLERANZ:
        return GLEICH
    zu_frame, zu_poster = abstand(k, f), abstand(k, p)
    if min(zu_frame, zu_poster) > TOLERANZ:
        return UNKLAR
    return RICHTIG if zu_frame <= zu_poster else POSTER


def pruefe_datei(pfad: str, gesichter: list[dict]) -> dict[str, str]:
    """{Punkt-ID: Urteil} fuer alle Gesichter eines Videos."""
    from ingest.netfs import retry_io
    from ingest.video import frame_image, poster_image, poster_offset, probe

    out = {}
    offen: dict[float, list] = defaultdict(list)
    for g in gesichter:
        da = alte_kacheln(g, (SIZE,))
        if da:
            offen[float(g.get("frame_ss") or 0.0)].append((g, da[0]))
        else:
            out[g["id"]] = OHNE_KACHEL
    if not offen:
        return out
    try:
        dauer = retry_io(lambda: probe(pfad).get("duration"), what=pfad)
        poster_ss = round(poster_offset(dauer), 3)
        poster = None
        for ss, posten in offen.items():
            if ss == poster_ss:
                # Der erste Pruefpunkt der Gesichter ist der des Posters.
                out.update({g["id"]: GLEICH for g, _ in posten})
                continue
            if poster is None:
                poster = retry_io(lambda: poster_image(pfad, dauer), what=pfad)
            frame = retry_io(lambda ss=ss: frame_image(pfad, ss), what=pfad)
            for g, kachel in posten:
                aus_frame, _ = _render(pfad, SIZE, g["box"], PAD, image=frame)
                aus_poster, _ = _render(pfad, SIZE, g["box"], PAD, image=poster)
                out[g["id"]] = urteil(kachel.read_bytes(), aus_frame, aus_poster)
    except Exception as e:
        logger.debug("%s nicht pruefbar: %s", pfad, e)
        for g in gesichter:
            out.setdefault(g["id"], UNLESBAR)
    return out


def _im_ausschnitt(gesicht: list, box: list) -> float:
    """Flaeche eines erkannten Gesichts, wenn seine Mitte im Zuschnitt liegt."""
    x1, y1, x2, y2 = box
    px, py = (x2 - x1) * PAD, (y2 - y1) * PAD
    a, b, c, d = gesicht
    mx, my = (a + c) / 2, (b + d) / 2
    drin = x1 - px <= mx <= x2 + px and y1 - py <= my <= y2 + py
    return float((c - a) * (d - b)) if drin else 0.0


def wer_war_zu_sehen(g: dict, embedder) -> np.ndarray | None:
    """Vektor des Gesichts, das die falsche Kachel zeigte."""
    from ingest.video import poster_image

    fund = embedder.process(g["file_path"], image=poster_image(g["file_path"]))
    if fund.get("error"):
        raise RuntimeError(fund["error"])
    drin = [(f, _im_ausschnitt(f["box"], g["box"])) for f in fund.get("faces") or []]
    drin = [x for x in drin if x[1] > 0]
    if not drin:
        return None
    vec = np.asarray(max(drin, key=lambda x: x[1])[0]["embedding"], dtype=np.float32)
    return vec / (float(np.linalg.norm(vec)) or 1.0)


class Vergleich:
    """Benannte Gesichter, deren Bild beim Benennen stimmte."""

    def __init__(self, benannt: list[dict], ausser: set[str]):
        gut = [g for g in benannt if g["id"] not in ausser]
        self.mat = np.stack([g["vec"] for g in gut]) if gut else np.zeros((0, 1), np.float32)
        self.person = np.array([str(g["person_id"]) for g in gut])
        self.foto = np.array([str(g.get("photo_id")) for g in gut])

    def naechste(self, vec: np.ndarray, g: dict) -> tuple[float | None, float | None]:
        """Groesste Aehnlichkeit zur eigenen und zu irgendeiner anderen Person.

        Dasselbe Video zaehlt nicht mit, sonst belegte ein Name sich selbst."""
        if not len(self.mat):
            return None, None
        sims = self.mat @ vec
        fremd = self.foto != str(g.get("photo_id"))
        eigen = self.person == str(g["person_id"])
        a, b = sims[eigen & fremd], sims[~eigen & fremd]
        return (float(a.max()) if len(a) else None, float(b.max()) if len(b) else None)


def name_urteil(eigen: float | None, andere: float | None) -> str:
    if eigen is None:
        return OHNE_VERGLEICH
    if eigen < MATCH_THRESHOLD or (andere is not None and andere > eigen):
        return AUSREISSER
    return PASST


def messen(q, limit: int = 0, arbeiter: int = 4, embedder=None, seed: int = 0) -> dict:
    videos, benannt = lade(q)
    je_datei = defaultdict(list)
    for g in videos:
        je_datei[g["file_path"]].append(g)
    dateien = sorted(je_datei)
    if limit and limit < len(dateien):
        dateien = random.Random(seed).sample(dateien, limit)
    print(f"{len(videos)} Video-Gesichter in {len(je_datei)} Dateien, geprueft werden "
          f"{len(dateien)} Dateien.", flush=True)

    urteile: dict[str, str] = {}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, arbeiter)) as pool:
        laeufe = pool.map(lambda d: pruefe_datei(d, je_datei[d]), dateien)
        for i, teil in enumerate(laeufe, 1):
            urteile.update(teil)
            if i % 50 == 0:
                rate = i / max(time.time() - t0, 0.001)
                print(f"  {i}/{len(dateien)}, noch {(len(dateien) - i) / rate / 60:.0f} min",
                      flush=True)

    geprueft = [g for g in videos if g["id"] in urteile]
    # Nur was nachweislich stimmte, darf einen Namen belegen. Standbilder
    # hatten den Fehler nie; bei einer Stichprobe zaehlt der ungepruefte Rest
    # der Videos deshalb nicht mit.
    ausser = {g["id"] for g in videos if urteile.get(g["id"]) not in (RICHTIG, GLEICH)}
    vergleich = Vergleich(benannt, ausser)
    kontrolle = Counter(
        name_urteil(*vergleich.naechste(g["vec"], g)) for g in geprueft
        if g["benannt"] and urteile[g["id"]] in (RICHTIG, GLEICH))

    zeilen = []
    for g in geprueft:
        if urteile[g["id"]] != POSTER:
            continue
        zeile = {"id": g["id"], "benannt": g["benannt"]}
        if g["benannt"]:
            eigen, andere = vergleich.naechste(g["vec"], g)
            zeile.update(person_id=g["person_id"], name=name_urteil(eigen, andere),
                         eigen=eigen, andere=andere)
            if embedder is not None:
                _sieh_nach(zeile, g, embedder, vergleich)
        zeilen.append(zeile)

    verdacht = [z for z in zeilen if z["benannt"] and ist_verdacht(z)]
    verdacht.sort(key=lambda z: (z["name"] != AUSREISSER, z["eigen"] or 0.0, z["id"]))
    for nr, z in enumerate(verdacht, 1):
        z["nr"] = nr
    return {"dateien": len(dateien), "vollstaendig": len(dateien) == len(je_datei),
            "kacheln": dict(Counter(urteile.values())),
            "kacheln_benannt": dict(Counter(urteile[g["id"]] for g in geprueft if g["benannt"])),
            "kontrolle": dict(kontrolle), "falsch": zeilen}


def _sieh_nach(zeile: dict, g: dict, embedder, vergleich: Vergleich) -> None:
    try:
        gesehen = wer_war_zu_sehen(g, embedder)
    except Exception as e:
        logger.debug("%s: Erkennung gescheitert: %s", g["id"], e)
        return
    if gesehen is None:
        zeile["zu_sehen"] = NIEMAND
        return
    zeile["zu_sehen"] = SELBE if float(gesehen @ g["vec"]) >= MATCH_THRESHOLD else ANDERE
    zeile["gesehen_eigen"] = vergleich.naechste(gesehen, g)[0]


def ist_verdacht(z: dict) -> bool:
    """Koennte der Name vom falschen Bild stammen?

    Ja, wenn der Vektor nicht zur Person passt, oder sich das nicht pruefen
    laesst -- ausser auf der Kachel war ohnehin derselbe Mensch.
    """
    return z["name"] != PASST and z.get("zu_sehen") != SELBE


def drucke(b: dict) -> None:
    n = sum(b["kacheln"].values())
    print(f"\n{'Alte Kachel':<24} {'alle':>7} {'benannt':>8}")
    for art in (GLEICH, RICHTIG, POSTER, UNKLAR, OHNE_KACHEL, UNLESBAR):
        print(f"{art:<24} {b['kacheln'].get(art, 0):7d} {b['kacheln_benannt'].get(art, 0):8d}")
    print(f"{'zusammen':<24} {n:7d} {sum(b['kacheln_benannt'].values()):8d}")
    benannt = [z for z in b["falsch"] if z["benannt"]]
    print(f"\nBenannt trotz falscher Kachel: {len(benannt)}")
    for feld in ("name", "zu_sehen"):
        for wert, k in Counter(z.get(feld, "nicht geprueft") for z in benannt).most_common():
            print(f"  {feld:<9} {wert:<24} {k:5d}")
    k = b["kontrolle"]
    print(f"Zum Vergleich, richtige Kachel: {k.get(AUSREISSER, 0)} Ausreisser "
          f"von {sum(k.values())}")
    print(f"Verdacht (Name womoeglich vom falschen Bild): {sum('nr' in z for z in benannt)}")


def seite(q, b: dict) -> str:
    """Die Verdachtsfaelle zum Ansehen: was zu sehen war, was gemeint ist."""
    from ingest.video import frame_image

    def bild(data: bytes) -> str:
        return f'<img src="data:image/jpeg;base64,{base64.b64encode(data).decode()}">'

    karten = []
    faelle = sorted((z for z in b["falsch"] if "nr" in z), key=lambda z: z["nr"])
    for z, g in _aktuelle(q, faelle):
        if g is None:
            continue
        alt = alte_kacheln(g, (SIZE,))
        try:
            neu, _ = _render(g["file_path"], SIZE, g["box"], PAD,
                             image=frame_image(g["file_path"], float(g.get("frame_ss") or 0.0)))
        except Exception as e:
            logger.debug("%s: %s", z["id"], e)
            neu = None
        karten.append(
            f"<div class=k><b>{z['nr']}. {html.escape(str(g.get('person_name')))}</b><p>"
            f"<figure>{bild(alt[0].read_bytes()) if alt else ''}<figcaption>war zu sehen"
            f"</figcaption></figure><figure>{bild(neu) if neu else 'nicht lesbar'}"
            f"<figcaption>trägt den Namen</figcaption></figure></div>")
    return ("<!doctype html><meta charset=utf-8><title>Video-Gesichter prüfen</title><style>"
            "body{font:16px sans-serif;margin:2em}.k{display:inline-block;margin:.5em;padding:.8em;"
            "border:1px solid #999;vertical-align:top}figure{display:inline-block;margin:.3em}"
            "</style><h1>Stimmt der Name beim rechten Bild?</h1><p>Links das falsche Bild, das beim "
            "Benennen womöglich zu sehen war. Rechts das Gesicht, an dem der Name hängt. "
            "Die Nummern notieren, bei denen der Name <b>rechts</b> falsch ist.</p>"
            + "".join(karten))


def _aktuelle(q, zeilen: list[dict]):
    """Zeilen des Berichts mit dem Stand, der jetzt im Index steht."""
    da = {}
    for i in range(0, len(zeilen), 256):
        for p in q.retrieve(collection_name=FACES, ids=[z["id"] for z in zeilen[i:i + 256]],
                            with_payload=True, with_vectors=False):
            da[str(p.id)] = {**(p.payload or {}), "id": str(p.id)}
    return [(z, da.get(z["id"])) for z in zeilen]


def reparieren(q, b: dict, apply: bool = False, loesen: set[int] = frozenset(),
               sicherung: Path | None = None) -> Counter:
    """Falsche Kacheln ersetzen und freigegebene Namen loesen.

    Erst die richtige Kachel, dann faellt die falsche: bricht der Lauf ab oder
    ist das Archiv weg, bleibt das alte Bild als Beleg liegen.
    """
    bekannt = {z["nr"] for z in b["falsch"] if "nr" in z}
    if loesen - bekannt:
        raise SystemExit(f"Nicht im Bericht: {sorted(loesen - bekannt)}")
    zahl: Counter = Counter()
    frei = []
    for z, g in _aktuelle(q, b["falsch"]):
        if g is None:
            zahl["Gesicht nicht mehr im Index"] += 1
            continue
        if z.get("nr") in loesen:
            if g.get("person_id") == z["person_id"]:
                frei.append(g)
            else:
                zahl["Name inzwischen geaendert, bleibt"] += 1
        alt = alte_kacheln(g)
        if not alt:
            zahl["Kachel schon ersetzt"] += 1
            continue
        if apply:
            try:
                face_thumb(g["file_path"], g["box"], g.get("frame_ss"), size=SIZE, pad=PAD,
                           content_hash=g.get("content_sha256"))
                for p in alt:
                    p.unlink(missing_ok=True)
            except Exception as e:
                logger.debug("%s: %s", z["id"], e)
                zahl["Video nicht lesbar, nichts angefasst"] += 1
                continue
        zahl["Kachel ersetzt" if apply else "Kachel zu ersetzen"] += 1
    zahl["Name geloest" if apply else "Name zu loesen"] = len(frei)
    if apply and frei:
        from api.routes.persons import AssignRequest, unassign_faces

        ziel = sicherung or DATA / f"video-kacheln-namen-{time.strftime('%Y%m%d-%H%M%S')}.json"
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_text(json.dumps(
            [{k: g.get(k) for k in ("id", "person_id", "person_name")} for g in frei],
            ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Vorherige Namen gesichert: {ziel}")
        unassign_faces(AssignRequest(face_ids=[g["id"] for g in frei]))
    print("Angewandt:" if apply else "Trockenlauf, nichts geschrieben:")
    for was, n in zahl.items():
        print(f"  {was:<40} {n:6d}")
    return zahl


def _nummern(text: str) -> set[int]:
    return {int(x) for x in text.replace(" ", "").split(",") if x}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bericht", type=Path, default=BERICHT)
    sub = ap.add_subparsers(dest="was", required=True)
    m = sub.add_parser("messen", help="nur lesen und zaehlen")
    m.add_argument("--limit", type=int, default=0, help="Stichprobe: so viele Videodateien")
    m.add_argument("--arbeiter", type=int, default=4, help="gleichzeitige Dateien")
    m.add_argument("--ohne-erkennung", action="store_true",
                   help="nicht nachsehen, wer auf der falschen Kachel war")
    m.add_argument("--seite", type=Path, default=SEITE)
    r = sub.add_parser("reparieren", help="ohne --apply nur ein Trockenlauf")
    r.add_argument("--apply", action="store_true")
    r.add_argument("--namen-loesen", type=_nummern, default=set(), metavar="3,7",
                   help="Nummern von der HTML-Seite, deren Name falsch ist")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    if args.was == "reparieren":
        if not args.bericht.is_file():
            print("Kein Bericht -- erst `messen`.")
            return 1
        b = json.loads(args.bericht.read_text(encoding="utf-8"))
        reparieren(client(), b, apply=args.apply, loesen=args.namen_loesen)
        return 0

    embedder = None
    if not args.ohne_erkennung:
        from ingest.face_embedder import FaceEmbedder

        embedder = FaceEmbedder(os.environ.get(
            "MODEL_DIR", str(Path.home() / ".cache" / "photovault-models")), cpu=True)
    q = client()
    b = messen(q, limit=args.limit, arbeiter=args.arbeiter, embedder=embedder)
    drucke(b)
    args.bericht.parent.mkdir(parents=True, exist_ok=True)
    args.bericht.write_text(json.dumps(b, indent=1), encoding="utf-8")
    args.seite.write_text(seite(q, b), encoding="utf-8")
    print(f"\nBericht: {args.bericht}\nSeite:   {args.seite}  (Bilder und Namen, bleibt lokal)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
