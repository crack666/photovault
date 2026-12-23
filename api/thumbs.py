"""Thumbnail-Cache.

Die Originale liegen auf dem NAS. Ein Bildraster mit 48 Treffern wuerde sonst
48 SMB-Reads a mehrere MB ausloesen -- pro Seitenaufruf. Einmal erzeugte
Thumbnails landen deshalb auf der lokalen Platte und werden von dort bedient.
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
from pathlib import Path

from ingest.media import VIDEO_EXTENSIONS, is_video
from ingest.netfs import is_transient

logger = logging.getLogger(__name__)

#: Wo die Vorschaubilder liegen -- im Arbeitsverzeichnis, nicht unter ~/.cache.
#:
#: Zwei Gruende. Im Container ist `~` das Heimatverzeichnis *im Container*:
#: der Cache stirbt dort bei jedem Neubau des Images, und 14.593 Bilder
#: muessen wieder ueber die Leitung. Und auf dem Rechner will man sehen,
#: wieviel das Werkzeug belegt, ohne in einem versteckten Ordner zu suchen.
#:
#: Abgeleitet vom Modulort, nicht vom Arbeitsverzeichnis: uvicorn wird nicht
#: immer aus dem Projektordner gestartet, und ein Cache, der je nach Aufruf
#: woanders liegt, ist kein Cache.
DEFAULT_CACHE = Path(__file__).resolve().parent.parent / "data" / "thumbs"

#: Der alte Ort. Wird beim Lesen weiter beruecksichtigt, damit ein Umzug
#: nicht bedeutet, dass 651 MB neu gerechnet werden -- `tools/thumbs.py
#: --move` schiebt sie herueber.
LEGACY_CACHE = Path.home() / ".cache" / "photovault-thumbs"


def _resolve_cache() -> Path:
    """Wo der Cache liegt -- *eine* Entscheidung, nicht eine je Prozess.

    Vorher stand hier nur `environ.get(..., DEFAULT_CACHE)`. Das sieht
    harmlos aus, war aber eine Falle: `start-local.sh` setzt die Variable
    fuer den Server, ein direkt gestartetes `python -m tools.thumbs` erbt
    sie nicht -- und faellt auf einen *anderen* Ort zurueck. Genau das ist
    passiert: der Umbenennungslauf hat 29.083 Kacheln (353 MB) aus dem
    schnellen Cache auf das Projektlaufwerk geschoben, wo der Server sie
    nicht mehr fand. Zwei Prozesse, zwei Wahrheiten, 14.593 Bilder wieder
    ueber die Leitung.

    Deshalb entscheidet nicht mehr die Startart, sondern der Befund:

    *Variable gesetzt* -- die gilt, ohne Widerrede. Der Container gibt sie
    mit, und wer sie setzt, meint sie.

    *Sonst der Merkzettel* `data/thumbs.path`. Den schreibt der Launcher
    einmal hin, und ab dann liest ihn jeder Prozess -- auch der, der ohne
    dessen Umgebung gestartet wurde. Das ist die eigentliche Reparatur:
    die Wahl liegt neben den Daten, nicht in einer Shell-Sitzung.

    *Sonst: liegt schon ein Cache am alten Ort*, ist er der Ort. Ein
    bestehender Cache wiegt mehr als eine Voreinstellung; umziehen bleibt
    eine ausdrueckliche Handlung (`--move`).

    *Sonst* das Arbeitsverzeichnis -- richtig fuer den Container und fuer
    eine frische Installation.
    """
    gesetzt = os.environ.get("PHOTOVAULT_THUMB_CACHE")
    if gesetzt:
        return Path(gesetzt)
    merk = DEFAULT_CACHE.parent / "thumbs.path"
    try:
        zeile = merk.read_text(encoding="utf-8").strip()
        if zeile:
            return Path(zeile)
    except OSError:
        pass
    try:
        # Ein Eintrag genuegt als Beweis; glob ist trage, das laeuft nicht
        # ueber 30.000 Dateien.
        if next(LEGACY_CACHE.glob("*/*.jpg"), None) is not None:
            return LEGACY_CACHE
    except OSError:
        pass
    return DEFAULT_CACHE


CACHE_DIR = _resolve_cache()
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
ALLOWED_SIZES = (160, 320, 640, 1280)


def normalize_size(size: int) -> int:
    """Auf feste Stufen runden -- sonst legt jede Pixelbreite einen Cache-Eintrag an."""
    for allowed in ALLOWED_SIZES:
        if size <= allowed:
            return allowed
    return ALLOWED_SIZES[-1]


def _rel(key: str, size: int) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    # Zweistufig, damit kein Verzeichnis mit 50k Eintraegen entsteht.
    return Path(digest[:2]) / f"{digest}_{size}.jpg"


def _cache_path(key: str, size: int) -> Path:
    return CACHE_DIR / _rel(key, size)


def _find_cached(keys: str | list[str], size: int) -> Path | None:
    """Ein vorhandenes Vorschaubild zu einem der Schluessel.

    Zwei Rueckfaelle, jeder aus demselben Grund: eine Umstellung darf nicht
    heissen, dass 295 MB ueber das Netzlaufwerk neu entstehen.

    *Ueber die Schluessel*, weil Stufe 3 den Cache vom Pfad auf den
    Inhalts-Hash umstellt. Der Pfad-Schluessel bleibt lesbar, bis
    `tools/thumbs.py --rekey` die Kacheln umbenannt hat -- umbenennen ist
    billig, neu rechnen nicht.

    *Ueber die Orte*, weil der Cache vom Heimatverzeichnis ins
    Arbeitsverzeichnis gezogen ist.
    """
    if isinstance(keys, str):
        keys = [keys]
    for key in keys:
        if not key:
            continue
        rel = _rel(key, size)
        neu = CACHE_DIR / rel
        if neu.is_file():
            return neu
        if LEGACY_CACHE != CACHE_DIR:
            alt = LEGACY_CACHE / rel
            if alt.is_file():
                return alt
    return None


WARN_TRUNCATED = "truncated"
WARN_UNREADABLE = "unreadable"


def _reraise_io(exc: OSError, file_path: str, truncated_ok: bool = False) -> None:
    """Transportfehler nicht als kaputte Datei behandeln — und nicht cachen.

    `EHOSTDOWN` beim Lesen sah sonst aus wie ein abgeschnittenes JPEG:
    Pillow decodierte ein paar Bytes, die Kachel landete im Cache, und
    nach Rueckkehr der NAS blieb das dunkle Geisterbild.
    """
    from api.archive import ArchiveUnavailable

    if is_transient(exc):
        raise ArchiveUnavailable(exc.errno, str(exc), file_path) from exc
    if truncated_ok:
        return
    raise exc


def get_thumb(
    file_path: str,
    size: int = 320,
    box: list | None = None,
    pad: float = 0.35,
    image=None,
    content_hash: str | None = None,
    extra: str | None = None,
    poster_ss: float | None = None,
) -> bytes:
    """JPEG liefern; beim ersten Mal erzeugen. `box` schneidet ein Gesicht aus.

    `image` ist ein bereits geladenes PIL-Image -- der Ingest reicht es durch,
    statt die Datei ein weiteres Mal zu dekodieren. `poster_ss` ist bei Videos
    der Zeitpunkt des Frames, der das Video vertritt.
    """
    data, _warn = make_thumb(file_path, size=size, box=box, pad=pad, image=image,
                             content_hash=content_hash, extra=extra, poster_ss=poster_ss)
    return data


def frame_extra(frame_ss) -> str:
    """Zusatz im Schluessel fuer den Zuschnitt aus einem Video-Frame.

    Hiess bis 23.12.2026 `ss=`. Unter dem Namen legte `tools.thumbs --warm`
    Zuschnitte aus dem Poster ab statt aus dem Frame: richtiger Kasten,
    falsches Bild, und beim Benennen sah man jemand anderen. Der neue Name
    laesst diese Kacheln verwaisen (`--prune` raeumt sie weg).
    """
    return f"frame={float(frame_ss or 0.0)}"


def face_extra(file_path: str, frame_ss=None) -> str | None:
    """`frame_extra` fuer ein Gesicht aus einem Video, sonst None (Standbild)."""
    if frame_ss is None and not is_video(file_path):
        return None
    return frame_extra(frame_ss)


def face_thumb(file_path: str, box: list, frame_ss=None, size: int = 320, pad: float = 0.35,
               content_hash: str | None = None, image=None) -> bytes:
    """Zuschnitt eines Gesichts, bei Videos aus dem Frame, auf dem es sitzt.

    Der eine Weg fuer Route und `tools.thumbs --warm`. Bis 23.12.2026 baute
    ihn jeder selbst, und einer vergass den Frame (photovault#90). Der Frame
    wird erst geholt, wenn die Kachel fehlt.
    """
    extra = face_extra(file_path, frame_ss)
    return get_thumb(file_path, size=size, box=box, pad=pad, content_hash=content_hash,
                     image=image, extra=extra,
                     poster_ss=None if extra is None else float(frame_ss or 0.0))


def cache_keys(file_path: str, box=None, pad: float = 0.35,
               content_hash: str | None = None, extra: str | None = None) -> tuple[str, list[str]]:
    """(Schluessel zum Schreiben, Schluessel zum Suchen).

    Geschrieben wird unter dem Inhalts-Hash, sobald er bekannt ist -- gleiche
    Bytes heissen dann gleiche Kachel, und ein Verschieben macht nichts
    ungueltig. Gesucht wird zusaetzlich unter dem Pfad, solange noch Kacheln
    aus der Zeit davor liegen.

    Der Zuschnitt eines Gesichts haengt am Kasten, nicht nur am Bild --
    deshalb geht er in beide Schluessel ein. Bei Videos kommt der Zeitpunkt
    des Frames dazu, sonst träfe der Zuschnitt das Poster statt das Bild,
    auf dem das Gesicht wirklich saß.
    """
    zusatz = f"|{box}|{pad}" if box else ""
    if extra:
        zusatz += f"|{extra}"
    pfad_key = f"{file_path}{zusatz}"
    if not content_hash:
        return pfad_key, [pfad_key]
    inhalt_key = f"sha256:{content_hash}{zusatz}"
    return inhalt_key, [inhalt_key, pfad_key]


def make_thumb(
    file_path: str,
    size: int = 320,
    box: list | None = None,
    pad: float = 0.35,
    image=None,
    content_hash: str | None = None,
    extra: str | None = None,
    poster_ss: float | None = None,
) -> tuple[bytes, str | None]:
    """Wie get_thumb, plus Warnung wenn die Datei unvollständig oder unlesbar ist."""
    size = normalize_size(size)
    key, suchen = cache_keys(file_path, box, pad, content_hash, extra=extra)
    vorhanden = _find_cached(suchen, size)
    if vorhanden is not None:
        try:
            return vorhanden.read_bytes(), None
        except OSError:
            pass

    cached = _cache_path(key, size)
    data, warn = _render(file_path, size, box, pad, image, poster_ss=poster_ss)
    if warn is None:
        warn = jpeg_truncation_hint(file_path)
    try:
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(cached)
    except OSError as e:
        logger.debug("Thumb cache write failed for %s: %s", file_path, e)
    return data, warn


def jpeg_truncation_hint(file_path: str) -> str | None:
    """JPEG ohne Endemarkierung in den letzten Bytes — typisch abgebrochener Transfer."""
    suffix = Path(file_path).suffix.lower()
    if suffix not in {".jpg", ".jpeg"}:
        return None
    try:
        with open(file_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            n = fh.tell()
            if n < 4:
                return WARN_UNREADABLE
            fh.seek(max(0, n - 64))
            tail = fh.read(64)
    except OSError:
        return WARN_UNREADABLE
    if b"\xff\xd9" not in tail:
        return WARN_TRUNCATED
    return None


def _render(file_path: str, size: int, box: list | None, pad: float, image=None,
            poster_ss: float | None = None) -> tuple[bytes, str | None]:
    from PIL import Image, ImageFile, ImageOps

    # Abgebrochene Kamera-JPEGs (Transfer, volle Karte) sollen eine Vorschau
    # liefern, keine 500er-Kachel. Pillow lässt den Rest der Datei weg.
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    warn = None

    if image is None:
        src = Path(file_path)
        try:
            suffix = src.suffix.lower()
            if suffix in VIDEO_EXTENSIONS:
                if box and poster_ss is None:
                    # Der Kasten gilt fuer einen bestimmten Frame. Auf dem
                    # Poster zeigt er womoeglich jemand anderen (#90).
                    raise ValueError("Zuschnitt aus einem Video braucht den Zeitpunkt des Frames")
                # Der Frame, der das Video vertritt -- vom Ingest als Medoid
                # der Caption-Frames gewaehlt. Ohne Angabe der alte feste
                # Zeitpunkt bei zehn Prozent.
                from ingest.video import frame_image, poster_image

                image = (frame_image(file_path, poster_ss) if poster_ss is not None
                         else poster_image(file_path))
            else:
                if suffix not in IMAGE_EXT or not src.is_file():
                    raise FileNotFoundError(file_path)
                try:
                    image = Image.open(src)
                except OSError as e:
                    _reraise_io(e, file_path)
                try:
                    image.load()
                except OSError as e:
                    _reraise_io(e, file_path, truncated_ok=True)
                    logger.warning("truncated image, using what decoded: %s (%s)", file_path, e)
                    warn = WARN_TRUNCATED
                    if getattr(image, "im", None) is None:
                        raise
        except OSError as e:
            _reraise_io(e, file_path)
    try:
        # Handyfotos tragen die Ausrichtung im EXIF; ohne das steht die Haelfte quer.
        image = ImageOps.exif_transpose(image)
    except Exception:
        pass
    image = image.convert("RGB")

    if box and len(box) == 4:
        w, h = image.size
        x1, y1, x2, y2 = (int(v) for v in box)
        bw, bh = max(1, x2 - x1), max(1, y2 - y1)
        px, py = int(bw * pad), int(bh * pad)
        image = image.crop(
            (max(0, x1 - px), max(0, y1 - py), min(w, x2 + px), min(h, y2 + py))
        )

    image.thumbnail((size, size))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=82)
    return buf.getvalue(), warn


def drop_cached(file_path: str, content_hash: str | None = None) -> int:
    """Alle Vorschaubilder zu einer Datei wegwerfen.

    Beim endgueltigen Loeschen bleibt sonst der Cache als Geisterbild zurueck:
    das Foto ist weg, aber die Oberflaeche zeigt es weiter, bis der Eintrag
    zufaellig verdraengt wird.

    Geraeumt werden beide Orte und **beide Schluessel**. Seit Stufe 3 liegen
    die Kacheln unter dem Inhalts-Hash; diese Funktion kannte nur den
    Pfad-Schluessel und war damit fuer fast jede Kachel ein Leerlauf -- das
    endgueltige Loeschen meldete still `thumbs: 0`, und das Geisterbild, das
    sie verhindern soll, blieb liegen. Aufgefallen beim Video-Nachziehen:
    das alte Poster kam nach dem "Verwerfen" in vier Millisekunden aus dem
    Cache. Wer den Hash hat, gibt ihn mit; ohne ihn bleibt es beim Pfad.
    """
    keys = [file_path]
    if content_hash:
        keys.append(f"sha256:{content_hash}")
    gone = 0
    for key in keys:
        for size in ALLOWED_SIZES:
            for basis in {CACHE_DIR, LEGACY_CACHE}:
                target = basis / _rel(key, size)
                try:
                    target.unlink()
                    gone += 1
                except FileNotFoundError:
                    pass
                except OSError as e:
                    logger.debug("Thumb %s nicht loeschbar: %s", target, e)
    return gone


def cache_stats() -> dict:
    if not CACHE_DIR.is_dir():
        return {"files": 0, "bytes": 0}
    files = bytes_ = 0
    for p in CACHE_DIR.rglob("*.jpg"):
        files += 1
        try:
            bytes_ += p.stat().st_size
        except OSError:
            pass
    return {"files": files, "bytes": bytes_}
