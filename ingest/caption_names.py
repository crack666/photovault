"""Nennt die Beschreibung noch, wer auf dem Foto ist?

Der Satz des Modells traegt die Namen, die beim Beschreiben bestaetigt waren.
Wird ein Gesicht danach geloest oder umgehaengt, stand der alte Name bis
24.12.2026 weiter im Satz, in der Suche und in der Datei. Jetzt traegt das Foto
`caption_stale`: die Namen im Satz, die auf keinem Gesicht mehr stehen.

Den Namen einfach auszutauschen waere falsch: aus "A haelt ein Baby" wuerde "B
haelt ein Baby", auch wenn B das Baby ist. Deshalb beschreibt der naechste Lauf
von `ingest.caption_pass` das Foto neu. Bis dahin zaehlt der alte Name in der
Suche nicht, und die Oberflaeche sagt es an. Von Hand Geschriebenes
(`caption_locked`) aendert niemand ausser dem Menschen; es wird nur angezeigt.

Anders beim Umbenennen einer Person: derselbe Mensch, neuer Name. Da wird im
Satz des Modells ersetzt, und `caption_file_due` merkt vor, dass die Datei noch
den alten traegt.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

STALE = "caption_stale"
FILE_DUE = "caption_file_due"

#: Was statt eines ueberholten Namens in Suche und Textvektor steht.
NEUTRAL = "eine Person"


def _muster(name: str) -> re.Pattern:
    # Auch der Genitiv: "Majas Fahrrad".
    return re.compile(rf"(?<!\w){re.escape(name)}(?=s?(?!\w))")


def _vorname(name: str) -> str:
    erster = name.split()[0] if name.split() else ""
    return erster if len(erster) > 2 and erster != name else ""


def _formen(name: str, andere: Iterable[str]) -> list[str]:
    """Voller Name, dazu der Vorname, solange ihn sonst niemand auf dem Foto traegt."""
    vorn = _vorname(name)
    if vorn and all(vorn not in a.split() for a in andere if a != name):
        return [name, vorn]
    return [name]


def nennt(text: str | None, name: str, namen: Iterable[str] = ()) -> bool:
    if not text or not name:
        return False
    # Steht "Maja Berg" noch auf dem Foto, ist ihr Name kein Beleg fuer "Maja".
    for da in sorted(namen, key=len, reverse=True):
        if da != name:
            text = _muster(da).sub("", text)
    return any(_muster(f).search(text) for f in _formen(name, namen))


def nach_aenderung(payload: dict[str, Any], namen: list[str],
                   weg: Iterable[str] = ()) -> dict[str, Any]:
    """Felder, die mit den neuen `person_names` zusammen geschrieben werden.

    `payload` ist der Stand davor. Leer, wenn sich an der Beschreibung nichts
    aendert.
    """
    vorher = list(payload.get(STALE) or [])
    pruefen = dict.fromkeys([*vorher, *(payload.get("person_names") or []), *weg])
    jetzt = [n for n in pruefen if n not in namen and nennt(payload.get("caption_de"), n, namen)]
    return {} if jetzt == vorher else {STALE: jetzt}


def nach_umbenennen(payload: dict[str, Any], alt: str, neu: str,
                    namen: list[str]) -> dict[str, Any]:
    """Dieselbe Person heisst anders. `namen` sind die neuen Namen am Foto."""
    text = payload.get("caption_de")
    if alt == neu or not nennt(text, alt, [n for n in namen if n != neu]):
        return nach_aenderung(payload, namen)
    vom_modell = payload.get("caption_source") == "llm" and not payload.get("caption_locked")
    # Zwei Personen zusammengelegt: aus "A und B" wuerde "B und B".
    if not vom_modell or neu in (payload.get("person_names") or []):
        return nach_aenderung(payload, namen, weg=[alt])
    formen = _formen(alt, [n for n in namen if n != neu])
    text = _muster(alt).sub(lambda _: neu, text)
    if len(formen) > 1:
        vorn_neu = _vorname(neu) or neu
        # Den eben eingesetzten vollen Namen nicht noch einmal anfassen.
        teile = _muster(neu).split(text)
        text = neu.join(_muster(formen[1]).sub(lambda _: vorn_neu, t) for t in teile)
    felder = {"caption_de": text, FILE_DUE: True}
    return {**nach_aenderung({**payload, "caption_de": text}, namen), **felder}


def ohne_alte_namen(payload: dict[str, Any]) -> str | None:
    """Der Satz fuer Suche und Vektor: ueberholte Namen durch "eine Person" ersetzt."""
    text = payload.get("caption_de")
    namen = payload.get("person_names") or []
    for alt in (payload.get(STALE) or []) if text else []:
        for form in _formen(alt, namen):
            text = re.sub(_muster(form).pattern + "s?", NEUTRAL, text)
    return text
