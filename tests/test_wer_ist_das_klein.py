"""„Wer ist das?" in einer kleinen Sammlung: wer mit 100 Fotos anfängt, soll jemanden benennen können."""
import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from api.known_faces import MIN_NEW_SIZE, min_group
from api.routes import persons


def _faces(n_je_person: int, personen: int):
    q = QdrantClient(":memory:")
    q.create_collection("faces", vectors_config=VectorParams(size=16, distance=Distance.COSINE))
    q.upsert("faces", [
        PointStruct(id=p * 1000 + i, vector=np.eye(16)[p].tolist(),
                    payload={"file_path": f"/f/{p}/{i}.jpg", "frontality": 0.9})
        for p in range(personen) for i in range(n_je_person)])
    return q


def test_kleine_sammlung_fragt_auch_nach_kleinen_gruppen(monkeypatch):
    monkeypatch.setattr(persons, "client", lambda: _faces(4, 3))
    persons.invalidate_clusters()
    d = persons.unlabeled_clusters()
    persons.invalidate_clusters()
    assert d["min_size"] == 3
    assert [c["size"] for c in d["clusters"]] == [4, 4, 4]


def test_grosses_archiv_bleibt_bei_zehn():
    assert min_group(0) == min_group(300) == 3
    assert min_group(1_000) == 5
    assert min_group(2_000) == min_group(17_000) == MIN_NEW_SIZE == 10
