"""`tools/backfill_file_hash.py` (#84): vor dem 23.12.2026 geschriebenes EXIF.

Qdrant laeuft im Speicher des Tests, die Bilder sind kuenstlich.
"""
import hashlib

import pytest
from PIL import Image

from ingest.identity import point_id_for
from ingest.relocate import recognize_moved
from tests.test_ingest_kennung import _einlesen, q  # noqa: F401 - Fixture
from tools import backfill_file_hash as bf


def _sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def _payload(q, uid):  # noqa: F811
    return q.retrieve("photos", [point_id_for(uid)])[0].payload


@pytest.fixture
def geschrieben(q, tmp_path):  # noqa: F811
    """Ein Foto, dessen Beschreibung im EXIF steht, ohne dass der Index davon weiss."""
    from ingest.exif_writer import write_caption

    f = tmp_path / "a.jpg"
    Image.new("RGB", (32, 32), "red").save(f)
    alt = _sha(f)
    uid = _einlesen(q, f, content_sha256=alt, person_names=["Mia"])
    write_caption(str(f), "Ein Boot", dry_run=False)
    assert _sha(f) != alt
    return f, uid, alt


def _umziehen(f):
    neu = f.parent / "Album" / f.name
    neu.parent.mkdir()
    f.rename(neu)
    return neu


def test_ohne_nachtrag_waere_es_ein_neues_foto(q, geschrieben):  # noqa: F811
    """Die Nachstellung aus #84. Faellt sie weg, prueft der naechste Test nichts."""
    neu = _umziehen(geschrieben[0])
    assert recognize_moved(q, [str(neu)]) == ([str(neu)], [])


def test_nachgetragenes_foto_wird_nach_umzug_erkannt(q, geschrieben):  # noqa: F811
    f, uid, alt = geschrieben
    assert bf.run(q, apply=True)[bf.NACHGETRAGEN] == 1
    p = _payload(q, uid)
    assert (p["file_sha256"], p["content_sha256"]) == (_sha(f), alt)

    neu = _umziehen(f)
    bleibt, erkannt = recognize_moved(q, [str(neu)])
    assert bleibt == [] and len(erkannt) == 1
    p = _payload(q, uid)
    assert (p["file_path"], p["person_names"]) == (str(neu), ["Mia"])


def test_vorgabe_ist_trockenlauf(q, geschrieben, monkeypatch, capsys):  # noqa: F811
    f, uid, _ = geschrieben
    bytes_vorher, vorher = f.read_bytes(), _payload(q, uid)
    monkeypatch.setattr(bf, "client", lambda: q)
    assert bf.main([]) == 0
    assert "diese 1 Fotos" in capsys.readouterr().out
    assert _payload(q, uid) == vorher and f.read_bytes() == bytes_vorher


def test_veralteter_nachtrag_wird_erneuert_zweiter_lauf_ist_leer(q, geschrieben):  # noqa: F811
    """`exif_tz_fix` schreibt ohne Index, auch in Dateien mit `file_sha256`."""
    f, uid, _ = geschrieben
    q.set_payload("photos", {"file_sha256": "von-frueher"}, points=[point_id_for(uid)])
    assert bf.run(q, apply=True)[bf.NACHGETRAGEN] == 1
    assert _payload(q, uid)["file_sha256"] == _sha(f)
    assert dict(bf.run(q, apply=True)) == {bf.GLEICH: 1}


def test_was_nicht_dran_ist_bleibt_unberuehrt(q, tmp_path):  # noqa: F811
    gleich, png, ohne = tmp_path / "g.jpg", tmp_path / "b.png", tmp_path / "o.jpg"
    for f in (gleich, png, ohne):
        Image.new("RGB", (8, 8)).save(f)
    uids = [_einlesen(q, gleich, content_sha256=_sha(gleich)),
            _einlesen(q, png, content_sha256="anders"),
            _einlesen(q, ohne),
            _einlesen(q, tmp_path / "weg.jpg", content_sha256="x")]
    assert dict(bf.run(q, apply=True)) == {bf.GLEICH: 1, bf.FORMAT: 1, bf.OHNE_HASH: 1, bf.FEHLT: 1}
    assert all("file_sha256" not in _payload(q, u) for u in uids)


def test_neuerer_eintrag_der_app_gewinnt(q, geschrieben, monkeypatch):  # noqa: F811
    """Schreibt die App waehrend des Laufs, ist ihr Hash der juengere."""
    _, uid, _ = geschrieben

    def hash_und_app_schreibt(pfad):
        q.set_payload("photos", {"file_sha256": "von-der-app"}, points=[point_id_for(uid)])
        return "veraltet"

    monkeypatch.setattr(bf, "content_hash", hash_und_app_schreibt)
    assert bf.run(q, apply=True)[bf.INZWISCHEN] == 1
    assert _payload(q, uid)["file_sha256"] == "von-der-app"


def test_archiv_nicht_eingehaengt_ist_ein_fehler(q, tmp_path, monkeypatch):  # noqa: F811
    _einlesen(q, tmp_path / "weg.jpg", content_sha256="x")
    monkeypatch.setattr(bf, "client", lambda: q)
    assert bf.main([]) == 1
