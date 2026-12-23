"""Schluessel und Bilder gehen nur dorthin, wo sie hingehoeren; die Karte
uebersteht einen Abbruch beim Schreiben."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from ingest import ollama_client, settings

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def wizard(monkeypatch):
    for n in ("LITELLM_URL", "PHOTOVAULT_EMBED_URL", "LITELLM_MASTER_KEY", "PHOTOVAULT_LLM",
              "PHOTOVAULT_CAPTION_MODEL", "PHOTOVAULT_EMBED_MODEL", "PHOTOVAULT_CAPTION_NUM_CTX"):
        # Erst setzen, dann loeschen: so raeumt monkeypatch auch weg, was
        # `apply_llm_env` in die Umgebung schreibt.
        monkeypatch.setenv(n, "")
        monkeypatch.delenv(n)
    monkeypatch.setattr(ollama_client, "_ai_stack_env_path", lambda: Path("/nirgends"))
    settings.save({"llm": {"mode": "openai", "url": "https://anbieter.example/v1",
                           "key": "eigener", "caption_model": "bild-modell"}})


def test_der_pool_schluessel_geht_nicht_an_den_anbieter(wizard, monkeypatch):
    monkeypatch.setenv("LITELLM_MASTER_KEY", "hauptschluessel")
    assert ollama_client.litellm_url() == "https://anbieter.example"
    assert "hauptschluessel" not in str(ollama_client.litellm_headers())


def test_die_wahl_im_wizard_gilt_auch_auf_der_kommandozeile(wizard):
    ollama_client.apply_llm_env()
    assert ollama_client.litellm_url() == "https://anbieter.example"
    assert ollama_client.caption_model() == "bild-modell"


def test_ausgeschaltet_bleibt_ausgeschaltet(wizard):
    settings.save({"llm": {"mode": "off"}})
    ollama_client.apply_llm_env()
    assert ollama_client.caption_model() == ""


def test_ohne_wahl_bleibt_es_beim_pool(wizard):
    settings.save({"llm": {"mode": ""}})
    ollama_client.apply_llm_env()
    assert ollama_client.caption_model() == "local"


def test_volle_platte_kostet_nicht_die_alte_karte(tmp_path, monkeypatch):
    from tools import atlas_build

    (tmp_path / "atlas.json").write_text('{"alt": 1}', encoding="utf-8")
    echt = Path.write_text

    def halb(self, data, *a, **kw):
        echt(self, data[: len(data) // 2], *a, **kw)
        raise OSError("No space left on device")
    monkeypatch.setattr(Path, "write_text", halb)
    with pytest.raises(OSError):
        atlas_build.write_map(tmp_path, {"neu": list(range(50))})
    monkeypatch.undo()
    assert json.loads((tmp_path / "atlas.json").read_text(encoding="utf-8")) == {"alt": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["atlas.json"]


def test_privates_kommt_nicht_ins_image():
    """`COPY . .` nimmt alles, was hier nicht steht -- auch die Namensliste."""
    regeln = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for datei in (".privacy-terms", ".privacy-denylist", ".privacy-allow", "places.json",
                  "*.bak*"):
        assert datei in regeln


def test_zweite_seite_der_alten_suchroute(monkeypatch):
    from api.routes import search

    q = QdrantClient(":memory:")
    q.create_collection("photos", vectors_config={
        "text": VectorParams(size=4, distance=Distance.COSINE)})
    ids = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 6)]
    q.upsert("photos", [PointStruct(id=i, vector={}, payload={"file_path": i}) for i in ids])
    monkeypatch.setattr(search, "qdrant", lambda: q)
    seiten = [search.search(search.SearchRequest(limit=2, offset=o)) for o in (0, 2, 4)]
    assert [r["id"] for s in seiten for r in s.results] == ids
    assert [s.total for s in seiten] == [5, 5, 5]
