"""Die Bibliothek als Ganzes: Zeitstrahl, Alben, Doppelte, Herunterladen.

Bis 24.12.2026 gab es keine Ansicht "alle meine Fotos": Wer die Bilder vom
letzten Urlaub sehen wollte, musste eine Suche formulieren (#99). Alles hier
liest nur. In den Papierkorb legt weiterhin allein `POST /api/trash`.
"""
from __future__ import annotations

import logging
import os
import re
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from api.qdrant_util import PHOTOS, client, visible
from ingest.captioner import unwrap_caption
from ingest.events import is_generic_album
from ingest.provenance import CAMERA, channel
from ingest.spaces import outside_library

logger = logging.getLogger(__name__)
router = APIRouter()

FIELDS = [
    "file_path", "file_size", "content_sha256", "date", "taken_at", "kind", "duration_s",
    "folder_name", "channel", "caption_de", "caption_display", "caption_locked",
    "person_ids", "person_names", "annotations", "event_name", "sequence_in_folder",
]

#: Der Zeitstrahl blaettert seitenweise, sortiert wird ueber den ganzen
#: Bestand. Ohne kurzes Merken laese jede Seite alle Punkte neu.
_TTL = 15.0
_cache: dict = {"at": 0.0, "rows": None}


def forget() -> None:
    """Nach einer Aenderung am Papierkorb: naechstes Mal neu lesen."""
    _cache["rows"] = None


def _rows(fresh: bool = False) -> list[dict]:
    """Alle sichtbaren Fotos, neueste zuerst. Ohne Datum ans Ende."""
    if fresh:
        forget()
    if _cache["rows"] is not None and time.monotonic() - _cache["at"] < _TTL:
        return _cache["rows"]
    q = client()
    rows: list[dict] = []
    offset = None
    while True:
        batch, offset = q.scroll(
            collection_name=PHOTOS, scroll_filter=visible(), limit=1024, offset=offset,
            with_payload=FIELDS, with_vectors=False,
        )
        rows.extend({**(p.payload or {}), "id": str(p.id)} for p in batch)
        if offset is None:
            break
    rows.sort(key=lambda r: (r.get("date") or "", r.get("taken_at") or "", r["id"]), reverse=True)
    _cache.update(at=time.monotonic(), rows=rows)
    return rows


def _handwork(row: dict) -> set:
    """Was an diesem Eintrag von Hand haengt und mit ihm verloren ginge."""
    out = {("person", p) for p in row.get("person_ids") or []}
    out |= {("notiz", a) for a in row.get("annotations") or []}
    if row.get("caption_locked"):
        out.add(("text", row.get("caption_de")))
    if row.get("event_name"):
        out.add(("serie", row["event_name"]))
    return out


#: Ordnernamen, die eine Sicherung verraten: benannt, aber kein Album.
_BACKUP = re.compile(r"\b(back-?up|sicherung|kopien?|copy|copies|duplikate?)\b|\b(alt|old)$", re.I)


def _is_album(name: str | None) -> bool:
    return not is_generic_album(name) and not _BACKUP.search(name or "")


def _rank(row: dict) -> tuple:
    """Welche von mehreren gleichen Dateien bleibt: die mit Handarbeit, dann
    die im benannten Album, dann die beschriebene, dann der kuerzeste Pfad."""
    return (-len(_handwork(row)), not _is_album(row.get("folder_name")),
            not row.get("caption_de"),
            len(row.get("file_path") or ""), row.get("file_path") or "", row["id"])


def _one_per_file(rows: list[dict]) -> list[dict]:
    """Bitgleiche Dateien einmal zeigen, und zwar die, die auch bliebe."""
    best: dict[str, dict] = {}
    for r in rows:
        digest = r.get("content_sha256")
        if digest and (digest not in best or _rank(r) < _rank(best[digest])):
            best[digest] = r
    return [r for r in rows if not r.get("content_sha256") or best[r["content_sha256"]] is r]


def _item(row: dict) -> dict:
    return {
        "id": row["id"],
        "date": row.get("date"),
        "kind": row.get("kind") or "photo",
        "duration_s": row.get("duration_s"),
        "folder_name": row.get("folder_name"),
        "caption_display": row.get("caption_display"),
        "caption_de": unwrap_caption(row.get("caption_de")) or None,
        "person_names": row.get("person_names") or [],
    }


@router.get("/timeline")
def timeline(
    media: Literal["all", "photo", "video"] = "all", album: Optional[str] = None,
    own: bool = False, limit: int = 120, offset: int = 0, fresh: bool = False,
) -> dict:
    """Alle Fotos, neueste zuerst; `own` laesst Empfangenes und Screenshots weg.

    `fresh` nach einem Einlese-Lauf: sonst zeigte die Seite bis zu 15 s lang den
    alten Stand und behauptete daneben, die neuen Fotos seien da.
    """
    rows = _rows(fresh)
    if album:
        rows = [r for r in rows if r.get("folder_name") == album]
    if media != "all":
        rows = [r for r in rows if (r.get("kind") or "photo") == media]
    if own:
        rows = [r for r in rows
                if (r.get("channel") or channel(r.get("file_path") or "")) == CAMERA]
    rows = _one_per_file(rows)
    years: list[dict] = []
    for i, r in enumerate(rows):
        year = (r.get("date") or "")[:4]
        if not years or years[-1]["year"] != year:
            years.append({"year": year, "offset": i, "count": 0})
        years[-1]["count"] += 1
    offset = max(0, offset)
    page = rows[offset : offset + max(1, min(limit, 500))]
    return {"total": len(rows), "offset": offset, "years": years,
            "items": [_item(r) for r in page]}


@router.get("/albums")
def albums(limit: int = 60) -> dict:
    """Benannte Alben, das mit dem neuesten Foto zuerst.

    Sammelordner wie `Camera` sind kein Album: dort steckt jedes Datum drin,
    und sie stuenden immer vorn.
    """
    groups: dict[str, list[dict]] = {}
    for r in _rows():
        name = r.get("folder_name")
        if name and _is_album(name):
            groups.setdefault(name, []).append(r)
    out = []
    for name, members in groups.items():
        rows = _one_per_file(members)
        days = [r["date"] for r in rows if r.get("date")]
        cover = next((r for r in rows if (r.get("kind") or "photo") == "photo"), rows[0])
        out.append({"name": name, "count": len(rows), "cover": cover["id"],
                    "from": min(days, default=None), "to": max(days, default=None)})
    out.sort(key=lambda a: (a["to"] or "", a["name"]), reverse=True)
    return {"total": len(out), "albums": out[: max(1, limit)]}


def _keys(row: dict, st: os.stat_result) -> set:
    """Woran sich zeigt, dass zwei Eintraege dieselbe Datei meinen."""
    return {(st.st_dev, st.st_ino), (row.get("file_path") or "").casefold()}


def _maybe_same(copy: dict, st: os.stat_result, keep: dict, keep_st: os.stat_result) -> str:
    """Dieselbe Freigabe, zweimal eingebunden, ist am Inode nicht zu erkennen."""
    a, b = Path(copy["file_path"]), Path(keep["file_path"])
    if st.st_dev != keep_st.st_dev and a.parts[-2:] == b.parts[-2:]:
        return ("liegt auf einem anderen Laufwerk unter demselben Namen. Ist dort derselbe "
                "Ordner zweimal eingebunden, wäre es dieselbe Datei")
    return ""


def _stat(row: dict) -> os.stat_result | None:
    try:
        return os.stat(row.get("file_path") or "")
    except OSError:
        return None


def _only_here(copy: dict, keep: dict) -> str:
    """Was mit dieser Kopie verloren ginge; leer heisst: nichts.

    Solche Kopien wirft kein Sammelknopf weg, sie brauchen einen eigenen Blick.
    """
    if _handwork(copy) - _handwork(keep):
        return "trägt Namen, Notizen oder einen Text, die der anderen fehlen"
    album = copy.get("folder_name")
    if _is_album(album) and album != keep.get("folder_name"):
        return f"gehört auch zum Album „{album}“"
    return ""


@router.get("/duplicates")
def duplicates(limit: int = 200) -> dict:
    """Bitgleiche Dateien, die mehrfach daliegen, und welche davon bleibt.

    Der Index allein genuegt dafuer nicht. Ein alter Eintrag, dessen Datei
    laengst woanders liegt, saehe aus wie ein Doppel, und wer dann das "Doppel"
    loescht, loescht die einzige Datei. Es zaehlen deshalb nur Dateien, die
    gerade wirklich daliegen, gleich gross sind und nicht dieselbe sind.
    """
    by_hash: dict[str, list[dict]] = {}
    for r in _rows():
        if r.get("content_sha256") and r.get("file_path"):
            by_hash.setdefault(r["content_sha256"], []).append(r)
    groups, extra, freed = [], 0, 0
    for rows in by_hash.values():
        if len(rows) < 2:
            continue
        rows.sort(key=_rank)
        there = [(r, st) for r in rows if (st := _stat(r))]
        if len(there) < 2:
            continue
        keep, keep_stat = there[0]
        seen = _keys(keep, keep_stat)
        copies = []
        for r, st in there[1:]:
            if st.st_size != keep_stat.st_size or seen & _keys(r, st):
                continue
            seen |= _keys(r, st)
            copies.append((r, st))
        if not copies:
            continue
        extra += len(copies)
        freed += sum(st.st_size for _, st in copies)
        groups.append({
            "keep": {**_item(keep), "folder": str(Path(keep["file_path"]).parent)},
            "copies": [{**_item(r), "folder": str(Path(r["file_path"]).parent),
                        "bytes": st.st_size,
                        "extra": _only_here(r, keep) or _maybe_same(r, st, keep, keep_stat)}
                       for r, st in copies],
        })
    groups.sort(key=lambda g: g["keep"].get("date") or "", reverse=True)
    return {"groups": groups[: max(1, limit)], "total_groups": len(groups),
            "copies": extra, "bytes": freed}


# --------------------------------------------------------------------------
# Herunterladen
# --------------------------------------------------------------------------

#: Kennungen stehen in der Adresse, und die ist begrenzt.
MAX_IDS = 200
_CHUNK = 1 << 20


class _Pipe:
    """Schreibziel fuer `zipfile`, aus dem laufend abgeholt wird.

    So entsteht das Archiv beim Senden: keine Zwischendatei und nie mehr als
    ein Stueck im Speicher.
    """

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._pos = 0

    def write(self, data) -> int:
        self._parts.append(bytes(data))
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    def flush(self) -> None:
        """`zipfile` ruft das auf; hier gibt es nichts zu leeren."""

    def take(self) -> bytes:
        out, self._parts = b"".join(self._parts), []
        return out


def _names(paths: list[str]) -> list[str]:
    """Dateinamen im Archiv; gleiche Namen aus zwei Ordnern werden nummeriert."""
    used: set[str] = set()
    out = []
    for path in paths:
        p = Path(path)
        name, n = p.name, 2
        while name.casefold() in used:
            name, n = f"{p.stem} ({n}){p.suffix}", n + 1
        used.add(name.casefold())
        out.append(name)
    return out


def zip_stream(paths: list[str]) -> Iterator[bytes]:
    pipe = _Pipe()
    missing: list[str] = []
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_STORED, strict_timestamps=False) as zf:  # type: ignore[arg-type]
        for path, name in zip(paths, _names(paths)):
            try:
                src = open(path, "rb")
            except OSError as e:
                logger.warning("Nicht im Download: %s (%s)", path, e)
                missing.append(name)
                continue
            with src:
                info = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                with zf.open(info, "w", force_zip64=info.file_size > 1 << 31) as dst:
                    while chunk := src.read(_CHUNK):
                        dst.write(chunk)
                        yield pipe.take()
        if missing:
            # Ein Archiv, dem still Fotos fehlen, faellt niemandem auf.
            zf.writestr("NICHT DABEI.txt", "Diese Dateien waren nicht lesbar:\n"
                        + "\n".join(missing) + "\n")
    yield pipe.take()


@router.get("/download")
def download(album: Optional[str] = None, ids: str = "") -> StreamingResponse:
    """Ein Album oder eine Auswahl als ZIP, die Originale unveraendert."""
    if album:
        rows = [r for r in _one_per_file(_rows()) if r.get("folder_name") == album]
        title = album
    else:
        wanted = [i for i in ids.split(",") if i]
        if not wanted:
            raise HTTPException(400, "Weder Album noch Fotos angegeben.")
        if len(wanted) > MAX_IDS:
            raise HTTPException(400, f"Höchstens {MAX_IDS} Fotos auf einmal.")
        chosen = set(wanted)
        rows = [r for r in _rows() if r["id"] in chosen]
        title = f"PhotoVault {datetime.now(timezone.utc):%Y-%m-%d}"
    paths = [r["file_path"] for r in rows
             if r.get("file_path") and not outside_library(r["file_path"])]
    if not paths:
        raise HTTPException(404, "Keine Fotos dazu gefunden.")
    name = f"{title}.zip"
    ascii_name = "".join(c if c.isascii() and (c.isalnum() or c in " .-_") else "_" for c in name)
    return StreamingResponse(zip_stream(paths), media_type="application/zip", headers={
        "Content-Disposition":
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}",
        "Cache-Control": "no-store",
    })
