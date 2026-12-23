"""Abgelehnte Vorschlaege bleiben weg, Orte mit Umlaut werden erkannt."""
from __future__ import annotations

import json

import pytest

from ingest import locations
from ingest.event_suggest import (
    coalesce_same_album,
    timestamp_suggestions,
    unify_folder_suggestions,
)

EV = {"channel": "camera", "start": "2011-10-23T09:00:00", "end": "2011-10-23T10:00:00",
      "folders": ["HandyPics", "GC 07"], "size": 12, "photo_ids": ["a"]}


def test_ignorierte_ordner_karte_kommt_nicht_wieder():
    span = ("camera", EV["start"], EV["end"])
    assert len(unify_folder_suggestions([EV])) == 1
    assert unify_folder_suggestions([EV], rejected=[(span, span)]) == []


def test_als_zufall_abgelehnt_bleibt_abgelehnt():
    """Die Karte schickt `taken_at`, wie es im Index steht -- mit `Z`."""
    a = {"id": "1", "channel": "camera", "taken_at": "2015-06-01T12:00:00Z"}
    b = {"id": "2", "channel": "whatsapp", "taken_at": "2015-06-01T12:00:01Z"}
    assert len(timestamp_suggestions([a, b])) == 1
    nein = [tuple((p["channel"], p["taken_at"], p["taken_at"]) for p in (a, b))]
    assert timestamp_suggestions([a, b], rejected=nein) == []


def test_name_der_zweiten_haelfte_bleibt():
    def teil(start, end, **kw):
        return {"channel": "camera", "start": start, "end": end, "folders": ["GC 07"],
                "album_paths": ["/p/GC 07"], "photo_ids": [start], **kw}
    out = coalesce_same_album([
        teil("2007-08-23T09:00:00", "2007-08-23T10:00:00", name=None),
        teil("2007-08-23T15:00:00", "2007-08-23T16:00:00", name="Games Convention")])
    assert [e["name"] for e in out] == ["Games Convention"]


@pytest.mark.parametrize("ordner, ort", [
    ("Türkei 2012", "Türkei"), ("Österreich Skiurlaub", "Österreich"),
    ("Dänemark", "Dänemark"), ("Ägypten 2009", "Ägypten"),
    ("Tuerkei", "Türkei"), ("Turkei", "Türkei"),
])
def test_laender_mit_umlaut(ordner, ort):
    assert locations.detect(ordner)[0] == ort


@pytest.fixture
def eigene(tmp_path, monkeypatch):
    p = tmp_path / "places.json"
    p.write_text(json.dumps({"Garmisch-Partenkirchen": "Garmisch-Partenkirchen", "Bad Ems": "Bad Ems"}),
                 encoding="utf-8")
    monkeypatch.setenv("PHOTOVAULT_PLACES", str(p))
    locations.reset_cache()
    yield
    locations.reset_cache()


def test_eigene_orte_mit_bindestrich_und_nur_ganze_woerter(eigene):
    assert locations.detect("2014 Garmisch-Partenkirchen")[0] == "Garmisch-Partenkirchen"
    assert locations.detect("Bad Ems 2010")[0] == "Bad Ems"
    assert locations.detect("Bad Emstal") is None


@pytest.mark.parametrize("getippt", ["Grömitz", "groemitz"])
def test_suche_findet_den_ort_mit_umlaut(getippt):
    from api.query import QueryNode, to_filter

    bedingung = to_filter(QueryNode(field="location", value=getippt))
    assert "groemitz" in bedingung.match.any
