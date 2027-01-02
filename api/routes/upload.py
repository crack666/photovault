"""Fotos vom Handy hereinholen.

Vorher fuehrte der Weg vom Handy ins Archiv ueber ein Netzlaufwerk oder ein
Kabel (#99). Hier kommt je Aufruf eine Datei an. Sie landet als neue Datei in
einem eigenen Ordner; ueberschrieben oder veraendert wird nie etwas.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Optional

from anyio import to_thread
from fastapi import APIRouter, HTTPException, Request

from api.archive import source_unavailable
from api.qdrant_util import PHOTOS, TRASH_KEY, client
from api.routes.library import _touched
from ingest.media import MEDIA_EXTENSIONS
from ingest.scanner import load_sources
from ingest.spaces import sources_file, under_root

logger = logging.getLogger(__name__)
router = APIRouter()

FOLDER = "Vom Handy"
MAX_BYTES = 8 << 30
#: So viel bleibt auf dem Ziellaufwerk mindestens frei.
RESERVE = 1 << 30
_PHONE = re.compile(r"handy|phone|mobil|smartphone", re.IGNORECASE)
_BAD = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


def target_dir() -> tuple[Optional[Path], str]:
    """Wohin Hochgeladenes kommt, und warum es gerade nicht geht (sonst leer).

    Der Ordner muss unter einer eingetragenen Quelle liegen, sonst sieht der
    naechste Einlese-Lauf ihn nie und die Fotos waeren da, aber unauffindbar.
    """
    try:
        include, exclude = load_sources(sources_file())
    except (OSError, ValueError):
        include, exclude = [], []
    if not include:
        return None, "Noch kein Ordner eingetragen. Das geht unter „Jobs“."
    fixed = os.environ.get("PHOTOVAULT_UPLOAD_DIR", "").strip()
    if fixed:
        target = Path(fixed)
        if not any(under_root(fixed, s) for s in include):
            return None, "PHOTOVAULT_UPLOAD_DIR liegt unter keiner eingetragenen Quelle."
    else:
        source = next((s for s in include if _PHONE.search(Path(s).name)), include[0])
        target = Path(source) / FOLDER
    if any(under_root(str(target), x) for x in exclude):
        return None, f"{target} ist vom Einlesen ausgenommen."
    existing = target if target.is_dir() else target.parent
    # Ein abgehaengtes Netzlaufwerk hinterlaesst einen leeren Ordner. Dort
    # hineinzuschreiben hiesse, die Fotos unter dem Laufwerk zu vergraben.
    if not existing.is_dir() or (reason := source_unavailable(str(target / "x"))):
        return None, reason if existing.is_dir() else f"{existing} ist gerade nicht erreichbar."
    if not os.access(existing, os.W_OK):
        return None, f"{existing} ist nur lesend eingebunden."
    return target, ""


def clean_name(raw: str) -> str:
    """Nur der Dateiname, ohne Pfad und ohne Zeichen, die ein Laufwerk ablehnt."""
    name = _BAD.sub("_", re.split(r"[/\\]", raw or "")[-1]).strip(" .")
    stem, ext = os.path.splitext(name)
    if ext.lower() not in MEDIA_EXTENSIONS or not stem:
        raise HTTPException(415, f"„{name or raw}“ ist kein Foto oder Video, das PhotoVault kennt.")
    # Ein Name fasst 255 Bytes; Platz bleibt fuer „ (2)“.
    return stem[:120].encode()[:230].decode(errors="ignore") + ext


def _known(digest: str) -> Optional[str]:
    """`da`, `papierkorb` oder None, wenn das Archiv diese Datei nicht hat.

    Ein Eintrag allein heisst nicht `da`: Fehlt seine Datei, ist die am Handy
    womoeglich die letzte, und „war schon da“ laedt zum Loeschen ein. Beim
    Einlesen bekommt der alte Eintrag die neue Datei samt seiner Namen.
    """
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    points, _ = client().scroll(
        collection_name=PHOTOS, limit=16, with_payload=[TRASH_KEY, "file_path", "file_mtime"],
        with_vectors=False,
        scroll_filter=Filter(must=[
            FieldCondition(key="content_sha256", match=MatchValue(value=digest))]),
    )
    rows = [p.payload or {} for p in points]
    if any(_still(r, digest) for r in rows if not r.get(TRASH_KEY)):
        return "da"
    return "papierkorb" if any(r.get(TRASH_KEY) for r in rows) else None


def _still(row: dict, digest: str) -> bool:
    """Liegt die Datei da, und ist es noch dieselbe?

    Wer ein Foto am Rechner zuschneidet und ueberschreibt, hat das Original nur
    noch am Handy. Ganz gelesen wird nur, wenn die Dateizeit nicht mehr stimmt.
    """
    path = Path(row.get("file_path") or "")
    try:
        return path.is_file() and (not _touched(row, path.stat()) or _digest(path) == digest)
    except OSError:
        return False


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _dress(part: Path, modified: Optional[float]) -> None:
    """Rechte und Zeit setzen. Manche Netzlaufwerke lassen das nicht zu; die
    Datei ist trotzdem da."""
    with suppress(OSError):
        # mkstemp legt nur fuer den eigenen Benutzer lesbar an.
        os.chmod(part, 0o644)
    if modified and 0 < modified <= time.time() + 86400:
        # Bei Bildern ohne EXIF ist das die einzige Aufnahmezeit.
        with suppress(OSError):
            os.utime(part, (modified, modified))


def _place(part: Path, target: Path, name: str, digest: str) -> Optional[str]:
    """Unter einem freien Namen ablegen. None: genau diese Datei liegt schon da."""
    stem, ext = os.path.splitext(name)
    n = 1
    while True:
        dest = target / (name if n == 1 else f"{stem} ({n}){ext}")
        try:
            # Den Namen belegen, bevor die Datei kommt: zwei gleichzeitige
            # `IMG_0001.jpg` duerfen sich nicht gegenseitig ersetzen.
            dest.open("xb").close()
        except FileExistsError:
            if dest.stat().st_size == part.stat().st_size and _digest(dest) == digest:
                return None
            n += 1
            continue
        try:
            os.replace(part, dest)
        except OSError:
            dest.unlink(missing_ok=True)
            raise
        return dest.name


@router.get("")
def upload_state() -> dict:
    target, why = target_dir()
    return {"ready": target is not None, "why": why, "folder": str(target) if target else None}


@router.post("")
async def upload(request: Request, name: str, modified: Optional[float] = None) -> dict:
    """Eine Datei annehmen; der Rumpf ist die Datei selbst.

    `already` sagt, warum nichts abgelegt wurde: `da` (im Archiv), `papierkorb`
    oder `wartet` (liegt schon im Ordner, ist aber noch nicht eingelesen).

    Der Typ muss `application/octet-stream` sein. Den darf eine fremde Webseite
    nicht ohne Voranfrage schicken, sonst koennte sie das Archiv befuellen.
    """
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
        raise HTTPException(415, "Erwartet wird application/octet-stream.")
    name = clean_name(name)
    target, why = await to_thread.run_sync(target_dir)
    if target is None:
        raise HTTPException(409, why)
    try:
        await to_thread.run_sync(lambda: target.mkdir(exist_ok=True))
        free = (await to_thread.run_sync(shutil.disk_usage, target)).free - RESERVE
        fd, tmp = await to_thread.run_sync(
            lambda: tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=target))
    except OSError as e:
        raise HTTPException(409, f"In {target} lässt sich nichts ablegen: {e.strerror}") from e
    part = Path(tmp)
    sha, size = hashlib.sha256(), 0
    try:
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "Die Datei ist zu groß.")
                if size > free:
                    raise HTTPException(507, "Auf dem Ziellaufwerk ist nicht genug Platz.")
                sha.update(chunk)
                await to_thread.run_sync(out.write, chunk)
            # „gespeichert“ laedt zum Loeschen am Handy ein: vorher auf die Platte.
            await to_thread.run_sync(out.flush)
            await to_thread.run_sync(os.fsync, out.fileno())
        if not size:
            raise HTTPException(400, "Die Datei ist leer.")
        digest = sha.hexdigest()
        if known := await to_thread.run_sync(_known, digest):
            return {"saved": None, "already": known, "bytes": size}
        await to_thread.run_sync(_dress, part, modified)
        saved = await to_thread.run_sync(_place, part, target, name, digest)
        return {"saved": saved, "already": None if saved else "wartet", "bytes": size}
    except OSError as e:
        logger.exception("Upload fehlgeschlagen")
        raise HTTPException(500, f"Speichern fehlgeschlagen: {e.strerror}") from e
    finally:
        await to_thread.run_sync(lambda: part.unlink(missing_ok=True))
