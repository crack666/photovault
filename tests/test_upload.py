"""Fotos vom Handy hereinholen (#99): nichts ueberschreiben, nichts vergraben."""
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.routes import upload

FORM = {"content-type": "application/octet-stream"}


@pytest.fixture
def handy(monkeypatch, tmp_path):
    quelle = tmp_path / "Handys"
    (tmp_path / "Fotos" / "Harz").mkdir(parents=True)
    (quelle / "Camera").mkdir(parents=True)
    liste = tmp_path / "sources.txt"
    liste.write_text(f"{tmp_path / 'Fotos'}\n{quelle}\n", encoding="utf-8")
    monkeypatch.setenv("PHOTOVAULT_SOURCES", str(liste))
    monkeypatch.delenv("PHOTOVAULT_PHOTO_ROOT", raising=False)
    monkeypatch.delenv("PHOTOVAULT_UPLOAD_DIR", raising=False)
    index = []
    monkeypatch.setattr(upload, "client",
                        lambda: SimpleNamespace(scroll=lambda **kw: (index, None)))
    web = TestClient(app, base_url="http://localhost")

    def send(name="IMG_1.jpg", body=b"bild", headers=FORM, **params):
        return web.post("/api/upload", params={"name": name, **params}, content=body, headers=headers)

    return SimpleNamespace(send=send, dir=quelle / "Vom Handy", index=index, liste=liste, quelle=quelle)


def dateien(handy):
    return {p.name: p.read_bytes() for p in handy.dir.iterdir()} if handy.dir.is_dir() else {}


def test_landet_im_handy_ordner_mit_aufnahmezeit(handy):
    r = handy.send(modified=1_700_000_000)
    assert r.json() == {"saved": "IMG_1.jpg", "already": None, "bytes": 4}
    assert dateien(handy) == {"IMG_1.jpg": b"bild"}
    assert os.stat(handy.dir / "IMG_1.jpg").st_mtime == 1_700_000_000


def test_gleicher_name_anderer_inhalt_ueberschreibt_nicht(handy):
    handy.send(body=b"eins")
    assert handy.send(body=b"zwei").json()["saved"] == "IMG_1 (2).jpg"
    assert dateien(handy) == {"IMG_1.jpg": b"eins", "IMG_1 (2).jpg": b"zwei"}


def test_zweimal_geschickt_liegt_einmal_da(handy):
    handy.send()
    assert handy.send().json()["already"] == "wartet"
    assert len(dateien(handy)) == 1


@pytest.mark.parametrize("payload, antwort", [({}, "da"), ({"trashed_at": "2026-01-01"}, "papierkorb")])
def test_schon_im_archiv(handy, payload, antwort):
    da = handy.quelle / "Camera" / "IMG_9.jpg"
    da.write_bytes(b"bild")
    handy.index.append(SimpleNamespace(payload={"file_path": str(da), **payload}))
    assert handy.send().json()["already"] == antwort
    assert dateien(handy) == {}


def test_eintrag_ohne_datei_heisst_nicht_schon_da(handy):
    """Wer „war schon da“ liest, loescht das Foto am Handy. Dann war es das letzte."""
    handy.index.append(SimpleNamespace(payload={"file_path": str(handy.quelle / "weg.jpg")}))
    assert handy.send().json()["saved"] == "IMG_1.jpg"


def test_langer_name_mit_mehrbyte_zeichen(handy):
    """Ein Dateiname fasst 255 Bytes, nicht 255 Zeichen."""
    assert handy.send(name="\U0001f384" * 100 + ".jpg").status_code == 200


def test_laufwerk_ohne_rechteverwaltung(handy, monkeypatch):
    def nein(*a, **kw):
        raise PermissionError(1, "nein")
    monkeypatch.setattr(upload.os, "chmod", nein)
    monkeypatch.setattr(upload.os, "utime", nein)
    assert handy.send(modified=1_700_000_000).json()["saved"] == "IMG_1.jpg"


@pytest.mark.parametrize("name", ["../../boese.jpg", "..\\boese.jpg", "/etc/boese.jpg"])
def test_kein_pfad_im_namen(handy, name):
    assert handy.send(name=name).json()["saved"] == "boese.jpg"
    assert dateien(handy) == {"boese.jpg": b"bild"}


@pytest.mark.parametrize("name", ["skript.sh", ".jpg", "", "bild.jpg.exe"])
def test_nur_fotos_und_videos(handy, name):
    assert handy.send(name=name).status_code == 415
    assert dateien(handy) == {}


def test_fremde_webseite_kommt_nicht_durch(handy):
    """`text/plain` darf jede Seite ohne Voranfrage schicken."""
    assert handy.send(headers={"content-type": "text/plain"}).status_code == 415


def test_leere_datei_hinterlaesst_nichts(handy):
    assert handy.send(body=b"").status_code == 400
    assert dateien(handy) == {}


def test_abgehaengtes_laufwerk_wird_nicht_beschrieben(handy):
    """Der leere Ordner eines ausgehaengten NAS nimmt Dateien klaglos an."""
    (handy.quelle / "Camera").rmdir()
    assert handy.send().status_code == 409
    assert not handy.dir.exists()


def test_ohne_quelle_steht_der_grund_da(handy):
    handy.liste.write_text("# nichts\n", encoding="utf-8")
    r = handy.send()
    assert r.status_code == 409 and "Jobs" in r.json()["detail"]


def test_ziel_ausserhalb_der_quellen_wird_abgelehnt(handy, monkeypatch, tmp_path):
    monkeypatch.setenv("PHOTOVAULT_UPLOAD_DIR", str(tmp_path / "woanders"))
    assert upload.upload_state()["ready"] is False
