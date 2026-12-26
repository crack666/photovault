"""FastAPI Application."""
from __future__ import annotations

import ipaddress
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from api import heimnetz, qdrant_version
from api.routes import (
    albums,
    atlas,
    capabilities,
    events,
    faces,
    ingest,
    jobs,
    library,
    persons,
    photos,
    search,
    setup,
    sources,
    trash,
    upload,
)
from api.routes import heimnetz as heimnetz_route

logger = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("PhotoVault API starting...")
    if (satz := qdrant_version.hint()):
        logger.warning(satz)
    yield
    logger.info("PhotoVault API shutting down...")


app = FastAPI(title="PhotoVault API", version="0.1.0", description="Lokale Foto-Suche", lifespan=lifespan)
_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:8000", "http://localhost:8000")
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_ORIGINS),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
#: Endungen, die es nur im eigenen Netz gibt (dazu Tailscale).
_LOCAL_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa", ".home",
                   ".ts.net")


def host_allowed(header: str) -> bool:
    """Wurde PhotoVault unter einer Adresse des eigenen Netzes angesprochen?

    Am Rechner selbst gibt es keine Anmeldung. Eine fremde Webseite kann
    ihren eigenen Namen aber auf 127.0.0.1 zeigen lassen; fuer den Browser ist
    das dann dieselbe Seite, und sie liest Fotos und leert den Papierkorb.
    Verraten wird sie vom Namen im Host-Kopf. Erlaubt: IP-Adressen, Namen ohne
    Punkt, die ueblichen Heimnetz-Endungen und was `PHOTOVAULT_HOSTS` nennt.
    """
    host = heimnetz.hostname(header)
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if "." not in host or host.endswith(_LOCAL_SUFFIXES):
        return True
    extra = os.environ.get("PHOTOVAULT_HOSTS", "").lower().split(",")
    return host in {h.strip() for h in extra}


@app.middleware("http")
async def only_known_hosts(request: Request, call_next):
    host = request.headers.get("host", "")
    if not host_allowed(host):
        return JSONResponse({"detail": f"Unbekannte Adresse {host!r}. Eigene Domain? "
                                       "In PHOTOVAULT_HOSTS eintragen."}, status_code=403)
    if heimnetz.foreign_page(request.method, request.headers, _ORIGINS):
        return JSONResponse({"detail": "Aufruf von einer fremden Webseite abgelehnt."}, status_code=403)
    if not heimnetz.needs_login(request.scope, host):
        return await call_next(request)
    return await _heimnetz_door(request, call_next)


async def _heimnetz_door(request: Request, call_next) -> Response:
    """Aus dem Heimnetz: nur private Adressen, nur mit Anmeldung (api/heimnetz.py)."""
    if heimnetz.from_outside(request.scope, request.headers):
        return JSONResponse({"detail": "PhotoVault antwortet nur im eigenen Netz."}, status_code=403)
    # Der Pfad, nach dem auch die Routen gehen. `request.url` setzt Starlette aus dem
    # Host-Kopf zusammen; mit `Host: rechner/anmelden?` hiesse jeder Weg `/anmelden`.
    path = request.scope["path"]
    renew = False
    if path not in heimnetz.OFFEN:
        known, renew = heimnetz.session(request.cookies.get(heimnetz.COOKIE))
        if not known:
            if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                query = request.scope.get("query_string", b"").decode("latin-1")
                back = f"{path}?{query}" if query else path
                return RedirectResponse(f"/anmelden?weiter={quote(back, safe='')}", status_code=303)
            return JSONResponse({"detail": "Bitte anmelden."}, status_code=401)
    response = await call_next(request)
    if renew:
        heimnetz_route.put_cookie(response, request, request.cookies[heimnetz.COOKIE])
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


app.include_router(search.router, prefix="/api/search", tags=["search"])
app.include_router(sources.router, prefix="/api/sources", tags=["sources"])
app.include_router(persons.router, prefix="/api/persons", tags=["persons"])
app.include_router(faces.router, prefix="/api/faces", tags=["faces"])
app.include_router(photos.router, prefix="/api/photos", tags=["photos"])
app.include_router(jobs.router, prefix="/api/jobs", tags=["jobs"])
app.include_router(events.router, prefix="/api/events", tags=["events"])
app.include_router(albums.router, prefix="/api/albums", tags=["albums"])
app.include_router(library.router, prefix="/api/library", tags=["library"])
app.include_router(upload.router, prefix="/api/upload", tags=["upload"])
app.include_router(ingest.router, prefix="/api/ingest", tags=["ingest"])
app.include_router(capabilities.router, prefix="/api/capabilities", tags=["capabilities"])
app.include_router(trash.router, prefix="/api/trash", tags=["trash"])
app.include_router(atlas.router, prefix="/api/atlas", tags=["atlas"])
app.include_router(setup.router, prefix="/api/setup", tags=["setup"])
app.include_router(heimnetz_route.router, prefix="/api/heimnetz", tags=["heimnetz"])


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": "photovault"}


@app.get("/")
def ui_index():
    index = WEB_DIR / "index.html"
    if not index.is_file():
        return {"status": "ok", "ui": False}
    # Erstlauf: keine Quelle und nicht eingerichtet -> zum Wizard. Eine
    # Installation mit Quellen kommt hier nie vorbei, ob der Wizard je lief
    # oder nicht (api/routes/setup.py: needs_setup).
    if (WEB_DIR / "setup.html").is_file() and setup.needs_setup():
        return RedirectResponse("/setup", status_code=307)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


@app.get("/setup")
def ui_setup():
    page = WEB_DIR / "setup.html"
    if not page.is_file():
        return {"status": "ok", "ui": False}
    return FileResponse(page, headers={"Cache-Control": "no-cache"})


@app.get("/jobs.html")
def ui_jobs():
    page = WEB_DIR / "jobs.html"
    if not page.is_file():
        return {"status": "ok", "ui": False}
    return FileResponse(page, headers={"Cache-Control": "no-cache"})


@app.get("/heimnetz")
def ui_heimnetz():
    return FileResponse(WEB_DIR / "heimnetz.html", headers={"Cache-Control": "no-cache", "X-Frame-Options": "DENY"})


@app.get("/anmelden")
def ui_login() -> HTMLResponse:
    page = (WEB_DIR / "anmelden.html").read_text(encoding="utf-8")
    page = page.replace("{{bereit}}", "ja" if heimnetz.password_set() else "nein")
    page = page.replace("{{port}}", str(heimnetz.pc_port()))
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.get("/manifest.webmanifest")
def ui_manifest():
    return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


class FreshStatic(StaticFiles):
    """Statische Dateien, die nicht veralten koennen.

    Die UI besteht aus ES-Modulen, und ein `import "./core/dom.js"` traegt
    keinen `?v=`-Parameter -- der Browser liefert dann beliebig lange die alte
    Fassung aus, waehrend index.html schon die neue erwartet. Genau das ist
    passiert: eine geaenderte Ansicht kam nicht an, obwohl die Datei auf der
    Platte richtig war.

    `no-cache` heisst nicht "nicht speichern", sondern "vorher nachfragen".
    StaticFiles beantwortet die Nachfrage mit 304, solange sich nichts
    geaendert hat -- es kostet also einen lokalen Rundlauf, keine Uebertragung.

    **Deshalb gibt es keine `?v=`-Stempel mehr.** Es waren 80 in 16 Dateien,
    von Hand gepflegt -- und sie standen auf zwei verschiedenen Werten (74
    auf 66, 6 auf 72). Eine Schutzmassnahme, die niemand mehr nachzieht,
    schuetzt nicht, sie taeuscht: an einer nicht erhoehten Zahl sieht man
    nicht, ob sie stimmt oder vergessen wurde. Dazu kam, dass sie das
    Problem gar nicht deckten, um das es hier geht -- ein Modul-Import ohne
    Stempel laedt trotzdem die alte Fassung. Das loest nur dieser Header,
    und er loest es fuer alle Dateien gleich.

    Wer statische Dateien einmal hinter einen Cache stellt, der `no-cache`
    ignoriert, braucht wieder einen Stempel -- dann aber einen berechneten,
    keinen getippten.
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


if (WEB_DIR / "static").is_dir():
    app.mount("/static", FreshStatic(directory=str(WEB_DIR / "static")), name="static")

