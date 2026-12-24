"""Heimnetz-Zugang: ohne Zutun nur dieser Rechner, eingeschaltet nur mit Passwort.

Was hier schiefgeht, sieht niemand: ein vergessener Weg antwortet einfach jedem
im Netz. Deshalb laeuft jeder Weg der App durch die Pruefung.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import heimnetz, qr
from api.main import app
from tests.test_endpunkte import wege

ROOT = Path(__file__).resolve().parent.parent
PW = "Regen Tisch Kamel"
LAN = "8001"


@pytest.fixture(autouse=True)
def _heimnetz(monkeypatch):
    monkeypatch.setenv("PHOTOVAULT_LAN_INNEN", LAN)
    monkeypatch.setenv("PHOTOVAULT_LAN_PORT", "8044")
    monkeypatch.setattr(heimnetz, "bremse", heimnetz.Bremse())
    monkeypatch.setattr(heimnetz, "in_container", lambda: False)


def handy(peer: str = "192.0.2.50", host: str = f"rechner:{LAN}") -> TestClient:
    # 192.0.2.0/24 ist fuer Beispiele reserviert und zaehlt in Python als privat.
    return TestClient(app, base_url=f"http://{host}", client=(peer, 4711), follow_redirects=False)


def pc() -> TestClient:
    return TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 4711), follow_redirects=False)


def anmelden(c: TestClient, pw: str = PW):
    return c.post("/api/heimnetz/anmelden", json={"passwort": pw})


class TestTuer:
    @pytest.mark.parametrize("gesetzt", [False, True])
    def test_kein_weg_antwortet_ohne_anmeldung(self, gesetzt):
        if gesetzt:
            heimnetz.set_password(PW)
        c = handy()
        geprueft = 0
        for methode, pfad in sorted(wege(app.routes)):
            pfad = re.sub(r"\{[^}]+\}", "x", pfad) + ("/atlas/atlas.json" if methode == "MOUNT" else "")
            if pfad in heimnetz.OFFEN:
                continue
            r = c.request("GET" if methode == "MOUNT" else methode, pfad)
            assert r.status_code == 401, (methode, pfad)
            geprueft += 1
        assert geprueft > 90

    def test_am_rechner_selbst_aendert_sich_nichts(self):
        heimnetz.set_password(PW)
        assert pc().get("/api/heimnetz").json()["am_pc"] is True
        assert pc().get("/jobs.html").status_code == 200

    def test_seite_fuehrt_zur_anmeldung_und_zurueck(self):
        r = handy().get("/?tab=people", headers={"accept": "text/html"})
        assert (r.status_code, r.headers["location"]) == (303, "/anmelden?weiter=%2F%3Ftab%3Dpeople")

    @pytest.mark.parametrize("pfad", ["/static/icons/../atlas/model.js", "/static/icons/%2e%2e/atlas/model.js",
                                      "/anmelden/../jobs.html", "//anmelden", "/static//icons/192.png"])
    def test_umweg_ueber_einen_offenen_pfad(self, pfad):
        c = handy()
        # httpx raeumt `..` sonst selbst auf, ein Angreifer tut das nicht
        req = c.build_request("GET", "/")
        req.url = req.url.copy_with(raw_path=pfad.encode())
        assert c.send(req).status_code == 401

    def test_pfad_im_host_kopf_taeuscht_die_tuer_nicht(self):
        r = handy().get("/jobs.html", headers={"host": "rechner/anmelden?"})
        assert r.status_code in (400, 401, 403)

    @pytest.mark.parametrize("peer, host, container, frei", [
        ("127.0.0.1", "localhost:8000", False, True),
        ("127.0.0.1", "pc.tail1234.ts.net:8000", False, True),      # tailscale serve
        ("127.0.0.1", "rechner:8000", False, False),
        ("192.0.2.50", "localhost:8000", False, False),             # API_HOST=0.0.0.0, Name gefaelscht
        ("192.0.2.1", "localhost:8000", True, True),                # Docker-Netz, Port nur auf 127.0.0.1
        ("192.0.2.1", "192.0.2.7:8000", True, False),               # altes docker-compose.yml
    ])
    def test_innerer_eingang(self, monkeypatch, peer, host, container, frei):
        monkeypatch.setattr(heimnetz, "in_container", lambda: container)
        r = TestClient(app, base_url=f"http://{host}", client=(peer, 1)).get("/jobs.html")
        assert r.status_code == (200 if frei else 401)

    @pytest.mark.parametrize("peer, host, kopf", [
        ("8.8.8.8", "rechner:8001", {}),
        ("192.0.2.50", "8.8.8.8:8001", {}),                         # Portfreigabe am Router
        ("192.0.2.50", "rechner:8001", {"x-forwarded-for": "8.8.8.8, 192.0.2.1"}),
        ("192.0.2.50", "rechner:8001", {"cf-connecting-ip": "2606:4700::1"}),
    ])
    def test_von_aussen_nicht_einmal_die_anmeldung(self, peer, host, kopf):
        heimnetz.set_password(PW)
        r = TestClient(app, base_url=f"http://{host}", client=(peer, 1)).get("/anmelden", headers=kopf)
        assert r.status_code == 403


class TestAnmeldung:
    def test_ablauf(self):
        assert anmelden(handy()).status_code == 403         # noch kein Passwort gewaehlt
        assert pc().post("/api/heimnetz/passwort", json={"passwort": PW}).status_code == 200
        c = handy()
        assert anmelden(c, "falsch falsch").status_code == 401
        r = anmelden(c)
        assert r.status_code == 200
        keks = r.headers["set-cookie"].lower()
        assert "httponly" in keks and "samesite=lax" in keks
        assert c.get("/jobs.html").status_code == 200
        assert c.get("/api/heimnetz").json() == {"am_pc": False}
        stand = pc().get("/api/heimnetz").json()
        assert len(stand["geraete"]) == 1
        # Ein zweites Geraet abmelden laesst das erste in Ruhe.
        d = handy()
        anmelden(d)
        d.post("/api/heimnetz/abmelden")
        assert (d.get("/jobs.html").status_code, c.get("/jobs.html").status_code) == (401, 200)
        assert pc().post("/api/heimnetz/alle-abmelden").json()["abgemeldet"] == 1
        assert c.get("/jobs.html").status_code == 401

    def test_neues_passwort_und_loeschen_melden_ab(self):
        for danach in (lambda: heimnetz.set_password("etwas ganz anderes"), heimnetz.remove_password):
            heimnetz.set_password(PW)
            c = handy()
            anmelden(c)
            assert c.get("/jobs.html").status_code == 200
            danach()
            assert c.get("/jobs.html").status_code == 401

    def test_weder_passwort_noch_schluessel_stehen_in_der_datei(self):
        heimnetz.set_password(PW)
        c = handy()
        anmelden(c)
        text = heimnetz.store_path().read_text(encoding="utf-8")
        assert PW not in text and c.cookies[heimnetz.COOKIE] not in text
        if os.name == "posix":
            assert heimnetz.store_path().stat().st_mode & 0o077 == 0

    def test_kaputte_datei_macht_nicht_auf(self):
        heimnetz.set_password(PW)
        c = handy()
        anmelden(c)
        for kaputt in ("{", "[]", '{"passwort": 1, "geraete": []}', '{"passwort": {"salz": 3}}'):
            heimnetz.store_path().write_text(kaputt, encoding="utf-8")
            assert c.get("/jobs.html").status_code == 401
            assert anmelden(handy()).status_code in (401, 403)

    def test_benutzt_verlaengert_unbenutzt_laeuft_ab(self):
        heimnetz.set_password(PW)
        c = handy()
        anmelden(c)

        def zuletzt(sek):
            d = json.loads(heimnetz.store_path().read_text(encoding="utf-8"))
            for g in d["geraete"].values():
                g["zuletzt"] = int(time.time()) - sek
            heimnetz.store_path().write_text(json.dumps(d) + " " * (sek % 7), encoding="utf-8")

        zuletzt(2 * 86400)
        r = c.get("/jobs.html")
        assert r.status_code == 200 and "max-age" in r.headers["set-cookie"].lower()
        assert "set-cookie" not in c.get("/jobs.html").headers
        zuletzt(heimnetz.GILT + 5)
        assert c.get("/jobs.html").status_code == 401

    @pytest.mark.parametrize("weg, rumpf", [
        ("/api/heimnetz/passwort", {"passwort": "neu neu neu"}), ("/api/heimnetz/alle-abmelden", None)])
    def test_verwaltung_nur_am_rechner(self, weg, rumpf):
        heimnetz.set_password(PW)
        c = handy()
        anmelden(c)
        assert c.post(weg, json=rumpf).status_code == 403
        assert c.delete("/api/heimnetz/passwort").status_code == 403
        # Tailscale kommt ohne Passwort herein, sitzt aber nicht am Rechner.
        ts = TestClient(app, base_url="http://pc.tail1.ts.net", client=("127.0.0.1", 1))
        assert ts.post(weg, json=rumpf).status_code == 403
        assert anmelden(handy()).status_code == 200

    def test_zu_kurz(self):
        r = pc().post("/api/heimnetz/passwort", json={"passwort": "kurz"})
        assert r.status_code == 400 and not heimnetz.password_set()


class TestBremse:
    def test_raten_wird_langsam_und_angemeldete_merken_nichts(self):
        heimnetz.set_password(PW)
        c = handy()
        anmelden(c)
        codes = [anmelden(handy(), f"versuch {i}").status_code for i in range(7)]
        assert codes == [401] * 5 + [429] * 2
        r = anmelden(handy())       # auch das richtige muss jetzt warten
        assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= 30
        assert c.get("/jobs.html").status_code == 200

    def test_wartezeit_waechst_und_wechselnde_absender_helfen_nicht(self):
        t = [0.0]
        b = heimnetz.Bremse(clock=lambda: t[0])
        zeiten = []
        for _ in range(12):
            t[0] += b.wartet("a")
            b.zaehlt("a")
            zeiten.append(b.wartet("a"))
        assert zeiten[:7] == [0, 0, 0, 0, 30, 60, 120] and zeiten[-1] == 900
        b = heimnetz.Bremse(clock=lambda: 0.0)
        for i in range(20):
            b.zaehlt(f"absender{i}")
        assert b.wartet("neu") == 30


class TestFremdeWebseite:
    @pytest.mark.parametrize("kopf, erlaubt", [
        ({}, True),                                                   # curl, Skript
        ({"origin": "http://localhost:8000"}, True),
        ({"origin": "http://localhost:3000"}, True),
        ({"origin": "http://boese.example"}, False),
        ({"origin": "null"}, False),
        ({"origin": "http://localhost:8820"}, False),                 # andere App auf demselben Rechner
        ({"sec-fetch-site": "cross-site"}, False),
    ])
    def test_schreiben(self, kopf, erlaubt):
        # Ohne Rumpf, also ohne den JSON-Schutz: ein Formular auf einer fremden Seite reichte.
        r = pc().post("/api/heimnetz/alle-abmelden", headers=kopf)
        assert r.status_code == (200 if erlaubt else 403)

    def test_https_vorbau_mit_gleichem_namen(self):
        k = {"origin": "https://pc.tail1.ts.net", "host": "pc.tail1.ts.net"}
        assert not heimnetz.foreign_page("POST", k)


def test_qr_code_ist_lesbar():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    for text in ("http://a/", "http://192.0.2.7:8044/", "http://" + "x" * 60 + ":8044/", "y" * 106):
        m = np.array(qr.matrix(text), dtype=np.uint8)
        bild = np.pad(np.where(m == 1, 0, 255).astype(np.uint8), 4, constant_values=255)
        gelesen, *_ = cv2.QRCodeDetector().detectAndDecode(cv2.resize(bild, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))
        assert gelesen == text
    with pytest.raises(ValueError):
        qr.svg("y" * 107)


def test_adressen_nur_private_und_nur_eingeschaltet(monkeypatch):
    heimnetz.store_path().with_name("heimnetz-adressen.txt").write_text(
        "\ufeff192.0.2.7\r\n8.8.8.8\r\n127.0.0.1\r\nmuell\r\n192.0.2.7\r\n", encoding="utf-8")
    assert heimnetz.addresses() == ["http://192.0.2.7:8044/"]
    monkeypatch.delenv("PHOTOVAULT_LAN_PORT")
    assert heimnetz.addresses() == []


def _frei() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_echter_server_mit_zwei_eingaengen(tmp_path):
    """Dass uvicorn je Port die richtige Nummer meldet, haengt an seiner Fassung."""
    innen, lan = _frei(), _frei()
    env = {**os.environ, "PHOTOVAULT_SETTINGS": str(tmp_path / "settings.json")}
    p = subprocess.Popen([sys.executable, "-m", "api.server", "--port", str(innen), "--lan-host", "127.0.0.1",
                          "--lan-port", str(lan)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def status(port: int) -> int:
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}/jobs.html", timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        for _ in range(120):
            try:
                assert status(innen) == 200
                break
            except OSError:
                assert p.poll() is None
                time.sleep(0.5)
        # Der Name im Host-Kopf ist derselbe, nur der Port ein anderer.
        assert status(lan) == 401
    finally:
        p.terminate()
        p.wait(20)


class TestStartdateien:
    def test_ab_werk_haengt_nichts_im_netz(self):
        text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        ports = re.findall(r'^\s+- "([^"]*:\d+)"$', text, flags=re.M)
        assert len(ports) == 3 and all(p.startswith("127.0.0.1:") for p in ports)

    @pytest.mark.skipif(not shutil.which("bash"), reason="bash fehlt")
    def test_start_sh_oeffnet_nur_den_eingang_mit_passwort(self, tmp_path):
        (tmp_path / "s.txt").write_text("", encoding="utf-8")

        def emit(**env):
            return subprocess.run(["bash", "start.sh", "--emit-override", str(tmp_path / "s.txt"), "0", str(tmp_path)],
                                  capture_output=True, text=True, check=True, cwd=ROOT,
                                  env={**os.environ, "LAN_PORT": "", **env}).stdout
        assert "ports:" not in emit()
        an = emit(LAN_PORT="8044")
        assert '- "0.0.0.0:8044:8001"' in an and 'PHOTOVAULT_LAN_PORT: "8044"' in an and ":8000" not in an
