"""Papierkorb: erst vormerken, dann wirklich loeschen.

Eigener Router unter `/api/trash`, nicht unter `/api/photos/trash`: dort
faengt `GET /api/photos/{point_id}` die Anfrage ab und haelt „trash" fuer eine
Foto-Kennung. Die POSTs kamen durch, das GET nicht -- ein Fehler, der nur an
einer von drei Routen sichtbar war.
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from api.archive import source_unavailable
from api.qdrant_util import FACES, PHOTOS, TRASH_KEY, client, visible
from api.routes import library
from api.thumbs import drop_cached
from ingest import image_space
from ingest.identity import content_hash

logger = logging.getLogger(__name__)
router = APIRouter()

# --------------------------------------------------------------------------
# Papierkorb
# --------------------------------------------------------------------------
#
# Zweistufig, und die erste Stufe faesst absichtlich keine Datei an. Ein
# Vermerk im Payload ist sofort, folgenlos und vollstaendig umkehrbar -- wer
# tausend Screenshots markiert und dann zweifelt, hat nichts verloren. Erst
# das Leeren loescht, und dann richtig: Datei, Punkt, Gesichter, Vorschaubild.
#
# Bewusst kein Verschieben in einen Papierkorb-Ordner als erste Stufe: das
# waere zweimal Datei-I/O fuer denselben Zweck, und ein abgebrochener Umzug
# hinterlaesst einen Zustand, den niemand mehr versteht.

TRASH_LOG = Path(__file__).resolve().parent.parent.parent / "logs"

# Die Wurzel und die Schranke liegen in ingest/spaces.py -- dort steht schon
# die Rechnung, was zur Sammlung gehoert, und die Albumliste braucht sie
# ebenfalls. Zwei Fassungen davon waeren zwei Wahrheiten.
from ingest.spaces import photo_root, under_root  # noqa: E402


class TrashRequest(BaseModel):
    photo_ids: list[str]
    #: `False` holt sie wieder heraus.
    trashed: bool = True
    #: Nur was jetzt noch eine ueberzaehlige Kopie ist. Die Liste der Doppelten
    #: kann lange offen stehen; ist das Original inzwischen weg, waere die
    #: "Kopie" die letzte Datei.
    copies_only: bool = False


@router.post("")
def set_trash(req: TrashRequest) -> dict:
    """In den Papierkorb legen oder daraus retten."""
    if not req.photo_ids:
        raise HTTPException(400, "photo_ids ist leer")
    skipped = {}
    if req.trashed and req.copies_only:
        copies = {c["id"] for g in library.duplicates(limit=sys.maxsize)["groups"]
                  for c in g["copies"]}
        wanted = req.photo_ids
        req.photo_ids = [i for i in wanted if i in copies]
        skipped = {"skipped": len(wanted) - len(req.photo_ids)}
        if not req.photo_ids:
            return {"trashed": 0, **skipped}
    q = client()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        if req.trashed:
            q.set_payload(
                collection_name=PHOTOS,
                payload={"trashed_at": stamp},
                points=req.photo_ids,
                wait=True,
            )
        else:
            q.clear_payload_keys(
                collection_name=PHOTOS, keys=["trashed_at"],
                points=req.photo_ids, wait=True,
            )
    except AttributeError:
        # Aeltere Clients kennen `clear_payload_keys` nicht.
        q.set_payload(collection_name=PHOTOS, payload={"trashed_at": None},
                      points=req.photo_ids, wait=True)
    except Exception as e:
        logger.exception("Trash failed")
        raise HTTPException(500, f"Papierkorb fehlgeschlagen: {e}") from e
    library.forget()
    return {"trashed" if req.trashed else "restored": len(req.photo_ids), **skipped}


@router.get("")
def list_trash(limit: int = 200, offset: int = 0) -> dict:
    """Was zur Loeschung vorgemerkt ist, neueste Markierung zuerst."""
    from qdrant_client.models import Filter, IsEmptyCondition, PayloadField

    q = client()
    marked: list[dict] = []
    offset_id = None
    while True:
        batch, offset_id = q.scroll(
            collection_name=PHOTOS, limit=512, offset=offset_id,
            with_payload=True, with_vectors=False,
            scroll_filter=Filter(
                must_not=[IsEmptyCondition(is_empty=PayloadField(key="trashed_at"))]
            ),
        )
        for point in batch:
            payload = point.payload or {}
            marked.append({
                "id": str(point.id),
                "file_path": payload.get("file_path"),
                "trashed_at": payload.get("trashed_at"),
                "caption_display": payload.get("caption_display"),
                "caption_de": payload.get("caption_de"),
                "date": payload.get("date"),
                "scene_tags": (payload.get("scene_tags") or [])[:6],
                "person_names": payload.get("person_names") or [],
                "file_size": payload.get("file_size"),
            })
        if offset_id is None:
            break
    marked.sort(key=lambda m: m["trashed_at"] or "", reverse=True)
    page = marked[offset : offset + max(1, limit)]
    return {
        "total": len(marked),
        "bytes": sum(m["file_size"] or 0 for m in marked),
        "photos": page,
        "offset": offset,
        "returned": len(page),
        # Was beim Loeschen unwiederbringlich verloren geht -- das darf man
        # nicht erst hinterher erfahren.
        "with_caption": sum(1 for m in marked if m["caption_de"]),
        "with_person": sum(1 for m in marked if m["person_names"]),
    }


class EmptyTrashRequest(BaseModel):
    #: Leer = alles, was im Papierkorb liegt.
    photo_ids: list[str] = []
    #: Ohne das passiert nichts. Es gibt kein Zurueck.
    confirm: bool = False
    #: Wie viele Fotos der Mensch bestaetigt hat. Liegen inzwischen mehr im
    #: Papierkorb (vom Handy aus hineingelegt), gilt sein Ja nicht fuer die.
    expected: Optional[int] = None


def _shown_elsewhere(q, points: list) -> set[str]:
    """Kennungen, deren Datei auch ein Eintrag ausserhalb des Papierkorbs zeigt.

    Zwei Eintraege auf derselben Datei gibt es aus Laeufen vor dem 23.12.2026
    (`ingest.pipeline._points_at`) und bei Pfaden, die sich nur in der
    Schreibweise unterscheiden oder ueber eine Verknuepfung fuehren. Wer den
    einen wegwirft, darf die Datei des anderen nicht verlieren.
    """
    from qdrant_client.models import FieldCondition, Filter, MatchAny

    def others(key: str, values: set[str]) -> dict[str, set[str]]:
        """Wert -> Pfade der sichtbaren Eintraege, die ihn tragen."""
        out: dict[str, set[str]] = {}
        todo = sorted(values)
        for i in range(0, len(todo), 128):
            offset = None
            while True:
                batch, offset = q.scroll(
                    collection_name=PHOTOS, limit=512, offset=offset,
                    scroll_filter=visible(Filter(must=[
                        FieldCondition(key=key, match=MatchAny(any=todo[i : i + 128]))])),
                    with_payload=[key, "file_path", TRASH_KEY], with_vectors=False,
                )
                for p in batch:
                    row = p.payload or {}
                    if row.get(key) and row.get("file_path") and not row.get(TRASH_KEY):
                        out.setdefault(row[key], set()).add(row["file_path"])
                if offset is None:
                    break
        return out

    rows = {str(p.id): p.payload or {} for p in points}
    by_path = others("file_path", {r["file_path"] for r in rows.values() if r.get("file_path")})
    by_hash = others("content_sha256",
                     {r["content_sha256"] for r in rows.values() if r.get("content_sha256")})
    return {i for i, r in rows.items()
            if r.get("file_path") in by_path
            or any(_same_file(r.get("file_path") or "", other)
                   for other in by_hash.get(r.get("content_sha256") or "", ()))}


def _same_file(a: str, b: str) -> bool:
    try:
        one, two = os.stat(a), os.stat(b)
    except OSError:
        return False
    if not os.path.samestat(one, two):
        return False
    # Ein fester Link ist ein eigener Name: den anderen kostet das Loeschen nichts.
    return one.st_nlink < 2 or a.casefold() == b.casefold()


def _replaced(payload: dict, path: str) -> bool:
    """Liegt an diesem Pfad heute etwas anderes als das weggeworfene Foto?

    Kameras zaehlen nach `IMG_9999` wieder von vorn, und wer eine Karte ueber
    einen alten Ordner kopiert, ersetzt Dateien gleichen Namens. Das Einlesen
    haelt den Pfad fuer bekannt, niemand hat das neue Bild je gesehen.

    Gelesen wird die Datei nur, wenn ihre Zeit nicht mehr stimmt.
    """
    known = {h for h in (payload.get("file_sha256"), payload.get("content_sha256")) if h}
    if not known:
        return False
    try:
        if not library._touched(payload, os.stat(path)):
            return False
    except OSError:
        return False        # was hier klemmt, meldet das Loeschen selbst
    digest = content_hash(path)
    return digest is not None and digest not in known


@router.post("/empty")
def empty_trash(req: EmptyTrashRequest) -> dict:
    """Endgueltig loeschen: Datei, Indexpunkt, Gesichter, Vorschaubild.

    Es gibt kein Zurueck. Deshalb sechs Vorkehrungen:

    * `confirm` muss gesetzt sein.
    * Geloescht wird nur, was wirklich im Papierkorb liegt. Kennungen in
      `photo_ids` waehlen aus dem Papierkorb aus, sie umgehen ihn nicht.
    * Geloescht wird nur innerhalb der Bibliothek (siehe `photo_root`).
    * Zeigt noch ein sichtbarer Eintrag auf dieselbe Datei, geht nur der
      weggeworfene Eintrag, die Datei bleibt (`shared` in der Antwort).
    * Liegt am Pfad inzwischen eine andere Datei, bleibt sie (`failed`).
    * Jeder geloeschte Pfad landet vorher in einem Protokoll unter `logs/`.
      Rueckgaengig macht das nichts, aber man kann hinterher sehen, was weg
      ist -- und das ist der Unterschied zwischen einem Fehler und einem
      Raetsel.

    Was sich nicht loeschen liess, bleibt im Papierkorb und im Index und steht
    unter `failed`. Bis 23.12.2026 verschwand der Punkt samt Namen und
    Gesichtern auch dann, wenn die Datei liegen blieb -- bei nur lesend
    eingebundenem Ordner, und bei abgehaengtem NAS fuer den ganzen Papierkorb.

    Was die zweite und dritte Schranke aussortiert haben, steht als
    `skipped` und `outside` in der Antwort: stillschweigend weniger zu
    loeschen als verlangt waere genauso schlecht wie zu viel.
    """
    from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

    q = client()
    ids = req.photo_ids
    if not ids:
        ids = [p["id"] for p in list_trash(limit=1_000_000)["photos"]]
        if req.expected is not None and len(ids) > req.expected:
            raise HTTPException(409, f"Im Papierkorb liegen inzwischen {len(ids)} Fotos, bestätigt "
                                     f"waren {req.expected}. Nichts gelöscht, bitte neu ansehen.")
    if not ids:
        return {"deleted": 0, "note": "Der Papierkorb ist leer."}

    found = []
    for i in range(0, len(ids), 128):
        found.extend(q.retrieve(collection_name=PHOTOS, ids=ids[i : i + 128],
                                with_payload=True, with_vectors=False))

    # Zwei Schranken, beide vor der Bestätigungsfrage — damit die Vorschau
    # dieselbe Zahl nennt, die das Löschen dann trifft.
    #
    # Erstens: nur, was wirklich vorgemerkt ist. `req.photo_ids` wurde bisher
    # ungeprüft übernommen; die Papierkorb-Bedingung galt allein im Zweig
    # ohne Kennungen. Ein Aufruf mit beliebigen Kennungen und `confirm` hat
    # damit Fotos gelöscht, die nie im Papierkorb lagen — die erste, bewusst
    # umkehrbare Stufe ließ sich vollständig überspringen.
    #
    # Zweitens: nur innerhalb der Bibliothek. Der Pfad kommt aus dem Payload.
    root = photo_root()
    if not root:
        raise HTTPException(
            500,
            "Bibliothekswurzel unbekannt — es wird nichts gelöscht. sources.txt "
            "prüfen oder PHOTOVAULT_PHOTO_ROOT setzen.",
        )

    erlaubt, nicht_vorgemerkt, ausserhalb = [], [], []
    for point in found:
        payload = point.payload or {}
        if not payload.get(TRASH_KEY):
            nicht_vorgemerkt.append(str(point.id))
            continue
        path = payload.get("file_path") or ""
        if path and not under_root(path, root):
            ausserhalb.append(path)
            continue
        erlaubt.append(point)
    found = erlaubt

    # Immer dieselben Schluessel, egal welcher Weg genommen wird. Eine
    # Antwort, deren Gestalt vom Ausgang abhaengt, zwingt jeden Aufrufer zu
    # einer Fallunterscheidung -- und der Aufrufer vergisst sie.
    leer = {"deleted": 0, "files": 0, "shared": 0, "thumbs": 0, "failed": [],
            "skipped": len(nicht_vorgemerkt), "outside": len(ausserhalb)}
    if not found:
        note = ("Nichts davon liegt im Papierkorb." if nicht_vorgemerkt or ausserhalb
                else "Keine dieser Kennungen steht im Index.")
        return {**leer, "note": note}
    if not req.confirm:
        return {**leer, "would_delete": len(found),
                "note": "Ohne confirm wird nichts gelöscht."}

    shared = _shown_elsewhere(q, found)
    TRASH_LOG.mkdir(parents=True, exist_ok=True)
    record = TRASH_LOG / f"deleted-{int(datetime.now(timezone.utc).timestamp())}.log"
    deleted_files = 0
    failed: list[dict] = []
    done = []
    # Anhaengen: zwei Laeufe in derselben Sekunde teilen sich den Namen, und
    # mit "w" war das erste Protokoll weg.
    with record.open("a", encoding="utf-8") as log:
        for point in found:
            payload = point.payload or {}
            path = payload.get("file_path") or ""
            if str(point.id) in shared:
                done.append(point)
                continue
            if path and _replaced(payload, path):
                failed.append({"path": path, "error": "Die Datei wurde seit dem Einlesen ersetzt oder "
                               "geändert, sie bleibt liegen. Soll sie weg, im Dateimanager löschen."})
                continue
            log.write(f"{point.id}\t{path}\t{payload.get('caption_de') or ''}\n")
            log.flush()  # vor dem Loeschen auf der Platte, nicht danach
            if not path:
                done.append(point)
                continue
            try:
                Path(path).unlink()
                deleted_files += 1
                done.append(point)
            except FileNotFoundError:
                reason = source_unavailable(path)
                if reason:
                    failed.append({"path": path, "error": reason})
                    continue
                deleted_files += 1  # schon weg zaehlt als erledigt
                done.append(point)
            except Exception as e:
                failed.append({"path": path, "error": str(e)})

    found = done
    if not found:
        return {**leer, "failed": failed, "log": str(record)}

    photo_hashes = [(p.payload or {}).get("photo_id") for p in found]
    try:
        q.delete(collection_name=PHOTOS, points_selector=[str(p.id) for p in found], wait=True)
        image_space.forget(q, [str(p.id) for p in found])
        for h in [h for h in photo_hashes if h]:
            q.delete(
                collection_name=FACES,
                points_selector=FilterSelector(filter=Filter(must=[
                    FieldCondition(key="photo_id", match=MatchValue(value=h))
                ])),
                wait=True,
            )
    except Exception as e:
        logger.exception("Trash delete failed")
        raise HTTPException(500, f"Index aufräumen fehlgeschlagen: {e}") from e
    library.forget()

    # Mit Inhalts-Hash: unter dem liegen die Kacheln seit Stufe 3. Nur mit
    # dem Pfad war das ein Leerlauf, und das Geisterbild blieb.
    thumbs = sum(drop_cached((p.payload or {}).get("file_path") or "",
                             (p.payload or {}).get("content_sha256")) for p in found)
    return {
        "deleted": len(found),
        "files": deleted_files,
        "shared": sum(1 for p in found if str(p.id) in shared),
        "thumbs": thumbs,
        "failed": failed,
        "skipped": len(nicht_vorgemerkt),
        "outside": len(ausserhalb),
        "log": str(record),
    }
