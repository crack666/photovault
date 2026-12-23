"""Faellt das Text-Embedding aus, muss die 503 zum gewaehlten Weg passen.

Bis 23.12.2026 fragte sie immer „Ollama erreichbar?“ -- mit LiteLLM als
Vorgabe suchte man damit am falschen Dienst.
"""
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
        search._caption_hits(None, None, "Balkon", limit=1, offset=0,
                             ids_only=False, min_score=None)
    assert e.value.status_code == 503
    assert nennt in e.value.detail and nicht not in e.value.detail
