"""Weboberflaeche und Wizard an den Raendern: fremde Adressen, krumme Ordnernamen,
kaputte oder von Hand bearbeitete Dateien."""
import json
import os

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.main import app
from api.routes import sources as route
from ingest import settings
from ingest import sources as src
from ingest.scanner import load_sources


class TestAdresse:
    @pytest.mark.parametrize("host", [
        "localhost:8000", "127.0.0.1:8000", "[::1]:8000", "192.0.2.7:8000", "rechner:8000",
        "rechner.home.arpa", "nas.local:8000", "pc.tail1234.ts.net", "PC.LAN",
    ])
    def test_eigenes_netz_kommt_durch(self, host):
        assert TestClient(app).get("/api/health", headers={"host": host}).status_code == 200

    @pytest.mark.parametrize("host", ["boese.example", "127.0.0.1.boese.example:8000", "ts.net.boese.example"])
    def test_fremder_name_wird_abgewiesen(self, host):
        assert TestClient(app).get("/api/health", headers={"host": host}).status_code == 403

    def test_eigener_name_laesst_sich_eintragen(self, monkeypatch):
        monkeypatch.setenv("PHOTOVAULT_HOSTS", "fotos.example.org, zweite.example")
        assert TestClient(app).get("/api/health", headers={"host": "fotos.example.org"}).status_code == 200


@pytest.fixture
def liste(tmp_path, monkeypatch):
    f = tmp_path / "sources.txt"
    monkeypatch.setattr(route, "FILE", str(f))
    monkeypatch.setenv("PHOTOVAULT_SOURCES", str(f))
    monkeypatch.setenv("PHOTOVAULT_PHOTO_ROOT", str(tmp_path))
    return f


class TestQuellen:
    @pytest.mark.parametrize("name", ["Privat #2", "Zeile\numbruch"])
    def test_ordner_den_die_liste_nicht_halten_kann(self, liste, tmp_path, name):
        """`/fotos/Privat #2` wurde als `/fotos/Privat` gelesen: eingelesen
        wurde ein anderer Ordner, und ein Ausschluss schloss den falschen aus."""
        (tmp_path / name).mkdir()
        with pytest.raises(HTTPException) as e:
            route.add_source(route.AddRequest(path=str(tmp_path / name), exclude=True))
        assert e.value.status_code == 400 and not liste.exists()

    def test_mit_dem_editor_gespeichert(self, tmp_path):
        """Der Windows-Editor setzt eine BOM davor; die erste Quelle fehlte dann."""
        f = tmp_path / "sources.txt"
        f.write_bytes(b"\xef\xbb\xbf/mnt/photo/Fotos\r\n")
        assert load_sources(str(f))[0] == ["/mnt/photo/Fotos"]
        assert [e.path for e in src.read(str(f)).entries] == ["/mnt/photo/Fotos"]

    def test_zwei_klicks_gleichzeitig(self, liste, tmp_path, monkeypatch):
        import threading

        for n in ("a", "b"):
            (tmp_path / n).mkdir()
        barriere = threading.Barrier(2, timeout=0.5)
        echt = src.write

        def langsam(path, lines):
            try:
                barriere.wait()     # nur zusammen, wenn beide gelesen haben
            except threading.BrokenBarrierError:
                pass
            echt(path, lines)

        monkeypatch.setattr(src, "write", langsam)
        ts = [threading.Thread(target=route.add_source,
                               args=(route.AddRequest(path=str(tmp_path / n)),)) for n in ("a", "b")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(load_sources(str(liste))[0]) == [str(tmp_path / "a"), str(tmp_path / "b")]

    def test_krummer_name_sperrt_den_waehler_nicht(self, liste, tmp_path):
        try:
            os.mkdir(os.path.join(os.fsencode(tmp_path), b"Gr\xfc\xdfe"))
        except OSError:
            pytest.skip("Dateisystem nimmt nur UTF-8")
        (tmp_path / "Fotos").mkdir()
        r = TestClient(app).get("/api/sources/browse", params={"path": str(tmp_path)})
        assert [d["name"] for d in r.json()["dirs"]] == ["Fotos"]


class TestEinstellungen:
    def test_bom_kostet_die_einstellungen_nicht(self):
        p = settings.settings_path()
        p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"llm": {"mode": "ollama"}}).encode())
        assert settings.load()["llm"]["mode"] == "ollama"

    def test_kaputte_datei_wird_nicht_ueberschrieben(self):
        p = settings.settings_path()
        p.write_text('{"nas": [{"name": "nas", "password": "geheim"}],}', encoding="utf-8")
        settings.save({"setup": {"step": "x"}})
        reste = [f for f in p.parent.iterdir() if "defekt" in f.name]
        assert len(reste) == 1 and "geheim" in reste[0].read_text(encoding="utf-8")

    def test_fremde_aenderung_geht_beim_speichern_nicht_verloren(self):
        settings.save({"llm": {"mode": "ollama"}})
        settings.load()
        p = settings.settings_path()
        d = json.loads(p.read_text(encoding="utf-8"))
        d["llm"]["caption_model"] = "von-hand"
        p.write_text(json.dumps(d), encoding="utf-8")
        os.utime(p, (1, 1))
        assert settings.save({"setup": {"step": "x"}})["llm"]["caption_model"] == "von-hand"
