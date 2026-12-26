"""Was jeder Test bekommt, ohne es zu bestellen.

`data/settings.json` ist Zustand dieser Installation, nicht der Tests: sobald
der Setup-Wizard einmal lief, stuende dort ein Modus und ein Modell -- und
jeder Test, der "kein Modell gewaehlt" oder "Ollama direkt" beschreibt,
laese ploetzlich etwas anderes. Deshalb zeigt `PHOTOVAULT_SETTINGS` in jedem
Test auf eine Datei, die es nicht gibt. Wer die Datei braucht, schreibt sie
selbst dorthin.
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

# Tests sitzen am Rechner selbst. Die Vorgabe `http://testserver` ist fuer PhotoVault
# ein Geraet im Heimnetz, und das muss sich anmelden (api/heimnetz.py).
_init = TestClient.__init__


def _am_rechner(self, app, base_url="http://localhost", **kw):
    _init(self, app, base_url=base_url, **kw)


TestClient.__init__ = _am_rechner


#: Ein leerer Wegwerf-Server statt des Speicher-Modus (#117, README "Tests").
ECHTER_SERVER = os.environ.get("PHOTOVAULT_TEST_QDRANT", "")

if ECHTER_SERVER:
    from qdrant_client import QdrantClient

    _qdrant_init = QdrantClient.__init__

    def _leeren(q) -> None:
        for c in q.get_collections().collections:
            q.delete_collection(c.name)

    def _am_server(self, location=None, *args, **kw):
        """Aus `:memory:` wird der Server, jedes Mal leer wie ein neuer Speicher."""
        if location != ":memory:":
            return _qdrant_init(self, location, *args, **kw)
        _qdrant_init(self, url=ECHTER_SERVER, timeout=60)
        _leeren(self)

    def pytest_sessionstart(session):
        q = QdrantClient(url=ECHTER_SERVER)
        belegt = [c.name for c in q.get_collections().collections]
        if belegt:
            pytest.exit(f"{ECHTER_SERVER} ist nicht leer ({', '.join(belegt)}). Die Tests "
                        "loeschen dort alles, deshalb laufen sie nicht.", returncode=2)
        QdrantClient.__init__ = _am_server

    def pytest_sessionfinish(session):
        if QdrantClient.__init__ is _am_server:
            _leeren(QdrantClient(url=ECHTER_SERVER))


@pytest.fixture(autouse=True)
def _kein_qdrant_von_nebenan(monkeypatch):
    """Die Fassung des Servers auf diesem Rechner geht keinen Test etwas an."""
    monkeypatch.setattr("api.qdrant_version.server_version", lambda: "")


@pytest.fixture(autouse=True)
def _kein_geerbtes_git(monkeypatch):
    """Git in Tests meint das Wegwerf-Repo, nie das, aus dem pytest startet.

    Laeuft pytest in einem Git-Hook oder mit gesetztem `GIT_DIR` (so macht man
    einen Windows-Worktree in WSL lesbar), gilt diese Variable vor dem Pfad:
    `git init tmp/main` richtet dann das echte Repo neu ein und setzt bei einem
    Worktree dort `core.bare=true`. So geschehen am 09.12.2026, nachgestellt am
    10.12.2026.
    """
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _eigene_einstellungen(monkeypatch, tmp_path):
    from ingest import settings

    monkeypatch.setenv("PHOTOVAULT_SETTINGS", str(tmp_path / "settings.json"))
    settings.reset_cache()
    yield
    settings.reset_cache()


@pytest.fixture(autouse=True)
def _eigener_kachel_cache(monkeypatch, tmp_path):
    """Vorschaubilder aus Tests landen nicht im Cache dieser Installation.

    Bis 24.12.2026 legte jeder Testlauf einige Kacheln unter
    `~/.cache/photovault-thumbs` ab, denn der Ort steht beim Import fest (#90).
    """
    import api.thumbs
    import tools.thumbs

    for modul in (api.thumbs, tools.thumbs):
        monkeypatch.setattr(modul, "CACHE_DIR", tmp_path / "kachel-cache")
        monkeypatch.setattr(modul, "LEGACY_CACHE", tmp_path / "kachel-cache")


@pytest.fixture(autouse=True)
def _bildraum_neu_zaehlen():
    """Welcher Bildraum gilt, merkt sich `image_space` 60 s -- ueber Tests hinweg."""
    from ingest import image_space

    image_space._cache.clear()
    yield
    image_space._cache.clear()
