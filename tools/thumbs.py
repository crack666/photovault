"""Den Vorschaubild-Cache ansehen, aufraeumen, umziehen, fuellen.

Der Cache ist der Grund, warum der Atlas schnell ist: nach dem ersten Zoom
werden die Originale nicht mehr geholt. 14.593 Fotos belegen darin rund
295 MB gegen 17,5 GB Originale -- Faktor 61.

Drei Dinge, die man daran tun will:

*Nachsehen.* Wo liegt er, wie gross ist er, wieviel davon ist Muell.

*Aufraeumen.* Der Schluessel ist der Dateipfad (`sha256(pfad)`). Wird ein
Foto verschoben oder geloescht, passt der Schluessel nicht mehr -- die alten
Kacheln bleiben liegen. Gemessen: 14.855 Waisen, 94,5 MB.

*Fuellen.* Vor einem Lauf soll dastehen, was er kostet, nicht danach.

    python -m tools.thumbs                  nachsehen
    python -m tools.thumbs --prune          Waisen loeschen
    python -m tools.thumbs --move           vom alten Ort herueberschieben
    python -m tools.thumbs --warm           fehlende erzeugen
    python -m tools.thumbs --warm --sizes 160,320
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import shutil
import sys
from pathlib import Path

from api.qdrant_util import FACES, PHOTOS, client
from api.thumbs import CACHE_DIR, LEGACY_CACHE, frame_extra, get_thumb

logger = logging.getLogger(__name__)

#: Diese beiden braucht die Karte. 640 und 1280 entstehen bei Bedarf --
#: 1280 fuer alle waere 2,4 GB fuer eine Ansicht, die man je Foto einmal
#: aufmacht.
ATLAS_SIZES = (160, 320)

MB = 1048576


def indexed_paths(q) -> list[str]:
    out, offset = [], None
    while True:
        batch, offset = q.scroll(
            collection_name=PHOTOS, limit=1024,
            with_payload=["file_path"], with_vectors=False, offset=offset,
        )
        out.extend((p.payload or {}).get("file_path") or "" for p in batch)
        if offset is None:
            return [p for p in out if p]


def digest(path: str) -> str:
    return hashlib.sha256(path.encode("utf-8")).hexdigest()


#: Der Wert, mit dem die Oberflaeche Gesichtsausschnitte anfordert. Ein
#: anderer `pad` erzeugt einen anderen Schluessel; nur diesen einen koennen
#: wir zuordnen, und nur diesen fordert die Oberflaeche.
FACE_PAD = 0.35


#: Steht in `gueltig`, wenn die Gesichter nicht zu Ende gelesen wurden.
UNVOLLSTAENDIG = "unvollstaendig"


def cache_soll(q, faces: str = FACES) -> tuple[list[tuple[str, list[str]]], set[str]]:
    """Welche Cache-Schluessel zu lebenden Daten gehoeren.

    Zurueck kommt (`je_foto`, `gueltig`):

    *`je_foto`* ist je Foto (Schreib-Digest, Such-Digests) -- dieselbe
    Reihenfolge wie in `api.thumbs.cache_keys`, also Inhalt vor Pfad.
    Daraus entsteht "vorhanden" und "fehlt", und zwar *je Foto*: ein Foto
    mit zwei moeglichen Schluesseln fehlt nicht zweimal.

    *`gueltig`* ist alles, was einem lebenden Foto oder Gesicht zuzuordnen
    ist. Was nicht darin steht, gehoert zu nichts mehr -- das und nur das
    ist eine Waise.

    Diese Funktion gab es vorher nicht, und ihr Fehlen war teuer. Der
    Bericht rechnete in `digest(file_path)`, also im Schluessel *vor* Stufe
    3. Nach der Umbenennung auf den Inhalts-Hash passte kein einziger
    Schluessel mehr: 29.068 arbeitende Kacheln standen als "verwaist",
    295 MB, und `--prune` haette den ganzen Cache geloescht -- gefolgt von
    `--warm`, das 14.593 Originale wieder ueber das Netzlaufwerk geholt
    haette.

    Gesichter stehen aus demselben Grund darin, nur schon laenger: ihr
    Schluessel enthaelt den Kasten (`cache_keys(..., box=...)`), also war er
    dem Bericht nie bekannt. Sie liegen bei 320 px, mitten im betrachteten
    Bereich, und wurden bei jedem `--prune` mitgeloescht.
    """
    from api.thumbs import cache_keys
    from ingest.media import is_video

    je_foto = []
    gueltig: set[str] = set()

    offset = None
    while True:
        batch, offset = q.scroll(
            collection_name=PHOTOS, limit=1024, offset=offset,
            with_payload=["file_path", "content_sha256"], with_vectors=False,
        )
        for p in batch:
            pl = p.payload or {}
            fp = pl.get("file_path")
            if not fp:
                continue
            schreib, suchen = cache_keys(fp, None, 0.35, pl.get("content_sha256"))
            such_d = [digest(k) for k in suchen]
            je_foto.append((digest(schreib), such_d))
            gueltig.update(such_d)
        if offset is None:
            break

    offset = None
    while True:
        try:
            batch, offset = q.scroll(
                collection_name=faces, limit=1024, offset=offset,
                with_payload=["file_path", "box", "content_sha256", "frame_ss"],
                with_vectors=False,
            )
        except Exception as e:
            # Der Bericht soll trotzdem laufen, aber was hier fehlt, ist keine
            # Waise (`report`).
            logger.warning("Gesichter nicht lesbar: %s", e)
            gueltig.add(UNVOLLSTAENDIG)
            break
        for p in batch:
            pl = p.payload or {}
            fp, box = pl.get("file_path"), pl.get("box")
            if not fp or not box or len(box) != 4:
                continue
            # Ein Gesicht auf einem Video-Frame traegt den Zeitpunkt im
            # Schluessel (`frame_extra`), sonst schnitte die Route das Poster an.
            # Ohne das hier zaehlte jeder solche Zuschnitt als Waise.
            extra = None
            if pl.get("frame_ss") is not None or is_video(fp):
                extra = frame_extra(pl.get("frame_ss"))
            _, suchen = cache_keys(fp, box, FACE_PAD, pl.get("content_sha256"), extra=extra)
            gueltig.update(digest(k) for k in suchen)
        if offset is None:
            break

    return je_foto, gueltig


def zaehle(hier: dict, je_foto, gueltig: set[str]) -> dict:
    """Eine Groesse auszaehlen: vorhanden, fehlend, doppelt, verwaist."""
    gut, fehlt, belegt = {}, set(), set()
    for schreib_d, such_d in je_foto:
        treffer = next((d for d in such_d if d in hier), None)
        if treffer is None:
            fehlt.add(schreib_d)
            continue
        gut[treffer] = hier[treffer]
        belegt.add(treffer)
        # Die restlichen Such-Schluessel dieses Fotos liegen ggf. auch noch
        # da -- Reste aus der Zeit vor der Umbenennung.
        belegt.update(d for d in such_d if d in hier)
    doppelt = {d: v for d, v in hier.items()
               if d in belegt and d not in gut}
    muell = {d: v for d, v in hier.items() if d not in gueltig}
    return {"gut": gut, "fehlt": fehlt, "doppelt": doppelt, "muell": muell}


def scan(base: Path, sizes) -> dict[int, dict[str, tuple[Path, int]]]:
    """{groesse: {digest: (Pfad, Bytes)}} -- was im Cache liegt."""
    out = {s: {} for s in sizes}
    if not base.is_dir():
        return out
    for f in base.rglob("*.jpg"):
        name = f.name
        if "_" not in name:
            continue
        dig, _, rest = name.partition("_")
        try:
            size = int(rest.removesuffix(".jpg"))
        except ValueError:
            continue
        if size not in out:
            continue
        try:
            out[size][dig] = (f, f.stat().st_size)
        except OSError:
            pass
    return out


def report(sizes) -> dict:
    q = client()
    je_foto, gueltig = cache_soll(q)
    da = scan(CACHE_DIR, sizes)
    alt = scan(LEGACY_CACHE, sizes) if LEGACY_CACHE != CACHE_DIR else {s: {} for s in sizes}

    print(f"Cache:      {CACHE_DIR}")
    if any(alt.values()):
        print(f"alter Ort:  {LEGACY_CACHE}   (wird beim Lesen noch benutzt)")
    print(f"Fotos im Index: {len(je_foto)}")
    print()
    print(f"{'px':>5} {'vorhanden':>10} {'MB':>8} {'fehlt':>7} {'doppelt':>8} "
          f"{'verwaist':>9} {'MB':>8}")
    # Wer nicht weiss, was gilt, wirft nichts weg: ein Zeitablauf bei den
    # Gesichtern machte bis 23.12.2026 jeden Zuschnitt zur Waise, ein leerer
    # Index den ganzen Cache.
    unklar = UNVOLLSTAENDIG in gueltig or not je_foto
    if unklar:
        print("Index leer oder nicht vollstaendig lesbar -- nichts gilt als verwaist.")
    zus = {"missing": {}, "orphans": {}, "dupes": {}, "bytes_orphan": 0,
           "bytes_used": 0, "avg": {}}
    doppelt_ges = 0
    for s in sizes:
        hier = da[s] | alt[s]        # neuer Ort gewinnt nicht, wir zaehlen nur
        z = zaehle(hier, je_foto, gueltig)
        gut, muell, fehlt, doppelt = z["gut"], z["muell"], z["fehlt"], z["doppelt"]
        if unklar:
            muell = {}
        b_gut = sum(v[1] for v in gut.values())
        b_muell = sum(v[1] for v in muell.values()) + sum(v[1] for v in doppelt.values())
        zus["missing"][s] = fehlt
        zus["orphans"][s] = muell | doppelt   # beides ist wegwerfbar
        zus["dupes"][s] = doppelt
        zus["bytes_orphan"] += b_muell
        zus["bytes_used"] += b_gut
        doppelt_ges += len(doppelt)
        # Mittelwert je Groesse, aus den vorhandenen dieser Groesse. Vorher
        # stand hier der Gesamtverbrauch geteilt durch die Zahl im *neuen*
        # Verzeichnis -- das ist leer, und die Schaetzung meldete 34 GB fuer
        # 118 Kacheln.
        zus["avg"][s] = b_gut / len(gut) if gut else 0
        print(f"{s:5d} {len(gut):10d} {b_gut/MB:8.1f} {len(fehlt):7d} "
              f"{len(doppelt):8d} {len(muell):9d} {b_muell/MB:8.1f}")
    # Was sonst noch im Verzeichnis liegt. Ohne diese Zeile wundert man
    # sich, warum nach --prune immer noch mehr belegt ist als "gebraucht":
    # die Grossansicht (1280) zaehlt hier nicht mit.
    rest_n = rest_b = 0
    for basis in {CACHE_DIR, LEGACY_CACHE}:
        if not basis.is_dir():
            continue
        for f in basis.rglob("*.jpg"):
            dig, _, rn = f.name.partition("_")
            try:
                if int(rn.removesuffix(".jpg")) in sizes:
                    continue
            except ValueError:
                pass
            rest_n += 1
            try:
                rest_b += f.stat().st_size
            except OSError:
                pass

    print()
    print(f"gebraucht: {zus['bytes_used']/MB:.0f} MB   verwaist: {zus['bytes_orphan']/MB:.0f} MB")
    if rest_n:
        print(f"dazu {rest_n} Kacheln anderer Groessen ({rest_b/MB:.0f} MB) -- "
              f"Grossansicht, hier nicht betrachtet.")
        print("            --sizes 160,320,640,1280 nimmt sie mit hinein.")
    if doppelt_ges:
        print(f"doppelt:   {doppelt_ges} Kacheln liegen zusaetzlich unter ihrem "
              f"alten Pfad-Schluessel")
        print("            (Rest der Umbenennung; --prune raeumt sie mit weg).")
    if zus["bytes_orphan"] > 0:
        print("            --prune gibt den verwaisten Platz frei.")
    fehlend = sum(len(v) for v in zus["missing"].values())
    if fehlend:
        kosten = sum(len(zus["missing"][s]) * zus["avg"][s] for s in sizes)
        print(f"fehlend:   {fehlend} Kacheln, geschaetzt {kosten/MB:.1f} MB")
        print("            --warm erzeugt sie.")
    return zus


def prune(zus) -> int:
    weg = 0
    frei = 0
    for _s, muell in zus["orphans"].items():
        for f, b in muell.values():
            try:
                f.unlink()
                weg += 1
                frei += b
            except OSError as e:
                logger.debug("nicht loeschbar: %s (%s)", f, e)
    print(f"{weg} verwaiste Kacheln entfernt, {frei/MB:.0f} MB frei.")
    return weg


def move() -> int:
    """Vom alten Ort in den neuen schieben, statt neu zu rechnen."""
    if LEGACY_CACHE == CACHE_DIR or not LEGACY_CACHE.is_dir():
        print("Nichts umzuziehen.")
        return 0
    n = 0
    for f in LEGACY_CACHE.rglob("*.jpg"):
        ziel = CACHE_DIR / f.relative_to(LEGACY_CACHE)
        if ziel.exists():
            f.unlink()
            continue
        ziel.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(f), str(ziel))
            n += 1
        except OSError as e:
            logger.warning("konnte %s nicht verschieben: %s", f, e)
    print(f"{n} Kacheln nach {CACHE_DIR} verschoben.")
    return n


def rekey(sizes) -> int:
    """Vorhandene Kacheln vom Pfad- auf den Inhalts-Schluessel umbenennen.

    Stufe 3 stellt den Cache-Schluessel um. Ohne diesen Lauf lesen alte
    Kacheln weiter (der Rueckfall in `_find_cached` sorgt dafuer), aber jede
    Verschiebung wuerde ab dann eine zweite Kachel erzeugen. Umbenennen ist
    ein Verzeichniseintrag; neu rechnen waeren 295 MB ueber das
    Netzlaufwerk.

    Fotos ohne Inhalts-Hash bleiben unberuehrt -- fuer sie gibt es noch
    keinen neuen Schluessel. `tools/backfill_hash.py` holt das nach.
    """
    from api.thumbs import _rel, cache_keys

    q = client()
    paare, offset = [], None
    while True:
        batch, offset = q.scroll(
            collection_name=PHOTOS, limit=512, offset=offset,
            with_payload=["file_path", "content_sha256"], with_vectors=False,
        )
        for p in batch:
            pl = p.payload or {}
            fp, h = pl.get("file_path"), pl.get("content_sha256")
            if fp and h:
                paare.append((fp, h))
        if offset is None:
            break

    if not paare:
        print("Kein Foto hat einen Inhalts-Hash -- erst tools/backfill_hash.py.")
        return 0

    umbenannt = schon = fehlt = 0
    for fp, h in paare:
        neu_key, _ = cache_keys(fp, None, 0.35, h)
        alt_key = fp
        for s_ in sizes:
            ziel = CACHE_DIR / _rel(neu_key, s_)
            if ziel.is_file():
                schon += 1
                continue
            quelle = None
            for basis in (CACHE_DIR, LEGACY_CACHE):
                kandidat = basis / _rel(alt_key, s_)
                if kandidat.is_file():
                    quelle = kandidat
                    break
            if quelle is None:
                fehlt += 1
                continue
            try:
                ziel.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(quelle), str(ziel))
                umbenannt += 1
            except OSError as e:
                logger.debug("konnte %s nicht umbenennen: %s", quelle, e)
                fehlt += 1
    print(f"{umbenannt} Kacheln umbenannt, {schon} lagen schon richtig, "
          f"{fehlt} nicht gefunden.")
    return umbenannt


def start_job(q=None):
    """Den Lauf auf der Jobs-Seite anmelden -- bevor er irgendetwas zaehlt.

    `thumbs` war der einzige startbare Lauf ohne Eintrag: kein Fortschritt
    ueber 5.027 Dateien, `busy` nie wahr, der Knopf also ein Doppelklick von
    zwei gleichzeitigen Laeufen entfernt, und hinterher nichts in der
    Historie (photovault#31). Angemeldet wird vor `report()`: die
    Bestandsaufnahme liest den ganzen Index und den Cache, und solange sie
    laeuft, stuende der Knopf sonst noch auf "Starten".
    """
    try:
        from ingest.jobs import JobTracker

        job = JobTracker(q if q is not None else client(), kind="thumbs", source=str(CACHE_DIR))
        job.update(phase="Bestandsaufnahme", force=True)
        return job
    except Exception as e:  # Tracking darf den Lauf nie stoppen.
        logger.debug("Job-Tracking nicht verfuegbar: %s", e)
        return None


class Meldung:
    """Fortschritt fuer die Jobs-Seite, ueber beide Phasen von `--warm`.

    Kacheln und Gesichtsausschnitte zaehlen je Phase von vorn -- die Zahl der
    Ausschnitte steht erst fest, wenn die Kacheln durch sind, und ein
    nachtraeglich wachsendes `total` liesse den Balken zurueckspringen. Die
    Fehler dagegen laufen durch: am Ende soll dastehen, wie viele es *im Lauf*
    waren, nicht nur in der letzten Phase.

    Ohne Job (kein Qdrant, Tests) tut sie nichts. Melden darf den Lauf nie
    stoppen.
    """

    def __init__(self, job=None):
        self.job = job
        self.fehler = 0

    def _update(self, **fields) -> None:
        if self.job is None:
            return
        try:
            self.job.update(**fields)
        except Exception as e:
            logger.debug("Job-Meldung fehlgeschlagen: %s", e)

    def phase(self, name: str, total: int) -> None:
        self._update(phase=name, total=total, processed=0, errors=self.fehler, force=True)

    def schritt(self, processed: int, force: bool = False) -> None:
        self._update(processed=processed, errors=self.fehler, force=force)

    def fehlschlag(self, path, reason) -> None:
        self.fehler += 1
        if self.job is not None:
            self.job.fail(path, reason)


def warm(zus, sizes, meldung: Meldung | None = None) -> int:
    meldung = meldung or Meldung()
    q = client()
    # Mit Inhalts-Hash, nicht nur mit Pfad: sonst legt gerade dieser Lauf --
    # der Job "Vorschaubilder anlegen" -- wieder Kacheln unter dem alten
    # Schluessel an, und das Umbenennen waere kein einmaliger Vorgang.
    #
    # Und nachgesehen wird unter dem *Schreib*-Schluessel, denn genau den
    # meldet `report()` als fehlend. Stand hier `digest(file_path)`, passte
    # nach der Umbenennung kein Eintrag mehr, und der Lauf meldete
    # "nichts zu tun", waehrend 29.174 Kacheln als fehlend im Bericht
    # standen.
    from api.thumbs import cache_keys

    nach_digest = {}
    offset = None
    while True:
        batch, offset = q.scroll(
            collection_name=PHOTOS, limit=512, offset=offset,
            with_payload=["file_path", "content_sha256", "poster_ss"], with_vectors=False,
        )
        for pt in batch:
            pl = pt.payload or {}
            fp = pl.get("file_path")
            if fp:
                h = pl.get("content_sha256")
                schreib, _ = cache_keys(fp, None, 0.35, h)
                nach_digest[digest(schreib)] = (fp, h, pl.get("poster_ss"))
        if offset is None:
            break
    todo = []
    for s in sizes:
        for d in zus["missing"][s]:
            treffer = nach_digest.get(d)
            if treffer:
                todo.append((treffer[0], s, *treffer[1:]))
    if not todo:
        print("Nichts zu tun -- alle Kacheln sind da.")
        return 0
    print(f"{len(todo)} Kacheln erzeugen. Jede liest das Original einmal;")
    print("ueber ein Netzlaufwerk ist das der langsame Teil.")
    meldung.phase("Kacheln", len(todo))
    fertig = 0
    for i, (p, s, h, ss) in enumerate(todo, 1):
        try:
            # Ein Video zeigt den Frame, den der Ingest gewaehlt hat, nicht den
            # festen Zeitpunkt bei zehn Prozent.
            get_thumb(p, size=s, content_hash=h, poster_ss=ss)
            fertig += 1
        except Exception as e:
            logger.debug("%s (%s px): %s", p, s, e)
            meldung.fehlschlag(p, e)
        meldung.schritt(i)
        if i % 200 == 0:
            print(f"  {i}/{len(todo)}", flush=True)
    meldung.schritt(len(todo), force=True)
    print(f"{fertig} von {len(todo)} erzeugt.")
    return fertig


#: Groesse, in der die Benennen-Seite die Gesichter anfordert (`cropUrl` im
#: Frontend haengt `?size=160` an). Die 640er der Grossansicht sind einzelne
#: Abrufe, nicht der Schwung, der die Seite ausbremst.
FACE_SIZE = 160


def warm_faces(sizes=(FACE_SIZE,), meldung: Meldung | None = None) -> int:
    """Die Gesichtsausschnitte vorerzeugen, nicht nur die Ganzbild-Kacheln.

    `cache_keys` nimmt den Kasten in den Schluessel auf -- eine Ganzbild-Kachel
    und ein Gesichtsausschnitt sind also verschiedene Eintraege. `--warm` hat
    bisher nur erstere erzeugt, womit der Lauf ausgerechnet fuer die Seite
    wirkungslos blieb, auf der es am meisten weh tut: "Wer ist das?" fordert
    beim ersten Blick auf eine grosse Gruppe hunderte Ausschnitte auf einmal
    an, und jeder kalte laesst den Server das **Original** oeffnen. Gemessen
    am 27.10.2026: 1.244 Kacheln fuer eine Person, 112 Anfragen allein fuer
    den ersten Bildschirm (photovault#34).

    Gruppiert wird nach Datei: ein Foto mit fuenf Gesichtern wurde sonst
    fuenfmal geoeffnet und dekodiert. `get_thumb` nimmt ein fertiges
    PIL-Image entgegen, also reicht einmal lesen.
    """
    from collections import defaultdict

    from api.thumbs import cache_keys
    from ingest.media import is_video

    meldung = meldung or Meldung()
    q = client()
    da = scan(CACHE_DIR, sizes)
    nach_datei: dict[tuple, list] = defaultdict(list)
    gesamt = 0

    offset = None
    while True:
        try:
            batch, offset = q.scroll(
                collection_name=FACES, limit=1024, offset=offset,
                with_payload=["file_path", "box", "content_sha256", "frame_ss"],
                with_vectors=False,
            )
        except Exception as e:
            logger.debug("Gesichter nicht lesbar: %s", e)
            break
        for pt in batch:
            pl = pt.payload or {}
            fp, box = pl.get("file_path"), pl.get("box")
            if not fp or not box or len(box) != 4:
                continue
            gesamt += 1
            h = pl.get("content_sha256")
            extra = None
            if pl.get("frame_ss") is not None or is_video(fp):
                extra = frame_extra(pl.get("frame_ss"))
            schreib, suchen = cache_keys(fp, box, FACE_PAD, h, extra=extra)
            ss = None if extra is None else float(pl.get("frame_ss") or 0.0)
            for s in sizes:
                if any(digest(k) in da[s] for k in suchen):
                    continue
                nach_datei[(fp, ss, h)].append((box, s))
        if offset is None:
            break

    fehlend = sum(len(v) for v in nach_datei.values())
    if not fehlend:
        print(f"Nichts zu tun -- alle {gesamt} Gesichtsausschnitte sind da.")
        return 0
    print(f"{fehlend} Gesichtsausschnitte aus {len(nach_datei)} Dateien erzeugen.")
    print("Jede Datei wird einmal gelesen, nicht einmal je Gesicht.")
    meldung.phase("Gesichter", fehlend)

    fertig = erledigt = 0
    for i, ((fp, ss, h), posten) in enumerate(nach_datei.items(), 1):
        bild = None
        extra = None if ss is None else frame_extra(ss)
        try:
            if ss is not None:
                # Der Frame, auf dem das Gesicht sitzt, wie in der Route.
                # `get_thumb` allein nimmt das Poster.
                from ingest.video import frame_image

                bild = frame_image(fp, ss)
            else:
                from PIL import Image, ImageFile

                ImageFile.LOAD_TRUNCATED_IMAGES = True
                bild = Image.open(fp)
                bild.load()
        except Exception as e:
            logger.debug("%s nicht lesbar: %s", fp, e)
            bild = None
            if ss is not None:
                for _ in posten:
                    meldung.fehlschlag(fp, e)
                erledigt += len(posten)
                meldung.schritt(erledigt)
                continue
        for box, s in posten:
            try:
                get_thumb(fp, size=s, box=box, pad=FACE_PAD, content_hash=h,
                          extra=extra, image=bild)
                fertig += 1
            except Exception as e:
                logger.debug("%s %s (%s px): %s", fp, box, s, e)
                meldung.fehlschlag(fp, e)
            erledigt += 1
        if bild is not None:
            bild.close()
        meldung.schritt(erledigt)
        if i % 100 == 0:
            print(f"  {i}/{len(nach_datei)} Dateien", flush=True)
    meldung.schritt(erledigt, force=True)
    print(f"{fertig} von {fehlend} erzeugt.")
    return fertig


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prune", action="store_true", help="verwaiste Kacheln loeschen")
    ap.add_argument("--move", action="store_true", help="vom alten Ort herueberschieben")
    ap.add_argument("--warm", action="store_true", help="fehlende Kacheln erzeugen")
    ap.add_argument("--no-faces", action="store_true",
                    help="bei --warm die Gesichtsausschnitte auslassen")
    ap.add_argument("--rekey", action="store_true",
                    help="vom Pfad- auf den Inhalts-Schluessel umbenennen")
    ap.add_argument("--sizes", default=",".join(str(s) for s in ATLAS_SIZES),
                    help="welche Groessen, mit Komma getrennt")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    sizes = [int(x) for x in args.sizes.split(",") if x.strip()]

    # Den Ort zuerst nennen, nicht erst im Bericht. `--move` und `--rekey`
    # verschieben Dateien, bevor `report()` etwas ausgibt -- lief das
    # Werkzeug auf einem anderen Verzeichnis als der Server, sah man das
    # vorher erst hinterher an der Rechnung.
    if args.move or args.rekey or args.prune or args.warm:
        print(f"Cache: {CACHE_DIR}")
        print()

    # Nur `--warm` ist der Lauf hinter dem Knopf "Vorschaubilder anlegen".
    # Nachsehen, Umziehen, Aufraeumen sind Sekunden und gehoeren nicht in die
    # Historie.
    job = start_job() if args.warm else None
    meldung = Meldung(job)
    try:
        if args.move:
            move()
            print()
        if args.rekey:
            rekey(sizes)
            print()
        zus = report(sizes)
        if args.prune:
            print()
            prune(zus)
        kacheln = gesichter = 0
        if args.warm:
            print()
            kacheln = warm(zus, sizes, meldung)
            # Die Gesichtsausschnitte gehoeren dazu: ohne sie laesst der Lauf
            # ausgerechnet die Seite kalt, auf der es am meisten weh tut.
            if not args.no_faces:
                print()
                gesichter = warm_faces(meldung=meldung)
    except BaseException as e:
        # Auch KeyboardInterrupt und SystemExit: ein abgebrochener Lauf soll
        # nicht zwei Minuten lang als "laeuft" stehen, bis er "stale" wird.
        if job is not None:
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                # Wie der SIGTERM-Handler des Trackers; `str(SystemExit(143))`
                # ist nur die Zahl.
                job.finish("aborted", phase="aborted", errors=meldung.fehler)
            else:
                job.finish("error", errors=meldung.fehler,
                           phase=(str(e).splitlines() or [""])[0][:200] or type(e).__name__)
        raise
    if job is not None:
        job.finish("done-with-errors" if meldung.fehler else "done",
                   errors=meldung.fehler,
                   phase=f"{kacheln} Kacheln, {gesichter} Gesichtsausschnitte erzeugt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
