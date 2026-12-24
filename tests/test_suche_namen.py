"""Suchsatz mit Namen, Suche ohne Treffer, falsche Person finden (#99)."""
from types import SimpleNamespace

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from api.caption_match import named_like, payload_matches
from api.routes import persons, search
from ingest.folder_parser import FolderParser

LEUTE = [{"id": "zelda-voss", "name": "Zelda Voß", "aliases": ["Zelli"]},
         {"id": "bodo", "name": "Bodo", "aliases": []}]


@pytest.fixture
def index(monkeypatch):
    q = QdrantClient(":memory:")
    q.create_collection("photos", {"text": VectorParams(size=2, distance=Distance.COSINE)})

    def foto(n, **payload):
        q.upsert("photos", [PointStruct(id=n, vector={"text": [1.0, n / 100]}, payload=payload)])

    monkeypatch.setattr(search, "qdrant", lambda: q)
    monkeypatch.setattr("api.people_index.known_persons", lambda client: LEUTE)
    monkeypatch.setattr("ingest.text_embedder.TextEmbedder.embed", lambda self, t: [1.0, 0.0])
    foto(1, person_ids=["zelda-voss"], person_names=["Zelda Voß"], caption_de="Ein Strand.")
    foto(2, person_ids=["bodo"], person_names=["Bodo"], caption_de="Ein Strand.")
    foto(3, folder_name="Harz", caption_de="Ein Zelt.")
    return foto


def suche(satz):
    r = search.search_by_query(search.QuerySearchRequest(
        query={"op": "and", "children": []}, caption_query=satz))
    return sorted(x["id"] for x in r.results), r


@pytest.mark.parametrize("satz, ids", [
    ("Zelda", [1]), ("zelli", [1]), ("Zelda Voss", [1]), ("Zelda Strand", [1]), ("Strand", [1, 2])])
def test_name_im_suchsatz(index, satz, ids):
    assert suche(satz)[0] == ids


def test_alle_fotos_der_person_auch_hinter_der_kandidatengrenze(index, monkeypatch):
    for n in range(10, 30):
        index(n, person_ids=["bodo"], person_names=["Bodo"])
    monkeypatch.setattr(search, "IDS_RANK_LIMIT", 3)
    assert suche("Bodo")[1].total == 21


def test_ohne_treffer_steht_da_was_die_einzelnen_woerter_finden(index):
    ids, r = suche("Zelda Zelt Marskanal")
    assert ids == [] and r.words == [{"word": "Zelda", "count": 1}, {"word": "Zelt", "count": 1}]


def test_wortmitte_ist_kein_name():
    assert named_like(["elda"], LEUTE) == []
    assert not payload_matches({"person_names": ["Zelda"]}, ["elda"])


def test_falsche_person_steht_vorn_auch_wenn_sie_scharf_ist(monkeypatch):
    """Sortiert wurde nach der Sicherheit, dass es ein Gesicht *ist*."""
    faces = [SimpleNamespace(id=str(n), vector=[1.0, 0.01 * n], payload={"score": 0.6}) for n in range(8)]
    faces.append(SimpleNamespace(id="fremd", vector=[0.0, 1.0], payload={"score": 0.99}))
    monkeypatch.setattr(persons, "client", lambda: None)
    monkeypatch.setattr(persons, "_faces_of_person", lambda q, pid: faces)
    r = persons.person_faces("zelda-voss", limit=3)
    assert r["faces"][0]["face_id"] == "fremd" and len(r["faces"]) == 3 and r["total"] == 9


@pytest.mark.parametrize("name, tag", [
    ("VID_20260810_140212.mp4", "2026-08-10"),
    ("IMG-20260810-WA0001.jpg", "2026-08-10"),
    ("VID_20250810_140212.mp4", "2026"),   # Album und Datei widersprechen sich
    ("IMG_4711.jpg", "2026"),
    ("IMG-20261399-WA0001.jpg", "2026"),
])
def test_tag_im_dateinamen_ist_genauer_als_das_jahr_im_album(name, tag):
    assert FolderParser("/b").parse(f"/b/Kroatien 2026/{name}")["date_hint"] == tag
