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
