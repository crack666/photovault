"""Dateien verschieben und den Index mitziehen.

Physisch immer `rename` auf demselben Volume. Der Qdrant-Punkt bleibt, wo er
ist — seit `photo_uid` eingefroren ist, hängt die Identität nicht mehr am
Pfad, und ein Umzug schreibt nur noch `file_path`, `folder_name` und `space`
um. Gesichter behalten ihre ID ohnehin; sonst zerbrechen Crop-URLs und
Personen-Zuordnungen.

Die andere Richtung deckt `recognize_moved` ab: eine Datei, die *ausserhalb*
von PhotoVault verschoben wurde. Ihr Inhalt sagt, dass sie dieselbe ist, ihr
Pfad nicht.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from ingest.filetimes import rename_same_volume
from ingest.folder_parser import album_dir
from ingest.identity import photo_id_for, point_id_for, uid_of
from ingest.spaces import root_from_index

logger = logging.getLogger(__name__)

#: Zeichen, die unter Windows und im Explorer Ordnernamen zerlegen.
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_PHOTOS = "photos"
_FACES = "faces"


def album_name_ok(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError("Name ist leer")
    if _BAD_NAME.search(cleaned) or cleaned.endswith(".") or cleaned.endswith(" "):
        raise ValueError(f"Ungültiger Ordnername: {name!r}")
    return cleaned


def replace_prefix(path: str, old_dir: str, new_dir: str) -> str:
    """Pfad umschreiben, sobald er unter `old_dir` liegt."""
    src = path.replace("\\", "/").rstrip("/")
    old = old_dir.replace("\\", "/").rstrip("/")
    new = new_dir.replace("\\", "/").rstrip("/")
    if src == old:
        return new
    if src.startswith(old + "/"):
        return new + src[len(old) :]
    return path


def _at_path(client, photos: str, path: str):
    """Welcher Punkt liegt (noch) an diesem Pfad?

    Vor Stufe 1 war die Punkt-ID aus dem Pfad gebildet, ein `retrieve`
    genuegte. Seit die Kennung eingefroren ist, passt sie nach dem ersten
    Verschieben nicht mehr zum Pfad -- die Frage ist jetzt wirklich "wer
    liegt hier", und die beantwortet nur eine Suche.
    """
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    filt = Filter(must=[FieldCondition(key="file_path", match=MatchValue(value=path))])
    batch, _ = client.scroll(
        collection_name=photos, scroll_filter=filt, limit=2,
        with_payload=True, with_vectors=False,
    )
    if batch:
        return batch[0]
    # Rueckfall fuer Punkte, die noch nie migriert wurden: dort stimmt die
    # alte Rechnung noch.
    got = client.retrieve(
        collection_name=photos, ids=[point_id_for(photo_id_for(path))],
        with_payload=True, with_vectors=False,
    )
    # Nur, wenn dort nicht laengst ein anderes Foto gemeint ist: die Kennung
    # eines verschobenen Fotos ist weiter die seines ersten Pfads.
    if got and (got[0].payload or {}).get("file_path") in (None, "", path):
        return got[0]
    return None


def migrate_photo(client, *, old_path: str, new_path: str, folder_name: str | None,
                  photos: str = _PHOTOS, faces: str = _FACES,
                  space_root: str | None = None) -> dict:
    """Einen verschobenen Punkt nachziehen -- ohne ihn zu bewegen.

    Vorher war das eine Operation an vier Stellen: den Punkt mit allen drei
    Vektoren holen, unter einer neuen ID neu schreiben, alle Gesichter
    umhaengen, den alten loeschen. Nur weil die Kennung `sha256(Pfad)` war
    und ein Verschieben sie aenderte.

    Seit sie eingefroren ist, bleibt der Punkt, wo er ist. Was sich aendert,
    ist der Pfad -- und was daran haengt: Albumname und Bereich. Die
    Gesichter behalten ihre Kennung und brauchen nur den neuen Pfad, weil
    ihre Zuschnitte aus der Datei kommen.

    Kein Vektor-Rundlauf (512 + 768 + 1024 Fliesskommazahlen je Foto), kein
    Upsert, kein Loeschen, kein Umhaengen. Und der Vorschaubild-Cache bleibt
    gueltig, weil er seit Stufe 3 am Inhalt haengt.

    `space_root` ist die Wurzel, unter der Bereiche gezaehlt werden. Ohne sie
    bliebe `space` stehen wie es war -- und genau das waere nach einem
    Verschieben aus dem Dump in die Bibliothek falsch.
    """
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    punkt = _at_path(client, photos, old_path)
    if punkt is None:
        raise KeyError(f"Foto nicht im Index: {old_path}")
    payload = dict(punkt.payload or {})
    uid = uid_of(payload)

    neu_payload = {"file_path": new_path}
    if folder_name:
        neu_payload["folder_name"] = folder_name
    if space_root is not None:
        from ingest.spaces import space_of

        neu_payload["space"] = space_of(new_path, space_root)
    client.set_payload(collection_name=photos, payload=neu_payload,
                       points=[punkt.id], wait=True)

    # Die Gesichter: ihre Kennung bleibt, nur der Pfad zieht mit. Gesucht
    # wird ueber die Kennung -- sie ist der Fremdschluessel, und genau
    # deshalb darf sie sich nicht bewegen.
    face_hits, offset = [], None
    filt = Filter(must=[FieldCondition(key="photo_id", match=MatchValue(value=uid))])
    while True:
        batch, offset = client.scroll(
            collection_name=faces, scroll_filter=filt, limit=64,
            offset=offset, with_payload=False, with_vectors=False,
        )
        face_hits.extend(batch)
        if offset is None:
            break
    if face_hits:
        client.set_payload(
            collection_name=faces, payload={"file_path": new_path},
            points=[f.id for f in face_hits], wait=True,
        )
    return {
        # Beide gleich: der Punkt ist derselbe. Die Felder bleiben, weil
        # Aufrufer `new_id` fuer ihre Rueckmeldung benutzen.
        "old_id": punkt.id,
        "new_id": punkt.id,
        "uid": uid,
        "faces": len(face_hits),
        "moved_point": False,
    }


def orphaned_by_content(client, photos: str = _PHOTOS, exists=None) -> dict[str, list]:
    """{Inhalts-Hash: Punkte}, deren Datei nicht mehr an ihrem Pfad liegt.

    Der Einstieg in die Wiedererkennung, und zwar von dieser Seite aus statt
    von den neuen Dateien -- aus Kostengruenden. Wuerde man jede unbekannte
    Datei hashen, kostete ein Erstlauf 14.593 volle Lesevorgaenge ueber das
    Netzlaufwerk (gemessen 35,8 ms bei kaltem Seiten-Cache, also rund neun
    Minuten) und faende garantiert nichts, weil der Index leer ist.

    Umgekehrt ist es ein Scroll plus ein `exists` je Punkt. Ist das Ergebnis
    leer -- der Normalfall -- wird keine einzige Datei gehasht.
    """
    import os

    exists = exists or os.path.exists
    out: dict[str, list] = {}
    offset = None
    while True:
        batch, offset = client.scroll(
            collection_name=photos, limit=1024, offset=offset,
            with_payload=["file_path", "content_sha256", "file_sha256"], with_vectors=False,
        )
        for p in batch:
            pl = p.payload or {}
            # `file_sha256` steht da, wo PhotoVault die Datei selbst geaendert
            # hat (EXIF); `content_sha256` ist der Stand beim Einlesen.
            h = pl.get("file_sha256") or pl.get("content_sha256")
            fp = pl.get("file_path")
            if not h or not fp or exists(fp):
                continue
            out.setdefault(h, []).append(p)
        if offset is None:
            return out


def recognize_moved(client, files: list[str], *, photos: str = _PHOTOS,
                    faces: str = _FACES, space_root: str | None = None,
                    exists=None) -> tuple[list[str], list[dict]]:
    """Unter unbekannten Dateien die erkennen, die nur verschoben wurden.

    Zurueck kommt (`bleibt`, `erkannt`): die Dateien, die wirklich neu sind,
    und die Umzuege, die stattdessen eingetragen wurden.

    Bis hierher war eine von aussen verschobene Datei ein *neues* Foto. Name,
    Beschreibung, Notizen, Bewertung und Gesichter blieben am alten Punkt
    haengen, dessen Datei es nicht mehr gab -- und niemand merkte es, weil
    beide Eintraege fuer sich plausibel aussahen. Das ist der Fall, den
    `photo_uid` loesen sollte; ohne diesen Schritt bliebe die Zusage in
    `ingest/identity.py` eine Absicht.

    Zwei Regeln, beide gegen stille Datenverluste:

    *Nur ein verwaister Kandidat wird uebernommen.* Liegen mehrere Punkte mit
    demselben Inhalt verwaist da, ist nicht entscheidbar, welcher gemeint
    ist. Dann wird die Datei als neu aufgenommen -- ein Eintrag zuviel ist
    reparierbar, zwei zusammengeworfene Historien nicht.

    *Ein Kandidat, dessen Datei noch existiert, wird nicht angefasst.* Dann
    ist die neue Datei eine Kopie, kein Umzug. Wuerde man den Punkt
    uebernehmen, verloere das noch vorhandene Original seinen Eintrag.
    """
    from ingest.identity import content_hash

    verwaist = orphaned_by_content(client, photos, exists=exists)
    if not verwaist:
        return files, []

    bleibt, erkannt = [], []
    for f in files:
        h = content_hash(f)
        kandidaten = verwaist.get(h or "") or []
        if len(kandidaten) != 1:
            if len(kandidaten) > 1:
                logger.info(
                    "%s: %d verwaiste Punkte mit gleichem Inhalt -- als neu "
                    "aufgenommen, statt zu raten", f, len(kandidaten))
            bleibt.append(f)
            continue
        alt = kandidaten[0]
        alt_pfad = (alt.payload or {}).get("file_path") or ""
        try:
            info = migrate_photo(
                client, old_path=alt_pfad, new_path=f,
                folder_name=Path(f).parent.name, photos=photos, faces=faces,
                space_root=space_root,
            )
        except Exception as e:
            logger.warning("Umzug %s -> %s nicht eingetragen: %s", alt_pfad, f, e)
            bleibt.append(f)
            continue
        # Verbraucht: derselbe Punkt darf nicht zwei neue Pfade bekommen.
        verwaist.pop(h, None)
        erkannt.append({"old_path": alt_pfad, "new_path": f, "uid": info.get("uid"),
                        "faces": info.get("faces", 0)})
        logger.info("wiedererkannt: %s liegt jetzt unter %s", alt_pfad, f)
    return bleibt, erkannt


def plan_album_rename(src: Path, new_name: str) -> dict:
    """Prüfen, ohne etwas zu verschieben."""
    src = Path(src)
    new_name = album_name_ok(new_name)
    dest = src.parent / new_name
    if not src.is_dir():
        raise FileNotFoundError(src)
    if dest.exists() and dest.resolve() != src.resolve():
        raise FileExistsError(dest)
    if src.name == new_name:
        raise ValueError("Name ist unverändert")
    if src.stat().st_dev != dest.parent.stat().st_dev:
        raise OSError("nicht dasselbe Volume")
    return {
        "from": str(src),
        "to": str(dest),
        "from_name": src.name,
        "to_name": new_name,
    }


def rename_album(
    client,
    src: Path,
    new_name: str,
    *,
    dry_run: bool = True,
    photos: str = _PHOTOS,
    faces: str = _FACES,
) -> dict:
    """Albumordner umbenennen (Move) und Index-IDs mitziehen."""
    plan = plan_album_rename(src, new_name)
    old_dir, new_dir = plan["from"], plan["to"]
    indexed = _photos_under(client, old_dir, photos)
    plan["photos"] = len(indexed)
    plan["dry_run"] = dry_run
    if dry_run:
        plan["ok"] = True
        return plan

    rename_same_volume(Path(old_dir), Path(new_dir))
    folder_name = Path(new_dir).name
    space_root = root_from_index(client, photos)
    migrated, failed = [], []
    for point in indexed:
        old_path = (point.payload or {}).get("file_path") or ""
        new_path = replace_prefix(old_path, old_dir, new_dir)
        # Ein Unterordner mit eigenem Namen bleibt sein eigenes Album.
        mine = (album_dir(Path(old_path)) == Path(old_dir)
                or album_dir(Path(new_path)) == Path(new_dir))
        try:
            migrated.append(migrate_photo(
                client, old_path=old_path, new_path=new_path,
                folder_name=folder_name if mine else None, photos=photos, faces=faces,
                space_root=space_root,
            ))
        except Exception as e:
            logger.exception("Index-Migration fehlgeschlagen für %s", old_path)
            failed.append({"path": old_path, "error": str(e)})
    plan["migrated"] = len(migrated)
    plan["faces"] = sum(m["faces"] for m in migrated)
    plan["failed"] = failed
    plan["ok"] = not failed
    # Caption-Kopfzeile enthält den Ordnernamen — ohne Vision neu setzen.
    try:
        from ingest.reembed import rebuild_text_vectors

        rebuild_text_vectors(client, [m["new_id"] for m in migrated], collection=photos)
    except Exception:
        logger.exception("Re-embed after album rename failed")
    return plan


LIBRARY_DIR_NAMES = {"fotos", "alben", "photos"}


def unique_dest(dest_dir: Path, filename: str) -> Path:
    dest = dest_dir / filename
    if not dest.exists():
        return dest
    stem, suf = Path(filename).stem, Path(filename).suffix
    n = 2
    while True:
        cand = dest_dir / f"{stem}-{n}{suf}"
        if not cand.exists():
            return cand
        n += 1


def library_root_for(file_paths: list[str]) -> Path:
    """Wohin eine aus einem Dump gezogene Serie gelegt wird.

    Unter `/mnt/photo/Handys/...` liegt meist ein Geschwister `Fotos` oder
    `Alben`. Das ist die Bibliothek, nicht der WhatsApp-Ordner selbst.
    """
    import os

    env = os.environ.get("PHOTOVAULT_LIBRARY")
    if env:
        return Path(env)
    for raw in file_paths:
        path = Path(raw)
        for parent in (path, *path.parents):
            if parent.name.lower() in LIBRARY_DIR_NAMES:
                return parent
            for cand in ("Fotos", "Alben", "photos"):
                sib = parent / cand
                if sib.is_dir():
                    return sib
    raise ValueError(
        "Kein Bibliotheksordner gefunden (Fotos/Alben). "
        "PHOTOVAULT_LIBRARY setzen oder dest_parent angeben."
    )


def dest_for_series(file_paths: list[str], name: str = "") -> dict:
    """Bibliotheksziel: Parent und optional Parent/Name.

    Ohne Treffer (kein Fotos/Alben, kein PHOTOVAULT_LIBRARY) bleiben beide
    Felder leer — die UI zeigt dann die Quellen trotzdem.
    """
    if not file_paths:
        return {"dest_parent": None, "dest": None}
    try:
        parent = library_root_for(file_paths)
    except ValueError:
        return {"dest_parent": None, "dest": None}
    cleaned = (name or "").strip()
    return {
        "dest_parent": str(parent),
        "dest": str(parent / cleaned) if cleaned else None,
    }


def needs_shelve(folders: list[str], series_name: str) -> bool:
    """Serie liegt noch im Dump oder verteilt — nicht den Dump umbenennen."""
    from ingest.events import is_generic_album

    if not folders:
        return True
    if any(is_generic_album(f) for f in folders):
        return True
    if len(folders) > 1:
        return True
    return False


def move_photos(
    client,
    point_ids: list[str],
    dest: Path,
    *,
    folder_name: str,
    dry_run: bool = True,
    reembed: bool = True,
    photos: str = _PHOTOS,
    faces: str = _FACES,
) -> dict:
    """Einzelne Dateien in einen neuen Ordner legen (Move, kein Copy).

    `reembed=False` laesst die Textvektoren, wie sie sind. Der Ordnername
    steckt im Vektor, nach einem Umzug ist er also veraltet -- aber jeder
    Vektor kostet einen Ollama-Aufruf, und wer tausend Screenshots aus der
    Bibliothek schiebt, will dafuer nicht die GPU belegen, die gerade
    Bildbeschreibungen rechnet. Nachziehen geht per POST /api/photos/reembed.
    """
    dest = Path(dest)
    folder_name = album_name_ok(folder_name)
    ids = [i for i in dict.fromkeys(point_ids) if i]
    if not ids:
        raise ValueError("keine Fotos")
    found = []
    for i in range(0, len(ids), 128):
        found.extend(
            client.retrieve(
                collection_name=photos, ids=ids[i : i + 128],
                with_payload=True, with_vectors=False,
            )
        )
    if not found:
        raise KeyError("keine dieser Fotos im Index")

    files = []
    skipped = []
    for point in found:
        payload = point.payload or {}
        old = payload.get("file_path") or ""
        if not old:
            skipped.append({"id": str(point.id), "reason": "kein Pfad"})
            continue
        src = Path(old)
        if dest.exists() and src.parent.resolve() == dest.resolve():
            skipped.append({"id": str(point.id), "reason": "liegt schon dort", "path": old})
            continue
        if not dry_run and not src.is_file():
            skipped.append({"id": str(point.id), "reason": "Datei fehlt", "path": old})
            continue
        target = unique_dest(dest, src.name)
        files.append({"id": str(point.id), "from": str(src), "to": str(target)})

    plan = {
        "dest": str(dest),
        "folder_name": folder_name,
        "photos": len(files),
        "skipped": skipped,
        "dry_run": dry_run,
        "files": files[:30],
    }
    if dry_run:
        plan["ok"] = True
        return plan

    if files:
        sample = Path(files[0]["from"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and dest.is_file():
            raise FileExistsError(dest)
        dest.mkdir(parents=True, exist_ok=True)
        if sample.exists() and sample.stat().st_dev != dest.stat().st_dev:
            raise OSError("nicht dasselbe Volume — kein Copy, Abbruch")

    space_root = root_from_index(client, photos)
    migrated, failed = [], []
    for item in files:
        try:
            target = unique_dest(dest, Path(item["from"]).name)
            rename_same_volume(Path(item["from"]), target)
        except Exception as e:
            logger.exception("Move fehlgeschlagen für %s", item["from"])
            failed.append({"path": item["from"], "error": str(e)})
            continue
        try:
            migrated.append(
                migrate_photo(
                    client,
                    old_path=item["from"],
                    new_path=str(target),
                    folder_name=folder_name,
                    photos=photos,
                    faces=faces,
                    space_root=space_root,
                )
            )
        except Exception as e:
            # Der Index antwortet nicht. Weiterzumachen hiesse, auch den Rest zu
            # bewegen, ohne dass ein Eintrag weiss, wohin.
            logger.exception("Index nicht nachgezogen für %s, Abbruch", item["from"])
            failed.append({"path": item["from"], "error": f"liegt jetzt unter {target}, der Index "
                           f"weiss es noch nicht (nächstes Einlesen holt es nach): {e}"})
            rest = files[len(migrated) + len(failed):]
            failed += [{"path": r["from"], "error": "nicht verschoben, Abbruch davor"} for r in rest]
            break
    plan["migrated"] = len(migrated)
    plan["new_ids"] = [m["new_id"] for m in migrated]
    plan["faces"] = sum(m.get("faces", 0) for m in migrated)
    plan["failed"] = failed
    plan["ok"] = not failed
    plan["reembedded"] = 0
    if reembed and migrated:
        try:
            from ingest.reembed import rebuild_text_vectors

            stats = rebuild_text_vectors(client, [m["new_id"] for m in migrated],
                                         collection=photos)
            plan["reembedded"] = stats.get("updated", 0)
        except Exception:
            logger.exception("Re-embed after shelve failed")
    return plan


def _photos_under(client, directory: str, collection: str) -> list:
    """Fotos, deren file_path unter diesem Ordner liegt, auch in Unterordnern.

    Bis 02.01.2027 wurde zuerst nach dem Albumnamen gefiltert. Hatte der Ordner
    eigene Fotos *und* Unterordner mit anderem Namen, zog das Umbenennen deren
    Dateien mit, ihre Eintraege aber nicht: Bild weg, Namen am toten Pfad.
    """
    prefix = directory.replace("\\", "/").rstrip("/") + "/"
    exact = directory.replace("\\", "/").rstrip("/")

    def under(point) -> bool:
        path = ((point.payload or {}).get("file_path") or "").replace("\\", "/")
        return path == exact or path.startswith(prefix)

    return [p for p in _scroll(client, collection, None) if under(p)]


def _scroll(client, collection: str, filt) -> list:
    out, offset = [], None
    while True:
        try:
            batch, offset = client.scroll(
                collection_name=collection, scroll_filter=filt, limit=256,
                offset=offset, with_payload=["file_path", "folder_name", "photo_id"],
                with_vectors=False,
            )
        except Exception:
            if filt is not None:
                return _scroll(client, collection, None)
            raise
        out.extend(batch)
        if offset is None:
            break
    return out
