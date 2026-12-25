"""Ob ein Suchsatz wirklich im Foto vorkommt -- nicht nur irgendwie ähnlich.

Der Textvektor trägt Person, Album und Caption. Fotos derselben Person
liegen deshalb bei Cosinus ~0,45 zu *jedem* Stichwort: „Balkon“ hebt ein
Sofa über ein Bier, weil der Vektor vor allem „Jonas Meyer, Wohnung“
kodiert. Ohne eine Prüfung gegen die Wörter selbst ist die Rangfolge
Rauschen, und 90 Fotos heißen Treffer.

Die harte Frage ist deshalb: steht das Wort in Beschreibung, Tags, Notiz,
Album oder im Namen einer benannten Person darauf? Fehlt es, ist die ehrliche Antwort leer -- nicht „hier sind
irgendwelche Fotos der Person“.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from ingest.caption_names import STALE, ohne_alte_namen
from ingest.captioner import unwrap_caption

#: Funktionswörter, die in „Feuerwerk in der Nacht“ nicht mitgesucht werden.
STOPWORDS = frozenset({
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einer", "einem",
    "eines", "und", "oder", "mit", "ohne", "auf", "aus", "bei", "nach", "von",
    "zu", "zum", "zur", "im", "in", "am", "an", "als", "wie", "ist", "sind",
    "war", "fuer", "für", "uber", "über", "the", "and", "or", "of", "a",
})

_SPLIT = re.compile(r"[^\w]+", re.UNICODE)
_UMLAUT = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss"})


def fold(text: str) -> str:
    return (text or "").casefold().translate(_UMLAUT)


def tokens(query: str) -> list[str]:
    """Inhaltliche Wörter. Leer heißt: an diesem Satz gibt es nichts zu prüfen."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _SPLIT.split(fold(query)):
        if len(raw) < 3 or raw in STOPWORDS or raw in seen:
            continue
        seen.add(raw)
        out.append(raw)
    return out


MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember")


def date_words(date: Any) -> str:
    """„2021-09-04“ -> „2021 September“, damit „September 2021“ etwas findet."""
    m = re.match(r"(\d{4})(?:-(\d{2}))?", str(date or ""))
    if not m:
        return ""
    monat = int(m.group(2) or 0)
    return m.group(1) + (f" {MONATE[monat - 1]}" if 1 <= monat <= 12 else "")


#: Was `haystack` liest -- fuer den Durchgang ohne Sprachmodell, der den ganzen
#: Bestand ansieht und deshalb nur diese Felder holt.
FELDER = ["caption_de", "caption_display", STALE, "folder_name", "location",
          "event_name", "person_ids", "scene_tags", "annotations", "person_names",
          "date", "taken_at", "content_sha256"]


def haystack(payload: dict[str, Any], aliases: dict[str, list[str]] | None = None) -> str:
    teile: list[str] = [
        unwrap_caption(ohne_alte_namen(payload)),
        str(payload.get("caption_display") or ""),
        str(payload.get("folder_name") or ""),
        str(payload.get("location") or ""),
        str(payload.get("event_name") or ""),
        date_words(payload.get("date")),
    ]
    for pid in payload.get("person_ids") or []:
        teile.extend((aliases or {}).get(pid, ()))
    for key in ("scene_tags", "annotations", "person_names"):
        teile.extend(str(x) for x in (payload.get(key) or []))
    return fold(" ".join(teile))


def payload_matches(payload: dict[str, Any], terms: Iterable[str],
                    aliases: dict[str, list[str]] | None = None) -> bool:
    """Jedes Wort muss als Wortanfang vorkommen -- „balkon“ trifft „Balkone“."""
    text = haystack(payload, aliases)
    if not text:
        return False
    return all(_starts_word(term, text) for term in terms)


def _starts_word(term: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}", text) is not None


def named_like(terms: Iterable[str], people: list[dict]) -> list[str]:
    """Personen, deren Name oder Spitzname mit einem der Woerter beginnt.

    Bis 24.12.2026 fand der Suchsatz „Mila“ nur Fotos, in deren Album oder
    Beschreibung das Wort stand, nicht die Fotos von Mila (#99).
    """
    words = list(terms)
    return [p["id"] for p in people
            if any(_starts_word(t, fold(" ".join([p["name"], *(p.get("aliases") or [])])))
                   for t in words)]


def collapse_copies(points: list) -> list:
    """Bitidentische Dateien einmal -- WhatsApp-Kopie neben dem Original."""
    seen: set[str] = set()
    out = []
    for point in points:
        digest = (getattr(point, "payload", None) or {}).get("content_sha256")
        if digest:
            if digest in seen:
                continue
            seen.add(digest)
        out.append(point)
    return out
