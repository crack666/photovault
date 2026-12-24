"""Search Routes: Payload-Filter + optional Text-Vektor (qwen3-embedding)."""
from __future__ import annotations

import logging
import os
import re
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from api.caption_match import FELDER, collapse_copies, named_like, payload_matches
from api.caption_match import tokens as caption_tokens
from api.qdrant_util import client as qdrant, visible
from api.query import QueryNode
from ingest.captioner import unwrap_caption
from ingest.dates import date_bound

logger = logging.getLogger(__name__)

#: Reissleine fuer `ids_only`. Mehr Punkte als der ganze Bestand kann eine
#: Suche nicht treffen; die Grenze faengt nur den Fall ab, dass die Schleife
#: aus einem anderen Grund nicht endet.
IDS_CAP = 200_000

#: Wie viele Kennungen der Freitext hoechstens liefert.
#:
#: Freitext ist eine *Rangfolge*, keine Menge -- "alle Treffer" gibt es dort
#: nicht, jedes Foto hat irgendeinen Abstand zum Suchsatz. Fuer die Karte
#: wird deshalb oben abgeschnitten, und die Antwort sagt es (`ranked`), damit
#: das Band nicht "412 Treffer" behauptet, wo "die 412 aehnlichsten" gemeint
#: ist.
IDS_RANK_LIMIT = 1500
router = APIRouter()

QDRANT_URL = os.environ.get("QDRANT_URL", "http://localhost:6333")
COLLECTION = "photos"


class SearchRequest(BaseModel):
    persons: list[str] = []
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    location: Optional[str] = None
    scene_tags: list[str] = []
    annotations: list[str] = []
    folder_name: Optional[str] = None
    #: Bereich = die erste Ordnerebene, also woher das Foto stammt (`Handys`
    #: der Dump, `Fotos` die Bibliothek). Mehrere heisst "einer davon" --
    #: als Und-Bedingung waere es immer leer, ein Foto liegt an einem Ort.
    spaces: list[str] = []
    caption_query: Optional[str] = None
    #: Wie die Kriterien verknüpft werden. "all" = jedes muss zutreffen
    #: (der Normalfall), "any" = eines genügt.
    match: Literal["all", "any"] = "all"
    #: Mehrere Personen: gemeinsam auf einem Foto ("all") oder jede für sich ("any").
    persons_match: Literal["all", "any"] = "all"
    #: Freitext ist kein Filter, sondern eine Rangfolge. Ab hier wird
    #: abgeschnitten -- ohne das kommen auch die schlechtesten Treffer mit.
    caption_min_score: Optional[float] = None
    limit: int = 50
    offset: int = 0


class SearchResponse(BaseModel):
    total: int
    results: list[dict]
    #: Namen, zu denen keine Person gefunden wurde -- die UI soll das zeigen,
    #: statt "keine Treffer" unerklaert stehen zu lassen.
    unknown_persons: list[str] = []


def space_scope(spaces: list[str]):
    """Bedingung „liegt in einem dieser Bereiche“ -- oder None.

    Mehrere Bereiche heißen „einer davon“. Als Und-Bedingung wäre das Ergebnis
    immer leer: ein Foto liegt an genau einem Ort.
    """
    if not spaces:
        return None
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    terms = [FieldCondition(key="space", match=MatchValue(value=s)) for s in spaces]
    return terms[0] if len(terms) == 1 else Filter(should=terms)


def media_scope(media: str | None):
    """Nur Fotos, nur Videos, oder nichts — fehlendes `kind` zaehlt als Foto."""
    want = (media or "all").strip().lower()
    if want in ("", "all", "both"):
        return None
    from qdrant_client.models import FieldCondition, Filter, IsEmptyCondition, MatchValue, PayloadField

    if want == "video":
        return FieldCondition(key="kind", match=MatchValue(value="video"))
    if want in ("photo", "photos", "image", "images"):
        return Filter(should=[
            FieldCondition(key="kind", match=MatchValue(value="photo")),
            IsEmptyCondition(is_empty=PayloadField(key="kind")),
        ])
    return None


def scope_text(spaces: list[str], media: str = "all") -> str:
    """Der Geltungsbereich in Worten -- er darf nicht unsichtbar wirken."""
    teile: list[str] = []
    if spaces:
        if len(spaces) == 1:
            teile.append(f"nur im Bereich {spaces[0]}")
        else:
            teile.append("nur in den Bereichen " + ", ".join(spaces))
    want = (media or "all").strip().lower()
    if want == "video":
        teile.append("nur Videos")
    elif want in ("photo", "photos", "image", "images"):
        teile.append("nur Fotos")
    return ", ".join(teile)


def _point_to_result(p) -> dict:
    payload = p.payload or {}
    return {
        "id": p.id,
        "file_path": payload.get("file_path"),
        "caption_de": unwrap_caption(payload.get("caption_de")) or None,
        "caption_display": payload.get("caption_display"),
        "annotations": payload.get("annotations") or [],
        "person_ids": payload.get("person_ids") or [],
        "person_names": payload.get("person_names") or [],
        "date": payload.get("date"),
        "location": payload.get("location"),
        "scene_tags": payload.get("scene_tags") or [],
        "folder_name": payload.get("folder_name"),
        "sequence_in_folder": payload.get("sequence_in_folder"),
        "person_suggestions": payload.get("person_suggestions") or [],
        "content_sha256": payload.get("content_sha256"),
        "kind": payload.get("kind") or "photo",
        "duration_s": payload.get("duration_s"),
        "score": getattr(p, "score", None),
    }


class QuerySearchRequest(BaseModel):
    """Zusammengeklickter Ausdruck statt fester Felder."""

    query: QueryNode
    #: Geltungsbereich, nicht Bedingung -- wie der Papierkorb. Steht deshalb
    #: neben dem Ausdruck und nicht in ihm: der Baum bleibt der des Nutzers.
    spaces: list[str] = []
    #: Foto, Video oder beides. Wie `spaces` ein Geltungsbereich, keine
    #: Bedingung im Baum -- sonst wird „nur Videos“ zur Alternative.
    media: str = "all"
    caption_query: Optional[str] = None
    caption_min_score: Optional[float] = None
    limit: int = 50
    offset: int = 0
    #: Nur die Kennungen, ohne Payload. Fuer die Karte: sie zeigt *wo* die
    #: Treffer liegen und braucht dafuer alle, nicht die ersten fuenfzig --
    #: aber von jedem nur, dass er dazugehoert. 14.000 volle Ergebnisse waeren
    #: mehrere Megabyte fuer eine Frage, die mit einer Liste beantwortet ist.
    ids_only: bool = False


class QuerySearchResponse(BaseModel):
    #: Wie viele Fotos die Bedingung *insgesamt* treffen -- nicht wie viele
    #: auf dieser Seite stehen. Vorher stand hier die Seitenlänge, und die
    #: Oberfläche schrieb bei 5.000 passenden Fotos „48 Treffer (erste
    #: Seite)" ohne einen Weg zur zweiten.
    total: int
    #: Wie viele auf dieser Seite stehen. Zusammen mit `offset` alles, was
    #: ein Blättern braucht.
    returned: int = 0
    offset: int = 0
    results: list[dict]
    #: Der Ausdruck in Worten -- kommt aus derselben Verschachtelung wie der Filter.
    expression: str
    conditions: int
    #: Der Geltungsbereich in Worten. Leer heißt: alles außer Papierkorb.
    scope: str = ""
    #: Nur bei `ids_only` gefüllt.
    ids: list[str] = []
    #: Wahr, wenn die Liste eine Rangfolge ist und oben abgeschnitten wurde --
    #: dann sind es „die N ähnlichsten", nicht „alle Treffer".
    ranked: bool = False
    #: Nur wenn ein Satz aus mehreren Woertern nichts trifft: wie oft jedes
    #: Wort fuer sich vorkommt. Sonst endet die Suche in einer Sackgasse.
    words: list[dict] = []


@router.post("/query", response_model=QuerySearchResponse)
def search_by_query(req: QuerySearchRequest) -> QuerySearchResponse:
    from api.people_index import known_persons, resolve
    from api.query import count_conditions, describe, to_filter

    # Ueber qdrant_util.client(), nicht selbst gebaut: ein neuer Client je
    # Anfrage kostet eine neue Verbindung samt Versionsabgleich -- bei der
    # Suche gemessen 27 Anfragen je Sekunde gegen 452 bei den Kacheln,
    # nachdem dort dasselbe behoben war.
    client = qdrant()
    people = known_persons(client)
    inner = to_filter(req.query, resolver=lambda v: resolve(v, people))
    extra = [c for c in (space_scope(req.spaces), media_scope(req.media)) if c is not None]
    if extra:
        from qdrant_client.models import Filter as _Filter

        inner = _Filter(must=[inner, *extra] if inner is not None else extra)
    filter_ = visible(inner)
    expression = describe(req.query)
    geltung = scope_text(req.spaces, req.media)

    try:
        if req.caption_query:
            points, total, words = _caption_hits(
                client, filter_, req.caption_query,
                limit=req.limit, offset=req.offset,
                ids_only=req.ids_only, min_score=req.caption_min_score,
            )
            if req.ids_only:
                return QuerySearchResponse(
                    total=total,
                    returned=len(points),
                    results=[],
                    ids=[str(p.id) for p in points],
                    ranked=True,
                    expression=expression or "alle Fotos",
                    conditions=count_conditions(req.query),
                    scope=geltung,
                )
            results = [_point_to_result(p) for p in points]
            return QuerySearchResponse(
                total=total,
                returned=len(results),
                offset=req.offset,
                results=results,
                words=words,
                ranked=True,
                expression=expression or "alle Fotos",
                conditions=count_conditions(req.query),
                scope=geltung,
            )
        elif req.ids_only:
            # Seitenweise bis zum Ende: `limit` ist hier keine Obergrenze,
            # sondern die Haeppchengroesse. Die Karte will alle.
            points, offset = [], None
            while True:
                batch, offset = client.scroll(
                    collection_name=COLLECTION, scroll_filter=filter_,
                    limit=1024, offset=offset,
                    with_payload=False, with_vectors=False,
                )
                points.extend(batch)
                if offset is None or len(points) >= IDS_CAP:
                    break
        else:
            # Blättern braucht eine Zahl, und `scroll` nimmt keine.
            #
            # Der `offset` von `scroll` ist ein Punkt-Cursor: die Kennung,
            # hinter der es weitergeht. Eine 48 dort sind keine 48 Punkte,
            # sondern eine Kennung, die es nicht gibt -- Qdrant fängt dann
            # wieder vorn an. Gemessen: Seite zwei lieferte dieselben 48
            # Fotos wie Seite eins. Aufgefallen ist das nie, weil die
            # Oberfläche nie einen Offset geschickt hat.
            #
            # `query_points` ohne Suchvektor listet dieselbe Menge in
            # Kennungsreihenfolge und versteht eine Zahl.
            points = client.query_points(
                collection_name=COLLECTION, query_filter=filter_,
                limit=req.limit, offset=req.offset,
                with_payload=True, with_vectors=False,
            ).points
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Query search failed")
        raise HTTPException(500, f"Suche fehlgeschlagen: {type(e).__name__}: {e}") from e

    if req.ids_only:
        return QuerySearchResponse(
            total=len(points),
            returned=len(points),
            results=[],
            ids=[str(p.id) for p in points],
            ranked=bool(req.caption_query),
            expression=expression or "alle Fotos",
            conditions=count_conditions(req.query),
            scope=geltung,
        )

    results = [_point_to_result(p) for p in points]
    return QuerySearchResponse(
        total=_total_for(client, filter_, req, len(results)),
        returned=len(results),
        offset=req.offset,
        results=results,
        expression=expression or "alle Fotos",
        conditions=count_conditions(req.query),
        scope=geltung,
    )


def _total_for(client, filter_, req, seite: int) -> int:
    """Wie viele Fotos die Bedingung trifft -- unabhängig von der Seitengröße.

    Qdrant zählt das selbst, exakt und ohne die Punkte zu holen. Die Rangfolge
    nach Bildbeschreibung ändert daran nichts: sie sortiert dieselbe Menge um.
    Nur eine Mindestähnlichkeit würde sie beschneiden, und dann ist die Zahl
    eine Obergrenze -- die Oberfläche setzt keine.

    Scheitert das Zählen, ist die Seitenlänge die ehrlichere Antwort als eine
    Ausnahme: die Treffer stehen ja schon da.
    """
    if req.caption_min_score is not None:
        return seite
    try:
        return client.count(
            collection_name=COLLECTION, count_filter=filter_, exact=True
        ).count
    except Exception as e:  # pragma: no cover -- Zaehlen ist Beiwerk
        logger.warning("Trefferzahl konnte nicht ermittelt werden: %s", e)
        return seite


def _caption_hits(client, filter_, query: str, *, limit: int, offset: int,
                  ids_only: bool, min_score: float | None):
    """Vektor holt Kandidaten, die Wörter entscheiden, wer ein Treffer ist.

    Gemessen an Jonas Meyer + „Balkon“: Cosinus 0,45 für ein Sofa,
    0,44 für ein Bier. Ohne die Wortprüfung ist die Rangfolge Rauschen.
    """
    from api.capabilities import hint_for, model_for
    from ingest.text_embedder import TextEmbedder

    terms = caption_tokens(query)
    vec = TextEmbedder().embed(query)
    if vec is None and terms:
        return _word_hits(client, filter_, query, terms, limit=limit, offset=offset, ids_only=ids_only)
    if vec is None:
        # Die Abhilfe haengt am Modus: "Ollama erreichbar?" war mit LiteLLM falsch.
        raise HTTPException(
            503, f"Text-Embedding fehlgeschlagen. {hint_for('embed', model_for('embed'))}")
    points = client.query_points(
        collection_name=COLLECTION, query=vec, using="text",
        query_filter=filter_,
        limit=IDS_RANK_LIMIT,
        offset=0,
        score_threshold=min_score,
        with_payload=True,
    ).points
    words: list[dict] = []
    if terms:
        from api.people_index import known_persons

        people = known_persons(client)
        aliases = {p["id"]: p.get("aliases") or [] for p in people}
        if min_score is None:
            points = _with_photos_of(client, filter_, named_like(terms, people), points)
        candidates = points
        points = [p for p in points if payload_matches(p.payload or {}, terms, aliases)]
        if not points and len(terms) > 1:
            words = _single_words(query, terms, candidates, aliases)
    points = collapse_copies(points)
    total = len(points)
    if ids_only:
        return points, total, words
    return points[offset:offset + limit], total, words


def _single_words(query: str, terms: list[str], candidates: list, aliases: dict) -> list[dict]:
    """Wie oft jedes Wort fuer sich vorkommt, wenn alle zusammen nichts treffen."""
    # Der Satz wird gefaltet verglichen („weihnachten“, „turkei“),
    # gezeigt werden soll das Wort, wie es dasteht.
    typed = {t: w for w in re.findall(r"\w+", query) for t in caption_tokens(w)}
    words = []
    for term in terms:
        hits = collapse_copies(
            [p for p in candidates if payload_matches(p.payload or {}, [term], aliases)])
        if hits:
            words.append({"word": typed.get(term, term), "count": len(hits)})
    return words


def _word_hits(client, filter_, query: str, terms: list[str], *, limit: int, offset: int,
               ids_only: bool):
    """Dieselben Woerter ohne Sprachmodell: alle Fotos ansehen, neueste zuerst.

    Der Vektor liefert nur Kandidaten und Rangfolge, ueber Treffer entscheiden
    auch sonst die Woerter. Bis 25.12.2026 war das Suchfeld ohne Sprachmodell
    gesperrt, obwohl Alben, Orte, Namen und Tags da waren.
    """
    from api.people_index import known_persons

    aliases = {p["id"]: p.get("aliases") or [] for p in known_persons(client)}
    alle, cursor = [], None
    while True:
        batch, cursor = client.scroll(
            collection_name=COLLECTION, scroll_filter=filter_, limit=2048, offset=cursor,
            with_payload=FELDER, with_vectors=False,
        )
        alle.extend(batch)
        if cursor is None:
            break
    points = [p for p in alle if payload_matches(p.payload or {}, terms, aliases)]
    words = _single_words(query, terms, alle, aliases) if not points and len(terms) > 1 else []
    points.sort(key=lambda p: str(p.payload.get("taken_at") or p.payload.get("date") or ""), reverse=True)
    points = collapse_copies(points)
    if ids_only:
        return points, len(points), words
    page = [p.id for p in points[offset:offset + limit]]
    full = {p.id: p for p in client.retrieve(COLLECTION, ids=page, with_payload=True)} if page else {}
    return [full[i] for i in page if i in full], len(points), words


def _with_photos_of(client, filter_, person_ids: list[str], points: list) -> list:
    """Zu den Kandidaten des Vektors alle Fotos der genannten Personen.

    Der Vektor liefert hoechstens `IDS_RANK_LIMIT`. Wer auf mehr Fotos ist,
    waere sonst nur zum Teil zu finden, und die Trefferzahl stimmte nicht.
    """
    if not person_ids:
        return points
    from qdrant_client.models import FieldCondition, Filter, MatchAny

    seen = {p.id for p in points}
    out, offset = list(points), None
    while True:
        batch, offset = client.scroll(
            collection_name=COLLECTION, limit=1024, offset=offset,
            scroll_filter=Filter(must=[
                filter_, FieldCondition(key="person_ids", match=MatchAny(any=person_ids))]),
            with_payload=True, with_vectors=False,
        )
        out.extend(p for p in batch if p.id not in seen)
        if offset is None:
            return out


@router.post("")
def search(req: SearchRequest) -> SearchResponse:
    from qdrant_client.models import DatetimeRange, FieldCondition, Filter, MatchValue

    # Ueber qdrant_util.client(), nicht selbst gebaut: ein neuer Client je
    # Anfrage kostet eine neue Verbindung samt Versionsabgleich -- bei der
    # Suche gemessen 27 Anfragen je Sekunde gegen 452 bei den Kacheln,
    # nachdem dort dasselbe behoben war.
    client = qdrant()
    conditions = []
    unresolved: list[str] = []
    if req.persons:
        from api.people_index import known_persons, resolve

        people = known_persons(client)
        person_terms = []
        for person in req.persons:
            ids = resolve(person, people)
            if not ids:
                unresolved.append(person)
                # Unbekannter Name: nicht ignorieren, sonst liefert die Suche
                # stillschweigend die Treffer *ohne* diese Person.
                ids = [person.lower()]
            if len(ids) == 1:
                person_terms.append(
                    FieldCondition(key="person_ids", match=MatchValue(value=ids[0]))
                )
            else:
                # "Sven" trifft mehrere -- eine davon muss es sein.
                person_terms.append(
                    Filter(
                        should=[
                            FieldCondition(key="person_ids", match=MatchValue(value=i))
                            for i in ids
                        ]
                    )
                )
        if req.persons_match == "any" and len(person_terms) > 1:
            conditions.append(Filter(should=person_terms))
        else:
            conditions.extend(person_terms)
    if req.date_from or req.date_to:
        kwargs = {}
        if req.date_from:
            kwargs["gte"] = date_bound(req.date_from, end=False)
        if req.date_to:
            kwargs["lte"] = date_bound(req.date_to, end=True)
        conditions.append(FieldCondition(key="taken_at", range=DatetimeRange(**kwargs)))
    if req.location:
        loc = req.location.lower().strip()
        conditions.append(FieldCondition(key="location_key", match=MatchValue(value=loc)))
    for tag in req.scene_tags:
        conditions.append(FieldCondition(key="scene_tags", match=MatchValue(value=tag.lower())))
    for note in req.annotations:
        conditions.append(FieldCondition(key="annotations", match=MatchValue(value=note.strip())))
    if req.folder_name:
        conditions.append(
            FieldCondition(key="folder_name", match=MatchValue(value=req.folder_name))
        )

    if not conditions:
        inner = None
    elif req.match == "any":
        inner = Filter(should=conditions)
    else:
        inner = Filter(must=conditions)

    # Der Bereich kommt als eigene Ebene dazu, nicht in die Kriterienliste:
    # bei match="any" wäre er dort eine *Alternative* ("... oder liegt in
    # Fotos") und würde die Auswahl aufweichen statt sie einzuschränken.
    scope = space_scope(req.spaces)
    if scope is not None:
        inner = Filter(must=[inner, scope]) if inner is not None else Filter(must=[scope])

    # Wer ein Foto in den Papierkorb legt, will es nicht als Suchtreffer
    # wiedersehen. Das war die offene Frage: von *wo* ausgeschlossen.
    filter_ = visible(inner)

    # Fehler hier nicht verschlucken: eine kaputte Suche saehe sonst exakt aus
    # wie "keine Treffer" und bliebe unbemerkt.
    try:
        if req.caption_query:
            points, total, _ = _caption_hits(
                client, filter_, req.caption_query,
                limit=req.limit, offset=req.offset,
                ids_only=False, min_score=req.caption_min_score,
            )
            results = [_point_to_result(p) for p in points]
            return SearchResponse(total=total, results=results, unknown_persons=unresolved)

        # Nicht `scroll`: dessen `offset` ist eine Kennung, keine Zahl, und Seite
        # zwei war wieder Seite eins (siehe `search_by_query`).
        points = client.query_points(
            collection_name=COLLECTION, query_filter=filter_,
            limit=req.limit, offset=req.offset,
            with_payload=True, with_vectors=False,
        ).points
        results = [_point_to_result(p) for p in points]
        return SearchResponse(total=_total_for(client, filter_, req, len(results)),
                              results=results, unknown_persons=unresolved)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Search failed")
        raise HTTPException(500, f"Suche fehlgeschlagen: {type(e).__name__}: {e}") from e


@router.get("/spaces")
def list_spaces(limit: int = 40) -> dict:
    """Welche Bereiche es gibt und wie viele Fotos darin liegen.

    Der Bereich ist die erste Ordnerebene -- woher ein Foto stammt. An diesem
    Bestand: `Handys` der Dump, aus dem aufgeräumt wird, `Fotos` die
    Bibliothek. Das ist die Frage, die eine Bedeutungssuche allein nicht
    beantwortet: Screenshots und Belege *sind* interessant, nur nicht zwischen
    den Fotos von Menschen.

    Gezählt wird ohne Papierkorb -- sonst stimmt die Zahl im Wähler nicht mit
    der Zahl der Treffer überein, und das sähe aus wie ein Fehler.
    """
    from api.qdrant_util import visible

    # Ueber qdrant_util.client(), nicht selbst gebaut: ein neuer Client je
    # Anfrage kostet eine neue Verbindung samt Versionsabgleich -- bei der
    # Suche gemessen 27 Anfragen je Sekunde gegen 452 bei den Kacheln,
    # nachdem dort dasselbe behoben war.
    client = qdrant()
    try:
        hits = client.facet(collection_name=COLLECTION, key="space",
                            facet_filter=visible(), limit=limit).hits
    except Exception as e:
        # Kein leeres Ergebnis vortäuschen: ohne Bereiche fehlt der Wähler,
        # und der Grund soll dastehen.
        logger.exception("Bereiche nicht zählbar")
        raise HTTPException(
            500, f"Bereiche nicht zählbar: {type(e).__name__}: {e}"
        ) from e
    return {
        "spaces": [{"name": str(h.value), "count": h.count} for h in hits],
        "total": sum(h.count for h in hits),
    }
