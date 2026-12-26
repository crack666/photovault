"""Merge: EXIF > Folder-JSON > Filename. Kein CLIP-Datum. Location persistieren."""
from __future__ import annotations

import logging
import re
from datetime import date, timezone
from pathlib import Path

from ingest.folder_parser import RE_DATE_IN_NAME, RE_US_STAMP
from ingest.localtime import local_day, parse_utc

logger = logging.getLogger(__name__)

RE_YEAR = re.compile(r"\b(19\d{2}|20\d{2})\b")
RE_FULL_DATE = re.compile(r"(19\d{2}|20\d{2})[-_](\d{2})[-_](\d{2})")


class Normalizer:
    def normalize(self, record) -> None:
        self._normalize_date(record)
        self._normalize_location(record)
        self._folder_event_tags(record)
        self._set_taken_at(record)

    def _normalize_date(self, record) -> None:
        if record.date and record.date_source == "exif":
            return

        hint = getattr(record, "date_hint", None)
        hint_source = getattr(record, "date_hint_source", None)
        # Ziffern im Namen sind nicht immer ein Tag: `IMG-20181399-WA0001`,
        # `scan_2015-30-12`. So ein Hinweis zaehlt wie keiner.
        hint = _valid_day(_as_iso_date(str(hint))) if hint else None
        if hint and not record.date:
            record.date = hint
            record.date_source = hint_source or "folder"
            record.date_confidence = 0.9 if hint_source == "folder_json" else 0.75
            return

        if record.date:
            return

        folder_name = record.folder_name or ""
        file_path = record.file_path or ""
        name = file_path.replace("\\", "/").rsplit("/", 1)[-1]
        # Dieselben Schranken wie im Parser. Ohne sie wurde aus der Uhrzeit in
        # `clip_04_10_2025_10_11_04.mp4` der 11. Oktober: Der Parser laesst den
        # Tag dort offen, weil 04/10 zweideutig ist, und hier fiel er wieder an.
        full = None if RE_US_STAMP.search(name) else RE_DATE_IN_NAME.search(name)
        day = _valid_day("-".join(full.groups())) if full else None
        if day:
            record.date = day
            record.date_source = "filename"
            record.date_confidence = 0.7
            return
        year = RE_YEAR.search(folder_name)
        if year:
            record.date = f"{year.group(1)}-01-01"
            record.date_source = "folder"
            record.date_confidence = 0.8
            return
        self._date_from_file_times(record)

    def _date_from_file_times(self, record) -> None:
        """Letzter Ausweg: Dateizeit. Besser ein grob datiertes Foto als eines,
        das durch jeden Zeitfilter faellt.

        Kopieren schiebt Zeitstempel nur nach vorne, nie zurueck -- also ist der
        aeltere der beiden der bessere Schaetzer. Unter Linux ist st_ctime die
        Inode-Aenderungszeit (= Kopierzeitpunkt), taugt also allein nicht.
        """
        candidates = [
            getattr(record, "file_mtime", None),
            getattr(record, "file_ctime", None),
        ]
        # Tag in Ortszeit: die Dateizeit liegt in UTC vor, der Kalendertag,
        # den ein Mensch dem Foto gibt, ist der vor Ort.
        days = [local_day(c) for c in candidates if c and len(c) >= 10]
        stamps = [d.isoformat() for d in days if d]
        if not stamps:
            return
        oldest = min(stamps)
        if not RE_YEAR.match(oldest[:4]):
            return
        record.date = oldest
        record.date_source = "file_time"
        record.date_confidence = 0.3

    def _normalize_location(self, record) -> None:
        if getattr(record, "location", None):
            self._ensure_location_key(record)
            return
        hint = getattr(record, "location_hint", None)
        if hint:
            record.location = hint
            record.location_source = "folder"
            self._ensure_location_key(record)
            return
        if record.gps:
            record.location_source = "exif_gps"
            return

    def _ensure_location_key(self, record) -> None:
        key = getattr(record, "location_key", None)
        loc = getattr(record, "location", None) or ""
        if not key and loc:
            record.location_key = loc.lower().strip()
        if getattr(record, "location_key", None):
            record.location_lc = record.location_key

    def _folder_event_tags(self, record) -> None:
        blob = " ".join(
            x
            for x in (record.folder_name, Path(record.file_path).stem if record.file_path else "")
            if x
        ).lower()
        mapping = {
            "geburtstag": "geburtstag",
            "birthday": "geburtstag",
            "hochzeit": "hochzeit",
            "silvester": "silvester",
            "weihnacht": "weihnachten",
            "taufe": "taufe",
            "jga": "party",
            "abschluss": "abschluss",
        }
        tags = list(record.scene_tags or [])
        for needle, tag in mapping.items():
            if needle in blob and tag not in tags:
                tags.append(tag)
        record.scene_tags = tags

    def _set_taken_at(self, record) -> None:
        """Zeitstempel setzen -- mit Uhrzeit, wo eine belegbar ist.

        Die Uhrzeit ist nicht Zierrat: Fotos derselben Gelegenheit liegen
        Minuten auseinander, die naechste Gelegenheit Stunden. Ohne sie laesst
        sich kein Ereignis abgrenzen, und "das Bild um 11:59 gehoert zu dem um
        12:00" ist nicht entscheidbar.

        Reihenfolge: EXIF-Aufnahmezeit, sonst die Dateizeit -- letztere aber
        nur, wenn ihr Tag zum ermittelten Datum passt. Sonst ist sie der
        Kopierzeitpunkt und wuerde eine Praezision vortaeuschen, die es nicht
        gibt; dann bleibt es bei Mitternacht.
        """
        if not record.date:
            record.taken_at = None
            return
        exif_dt = getattr(record, "exif_datetime", None)
        if exif_dt and exif_dt[:10] == record.date:
            record.taken_at = exif_dt
            return
        if len(record.date) == 4 and record.date.isdigit():
            record.taken_at = f"{record.date}-01-01T00:00:00Z"
            return
        if len(record.date) != 10:
            record.taken_at = None
            return
        # Der Index bleibt in UTC. Ob die Dateizeit zum Tag passt, entscheidet
        # aber der Tag in Ortszeit -- sonst faellt eine um 00:30 empfangene
        # Datei auf den Vortag und verliert ihre Uhrzeit (Issue #43).
        mtime = getattr(record, "file_mtime", None)
        day = local_day(mtime) if mtime and len(str(mtime)) >= 19 else None
        if day is not None and day.isoformat() == record.date:
            aware = parse_utc(mtime)
            stamp = (aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                     if aware else str(mtime)[:19])
            record.taken_at = f"{stamp}Z"
            return
        record.taken_at = f"{record.date}T00:00:00Z"


def _valid_day(day: str) -> str | None:
    try:
        return date.fromisoformat(day).isoformat()
    except ValueError:
        return None


def _as_iso_date(hint: str) -> str:
    hint = hint.strip()
    if re.fullmatch(r"\d{4}", hint):
        return f"{hint}-01-01"
    m = RE_FULL_DATE.search(hint)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", hint):
        return hint
    return hint[:10]
