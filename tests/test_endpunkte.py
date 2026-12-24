"""Jeder Weg, den die App ausliefert, steht mit Wirkung und Schutz in docs/endpunkte.md.

Ein neuer Weg ohne Zeile macht den Test rot, eine Zeile ohne Weg auch. Was ein Weg auslöst und was ihn
schützt, kann kein Test wissen; das ordnet ein, wer ihn baut. Der Test ruft keinen Weg auf.
"""
import re
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

# --- Projekt -----------------------------------------------------------------
LISTE = Path(__file__).resolve().parents[1] / "docs" / "endpunkte.md"


def apps() -> dict[str, FastAPI]:
    """Überschrift in der Liste -> App."""
    from api.main import app

    return {"API": app}


# -----------------------------------------------------------------------------

LESEND = "nur lesend"
SCHREIBEND = {"POST", "PUT", "PATCH", "DELETE", "WS"}
ZEILE = re.compile(r"\| (GET|POST|PUT|PATCH|DELETE|WS|MOUNT) \| `([^`]+)` \| ([^|]+) \| ([^|]+) \|$")


def wege(routen, vorsatz: str = "") -> set[tuple[str, str]]:
    """(Methode, Pfad), auch versteckte Wege, WebSockets und Mounts.

    FastAPI legt eingebundene Router seit 0.141 als eigenes Objekt ab, davor flach. Eine unbekannte
    Form ist ein Fehler, sonst fehlte der Weg still.
    """
    out: set[tuple[str, str]] = set()
    for r in routen:
        if hasattr(r, "original_router"):
            out |= wege(r.original_router.routes, vorsatz + r.include_context.prefix)
            continue
        pfad = getattr(r, "path", None)
        assert pfad is not None, f"unbekannte Form einer Route: {r!r}"
        methoden = getattr(r, "methods", None)
        if methoden:
            out |= {(m, vorsatz + pfad) for m in methoden if m != "HEAD" or "GET" not in methoden}
        else:
            out.add(("MOUNT" if type(r).__name__ == "Mount" else "WS", vorsatz + pfad))
    return out


def lies(text: str) -> dict[str, dict[tuple[str, str], tuple[str, str]]]:
    """Überschrift -> {(Methode, Pfad): (löst aus, Schutz)}."""
    liste: dict[str, dict[tuple[str, str], tuple[str, str]]] = {}
    teil = ""
    for z in text.splitlines():
        if z.startswith("## "):
            teil = z[3:].strip()
        elif m := ZEILE.match(z.strip()):
            weg = (m[1], m[2])
            assert weg not in liste.setdefault(teil, {}), f"doppelt: {weg}"
            liste[teil][weg] = (m[3].strip(), m[4].strip())
        else:
            assert not re.match(r"\| (GET|POST|PUT|PATCH|DELETE|WS|MOUNT) ", z), f"Zeile nicht lesbar: {z}"
    return liste


def abweichungen(app: FastAPI, zeilen) -> tuple[list, list]:
    da = wege(app.routes)
    return sorted(da - set(zeilen)), sorted(set(zeilen) - da)


def test_jeder_weg_steht_in_der_liste():
    liste = lies(LISTE.read_text(encoding="utf-8"))
    for name, app in apps().items():
        neu, weg = abweichungen(app, liste.get(name, {}))
        assert not neu, f"{name}: neue Wege ohne Zeile in docs/endpunkte.md: {neu}. Erst prüfen, was sie auslösen und was sie schützt."
        assert not weg, f"{name}: steht in docs/endpunkte.md, wird aber nicht mehr ausgeliefert: {weg}"


def test_schreibende_wege_nennen_ihre_wirkung():
    for name, zeilen in lies(LISTE.read_text(encoding="utf-8")).items():
        for (methode, pfad), (wirkung, schutz) in zeilen.items():
            assert len(schutz) > 2, f"{name} {methode} {pfad}: Schutz fehlt"
            if methode in SCHREIBEND:
                assert wirkung != LESEND and len(wirkung) > 10, f"{name} {methode} {pfad}: Was löst er aus?"


def test_ein_neuer_weg_wird_gemeldet():
    """Gegenprobe: jede Bauart, auch versteckt und in einem Router im Router."""
    app = FastAPI(openapi_url=None)
    innen, aussen = APIRouter(prefix="/innen"), APIRouter(prefix="/aussen")
    innen.add_api_route("/senden", lambda: None, methods=["POST"], include_in_schema=False)
    aussen.include_router(innen)
    app.include_router(aussen, prefix="/api")
    app.add_api_websocket_route("/strom", lambda ws: None)
    app.mount("/neu", FastAPI(openapi_url=None))
    assert abweichungen(app, {("GET", "/alt"): ("", "")}) == (
        [("MOUNT", "/neu"), ("POST", "/api/aussen/innen/senden"), ("WS", "/strom")], [("GET", "/alt")])


def _routen(routen, vorsatz: str = ""):
    for r in routen:
        if hasattr(r, "original_router"):
            yield from _routen(r.original_router.routes, vorsatz + r.include_context.prefix)
        elif getattr(r, "methods", None):
            for m in r.methods:
                yield (m, vorsatz + r.path), r


def test_das_wort_json_stimmt_mit_dem_code():
    """`JSON` heisst: Der Weg verlangt einen Rumpf. Ohne Rumpf kommt eine fremde Webseite mit einem Formular durch."""
    zeilen = lies(LISTE.read_text(encoding="utf-8"))["API"]
    for weg, r in _routen(apps()["API"].routes):
        if weg[0] == "POST":
            verlangt = bool(r.dependant.body_params) and all(b.field_info.is_required() for b in r.dependant.body_params)
            assert ("`JSON`" in zeilen[weg][1] and "kein `JSON`" not in zeilen[weg][1]) == verlangt, weg


def test_ein_rumpf_ohne_json_kommt_nicht_an():
    """Die Zusage hinter `JSON` haengt an der FastAPI-Fassung, nicht an unserem Code."""
    class Rumpf(BaseModel):
        x: int

    app = FastAPI()

    @app.post("/x")
    def x(r: Rumpf) -> dict:
        return {"x": r.x}

    c = TestClient(app)
    assert c.post("/x", json={"x": 1}).status_code == 200
    assert c.post("/x", content='{"x": 1}', headers={"content-type": "text/plain"}).status_code == 422
