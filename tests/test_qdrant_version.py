"""Ein unpassendes Qdrant wird dem Nutzer gesagt, mit Abhilfe (#117)."""
from __future__ import annotations

import pytest

from api import capabilities as cap
from api.qdrant_version import mismatch


@pytest.mark.parametrize("server", ["1.19.2", "1.20.3", "1.21.0", "", "dev"])
def test_passend_oder_unklar_bleibt_still(server):
    assert mismatch(server, "1.20.1") == ""


def test_alter_server_nennt_fassung_und_abhilfe():
    satz = mismatch("1.18.3", "1.20.1")
    assert "1.18.3" in satz and "mindestens 1.19" in satz and "start.bat" in satz


def test_neuer_server_wird_nicht_zurueckgesetzt():
    """Qdrant kann seinen Speicher nicht zurueckwandeln."""
    satz = mismatch("1.22.0", "1.20.1")
    assert "höchstens 1.21" in satz and "nicht zurücksetzen" in satz


def test_oberflaeche_bekommt_den_hinweis(monkeypatch):
    monkeypatch.setattr(cap, "llm_models", lambda: None)
    monkeypatch.setattr("api.qdrant_version.server_version", lambda: "1.18.3")
    cap.forget()
    try:
        db = cap.snapshot()["features"]["database"]
    finally:
        cap.forget()
    assert db["ok"] is False and "1.18.3" in db["why"] and db["lost"]
