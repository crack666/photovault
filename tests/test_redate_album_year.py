"""`tools/redate_album_year.py` (#100): Altbestand am 1. Januar des Albumjahrs.

Der teure Fehler waere, ein von Hand gesetztes oder ein Kameradatum zu treffen
oder den Rueckweg erst zu brauchen, wenn er nicht geht. Qdrant laeuft im
Speicher des Tests, alle Pfade sind erfunden.
"""
from types import SimpleNamespace

import pytest

from ingest.identity import point_id_for
from tests.test_ingest_kennung import _einlesen, q  # noqa: F401 - Fixture
from tools import redate_album_year as ra

ALBUM = "/nirgendwo/Testalbum 2020/"
ALT = {"date": "2020-01-01", "taken_at": "2020-01-01T00:00:00Z", "date_source": "folder_name",
       "date_confidence": 0.75, "folder_name": "Testalbum 2020", "caption_display": "Januar 2020 · Winter · Testalbum"}


class Einbetter:
    def __init__(self, geht=True):
        self.geht, self.texte = geht, []

    def embed_batch(self, texte):
        self.texte += texte
        return [[1.0, 0.0, 0.0, 0.0] if self.geht else None for _ in texte]


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    monkeypatch.setenv("PHOTOVAULT_TZ", "Europe/Berlin")


@pytest.fixture
def bestand(q, monkeypatch):  # noqa: F811
    """Ein Video und ein WhatsApp-Bild zum Umdatieren, daneben alles, was bleiben muss."""
    monkeypatch.setattr(q, "create_snapshot", lambda **_: SimpleNamespace(name="s"), raising=False)
    monkeypatch.setattr(q, "list_snapshots", lambda _c: [SimpleNamespace(name="s", size=1)], raising=False)
    neu = {
        "video": (ALBUM + "VID_20200810_140212.mp4", {"kind": "video", "file_mtime": "2020-08-10T12:02:40Z"}),
        "whatsapp": (ALBUM + "IMG-20200811-WA0003.jpg", {"file_mtime": "2023-05-05T10:00:00Z"}),
        "von_hand": (ALBUM + "VID_20200812_100000.mp4", {"date_source": "accepted"}),
        "kamera": (ALBUM + "VID_20200813_100000.mp4", {"date_source": "exif"}),
        "anderes_jahr": (ALBUM + "VID_20190810_100000.mp4", {}),
        "ohne_tag": (ALBUM + "Rede.mp4", {}),
        "uhrzeit": (ALBUM.replace("2020", "x") + "clip_04_16_2020_19_29_04.mp4",
                    {"kind": "video", "date": "2020-19-29", "taken_at": "2020-19-29T00:00:00Z",
                     "date_source": "filename", "folder_name": "Testalbum x"}),
        "neujahr": (ALBUM + "VID_20200101_100000.mp4", {}),
    }
    return {n: point_id_for(_einlesen(q, pfad, **{**ALT, **mehr})) for n, (pfad, mehr) in neu.items()}


def _alle(q):  # noqa: F811
    return {str(p.id): p.payload for p in q.scroll("photos", limit=100, with_payload=True)[0]}


def _lauf(q, tmp_path, *args, emb=None):  # noqa: F811
    return ra.main(list(args), qc=q, embedder=emb or Einbetter(), ordner=tmp_path)


def test_trockenlauf_schreibt_nichts_und_nennt_keine_namen(q, bestand, tmp_path, capsys):  # noqa: F811
    vorher = _alle(q)
    assert _lauf(q, tmp_path) == 0
    aus = capsys.readouterr().out
    assert _alle(q) == vorher and not list(tmp_path.iterdir())
    assert "3 werden umdatiert (2 Albumjahr, 1 unmoeglich)" in aus and "2 Videos, 1 Fotos" in aus
    assert "Testalbum" not in aus and "VID_" not in aus


def test_schreibt_nur_die_richtigen_und_kommt_zurueck(q, bestand, tmp_path):  # noqa: F811
    vorher = _alle(q)
    emb = Einbetter()
    assert _lauf(q, tmp_path, "--apply", emb=emb) == 0
    jetzt = _alle(q)
    v, w = jetzt[bestand["video"]], jetzt[bestand["whatsapp"]]
    assert (v["date"], v["taken_at"], v["date_source"]) == ("2020-08-10", "2020-08-10T12:02:40Z", "filename")
    assert "August 2020" in v["caption_display"] and "Sommer" in v["caption_display"]
    assert (jetzt[bestand["uhrzeit"]]["date"], jetzt[bestand["uhrzeit"]]["date_source"]) == ("2020-04-16", "filename")
    # Die Dateizeit ist ein spaeterer Kopiertag: keine Uhrzeit erfinden
    assert (w["date"], w["taken_at"]) == ("2020-08-11", "2020-08-11T00:00:00Z")
    for n in ("von_hand", "kamera", "anderes_jahr", "ohne_tag", "neujahr"):
        assert jetzt[bestand[n]] == vorher[bestand[n]], n
    assert len(emb.texte) == 3
    assert ra.plan(q)[0] == []                       # Fertig, wenn: Zaehlung ergibt null

    (datei,) = tmp_path.iterdir()
    assert _lauf(q, tmp_path, "--undo", str(datei)) == 0
    assert _alle(q) == jetzt                         # auch der Rueckweg hat einen Trockenlauf
    assert _lauf(q, tmp_path, "--undo", str(datei), "--apply") == 0
    assert _alle(q) == {**vorher, **{bestand[n]: {**vorher[bestand[n]], "caption_display": ra.caption_display(
        vorher[bestand[n]])} for n in ("video", "whatsapp", "uhrzeit")}}


def test_inzwischen_von_hand_gesetzt_bleibt(q, bestand, tmp_path):  # noqa: F811
    schritte, _ = ra.plan(q)
    q.set_payload("photos", {"date": "2020-08-09", "date_source": "accepted"}, points=[bestand["video"]])
    z = ra.schreibe(q, schritte, "alt", "neu", embedder=Einbetter())
    assert (z["geschrieben"], z["inzwischen_anders"]) == (2, 1)
    assert _alle(q)[bestand["video"]]["date"] == "2020-08-09"


def test_ohne_snapshot_wird_nicht_geschrieben(q, bestand, tmp_path, monkeypatch):  # noqa: F811
    vorher = _alle(q)
    monkeypatch.setattr(q, "list_snapshots", lambda _c: [])
    with pytest.raises(RuntimeError):
        _lauf(q, tmp_path, "--apply")
    assert _alle(q) == vorher


def test_ausfall_beim_einbetten_ist_nachholbar(q, bestand, tmp_path, capsys):  # noqa: F811
    assert _lauf(q, tmp_path, "--apply", emb=Einbetter(geht=False)) == 1
    (datei,) = tmp_path.iterdir()
    assert _lauf(q, tmp_path, "--vektoren", str(datei)) == 0
    assert "neu: 3" in capsys.readouterr().out
