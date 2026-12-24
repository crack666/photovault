"""Heimnetz-Zugang: anmelden, Passwort setzen, Geraete abmelden.

Passwort und Geraeteliste gibt es nur am Rechner selbst (`heimnetz.at_pc`).
Ein angemeldetes Handy kann sich abmelden, mehr nicht.
"""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from api import heimnetz, qr

router = APIRouter()


def _nur_am_pc(request: Request) -> None:
    if not heimnetz.at_pc(request.scope, request.headers.get("host", "")):
        raise HTTPException(403, "Das geht nur an dem Rechner, auf dem PhotoVault läuft.")


class PasswortRequest(BaseModel):
    passwort: str


def put_cookie(response, request: Request, token: str) -> None:
    response.set_cookie(heimnetz.COOKIE, token, max_age=heimnetz.GILT, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https", path="/")


@router.get("")
def state(request: Request) -> dict:
    if not heimnetz.at_pc(request.scope, request.headers.get("host", "")):
        return {"am_pc": False}
    return {
        "am_pc": True,
        "an": heimnetz.public_port() is not None,
        "passwort_gesetzt": heimnetz.password_set(),
        "adressen": [{"url": u, "qr": qr.svg(u)} for u in heimnetz.addresses()],
        "port": heimnetz.public_port(),
        "geraete": heimnetz.devices(),
        # Neues Image, aber noch das alte docker-compose.yml: dann haengt der
        # Port auf allen Schnittstellen, und die Startskripte kennen `lan` nicht.
        "startdateien_alt": heimnetz.in_container() and not os.environ.get("PHOTOVAULT_STARTDATEIEN"),
        "docker": heimnetz.in_container(),
        "min_laenge": heimnetz.MIN_LAENGE,
    }


@router.post("/passwort")
def set_password(req: PasswortRequest, request: Request) -> dict:
    _nur_am_pc(request)
    try:
        heimnetz.set_password(req.passwort)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@router.delete("/passwort")
def remove_password(request: Request) -> dict:
    _nur_am_pc(request)
    heimnetz.remove_password()
    return {"ok": True}


@router.post("/anmelden")
def login(req: PasswortRequest, request: Request) -> JSONResponse:
    if not heimnetz.password_set():
        raise HTTPException(403, "Am Rechner ist noch kein Passwort gewählt.")
    peer = request.client.host if request.client else ""
    try:
        token = heimnetz.login(req.passwort, peer, request.headers.get("user-agent", ""))
    except heimnetz.ZuOft as e:
        raise HTTPException(429, str(e), headers={"Retry-After": str(e.seconds)}) from e
    if token is None:
        raise HTTPException(401, "Das Passwort stimmt nicht.")
    response = JSONResponse({"ok": True})
    put_cookie(response, request, token)
    return response


@router.post("/abmelden")
def logout(request: Request) -> JSONResponse:
    heimnetz.logout(request.cookies.get(heimnetz.COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(heimnetz.COOKIE, path="/")
    return response


@router.post("/alle-abmelden")
def logout_all(request: Request) -> dict:
    _nur_am_pc(request)
    return {"ok": True, "abgemeldet": heimnetz.logout_all()}
