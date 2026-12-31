"""Der Setup-Wizard als Server: Empfehlung, Modellwahl, Stoppuhr, Erstlauf.

Was hier geprueft wird, sind die Stellen, an denen ein Fremder sonst allein
waere: dass die Empfehlung aus dem Speicher kommt, dass der Schluessel nie
zurueckkommt, dass die Test-Caption eine Hochrechnung liefert -- und dass
eine bestehende Installation nach dem Update *nicht* auf der
Einrichtungsseite landet.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from api.routes import setup as su
from ingest import settings


@pytest.fixture(autouse=True)
def _ohne_umgebung(monkeypatch):
    for name in ("LITELLM_URL", "PHOTOVAULT_EMBED_URL", "LITELLM_MASTER_KEY",
                 "PHOTOVAULT_CAPTION_MODEL", "PHOTOVAULT_EMBED_MODEL", "OLLAMA_URL",
                 "GPU_VRAM_MB"):
        monkeypatch.delenv(name, raising=False)


class TestEmpfehlung:
    def test_bänder_aus_gemessenem_speicher(self):
        """Die 5060 Ti gibt es mit 8 und 16 GB -- nur die Zahl trennt sie."""
        assert su.recommend(32_607)["caption_model"] == "qwen3.8:27b"
        assert su.recommend(16_000)["caption_model"] == "gemma4:12b"
        assert su.recommend(8_000)["caption_model"] == "gemma4:e4b-it-qat"
        assert su.recommend(8_000)["embed_model"] == "qwen3-embedding:0.6b"
        assert su.recommend(0)["cpu"] is True and su.recommend(16_000)["cpu"] is False

    def test_zu_wenig_arbeitsspeicher_steht_vor_dem_download_da(self):
        """PC mit 8 GB: Docker Desktop hat davon knapp 4, das Modell ist groesser."""
        assert "nur 3,9 GB" in su.recommend(0, 3_900)["why"]
        assert "Docker hat" not in su.recommend(0, 7_800)["why"]
        assert "Docker hat" not in su.recommend(0)["why"]             # unbekannt
        assert "Docker hat" not in su.recommend(16_000, 3_900)["why"]  # rechnet auf der Karte

    def test_ollama_darf_beim_pruefen_minutenlang_schweigen(self, monkeypatch):
        from ingest import ollama_client

        gesehen = []
        monkeypatch.setattr(ollama_client.urllib.request, "urlopen",
                            lambda req, timeout: gesehen.append(timeout))
        ollama_client.ollama_pull("gemma4:e2b-it-qat")
        assert gesehen[0] >= 600

    def test_jede_stufe_passt_in_ihr_band(self):
        """Caption- und Embedding-Modell muessen zusammen unter die Untergrenze
        des Bands passen -- sonst empfiehlt der Wizard etwas, das nicht laedt."""
        for row in su.RECOMMENDATIONS:
            if row["min_mb"]:
                assert (row["caption_gb"] + row["embed_gb"]) * 1000 < row["min_mb"], row

    def test_vram_kommt_aus_der_umgebung(self, monkeypatch):
        assert su.vram_mb() == 0
        monkeypatch.setenv("GPU_VRAM_MB", "16311")
        assert su.vram_mb() == 16311
        monkeypatch.setenv("GPU_VRAM_MB", "kaputt")
        assert su.vram_mb() == 0


class TestErstlauf:
    def test_ohne_quellen_und_nicht_fertig_braucht_es_den_wizard(self, monkeypatch):
        monkeypatch.setattr("api.routes.jobs.sources_ready", lambda: "Keine sources.txt")
        assert su.needs_setup() is True

    def test_bestehende_installation_mit_quellen_wird_nicht_umgeleitet(self, monkeypatch):
        """Der Wizard lief hier nie -- und trotzdem ist das eingerichtet."""
        monkeypatch.setattr("api.routes.jobs.sources_ready", lambda: "")
        assert su.needs_setup() is False

    def test_fertig_gemeldet_heisst_fertig(self, monkeypatch):
        monkeypatch.setattr("api.routes.jobs.sources_ready", lambda: "Keine sources.txt")
        su.finish()
        assert su.needs_setup() is False

    def test_startseite_leitet_nur_im_erstlauf_um(self, monkeypatch, tmp_path):
        from api import main as app_main

        (tmp_path / "index.html").write_text("<p>ui</p>", encoding="utf-8")
        (tmp_path / "setup.html").write_text("<p>setup</p>", encoding="utf-8")
        monkeypatch.setattr(app_main, "WEB_DIR", tmp_path)
        monkeypatch.setattr(su, "needs_setup", lambda: True)
        assert app_main.ui_index().headers["location"] == "/setup"
        monkeypatch.setattr(su, "needs_setup", lambda: False)
        assert "location" not in app_main.ui_index().headers


class TestModellwahl:
    def test_speichern_gibt_den_schluessel_nie_zurueck(self, monkeypatch):
        monkeypatch.setattr(su.cap, "forget", lambda: None)
        out = su.save_llm(su.LlmRequest(mode="openai", url="https://api.example.com/v1/",
                                        key="TESTSCHLUESSEL-9876", caption_model="vision-x"))
        assert out["llm"]["has_key"] is True
        assert "geheim" not in json.dumps(out)
        assert settings.pool_key() == "TESTSCHLUESSEL-9876"
        assert settings.pool_url() == "https://api.example.com"

    def test_anbieter_wird_mit_genau_einem_v1_gefragt(self, monkeypatch):
        """Die Vorlagen im Wizard enden auf /v1; gefragt wurde /v1/v1/models."""
        import io

        gefragt = []
        monkeypatch.setattr(su.urllib.request, "urlopen", lambda req, timeout=0:
                            gefragt.append(req.full_url) or io.BytesIO(b'{"data":[{"id":"m"}]}'))
        for url in ("https://api.example.com/v1", "https://api.example.com"):
            su.save_llm(su.LlmRequest(mode="openai", url=url))
            assert su.llm_models()["reachable"] is True
        assert gefragt == ["https://api.example.com/v1/models"] * 2

    def test_modellwahl_laesst_die_adresse_des_eigenen_ollama_stehen(self):
        eigenes = "http://host.docker.internal:11434"
        su.save_llm(su.LlmRequest(mode="ollama", url=eigenes))
        su.save_llm(su.LlmRequest(mode="ollama", caption_model="gemma4:12b"))
        assert su.cap.ollama_url() == eigenes
        # Ein Moduswechsel nimmt sie nicht mit, ein leeres Feld loescht sie.
        with pytest.raises(HTTPException):
            su.save_llm(su.LlmRequest(mode="openai"))
        su.save_llm(su.LlmRequest(mode="ollama", url=""))
        assert settings.wizard_ollama_url() == ""

    def test_ollama_liste_auch_solange_ein_anbieter_gilt(self, monkeypatch):
        su.save_llm(su.LlmRequest(mode="openai", url="https://api.example.com/v1"))
        monkeypatch.setattr(su, "ollama_tags", lambda timeout=5: [{"name": "gemma4:12b", "size": 0}])
        d = su.llm_models(ask="ollama")
        assert [m["name"] for m in d["models"]] == ["gemma4:12b"] and "11434" in d["url"]

    def test_schluessel_bleibt_wenn_er_nicht_mitgeschickt_wird(self, monkeypatch):
        monkeypatch.setattr(su.cap, "forget", lambda: None)
        su.save_llm(su.LlmRequest(mode="openai", url="https://x", key="schluessel-eins"))
        su.save_llm(su.LlmRequest(mode="openai", url="https://x", caption_model="m"))
        assert settings.pool_key() == "schluessel-eins"

    def test_cloud_ohne_adresse_wird_abgewiesen(self):
        with pytest.raises(HTTPException) as err:
            su.save_llm(su.LlmRequest(mode="openai", url=""))
        assert err.value.status_code == 400

    def test_unbekannter_modus_wird_abgewiesen(self):
        with pytest.raises(HTTPException):
            su.save_llm(su.LlmRequest(mode="magie"))

    def test_zustand_nennt_was_die_umgebung_festnagelt(self, monkeypatch):
        """Der Wizard darf nicht anbieten, was er nicht aendern kann."""
        monkeypatch.setattr(su.cap, "llm_models", lambda: {"local", "embedder"})
        monkeypatch.setattr("api.routes.jobs.sources_ready", lambda: "")
        monkeypatch.setenv("LITELLM_URL", "http://127.0.0.1:4000")
        st = su.state()
        assert st["llm"]["effective"]["from_env"]["pool"] is True
        assert st["llm"]["effective"]["caption_model"] == "local"
        assert st["llm"]["caption_ready"] is True
        assert st["needs_setup"] is False

    def test_zustand_ohne_modell_ist_nicht_bereit(self, monkeypatch):
        monkeypatch.setattr(su.cap, "llm_models", lambda: {"gemma4:12b"})
        monkeypatch.setattr("api.routes.jobs.sources_ready", lambda: "keine")
        st = su.state()
        assert st["llm"]["caption_ready"] is False
        assert st["gpu"]["recommendation"]["cpu"] is True


class TestZiehen:
    def test_fortschritt_wird_zeilenweise_durchgereicht(self, monkeypatch):
        import io

        class Antwort(io.BytesIO):
            def close(self):
                self.closed_by_us = True
                super().close()

        body = (b'{"status":"pulling manifest"}\n'
                b'{"status":"pulling abc","total":100,"completed":40}\n'
                b'{"status":"success"}')
        monkeypatch.setattr(su.urllib.request, "urlopen", lambda req, timeout=0: Antwort(body))
        monkeypatch.setattr(su.cap, "forget", lambda: None)
        resp = su.pull_model(su.PullRequest(model="gemma4:12b"))

        async def sammeln():
            return b"".join([c async for c in resp.body_iterator])

        lines = asyncio.run(sammeln()).decode().splitlines()
        assert [json.loads(l)["status"] for l in lines] == ["pulling manifest", "pulling abc", "success"]

    def test_ziehen_nur_mit_ollama(self, monkeypatch):
        settings.save({"llm": {"mode": "openai", "url": "https://x"}})
        with pytest.raises(HTTPException) as err:
            su.pull_model(su.PullRequest(model="egal"))
        assert err.value.status_code == 409

    def test_unerreichbares_ollama_ist_502_mit_adresse(self, monkeypatch):
        def kaputt(req, timeout=0):
            raise OSError("connection refused")

        monkeypatch.setattr(su.urllib.request, "urlopen", kaputt)
        with pytest.raises(HTTPException) as err:
            su.pull_model(su.PullRequest(model="gemma4:12b"))
        assert err.value.status_code == 502 and "11434" in err.value.detail


class TestStoppuhr:
    def test_test_caption_liefert_dauer_und_hochrechnung(self, monkeypatch, tmp_path):
        foto = tmp_path / "a.jpg"
        foto.write_bytes(b"\xff\xd8" + b"x" * 64)
        settings.save({"llm": {"caption_model": "gemma4:e2b-it-qat"}})
        monkeypatch.setattr("api.routes.sources._in_der_bibliothek", lambda p: p)

        class Langsam:
            def __init__(self, model=None, **kw):
                self.model = model

            def caption_structured(self, path, ctx=None, **kw):
                return {"caption_de": "Ein Garten.", "scene_tags": ["garten"]}

        monkeypatch.setattr("ingest.captioner.Captioner", Langsam)
        ticks = iter([100.0, 138.0])
        monkeypatch.setattr(su.time, "monotonic", lambda: next(ticks))
        out = su.test_caption(su.TestRequest(path=str(foto), photos=4800))
        assert out["seconds"] == 38.0
        assert out["estimate"] == {"photos": 4800, "hours": 50.7}
        assert out["model"] == "gemma4:e2b-it-qat" and out["caption_de"] == "Ein Garten."

    def test_ohne_modell_keine_stoppuhr(self):
        with pytest.raises(HTTPException) as err:
            su.test_caption(su.TestRequest(path="/x"))
        assert err.value.status_code == 409

    def test_embedding_probe_merkt_sich_die_dimension(self, monkeypatch):
        class Emb:
            def __init__(self, model=None, **kw):
                pass

            def raw_batch(self, texts):
                return [[0.1] * 1024]

        monkeypatch.setattr("ingest.text_embedder.TextEmbedder", Emb)
        monkeypatch.setattr(su, "_collection_text_dim", lambda: None)
        out = su.probe_embedding(su.EmbedProbeRequest())
        assert out["dim"] == 1024 and out["stored"] is True
        assert settings.text_vector_size() == 1024

    def test_embedding_probe_ueberschreibt_keine_bestehende_collection(self, monkeypatch):
        class Emb:
            def __init__(self, model=None, **kw):
                pass

            def raw_batch(self, texts):
                return [[0.1] * 1024]

        monkeypatch.setattr("ingest.text_embedder.TextEmbedder", Emb)
        monkeypatch.setattr(su, "_collection_text_dim", lambda: 2560)
        out = su.probe_embedding(su.EmbedProbeRequest())
        assert out["stored"] is False and "2560" in out["note"]
        assert settings.text_vector_size() == 2560


class TestOrdnerwaehlerImVerbund:
    """Zwei Fehler aus dem ersten Browserlauf des Wizards.

    Ohne `sources.txt` starben Baum und Trockenlauf mit 500 -- der Wizard ist
    aber genau der Moment, in dem es die Datei noch nicht gibt. Und nach der
    ersten Quelle auf `D:` verweigerte die Bibliothekswurzel (gemeinsames
    Elternverzeichnis) jede zweite auf `C:` -- im Verbund muss der Waehler
    ueberall auf den Laufwerken hin duerfen."""

    @pytest.fixture
    def laufwerke(self, tmp_path, monkeypatch):
        from api.routes import sources as sr

        host = tmp_path / "host"
        for rel in ("d/Fotos/Urlaub", "d/Fotos/Screenshots", "c/Users/x/Bilder"):
            (host / rel).mkdir(parents=True)
        (host / "d/Fotos/Urlaub/a.jpg").write_bytes(b"\xff\xd8" + b"x" * 64)
        monkeypatch.setenv("PHOTOVAULT_BROWSE_ROOT", str(host))
        monkeypatch.setenv("PHOTOVAULT_SOURCES", str(tmp_path / "sources.txt"))
        monkeypatch.setattr(sr, "FILE", str(tmp_path / "sources.txt"))
        monkeypatch.setattr(sr, "client", lambda: None)
        monkeypatch.setattr(sr, "_count_in_index", lambda q, p: 0)
        return host

    def test_baum_und_trockenlauf_gehen_ohne_datei(self, laufwerke):
        from api.routes import sources as sr

        d = sr.browse("")
        assert d["path"] == str(laufwerke) and {x["name"] for x in d["dirs"]} == {"c", "d"}
        assert sr.preview()["total"] == 0

    def test_erste_quelle_legt_die_datei_an(self, laufwerke, tmp_path):
        from api.routes import sources as sr

        sr.add_source(sr.AddRequest(path=str(laufwerke / "d/Fotos")))
        text = (tmp_path / "sources.txt").read_text(encoding="utf-8")
        assert str(laufwerke / "d/Fotos") in text and text.startswith("#")

    def test_zweites_laufwerk_bleibt_erlaubt(self, laufwerke):
        from api.routes import sources as sr

        sr.add_source(sr.AddRequest(path=str(laufwerke / "d/Fotos")))
        sr.add_source(sr.AddRequest(path=str(laufwerke / "d/Fotos/Screenshots"), exclude=True))
        sr.add_source(sr.AddRequest(path=str(laufwerke / "c/Users/x/Bilder")))
        aktiv = [e["path"] for e in sr.list_sources()["entries"] if e["enabled"]]
        assert len(aktiv) == 3
        assert sr.browse("")["root"] == str(laufwerke)     # die Krumen fangen bei den Laufwerken an

    def test_ausserhalb_der_laufwerke_bleibt_zu(self, laufwerke, tmp_path):
        from api.routes import sources as sr

        with pytest.raises(HTTPException) as err:
            sr.browse(str(tmp_path))
        assert err.value.status_code == 403

    def test_gesperrte_datei_macht_das_laufwerk_nicht_unlesbar(self, laufwerke, monkeypatch, tmp_path):
        """Auf jedem Windows liegt C:\\swapfile.sys, und schon `is_dir` darauf
        wirft. Damit liess sich ganz C: nicht oeffnen (gemessen 25.12.2026)."""
        from api.routes import sources
        from ingest.scanner import NASScanner

        ordner = tmp_path / "gesperrt"
        (ordner / "Fotos").mkdir(parents=True)
        (ordner / "swapfile.sys").write_bytes(b"x")
        (ordner / "Fotos" / "a.jpg").write_bytes(b"x" * 100)
        (ordner / "Fotos" / "zu.jpg").write_bytes(b"x" * 100)
        monkeypatch.setenv("PHOTOVAULT_BROWSE_ROOT", str(ordner))
        echt = Path.stat

        def stat(self, **kw):
            if self.name in ("swapfile.sys", "zu.jpg"):
                raise PermissionError(13, "Permission denied", str(self))
            return echt(self, **kw)

        monkeypatch.setattr(Path, "stat", stat)
        assert [d["name"] for d in sources.browse("")["dirs"]] == ["Fotos"]
        assert NASScanner(str(ordner)).scan() == [str(ordner / "Fotos" / "a.jpg")]

    def test_bilderordner_stehen_oben_als_vorschlag(self, tmp_path, monkeypatch):
        """Wer vor "Laufwerk C:" steht, kennt den Weg Users/<name>/Pictures nicht."""
        from api.routes import sources

        for p in ("c/Users/ich/Pictures", "c/Users/ich/OneDrive/Bilder", "c/Users/Public/Pictures", "d/Fotos"):
            (tmp_path / p / "Urlaub").mkdir(parents=True)
        (tmp_path / "c/Users/Dienst/Pictures").mkdir(parents=True)          # leer
        (tmp_path / "c/Users/Dienst/Pictures/desktop.ini").write_text("x")
        monkeypatch.setenv("PHOTOVAULT_BROWSE_ROOT", str(tmp_path))
        monkeypatch.setattr(sources, "FILE", str(tmp_path / "sources.txt"))
        assert sources.browse("")["suggested"] == [
            str(tmp_path / "c/Users/ich/Pictures"), str(tmp_path / "c/Users/ich/OneDrive/Bilder")]
        assert sources.browse(str(tmp_path / "c"))["suggested"] == []

    def test_schon_beschreibbare_ordner_brauchen_keinen_neustart(self, tmp_path, monkeypatch):
        """Sonst wartet die Seite drei Minuten auf ein Startskript, das fertig ist."""
        from api.routes import sources

        datei = tmp_path / "sources.txt"
        monkeypatch.setattr(sources, "FILE", str(datei))
        assert su._sources_writable() is False            # noch keine Datei
        (tmp_path / "Fotos").mkdir()
        datei.write_text(f"{tmp_path / 'Fotos'}\n", encoding="utf-8")
        assert su._sources_writable() is True
        monkeypatch.setattr(su.os, "access", lambda p, m: False)   # nur lesend eingebunden
        assert su._sources_writable() is False
