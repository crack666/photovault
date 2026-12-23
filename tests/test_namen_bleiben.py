"""Namen, Spitznamen und Zuordnungen gehen nicht still verloren.

Alles hier ist nachgestellt: ein Lesefehler zur falschen Zeit, ein Abbruch
mitten im Umbenennen, zwei Namen mit derselben Kennung. Qdrant laeuft im
Speicher des Tests, nie auf 6333.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from api import person_meta
from api.routes import persons
from ingest.face_cluster import person_id_from_name
from ingest.identity import point_id_for, photo_uid_for
from ingest.qdrant_writer import QdrantWriter


class _Stoerbar:
    """Der echte Client im Speicher; einzelne Aufrufe scheitern auf Wunsch."""

    def __init__(self, q):
        self._q = q
        self.stoert = lambda name, kw: False

    def __getattr__(self, name):
        echt = getattr(self._q, name)
        if not callable(echt):
            return echt

        def ruf(*a, **kw):
            if self.stoert(name, kw):
                raise ConnectionError("Qdrant gerade weg")
            return echt(*a, **kw)
        return ruf


@pytest.fixture
def q(monkeypatch):
    c = QdrantClient(":memory:")
    c.create_collection("photos", vectors_config={
        "text": VectorParams(size=4, distance=Distance.COSINE)})
    c.create_collection("faces", vectors_config=VectorParams(size=4, distance=Distance.COSINE))
    s = _Stoerbar(c)
    monkeypatch.setattr(person_meta, "_ready", {})
    monkeypatch.setattr(persons, "client", lambda: s)
    monkeypatch.setattr(persons, "rebuild_text_vectors", lambda *a, **kw: {})
    return s


def _foto(q, pfad, *gesichter, ids=(), namen=()):
    """Ein Foto mit Gesichtern `(person_id, person_name)`; `None` heisst unbenannt."""
    uid = photo_uid_for(pfad)
    q.upsert("photos", [PointStruct(id=point_id_for(uid), vector={}, payload={
        "photo_id": uid, "photo_uid": uid, "file_path": pfad,
        "person_ids": list(ids), "person_names": list(namen)})])
    fids = []
    for i, g in enumerate(gesichter):
        fid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{pfad}:{i}"))
        pl = {"photo_id": uid, "file_path": pfad, "box": [i, 0, i + 9, 9]}
        if g:
            pl |= {"person_id": g[0], "person_name": g[1]}
        q.upsert("faces", [PointStruct(id=fid, vector=[1.0, 0, 0, 0], payload=pl)])
        fids.append(fid)
    return point_id_for(uid), fids


def _pl(q, sammlung, pid):
    return q.retrieve(sammlung, [pid], with_payload=True)[0].payload


class TestSpitznamen:
    def test_ein_lesefehler_beim_favoriten_loescht_sie_nicht(self, q):
        person_meta.save(q, "mia", ["Mimi"], "Nichte")
        q.stoert = lambda name, kw: name in ("scroll", "retrieve")
        with pytest.raises(ConnectionError):
            person_meta.save(q, "mia", pin="favorite")
        q.stoert = lambda name, kw: False
        assert person_meta.load_all(q)["mia"]["aliases"] == ["Mimi"]

    def test_zusammenlegen_behaelt_beide(self, q):
        person_meta.save(q, "max", ["Maxi"], pin="favorite")
        person_meta.save(q, "max-berg", ["Bergi"], "Onkel")
        person_meta.rename(q, "max", "max-berg")
        meta = person_meta.load_all(q)
        assert set(meta) == {"max-berg"}
        assert meta["max-berg"] == {"aliases": ["Bergi", "Maxi"], "note": "Onkel",
                                    "pin": "favorite"}


class TestUmbenennen:
    def test_abbruch_laesst_sich_wiederholen(self, q):
        """Die Gesichter hiessen schon neu, die Fotos noch alt -- und ein
        zweiter Versuch fand unter dem alten Namen keine Gesichter mehr."""
        fotos = [_foto(q, f"/p/{i}.jpg", ("max", "Max"), ids=["max"], namen=["Max"])[0]
                 for i in range(3)]
        offen = [0]

        def stoert(name, kw):
            if name == "set_payload" and kw.get("collection_name") == "photos":
                offen[0] += 1
                return offen[0] == 2
            return False
        q.stoert = stoert
        with pytest.raises(ConnectionError):
            persons.rename_person("max", persons.RenameRequest(name="Max Berg"))
        q.stoert = lambda name, kw: False
        persons.rename_person("max", persons.RenameRequest(name="Max Berg"))
        assert [_pl(q, "photos", f)["person_names"] for f in fotos] == [["Max Berg"]] * 3
        assert [_pl(q, "photos", f)["person_ids"] for f in fotos] == [["max-berg"]] * 3

    def test_andere_schreibweise_am_foto_bleibt_nicht_stehen(self, q):
        a, _ = _foto(q, "/p/1.jpg", ("max-berg", "Max Berg"), ids=["max-berg"], namen=["Max Berg"])
        b, _ = _foto(q, "/p/2.jpg", ("max-berg", "max berg"), ("zelda", "Zelda"),
                     ids=["zelda", "max-berg"], namen=["Zelda", "max berg"])
        persons.rename_person("max-berg", persons.RenameRequest(name="Max Tal"))
        assert _pl(q, "photos", a)["person_names"] == ["Max Tal"]
        assert _pl(q, "photos", b)["person_names"] == ["Max Tal", "Zelda"]
        assert _pl(q, "photos", b)["person_ids"] == ["max-tal", "zelda"]


class TestKennungen:
    def test_namen_ohne_lateinische_buchstaben_sind_verschiedene_personen(self):
        assert person_id_from_name("Иван") != person_id_from_name("Олег")
        assert person_id_from_name("Иван") == person_id_from_name(" иван ")

    def test_bestehende_kennungen_bleiben(self):
        assert person_id_from_name("Bödo Bräß") == "boedo-braess"
        assert person_id_from_name("Zoë") == "zo"


def test_ueberspringen_nimmt_den_namen_auch_vom_foto(q):
    foto, fids = _foto(q, "/p/1.jpg", ("mia", "Mia"), None, ids=["mia"], namen=["Mia"])
    persons.skip_faces(persons.SkipRequest(face_ids=fids))
    assert _pl(q, "photos", foto)["person_ids"] == []


def test_gesichter_werden_nicht_ueberschrieben_wenn_namen_nicht_lesbar_sind(q):
    w = QdrantWriter.on(q)
    rec = SimpleNamespace(photo_id="u", file_path="/p/1.jpg", content_sha256=None, faces=[
        {"embedding": [1.0, 0, 0, 0], "box": [0, 0, 9, 9], "score": .9}])
    w.upsert_faces(rec)
    fid = w.face_point_id("u", 0, [0, 0, 9, 9])
    q.set_payload("faces", {"person_id": "mia", "person_name": "Mia"}, points=[fid])
    q.stoert = lambda name, kw: name == "retrieve"
    with pytest.raises(ConnectionError):
        w.upsert_faces(rec)
    q.stoert = lambda name, kw: False
    assert _pl(q, "faces", fid)["person_name"] == "Mia"
