"""`tools/video_kacheln.py`: falsche Kacheln zaehlen, ersetzen, Namen loesen (#90).

Nur kuenstliche Bilder, Qdrant im Speicher, Cache im Temp-Ordner.
"""
from __future__ import annotations

import io
import json
import uuid

import numpy as np
import pytest
from PIL import Image
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

import api.thumbs as cache
from api import person_meta
from api.routes import persons
from tools import video_kacheln as vk

POSTER_SS, MITTE = 1.0, 5.0
BOX = [20, 20, 60, 60]


def _bild(farbe):
    return Image.new("RGB", (100, 100), farbe)


FRAME = {POSTER_SS: _bild("red"), MITTE: _bild("blue")}


def _vec(i, j=None):
    v = np.zeros(8, dtype=np.float32)
    v[i] = 1.0
    if j is not None:
        v[j] = 0.2
    return v.tolist()


@pytest.fixture
def welt(tmp_path, monkeypatch):
    import ingest.video as video

    ort = tmp_path / "cache"
    for m in (cache, vk):
        monkeypatch.setattr(m, "CACHE_DIR", ort)
        monkeypatch.setattr(m, "LEGACY_CACHE", ort)
    monkeypatch.setattr(vk, "DATA", tmp_path / "data")
    monkeypatch.setattr(video, "probe", lambda p: {"duration": 10.0})
    monkeypatch.setattr(video, "poster_image", lambda p, d=None: FRAME[POSTER_SS].copy())
    monkeypatch.setattr(video, "frame_image", lambda p, ss=0.0: FRAME[ss].copy())
    q = QdrantClient(":memory:")
    q.create_collection("photos", vectors_config={
        "text": VectorParams(size=4, distance=Distance.COSINE)})
    q.create_collection("faces", vectors_config=VectorParams(size=8, distance=Distance.COSINE))
    monkeypatch.setattr(person_meta, "_ready", {})
    monkeypatch.setattr(persons, "client", lambda: q)
    monkeypatch.setattr(persons, "rebuild_text_vectors", lambda *a, **kw: {})
    return q


def _gesicht(q, datei, vec, person=None, ss=None, kachel=None):
    """Ein Gesicht; `kachel` ist das Bild, aus dem die alte Kachel stammt."""
    fid = str(uuid.uuid4())
    pl = {"file_path": datei, "photo_id": datei, "box": BOX, "content_sha256": datei,
          "frame_ss": ss}
    if person:
        pl.update(person_id=person, person_name=person.title())
    q.upsert("faces", [PointStruct(id=fid, vector=vec, payload=pl)])
    if kachel is not None:
        data, _ = cache._render(datei, 160, BOX, vk.PAD, image=kachel)
        ziel = cache.CACHE_DIR / cache._rel(vk.alte_schluessel(pl)[0], 160)
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_bytes(data)
    return fid


class _Detektor:
    """Sieht auf dem Poster ein Gesicht mit diesem Vektor."""

    def __init__(self, vec, box=BOX):
        self.vec, self.box = vec, box

    def process(self, pfad, image=None):
        return {"faces": [{"box": self.box, "embedding": self.vec}]}


def _bestand(q):
    """`p1` ist Vektor 0, `p2` Vektor 1, je mit einem Standbild als Beleg."""
    _gesicht(q, "/a.jpg", _vec(0), "p1")
    _gesicht(q, "/b.jpg", _vec(1), "p2")
    return {
        "richtig": _gesicht(q, "/1.mp4", _vec(0, 2), "p1", MITTE, FRAME[MITTE]),
        "gleich": _gesicht(q, "/2.mp4", _vec(0, 3), "p1", POSTER_SS, FRAME[POSTER_SS]),
        "passt": _gesicht(q, "/3.mp4", _vec(0, 4), "p1", MITTE, FRAME[POSTER_SS]),
        "vertauscht": _gesicht(q, "/4.mp4", _vec(1, 5), "p1", MITTE, FRAME[POSTER_SS]),
        "offen": _gesicht(q, "/5.mp4", _vec(6), None, MITTE, FRAME[POSTER_SS]),
    }


def _abbild(q):
    punkte = [(str(p.id), p.payload) for c in ("faces", "photos")
              for p in q.scroll(c, limit=100)[0]]
    return sorted(punkte, key=str), {p: p.read_bytes() for p in cache.CACHE_DIR.rglob("*.jpg")}


def test_messen_findet_falsche_kacheln_und_den_falschen_namen(welt):
    ids = _bestand(welt)
    vorher = _abbild(welt)
    b = vk.messen(welt, embedder=_Detektor(_vec(0)))
    assert b["kacheln"] == {vk.RICHTIG: 1, vk.GLEICH: 1, vk.POSTER: 3}
    assert b["kacheln_benannt"][vk.POSTER] == 2
    je = {z["id"]: z for z in b["falsch"]}
    assert je[ids["passt"]]["name"] == vk.PASST
    falsch = je[ids["vertauscht"]]
    assert (falsch["name"], falsch["zu_sehen"], falsch["nr"]) == (vk.AUSREISSER, vk.ANDERE, 1)
    assert [z["id"] for z in b["falsch"] if "nr" in z] == [ids["vertauscht"]]
    assert b["kontrolle"] == {vk.PASST: 2}
    json.dumps(b)
    assert _abbild(welt) == vorher, "messen darf nichts schreiben"


def test_zwei_falsche_namen_belegen_einander_nicht(welt):
    """Wer eine ganze Gruppe nach demselben falschen Bild benannte, hat
    lauter Gesichter, die gut zueinander passen."""
    _gesicht(welt, "/a.jpg", _vec(0), "p1")
    for d in ("/1.mp4", "/2.mp4"):
        _gesicht(welt, d, _vec(1), "p1", MITTE, FRAME[POSTER_SS])
    b = vk.messen(welt)
    assert [z["name"] for z in b["falsch"]] == [vk.AUSREISSER] * 2


def test_stichprobe_nimmt_ungepruefte_videos_nicht_als_beleg(welt):
    for d in ("/1.mp4", "/2.mp4"):
        _gesicht(welt, d, _vec(1), "p1", MITTE, FRAME[POSTER_SS])
    b = vk.messen(welt, limit=1)
    assert [z["name"] for z in b["falsch"]] == [vk.OHNE_VERGLEICH]


def test_war_dieselbe_person_zu_sehen_ist_es_kein_verdacht(welt):
    _gesicht(welt, "/1.mp4", _vec(1), "p1", MITTE, FRAME[POSTER_SS])
    assert "nr" not in vk.messen(welt, embedder=_Detektor(_vec(1)))["falsch"][0]
    # Ein Gesicht am anderen Bildrand war nicht im Ausschnitt.
    daneben = vk.messen(welt, embedder=_Detektor(_vec(1), [80, 80, 99, 99]))["falsch"][0]
    assert daneben["zu_sehen"] == vk.NIEMAND and daneben["nr"] == 1


def test_fremdes_bild_ist_unklar_und_kaputtes_video_unlesbar(welt, monkeypatch):
    import ingest.video as video

    _gesicht(welt, "/1.mp4", _vec(1), "p1", MITTE, _bild("green"))
    assert vk.messen(welt)["kacheln"] == {vk.UNKLAR: 1}

    def weg(*a, **kw):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(video, "frame_image", weg)
    assert vk.messen(welt)["kacheln"] == {vk.UNLESBAR: 1}


def test_trockenlauf_ist_die_vorgabe(welt, tmp_path, monkeypatch):
    _bestand(welt)
    datei = tmp_path / "b.json"
    datei.write_text(json.dumps(vk.messen(welt)), encoding="utf-8")
    monkeypatch.setattr(vk, "client", lambda: welt)
    vorher = _abbild(welt)
    assert vk.main(["--bericht", str(datei), "reparieren", "--namen-loesen", "1"]) == 0
    assert _abbild(welt) == vorher
    assert not (tmp_path / "data").exists()


def test_apply_ersetzt_nur_falsche_kacheln_und_loest_nur_freigegebene_namen(welt, tmp_path):
    ids = _bestand(welt)
    b = vk.messen(welt)
    richtig = {i: p for i, p in ids.items() if i in ("richtig", "gleich")}
    zahl = vk.reparieren(welt, b, apply=True, loesen={1}, sicherung=tmp_path / "s.json")
    assert zahl["Kachel ersetzt"] == 3 and zahl["Name geloest"] == 1

    stand = {str(p.id): p.payload for p in welt.scroll("faces", limit=100)[0]}
    assert "person_id" not in stand[ids["vertauscht"]]
    assert stand[ids["passt"]]["person_id"] == "p1"
    gesichert = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))
    assert [(g["id"], g["person_id"]) for g in gesichert] == [(ids["vertauscht"], "p1")]

    for fid in richtig.values():
        assert vk.alte_kacheln(stand[fid]), "richtige Kacheln bleiben"
    pl = stand[ids["passt"]]
    assert not vk.alte_kacheln(pl)
    neu, _ = cache.cache_keys(pl["file_path"], BOX, vk.PAD, pl["content_sha256"],
                              extra=cache.frame_extra(MITTE))
    farbe = Image.open(io.BytesIO((cache.CACHE_DIR / cache._rel(neu, 160)).read_bytes()))
    assert farbe.getpixel((5, 5))[2] > 200
    # Ein zweiter Lauf findet nichts mehr.
    assert vk.reparieren(welt, b, apply=True)["Kachel schon ersetzt"] == 3


def test_apply_laesst_alles_liegen_wenn_das_video_fehlt(welt, monkeypatch):
    import ingest.video as video

    _bestand(welt)
    b = vk.messen(welt)

    def weg(*a, **kw):
        raise RuntimeError("Archiv weg")

    monkeypatch.setattr(video, "frame_image", weg)
    vorher = _abbild(welt)
    assert vk.reparieren(welt, b, apply=True)["Video nicht lesbar, nichts angefasst"] == 3
    assert _abbild(welt) == vorher


def test_inzwischen_geaenderter_name_bleibt(welt):
    ids = _bestand(welt)
    b = vk.messen(welt)
    welt.set_payload("faces", {"person_id": "p2", "person_name": "P2"},
                     points=[ids["vertauscht"]])
    vk.reparieren(welt, b, apply=True, loesen={1})
    stand = welt.retrieve("faces", [ids["vertauscht"]])[0].payload
    assert stand["person_id"] == "p2"


def test_unbekannte_nummer_bricht_vor_dem_schreiben_ab(welt):
    _bestand(welt)
    b = vk.messen(welt)
    vorher = _abbild(welt)
    with pytest.raises(SystemExit):
        vk.reparieren(welt, b, apply=True, loesen={99})
    assert _abbild(welt) == vorher


def test_seite_zeigt_verdacht_mit_beiden_bildern(welt):
    _bestand(welt)
    text = vk.seite(welt, vk.messen(welt))
    assert text.count("<img") == 2 and "1. P1" in text
