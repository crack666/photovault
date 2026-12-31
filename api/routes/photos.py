"""Fotos nachtraeglich anreichern: eigene Notizen, dann neu einbetten.

Das ist Wissen, das kein Modell aus Pixeln holen kann -- "das war im Stripclub",
"das ist Omas Garten". Es macht Teilmengen innerhalb eines Events unterscheidbar
und verknuepft gleichartige Abschnitte ueber Events hinweg.
"""
from __future__ import annotations

import logging
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from api.archive import media_http_error, source_unavailable, why_unavailable
from api.qdrant_util import FACES, PHOTOS, client, visible
from api.thumbs import drop_cached, make_thumb
from ingest.captioner import unwrap_caption
from ingest.reembed import apply_annotations, rebuild_text_vectors
from ingest.spaces import outside_library

logger = logging.getLogger(__name__)
router = APIRouter()



class AnnotateRequest(BaseModel):
    photo_ids: list[str] = Field(..., description="Qdrant-Punkt-IDs der markierten Fotos")
    annotations: list[str] = Field(default_factory=list)
    mode: Literal["add", "remove", "replace"] = "add"
    reembed: bool = Field(True, description="Text-Vektoren direkt neu rechnen")


class AnnotateResponse(BaseModel):
    changed: int
    missing: int
    reembedded: int
    failed: int


class ReembedRequest(BaseModel):
    photo_ids: Optional[list[str]] = None
    folder_name: Optional[str] = Field(None, description="Statt IDs: ganzes Album")
    limit: int = 5000


#: Was die Detailansicht zeigt -- und woher es stammt. Die Herkunft ist hier
#: die eigentliche Information: ein EXIF-Datum wiegt anders als ein geratenes.
@router.get("/{point_id}")
def photo_detail(point_id: str) -> dict:
    q = client()
    try:
        points = q.retrieve(collection_name=PHOTOS, ids=[point_id], with_payload=True)
    except Exception as e:
        raise HTTPException(404, f"Foto nicht gefunden: {e}") from e
    if not points:
        raise HTTPException(404, "Foto nicht gefunden")
    p = points[0].payload or {}
    path = p.get("file_path") or ""
    exif = p.get("exif") or {}
    return {
        "id": point_id,
        "file_path": path,
        "file_name": path.rsplit("/", 1)[-1] if path else None,
        "kind": p.get("kind") or "photo",
        "duration_s": p.get("duration_s"),
        "folder_name": p.get("folder_name"),
        "event_name": p.get("event_name"),
        "sequence_in_folder": p.get("sequence_in_folder"),
        "caption_display": p.get("caption_display"),
        "caption_de": unwrap_caption(p.get("caption_de")) or None,
        "caption_source": p.get("caption_source") or ("manual" if p.get("caption_locked") else "llm"),
        "caption_locked": bool(p.get("caption_locked")),
        # Namen im Satz, die auf keinem Gesicht mehr stehen (`ingest/caption_names.py`).
        "caption_stale": p.get("caption_stale") or [],
        "date": p.get("date"),
        "date_source": p.get("date_source"),
        "date_confidence": p.get("date_confidence"),
        "taken_at": p.get("taken_at"),
        "file_mtime": p.get("file_mtime"),
        "file_ctime": p.get("file_ctime"),
        "file_size": p.get("file_size"),
        "location": p.get("location"),
        "location_source": p.get("location_source"),
        "gps": p.get("gps"),
        "person_names": p.get("person_names") or [],
        "person_ids": p.get("person_ids") or [],
        "person_suggestions": p.get("person_suggestions") or [],
        "face_count": p.get("face_count"),
        "scene_tags": p.get("scene_tags") or [],
        "annotations": p.get("annotations") or [],
        "camera": " ".join(x for x in (exif.get("Make"), exif.get("Model")) if x) or None,
        "exif": exif,
        "ingested_at": p.get("ingested_at"),
        "file_warning": p.get("file_warning"),
        # Damit die Grossansicht weiss, ob ihr Knopf "in den Papierkorb" oder
        # "zurueckholen" heissen muss. Ohne das stand beim Oeffnen eines schon
        # vorgemerkten Fotos das Falsche dran.
        "trashed_at": p.get("trashed_at"),
    }


class CaptionRequest(BaseModel):
    caption_de: str
    #: Von Hand geschriebene Captions überleben spätere Vision-Läufe.
    lock: bool = True


@router.post("/{point_id}/caption")
def set_caption(point_id: str, req: CaptionRequest) -> dict:
    """Caption von Hand setzen und gegen den nächsten Vision-Lauf schützen."""
    text = unwrap_caption(req.caption_de)
    q = client()
    try:
        points = q.retrieve(collection_name=PHOTOS, ids=[point_id], with_payload=True)
    except Exception as e:
        raise HTTPException(404, f"Foto nicht gefunden: {e}") from e
    if not points:
        raise HTTPException(404, "Foto nicht gefunden")
    q.set_payload(
        collection_name=PHOTOS,
        payload={
            "caption_de": text or None,
            "caption_source": "manual" if text else None,
            "caption_locked": bool(req.lock and text),
            "caption_stale": [],
        },
        points=[point_id],
        wait=True,
    )
    stats = rebuild_text_vectors(q, [point_id], collection=PHOTOS)
    return {"id": point_id, "caption_de": text or None,
            "locked": bool(req.lock and text), "reembedded": stats.get("updated", 0)}


#: Geschätzte Herkunft — der Mensch darf sie zur Aufnahmezeit machen.
_ESTIMATED_DATE = {"filename", "folder", "folder_name", "folder_json", "file_time", "album"}


@router.post("/{point_id}/accept-date")
def accept_date(point_id: str) -> dict:
    """Geschätztes Aufnahmedatum festschreiben — in den Index und, wo möglich, ins EXIF.

    Echte Kameradaten (`date_source=exif`) werden nicht überschrieben. Die
    Dateizeit bleibt erhalten.
    """
    q = client()
    try:
        points = q.retrieve(collection_name=PHOTOS, ids=[point_id], with_payload=True)
    except Exception as e:
        raise HTTPException(404, f"Foto nicht gefunden: {e}") from e
    if not points:
        raise HTTPException(404, "Foto nicht gefunden")
    payload = points[0].payload or {}
    source = payload.get("date_source") or ""
    if source == "accepted":
        return {"id": point_id, "already": True, "date": payload.get("date"),
                "taken_at": payload.get("taken_at"), "written": False}
    if source == "exif":
        raise HTTPException(400, "Aufnahmedatum stammt schon aus den Bilddaten")
    if source and source not in _ESTIMATED_DATE:
        raise HTTPException(400, f"Herkunft {source} wird nicht übernommen")
    when = _when_from_payload(payload)
    if when is None:
        raise HTTPException(400, "kein Datum zum Übernehmen")
    path = payload.get("file_path") or ""
    written, reason = False, ""
    if path:
        from ingest.exif_writer import write_capture_time

        try:
            out = write_capture_time(
                path, when, source="accepted", dry_run=False, overwrite=False,
            )
            written = bool(out.get("written"))
            reason = out.get("reason") or ""
            # Steht die Zeit schon in der Datei, ist sie Ortszeit. Der Index
            # haengt ihr trotzdem ein `Z` an; als UTC umgerechnet wurde aus dem
            # 31.12. um 23:30 der 1. Januar des naechsten Jahres.
            steht = out.get("previous")
            if steht and steht[:10].replace(":", "-") == payload.get("date"):
                when = datetime.strptime(steht, "%Y:%m:%d %H:%M:%S")
        except Exception as e:
            logger.warning("EXIF-Datum nicht schreibbar (%s): %s", path, e)
            reason = str(e)
    if written:
        _remember_hash(q, point_id, path)
    stamp = when.strftime("%Y-%m-%dT%H:%M:%S")
    if when.tzinfo is not None:
        from ingest.localtime import to_local

        day = to_local(when).strftime("%Y-%m-%d")
    else:
        day = when.strftime("%Y-%m-%d")
    q.set_payload(
        collection_name=PHOTOS,
        payload={
            "date": day,
            "taken_at": stamp,
            "date_source": "accepted",
            "date_confidence": 1.0,
        },
        points=[point_id],
        wait=True,
    )
    stats = rebuild_text_vectors(q, [point_id], collection=PHOTOS)
    return {
        "id": point_id,
        "date": day,
        "taken_at": stamp,
        "written": written,
        "exif_reason": reason,
        "reembedded": stats.get("updated", 0),
    }


class SetDateRequest(BaseModel):
    date: str
    time: str | None = None


@router.post("/{point_id}/date")
def set_date(point_id: str, req: SetDateRequest) -> dict:
    """Aufnahmedatum von Hand setzen — auch wenn der Index „EXIF“ sagt.

    Kopierzeit ohne DateTimeOriginal sieht aus wie Bilddaten. Der Mensch
    sieht Ordner und Nachbarn und korrigiert. Überschreibt den Index und,
    wo möglich, die Datei (Notiz `accepted`, Dateizeit bleibt).
    """
    day = (req.date or "").strip()
    try:
        # `strptime` nimmt auch `2008-4-1`; im Index sortiert und filtert das falsch.
        day = datetime.strptime(day, "%Y-%m-%d").date().isoformat()
    except ValueError as e:
        raise HTTPException(400, "Datum muss YYYY-MM-DD sein") from e
    clock = (req.time or "").strip()
    if clock:
        try:
            datetime.strptime(clock[:8], "%H:%M:%S" if clock.count(":") == 2 else "%H:%M")
        except ValueError as e:
            raise HTTPException(400, "Uhrzeit unlesbar") from e
        if clock.count(":") == 1:
            clock = clock + ":00"
        when = datetime.strptime(f"{day}T{clock[:8]}", "%Y-%m-%dT%H:%M:%S")
    else:
        when = datetime.strptime(day, "%Y-%m-%d")

    q = client()
    try:
        points = q.retrieve(collection_name=PHOTOS, ids=[point_id], with_payload=True)
    except Exception as e:
        raise HTTPException(404, f"Foto nicht gefunden: {e}") from e
    if not points:
        raise HTTPException(404, "Foto nicht gefunden")
    payload = points[0].payload or {}
    path = payload.get("file_path") or ""
    written, reason = False, ""
    if path:
        from ingest.exif_writer import write_capture_time

        try:
            out = write_capture_time(
                path, when, source="accepted", dry_run=False, overwrite=True,
            )
            written = bool(out.get("written"))
            reason = out.get("reason") or ""
        except Exception as e:
            logger.warning("EXIF-Datum nicht schreibbar (%s): %s", path, e)
            reason = str(e)
    if written:
        _remember_hash(q, point_id, path)
    stamp = when.strftime("%Y-%m-%dT%H:%M:%S")
    q.set_payload(
        collection_name=PHOTOS,
        payload={
            "date": day,
            "taken_at": stamp,
            "date_source": "accepted",
            "date_confidence": 1.0,
        },
        points=[point_id],
        wait=True,
    )
    stats = rebuild_text_vectors(q, [point_id], collection=PHOTOS)
    return {
        "id": point_id,
        "date": day,
        "taken_at": stamp,
        "written": written,
        "exif_reason": reason,
        "reembedded": stats.get("updated", 0),
    }


def _remember_hash(q, point_id: str, path: str) -> None:
    from ingest.identity import remember_file_hash

    try:
        remember_file_hash(q, point_id, path, PHOTOS)
    except Exception as e:
        logger.warning("Datei-Hash nicht gemerkt: %s (%s)", path, e)


def _when_from_payload(payload: dict) -> datetime | None:
    """Zeitpunkt aus dem Index.

    `taken_at` mit `Z` ist UTC und kommt mit Zone zurueck -- der EXIF-Schreiber
    rechnet in Ortszeit um (Issue #43). Mitternacht heisst „Uhr unbekannt“
    und bleibt der blanke Tag; umgerechnet waere daraus 02:00 geworden.
    """
    raw = str(payload.get("taken_at") or payload.get("date") or "")
    if len(raw) >= 19 and raw[11:19] != "00:00:00":
        from ingest.localtime import parse_utc

        aware = parse_utc(raw)
        if aware is not None:
            return aware.astimezone(timezone.utc)
    raw = raw.replace("Z", "")
    if len(raw) >= 19 and raw[11:19] == "00:00:00":
        raw = raw[:10]
    for fmt, n in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(raw[:n], fmt)
        except ValueError:
            continue
    return None


class BulkCaptionRequest(BaseModel):
    photo_ids: list[str]
    caption_de: str
    lock: bool = True
    #: Wie bei `annotate`. Der Haken in der Karte versprach Kontrolle ueber
    #: die GPU-Last und hatte hier keine Wirkung -- neu eingebettet wurde
    #: immer. Voreinstellung bleibt True, damit bestehende Aufrufer sich
    #: nicht anders verhalten.
    reembed: bool = Field(True, description="Text-Vektoren direkt neu rechnen")


@router.post("/caption/bulk")
def set_captions(req: BulkCaptionRequest) -> dict:
    """Dieselbe Caption auf viele Fotos -- für ganze Abschnitte eines Events."""
    text = unwrap_caption(req.caption_de)
    if not req.photo_ids:
        raise HTTPException(400, "photo_ids ist leer")
    if not text:
        raise HTTPException(400, "caption_de ist leer")
    q = client()
    q.set_payload(
        collection_name=PHOTOS,
        payload={"caption_de": text, "caption_source": "manual",
                 "caption_locked": bool(req.lock), "caption_stale": []},
        points=req.photo_ids,
        wait=True,
    )
    stats = (
        rebuild_text_vectors(q, req.photo_ids, collection=PHOTOS)
        if req.reembed else {}
    )
    return {"updated": len(req.photo_ids), "locked": bool(req.lock),
            "reembedded": stats.get("updated", 0)}


def _stamp_file_warning(q, point_id: str, payload: dict, warning: str) -> None:
    """Einmal setzen — die Datei ändert sich nicht von allein."""
    if payload.get("file_warning") == warning:
        return
    try:
        q.set_payload(
            collection_name=PHOTOS,
            payload={"file_warning": warning},
            points=[point_id],
            wait=True,
        )
        payload["file_warning"] = warning
    except Exception:
        logger.debug("file_warning for %s not stored", point_id)


@router.get("/{point_id}/thumb")
def photo_thumb(point_id: str, size: int = 320):
    """Verkleinertes JPEG des Fotos. Ohne das zeigt die Suche nur Text."""
    q = client()
    try:
        points = q.retrieve(
            collection_name=PHOTOS, ids=[point_id],
            with_payload=["file_path", "file_warning", "content_sha256", "poster_ss"],
        )
    except Exception as e:
        raise HTTPException(404, f"Foto nicht gefunden: {e}") from e
    if not points:
        raise HTTPException(404, "Foto nicht gefunden")
    payload = points[0].payload or {}
    path = payload.get("file_path")
    if not path:
        raise HTTPException(404, "Foto hat keinen Pfad")
    try:
        # Der Inhalts-Hash als Cache-Schluessel: gleiche Bytes, gleiche
        # Kachel. Fehlt er (noch nicht nachgetragen), faellt make_thumb auf
        # den Pfad zurueck -- die Umstellung ist damit nicht stufenweise
        # kaputt, sondern stufenweise besser.
        data, warn = make_thumb(path, size=size,
                                content_hash=payload.get("content_sha256"),
                                poster_ss=payload.get("poster_ss"))
    except Exception as e:
        logger.warning("Thumb failed for %s: %s", path, e)
        err = media_http_error(e, path)
        # Nur eine wirklich fehlende Datei vermerken — nicht den Mount-Ausfall.
        # Sonst klebt `file_warning=missing` an tausend Fotos, die da sind.
        if err.status_code == 404:
            _stamp_file_warning(q, point_id, payload, "missing")
        elif err.status_code >= 500 and source_unavailable(path) is None:
            _stamp_file_warning(q, point_id, payload, "unreadable")
        raise err from e
    # `make_thumb` prueft die Endemarkierung schon -- aber nur, wenn es das
    # Vorschaubild wirklich erzeugt. Hier noch einmal zu pruefen hiess: bei
    # *jedem* Abruf die Originaldatei auf dem Netzlaufwerk oeffnen, auch wenn
    # die Kachel aus dem Cache kam. Gemessen 14 ms von 24 ms je Anfrage --
    # der Cache sparte das Dekodieren, nicht den Weg zum NAS. Und weil ein
    # gesundes Foto nie einen Vermerk bekommt, wiederholte sich das fuer
    # immer.
    if warn and not payload.get("file_warning"):
        _stamp_file_warning(q, point_id, payload, warn)
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/{point_id}/media")
@router.get("/{point_id}/media/{name}")
def photo_media(point_id: str, name: str = ""):
    """Originaldatei — bei Videos mit Range, damit der Player spulen kann.

    Der Dateiname am Ende der Adresse wird nicht gelesen, er steht nur fuer
    den Browser da: wer das Bild aus der Grossansicht in den Explorer zieht,
    bekommt die Datei unter dem Namen, den die Adresse traegt. Ohne ihn hiess
    jede Kopie `media` (vorher `thumb.jpg`, und das zweite Bild ueberschrieb
    das erste).
    """
    q = client()
    try:
        points = q.retrieve(
            collection_name=PHOTOS, ids=[point_id],
            with_payload=["file_path", "kind"],
        )
    except Exception as e:
        raise HTTPException(404, f"Foto nicht gefunden: {e}") from e
    if not points:
        raise HTTPException(404, "Foto nicht gefunden")
    payload = points[0].payload or {}
    path = payload.get("file_path")
    if not path:
        raise HTTPException(404, "Foto hat keinen Pfad")
    blocked = why_unavailable(path)
    if blocked:
        raise HTTPException(503, blocked)
    src = Path(path)
    if not src.is_file():
        err = media_http_error(FileNotFoundError(path), path)
        raise err
    from ingest.media import kind_of, video_mime

    if kind_of(path) == "video":
        mime = video_mime(path)
    else:
        # Nicht pauschal JPEG: ein PNG oder HEIC unter falschem Typ zeigt der
        # Browser nicht an, und ein gezogenes HEIC bekaeme die falsche Endung.
        mime = mimetypes.guess_type(src.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=mime,
        filename=src.name,
        # inline: im neuen Tab angezeigt statt heruntergeladen.
        content_disposition_type="inline",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/annotate", response_model=AnnotateResponse)
def annotate(req: AnnotateRequest) -> AnnotateResponse:
    if not req.photo_ids:
        raise HTTPException(400, "photo_ids ist leer")
    if req.mode != "replace" and not req.annotations:
        raise HTTPException(400, "annotations ist leer")
    q = client()
    try:
        result = apply_annotations(
            q, req.photo_ids, req.annotations, mode=req.mode, collection=PHOTOS
        )
    except Exception as e:
        logger.exception("Annotate failed")
        raise HTTPException(500, f"Annotieren fehlgeschlagen: {e}") from e

    reembedded = failed = 0
    if req.reembed and result.get("changed_ids"):
        stats = rebuild_text_vectors(
            q, result["changed_ids"], collection=PHOTOS
        )
        reembedded, failed = stats["updated"], stats["failed"]
    return AnnotateResponse(
        changed=result["changed"],
        missing=result["missing"],
        reembedded=reembedded,
        failed=failed,
    )


@router.post("/reembed")
def reembed(req: ReembedRequest) -> dict:
    """Text-Vektoren neu bauen -- nach Labeling, Annotationen oder Metadaten-Fixes."""
    q = client()
    ids = req.photo_ids or []
    if not ids and req.folder_name:
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        filt = Filter(
            must=[FieldCondition(key="folder_name", match=MatchValue(value=req.folder_name))]
        )
        offset = None
        while len(ids) < req.limit:
            batch, offset = q.scroll(
                collection_name=PHOTOS,
                scroll_filter=filt,
                limit=min(256, req.limit - len(ids)),
                offset=offset,
                with_payload=False,
                with_vectors=False,
            )
            ids.extend(str(p.id) for p in batch)
            if offset is None:
                break
    if not ids:
        raise HTTPException(400, "Weder photo_ids noch ein Album mit Treffern angegeben")
    try:
        return rebuild_text_vectors(q, ids, collection=PHOTOS)
    except Exception as e:
        logger.exception("Reembed failed")
        raise HTTPException(500, f"Re-Embed fehlgeschlagen: {e}") from e


#: Mehr als das nimmt der Schwerpunkt nicht auf, ohne zu Brei zu werden --
#: und mehr Beispiele machen den Vorschlag nicht besser, nur langsamer.
MAX_POSITIVES = 64
MAX_SIMILAR = 2000


class SimilarRequest(BaseModel):
    """„Mehr davon" -- die Auswahl wird zur Abfrage."""

    photo_ids: list[str] = Field(..., description="Beispiele, denen die Treffer ähneln sollen")
    negative_ids: list[str] = Field(default_factory=list, description="Gegenbeispiele")
    #: `clip` = wie es aussieht, `text` = worum es geht (Album, Datum, Personen,
    #: Caption). Der Textvektor ist nur so gut wie die Captions, die schon da sind.
    using: Literal["clip", "text"] = "clip"
    #: `average` mittelt die Beispiele -- vorhersagbar, solange die Auswahl
    #: zusammengehört. `best` misst gegen jedes einzeln und trägt weiter,
    #: streut aber auch mehr.
    strategy: Literal["average", "best"] = "average"
    limit: int = 200
    score_threshold: Optional[float] = None


def _sample(ids: list[str], cap: int) -> list[str]:
    """Gleichmäßig ausdünnen statt vorn abschneiden -- sonst beschreibt eine
    Auswahl von 1 200 Fotos nur ihre ersten 64."""
    if len(ids) <= cap:
        return ids
    step = len(ids) / cap
    return [ids[int(i * step)] for i in range(cap)]


@router.post("/similar")
def similar(req: SimilarRequest) -> dict:
    """Ähnliche Fotos zu einer Auswahl.

    Das ist die Abfragesprache eines Vektorraums, und ohne sie ist eine Karte
    nur ein Poster: man sieht etwas, kann ihm aber nicht folgen.

    Gefragt wird über die Punkt-IDs, nicht über Vektoren -- Qdrant holt sie
    selbst. Damit kommt weder Ollama noch die GPU ins Spiel, und die Abfrage
    stört einen laufenden Caption-Lauf nicht.
    """
    if not req.photo_ids:
        raise HTTPException(400, "photo_ids ist leer")
    limit = max(1, min(req.limit, MAX_SIMILAR))
    positive = _sample(req.photo_ids, MAX_POSITIVES)
    negative = _sample(req.negative_ids, MAX_POSITIVES)

    q = client()
    space = req.using
    found = None
    if req.using == "clip":
        # "Wie es aussieht" liest den besten vollen Bildraum (#66): SigLIP 2,
        # sobald sein Re-Embed durch ist, sonst CLIP.
        from ingest.image_space import active

        spec = active(q)
        if spec.collection != PHOTOS:
            try:
                # Nur Beispiele, die im neuen Raum stehen: eine einzige fehlende
                # ID laesst Qdrant die ganze Anfrage ablehnen.
                da = _present(q, spec, positive + negative)
                pos = [i for i in positive if i in da]
                neg = [i for i in negative if i in da]
                if pos:
                    found = _similar_side(q, spec, _neighbour_query(pos, neg, req.strategy),
                                          limit + len(positive), req.score_threshold)
                    space = spec.key
            except Exception as e:
                logger.warning("Similar im Raum %s fehlgeschlagen, lese clip: %s", spec.key, e)
                found = None
    if found is None:
        space = req.using
        try:
            found = q.query_points(
                collection_name=PHOTOS,
                query=_neighbour_query(positive, negative, req.strategy),
                using=req.using,
                query_filter=visible(),
                # Die Beispiele selbst kommen zurueck und wuerden Plaetze belegen.
                limit=limit + len(positive),
                with_payload=False,
                with_vectors=False,
                score_threshold=req.score_threshold,
            ).points
        except Exception as e:
            logger.exception("Similar failed")
            raise HTTPException(500, f"Ähnlichkeitssuche fehlgeschlagen: {e}") from e

    seen = set(req.photo_ids)
    results = [
        {"id": str(p.id), "score": round(float(p.score), 4)}
        for p in found
        if str(p.id) not in seen
    ][:limit]
    return {"using": req.using, "space": space, "strategy": req.strategy,
            "from": len(positive), "results": results}


def _neighbour_query(positive: list[str], negative: list[str], strategy: str):
    """Die Abfrage zu einer Auswahl; ein einzelnes Beispiel ist Nachbarschaft."""
    from qdrant_client import models

    if len(positive) == 1 and not negative:
        return positive[0]
    return models.RecommendQuery(
        recommend=models.RecommendInput(
            positive=list(positive),
            negative=list(negative),
            strategy=(
                models.RecommendStrategy.BEST_SCORE
                if strategy == "best"
                else models.RecommendStrategy.AVERAGE_VECTOR
            ),
        )
    )


def _present(q, spec, ids: list[str]) -> set[str]:
    """Welche dieser IDs stehen in der Beistell-Collection?"""
    if not ids:
        return set()
    return {str(p.id) for p in q.retrieve(collection_name=spec.collection, ids=list(ids),
                                          with_payload=False, with_vectors=False)}


def _visible_ids(q, ids: list[str]) -> set[str]:
    """Welche dieser IDs darf die Oberflaeche zeigen -- derselbe Filter wie ueberall."""
    from qdrant_client.models import Filter, HasIdCondition

    out, offset = set(), None
    while True:
        batch, offset = q.scroll(
            collection_name=PHOTOS, limit=max(1, len(ids)), offset=offset,
            scroll_filter=visible(Filter(must=[HasIdCondition(has_id=ids)])),
            with_payload=False, with_vectors=False,
        )
        out.update(str(p.id) for p in batch)
        if offset is None:
            return out


def _similar_side(q, spec, query, limit: int, score_threshold) -> list:
    """Aehnlichkeit in einer Beistell-Collection, Papierkorb danach abziehen.

    Die Beistell-Collection traegt keinen Papierkorb-Stempel (der gehoert zu
    `photos` und wechselt dort); gefiltert wird darum nachtraeglich ueber die
    IDs, mit demselben `visible()` wie im alten Raum. Reicht es danach nicht
    fuer `limit`, wird verdoppelt und neu geholt: ein voller Papierkorb soll
    die Trefferliste nicht kuerzen.
    """
    holen = limit + 64
    while True:
        roh = q.query_points(
            collection_name=spec.collection, query=query, using=spec.vector,
            limit=holen, with_payload=False, with_vectors=False,
            score_threshold=score_threshold,
        ).points
        if not roh:
            return []
        sichtbar = _visible_ids(q, [str(p.id) for p in roh])
        gut = [p for p in roh if str(p.id) in sichtbar]
        if len(gut) >= limit or len(roh) < holen:
            return gut[:limit]
        holen *= 2


class RelocateRequest(BaseModel):
    """Eine Auswahl in einen eigenen Ordner legen.

    Der Anlass ist konkret: Screenshots und Dokumente sind ein eigenes Thema
    und gehoeren nicht in dieselbe Sammlung wie die Fotos von Menschen. Sie zu
    loeschen waere zu viel -- sie in einen eigenen Ordner zu schieben genau
    richtig, und danach fallen sie aus der Bibliothek heraus.
    """

    photo_ids: list[str]
    #: Ordnername unter dem Bibliotheksziel. `dest_parent` ueberschreibt das
    #: automatisch gefundene Elternverzeichnis.
    folder_name: str
    dest_parent: Optional[str] = None
    #: Ohne `confirm` wird nur geplant, nichts bewegt.
    confirm: bool = False
    #: Textvektoren nachziehen. Standard aus: das kostet je Foto einen
    #: Ollama-Aufruf und damit die GPU, die vielleicht Captions rechnet.
    reembed: bool = False


@router.post("/relocate")
def relocate(req: RelocateRequest) -> dict:
    """Dateien verschieben (Move, kein Copy) und den Index nachziehen.

    Standardmaessig ein Trockenlauf: die Antwort zeigt, was passieren wuerde.
    Erst `confirm: true` bewegt etwas. Bei zweieinhalbtausend Dateien ist das
    kein Komfort, sondern die Bremse vor dem Unwiderruflichen.
    """
    from pathlib import Path

    from ingest.relocate import library_root_for, move_photos

    if not req.photo_ids:
        raise HTTPException(400, "photo_ids ist leer")
    if not req.folder_name.strip():
        raise HTTPException(400, "folder_name ist leer")

    q = client()
    if req.dest_parent:
        if (reason := outside_library(req.dest_parent)):
            raise HTTPException(403, reason)
        parent = Path(req.dest_parent)
    else:
        # Das Bibliotheksziel steht neben dem Dump, nicht darin -- unter
        # /mnt/photo/Handys/... liegt meist ein Geschwister `Fotos`.
        sample = q.retrieve(collection_name=PHOTOS, ids=req.photo_ids[:20],
                            with_payload=["file_path"], with_vectors=False)
        paths = [(p.payload or {}).get("file_path") for p in sample]
        try:
            parent = library_root_for([p for p in paths if p])
        except ValueError as e:
            raise HTTPException(
                400,
                f"{e} — dest_parent angeben oder PHOTOVAULT_LIBRARY setzen.",
            ) from e

    try:
        return move_photos(
            q,
            req.photo_ids,
            parent / req.folder_name.strip(),
            folder_name=req.folder_name.strip(),
            dry_run=not req.confirm,
            reembed=req.reembed,
        )
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        # Anderes Volume: `move_photos` bricht bewusst ab, statt zu kopieren.
        raise HTTPException(409, str(e)) from e
    except Exception as e:
        logger.exception("Relocate failed")
        raise HTTPException(500, f"Verschieben fehlgeschlagen: {e}") from e
