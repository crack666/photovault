"""Faellt das Text-Embedding aus, entscheiden die Woerter allein; gibt es
keine, muss die 503 zum gewaehlten Weg passen.

Bis 23.12.2026 fragte sie immer „Ollama erreichbar?“ -- mit LiteLLM als
Vorgabe suchte man damit am falschen Dienst.
"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.routes import search


@pytest.mark.parametrize(("modus", "nennt", "nicht"), [
    ("litellm", "LiteLLM", "Ollama"),
    ("ollama", "Ollama", "LiteLLM"),
])
def test_503_nennt_den_dienst_der_gerade_gilt(monkeypatch, modus, nennt, nicht):
    monkeypatch.setenv("PHOTOVAULT_LLM", modus)
    monkeypatch.setenv("PHOTOVAULT_EMBED_MODEL", "embedder")
    monkeypatch.setenv("LITELLM_URL", "http://litellm.test:4000")
    monkeypatch.setattr("ingest.text_embedder.TextEmbedder.embed", lambda self, text: None)
    with pytest.raises(HTTPException) as e:
        search._caption_hits(None, None, "am", limit=1, offset=0,
                             ids_only=False, min_score=None)
    assert e.value.status_code == 503
    assert nennt in e.value.detail and nicht not in e.value.detail


class _Index:
    def __init__(self, payloads):
        self.punkte = [SimpleNamespace(id=i, payload=p) for i, p in enumerate(payloads)]

    def scroll(self, collection_name, limit, offset=None, **_):
        start = offset or 0
        ende = start + 2                      # kleine Seiten: der Umlauf muss stimmen
        return self.punkte[start:ende], ende if ende < len(self.punkte) else None

    def retrieve(self, _collection, ids, **_):
        return [p for p in reversed(self.punkte) if p.id in ids]


def test_ohne_sprachmodell_suchen_die_woerter_selbst(monkeypatch):
    """Ein Fremder ohne Ollama hatte ein gesperrtes Suchfeld, obwohl Alben und
    Daten da waren. Neueste zuerst, ueber alle Seiten, blaetterbar."""
    monkeypatch.setattr("ingest.text_embedder.TextEmbedder.embed", lambda self, text: None)
    monkeypatch.setattr("api.people_index.known_persons", lambda client: [])
    index = _Index([
        {"folder_name": "Urlaub Ostsee", "date": "2019-07-12", "taken_at": "2019-07-12T10:00:00"},
        {"folder_name": "Garten", "date": "2023-05-20"},
        {"folder_name": "Urlaub Ostsee", "date": "2019-07-13", "taken_at": "2019-07-13T10:00:00"},
        {"folder_name": "Wandern", "date": "2021-09-04"},
        {"folder_name": "Ostsee im Herbst", "date": "2021-09-20", "taken_at": "2021-09-20T10:00:00"},
    ])

    def suche(text, **kw):
        points, total, words = search._caption_hits(
            index, None, text, **{"limit": 10, "offset": 0, "ids_only": False, "min_score": None, **kw})
        return [p.id for p in points], total, words

    assert suche("Ostsee") == ([4, 2, 0], 3, [])
    assert suche("Ostsee", limit=1, offset=1) == ([2], 3, [])
    assert suche("September 2021") == ([4, 3], 2, [])
    ids, total, words = suche("Garten Ostsee")
    assert (ids, total) == ([], 0)
    assert words == [{"word": "Garten", "count": 1}, {"word": "Ostsee", "count": 3}]
