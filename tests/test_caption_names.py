"""Beschreibungen folgen den Namen: kein Satz nennt still jemanden, der nicht drauf ist.

Erfundene Namen, Qdrant im Speicher, keine Dateien aus dem Archiv.
"""
from __future__ import annotations

import uuid

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from api import person_meta
from api.caption_match import payload_matches
from api.routes import persons
from ingest import caption_pass as cp
from ingest.caption_names import (
    FILE_DUE,
    STALE,
    nach_aenderung,
    nach_umbenennen,
    nennt,
    ohne_alte_namen,
)
from ingest.grounding import grounded_document
from tools import caption_names as werkzeug

A, B, C = "Xenia Muster", "Yorick Muster", "Xenia Beispiel"
SATZ = f"{A} hält ein Baby auf dem Arm."


def _pid(uid):
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, uid))


@pytest.fixture
def q(monkeypatch):
    c = QdrantClient(":memory:")
    c.create_collection("photos", vectors_config={
        "text": VectorParams(size=4, distance=Distance.COSINE)})
    c.create_collection("faces", vectors_config=VectorParams(size=4, distance=Distance.COSINE))
    monkeypatch.setattr(person_meta, "_ready", {})
    monkeypatch.setattr(persons, "client", lambda: c)
    c.gebettet = []
    monkeypatch.setattr(persons, "rebuild_text_vectors",
                        lambda _q, ids, **kw: c.gebettet.extend(ids) or {"updated": len(ids)})
    return c


def _foto(q, uid, *namen, satz=SATZ, **extra):
    ids = [n.lower().replace(" ", "-") for n in namen]
    q.upsert("photos", [PointStruct(id=_pid(uid), vector={}, payload={
        "photo_id": uid, "photo_uid": uid, "file_path": f"/x/{uid}.jpg", "person_ids": sorted(ids),
        "person_names": [n for _, n in sorted(zip(ids, namen))], "caption_de": satz,
        "caption_source": "llm", **extra})])
    out = []
    for pid, n in zip(ids, namen):
        fid = str(uuid.uuid4())
        q.upsert("faces", [PointStruct(id=fid, vector=[1, 0, 0, 0], payload={
            "photo_id": uid, "person_id": pid, "person_name": n})])
        out.append(fid)
    return out


def _stand(q, uid):
    return q.retrieve("photos", [_pid(uid)])[0].payload


def test_umhaengen_markiert_und_laesst_den_satz(q):
    """Ersetzen ergaebe hier "Yorick haelt ein Baby" -- dabei ist er das Baby."""
    f, = _foto(q, "u", A, person_suggestions=["xenia-muster", "jemand"])
    persons.move_faces(persons.MoveFacesRequest(face_ids=[f], name=B))
    p = _stand(q, "u")
    assert p["caption_de"] == SATZ and p[STALE] == [A]
    assert p["person_suggestions"] == ["jemand"]
    assert q.gebettet == [_pid("u")]
    # Suche und Vektor kennen den alten Namen nicht mehr.
    assert "Xenia" not in grounded_document(p) and "eine Person hält" in grounded_document(p)
    assert not payload_matches(p, ["xenia"]) and payload_matches(p, ["baby"])


def test_loesen_ueberspringen_und_zurueck(q):
    f, = _foto(q, "u", A)
    persons.unassign_faces(persons.AssignRequest(face_ids=[f]))
    assert _stand(q, "u")[STALE] == [A]
    persons.create_person(persons.PersonCreate(name=A, face_ids=[f]))
    assert _stand(q, "u")[STALE] == [], "der Name stimmt wieder"
    persons.skip_faces(persons.SkipRequest(face_ids=[f]))
    assert _stand(q, "u")[STALE] == [A]


def test_zweites_gesicht_derselben_person_haelt_den_namen(q):
    f, _ = _foto(q, "u", A, A)
    persons.unassign_faces(persons.AssignRequest(face_ids=[f]))
    assert not _stand(q, "u").get(STALE)


def test_umbenennen_ersetzt_nur_im_satz_des_modells(q):
    _foto(q, "modell", A, satz=f"{A} und Yorick. Xenias Hut ist rot.")
    _foto(q, "hand", A, caption_locked=True, caption_source="manual")
    persons.rename_person("xenia-muster", persons.RenameRequest(name="Zora Neu"))
    p = _stand(q, "modell")
    assert p["caption_de"] == "Zora Neu und Yorick. Zoras Hut ist rot."
    assert p[FILE_DUE] is True and not p.get(STALE)
    hand = _stand(q, "hand")
    assert hand["caption_de"] == SATZ and hand[STALE] == [A] and FILE_DUE not in hand


def test_zusammenlegen_macht_kein_b_und_b():
    p = {"caption_de": f"{A} und {B} winken.", "caption_source": "llm", "person_names": [A, B]}
    assert nach_umbenennen(p, A, B, [B]) == {STALE: [A]}


def test_heirat_ersetzt_nur_den_nachnamen():
    p = {"caption_de": f"{A} lacht. Xenia winkt.", "caption_source": "llm", "person_names": [A]}
    neu = nach_umbenennen(p, A, "Xenia Neu", ["Xenia Neu"])
    assert neu["caption_de"] == "Xenia Neu lacht. Xenia winkt."


@pytest.mark.parametrize("text,name,da,soll", [
    ("Xenias Fahrrad", A, [], True),
    ("Xeniastraße", A, [], False),
    ("Xenia winkt", A, [C], False),          # kann die andere Xenia sein
    (f"{C} winkt", A, [C], False),
    (f"{A} und {C}", A, [C], True),
    ("ein Kind", A, [], False),
    (None, A, [], False),
])
def test_wann_ein_satz_jemanden_nennt(text, name, da, soll):
    assert nennt(text, name, da) is soll


def test_ohne_betroffenen_satz_wird_nichts_vermerkt():
    assert nach_aenderung({"caption_de": "Ein Garten.", "person_names": [A]}, []) == {}
    assert ohne_alte_namen({"caption_de": None, STALE: [A]}) is None


@pytest.fixture
def lauf(q, monkeypatch):
    """`caption_pass.run` mit Modell und Datei-Schreiber als Attrappe."""
    dateien = []

    class Modell:
        def __init__(self, **kw):
            pass

        def caption_structured(self, pfad, ctx, **kw):
            return {"caption_de": "Neu: " + ", ".join(ctx["people_assigned"]), "scene_tags": []}

    monkeypatch.setattr(cp, "Captioner", Modell)
    monkeypatch.setattr(cp, "TextEmbedder", lambda: None)
    monkeypatch.setattr(cp, "rebuild_text_vectors", lambda *a, **kw: {"updated": 0})
    monkeypatch.setattr(cp, "_load_image", lambda p: setattr(p, "image_b64", "x") or True)
    monkeypatch.setattr("ingest.exif_writer.write_caption", lambda pfad, text, **kw: (
        dateien.append((pfad, text)), {"written": True})[1])
    monkeypatch.setattr("ingest.identity.remember_file_hash", lambda *a: None)
    return lambda **kw: (cp.run(q, track=False, workers=1, io_workers=1, **kw), dateien)[1]


def test_naechster_lauf_beschreibt_nur_veraltete_neu(q, lauf):
    f, = _foto(q, "alt", A)
    _foto(q, "gut", A)
    _foto(q, "hand", B, caption_locked=True, caption_source="manual", **{STALE: [A]})
    persons.move_faces(persons.MoveFacesRequest(face_ids=[f], name=B))
    dateien = lauf()
    assert dateien == [("/x/alt.jpg", f"Neu: {B}")]
    assert _stand(q, "alt")["caption_de"] == f"Neu: {B}" and _stand(q, "alt")[STALE] == []
    assert _stand(q, "gut")["caption_de"] == SATZ
    assert _stand(q, "hand")["caption_de"] == SATZ and _stand(q, "hand")[STALE] == [A]
    dateien.clear()
    assert lauf() == [], "danach ist nichts mehr offen"


def test_umbenannter_satz_kommt_in_die_datei(q, lauf):
    _foto(q, "u", A)
    persons.rename_person("xenia-muster", persons.RenameRequest(name="Zora Neu"))
    assert lauf(dry_run=True) == [] and _stand(q, "u")[FILE_DUE] is True
    assert lauf() == [("/x/u.jpg", "Zora Neu hält ein Baby auf dem Arm.")]
    assert _stand(q, "u")[FILE_DUE] is False


def test_datei_bleibt_vorgemerkt_wenn_schreiben_scheitert(q, lauf, monkeypatch):
    _foto(q, "u", A, **{FILE_DUE: True})

    def weg(*a, **kw):
        raise ValueError("Archiv weg")

    monkeypatch.setattr("ingest.exif_writer.write_caption", weg)
    lauf()
    assert _stand(q, "u")[FILE_DUE] is True


def test_veralteter_satz_geht_nicht_mehr_in_die_datei(q, lauf):
    _foto(q, "u", B, **{STALE: [A]})
    assert lauf(exif_only=True) == []


def test_von_hand_speichern_hebt_den_vermerk_auf(q, monkeypatch):
    from api.routes import photos

    _foto(q, "u", B, **{STALE: [A]})
    monkeypatch.setattr(photos, "client", lambda: q)
    monkeypatch.setattr(photos, "rebuild_text_vectors", lambda *a, **kw: {})
    assert photos.photo_detail(_pid("u"))["caption_stale"] == [A]
    photos.set_caption(_pid("u"), photos.CaptionRequest(caption_de="Selbst geschrieben."))
    assert _stand(q, "u")[STALE] == []


def test_vermerk_ueberlebt_neues_einlesen():
    from ingest.pipeline import IngestPipeline, PhotoRecord, _apply_prior

    assert {STALE, FILE_DUE} <= set(IngestPipeline.PRESERVE_FIELDS)
    r = PhotoRecord(file_path="/x/u.jpg", photo_id="u")
    _apply_prior(r, {STALE: [A], FILE_DUE: True})
    assert r.caption_stale == [A] and r.caption_file_due


def test_werkzeug_zaehlt_und_schreibt_ohne_apply_nichts(q, monkeypatch, tmp_path):
    _foto(q, "gut", A)
    _foto(q, "falsch", B, face_count=1)                                         # Satz nennt A
    _foto(q, "anlass", B, folder_name="Xenias Geburtstag")
    _foto(q, "vorname", B, satz="Xenia winkt.")
    _foto(q, "brief", satz=f"Ein Brief an {A}.", face_count=0)
    vorher = {u: _stand(q, u) for u in ("gut", "falsch", "anlass", "vorname", "brief")}
    zahl = werkzeug.run(q, beispiele=tmp_path / "b.json")
    assert (zahl[werkzeug.FALSCH], zahl[werkzeug.ANLASS], zahl[werkzeug.VORNAME]) == (1, 1, 1)
    assert {u: _stand(q, u) for u in vorher} == vorher
    monkeypatch.setattr(werkzeug, "rebuild_text_vectors", lambda *a, **kw: {})
    werkzeug.run(q, apply=True)
    assert _stand(q, "falsch")[STALE] == [A] and _stand(q, "falsch")["caption_de"] == SATZ
    assert not any(STALE in _stand(q, u) for u in ("anlass", "vorname", "brief"))
