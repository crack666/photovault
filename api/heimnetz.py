"""Wer PhotoVault aus dem Heimnetz erreicht, meldet sich mit einem Passwort an.

Ab Werk hoert PhotoVault nur auf diesem Rechner und fragt nach nichts. Schaltet
jemand das Heimnetz ein (`start.bat lan`, `start.sh lan`), kommt ein *zweiter*
Eingang dazu (`api/server.py`), und nur dort gilt die Anmeldung. Zwei Eingaenge
statt einer Pruefung der Absenderadresse, weil Docker Desktop und der
Windows-Portproxy die Adresse des Handys durch ihre eigene ersetzen: von innen
sieht der Aufruf vom Sofa genauso aus wie der vom Schreibtisch.

Was hier steht, braucht keinen fremden Dienst: Passwort als scrypt-Hash und je
Geraet ein zufaelliger Schluessel (auch nur als Hash) in `data/heimnetz.json`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ingest import settings

logger = logging.getLogger(__name__)

COOKIE = "photovault_geraet"
MIN_LAENGE = 8
MAX_LAENGE = 200
#: So lange bleibt ein Geraet angemeldet, wenn es niemand mehr benutzt.
GILT = 180 * 86400
MAX_GERAETE = 50

#: Ohne Anmeldung erreichbar: die Anmeldung selbst und was der Startbildschirm braucht.
#: Einzelne Pfade, kein Ordner: `/static/icons/../atlas/atlas.json` faengt auch so an,
#: und in dieser Datei stehen Namen.
OFFEN = {"/anmelden", "/api/heimnetz/anmelden", "/api/health", "/manifest.webmanifest",
         "/static/icons/180.png", "/static/icons/192.png", "/static/icons/512.png"}

_CGNAT = ipaddress.ip_network("100.64.0.0/10")     # Tailscale


# --------------------------------------------------------------------------
# Woher kommt der Aufruf?
# --------------------------------------------------------------------------

def hostname(header: str) -> str:
    """Der Name aus dem Host-Kopf, ohne Port und ohne Klammern."""
    host = header.strip().lower()
    host = host[1:].split("]")[0] if host.startswith("[") else host.rsplit(":", 1)[0]
    return host.rstrip(".")


def _ip(text: str):
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def private_ip(text: str) -> bool:
    ip = _ip(text)
    if ip is None:
        return False
    return ip.is_loopback or ip.is_link_local or (ip.is_private and not ip.is_unspecified) \
        or (ip.version == 4 and ip in _CGNAT)


def in_container() -> bool:
    return bool(os.environ.get("PHOTOVAULT_TWO_PHASE")) or Path("/.dockerenv").exists()


def _own_hosts() -> set[str]:
    return {h.strip() for h in os.environ.get("PHOTOVAULT_HOSTS", "").lower().split(",") if h.strip()}


def _is_loopback_name(name: str) -> bool:
    ip = _ip(name)
    return ip.is_loopback if ip is not None else name == "localhost" or name.endswith(".localhost")


def _local_door(scope) -> bool:
    """Kam der Aufruf durch den Eingang, der nur auf diesem Rechner offen ist?"""
    server = scope.get("server") or ("", None)
    lan = os.environ.get("PHOTOVAULT_LAN_INNEN", "")
    if lan and str(server[1]) == lan:
        return False
    peer = _ip((scope.get("client") or ("",))[0])
    # Im Container ist der Absender immer das Docker-Netz. Dort entscheidet die
    # Veroeffentlichung des Ports (docker-compose.yml: nur 127.0.0.1).
    return peer is None or peer.is_loopback or in_container()


def at_pc(scope, host: str) -> bool:
    """Sitzt jemand am Rechner selbst? Nur dann darf er das Passwort setzen."""
    return _local_door(scope) and _is_loopback_name(hostname(host))


def needs_login(scope, host: str) -> bool:
    """Ohne Anmeldung geht es nur am Rechner selbst und hinter einem Vorbau, der
    eine eigene Zugangskontrolle hat: Tailscale oder eine Domain aus
    `PHOTOVAULT_HOSTS`. Alles andere am inneren Eingang heisst, dass er doch im
    Netz haengt -- ein aelteres docker-compose.yml oder `API_HOST=0.0.0.0`.
    """
    if not _local_door(scope):
        return True
    name = hostname(host)
    return not (_is_loopback_name(name) or name.endswith(".ts.net") or name in _own_hosts())


def from_outside(scope, headers) -> bool:
    """Kommt der Aufruf erkennbar nicht aus einem privaten Netz?"""
    name = hostname(headers.get("host", ""))
    if _ip(name) is not None and not private_ip(name):
        return True         # unter der oeffentlichen Adresse des Routers aufgerufen
    peer = (scope.get("client") or ("",))[0]
    if _ip(peer) is not None and not private_ip(peer):
        return True
    forwarded = [*headers.get("x-forwarded-for", "").split(","), headers.get("x-real-ip", ""),
                 headers.get("cf-connecting-ip", "")]
    return any(_ip(v.strip()) is not None and not private_ip(v.strip()) for v in forwarded)


def foreign_page(method: str, headers, allowed: tuple[str, ...] = ()) -> bool:
    """Loest gerade eine fremde Webseite im Browser des Nutzers etwas aus?

    Browser nennen bei jedem schreibenden Aufruf die Seite, von der er kommt.
    Programme ohne Browser schicken nichts davon und sind nicht gemeint.
    """
    if method in ("GET", "HEAD", "OPTIONS"):
        return False
    origin = headers.get("origin")
    if origin is None:
        return headers.get("sec-fetch-site", "") == "cross-site"
    if origin in allowed:
        return False
    try:
        netloc = urlsplit(origin).netloc.lower()
    except ValueError:
        return True
    plain = re.compile(r":(80|443)$")
    return not netloc or plain.sub("", netloc) != plain.sub("", headers.get("host", "").strip().lower())


# --------------------------------------------------------------------------
# Passwort und Geraete
# --------------------------------------------------------------------------

_lock = threading.RLock()
_cache: tuple[Any, dict] = (None, {})


def store_path() -> Path:
    return settings.settings_path().with_name("heimnetz.json")


def _load() -> dict:
    """Der Stand auf der Platte. Unlesbar zaehlt wie kein Passwort: dann bleibt
    das Heimnetz zu, statt offen zu stehen."""
    global _cache
    path = store_path()
    try:
        st = path.stat()
        stamp = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _lock:
        if _cache[0] == stamp:
            return _cache[1]
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            data = raw if isinstance(raw, dict) and isinstance(raw.get("geraete", {}), dict) else {}
        except (OSError, ValueError) as e:
            logger.warning("%s nicht lesbar (%s), das Heimnetz bleibt zu", path, type(e).__name__)
            data = {}
        _cache = (stamp, data)
        return data


def _save(data: dict) -> None:
    global _cache
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    _cache = (None, {})


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1,
                          maxmem=64 * 1024 * 1024, dklen=32)


def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_set() -> bool:
    return bool(_load().get("passwort"))


def set_password(password: str) -> None:
    """Setzen oder aendern. Alle Geraete muessen sich danach neu anmelden."""
    if len(password.strip()) < MIN_LAENGE:
        raise ValueError(f"Das Passwort braucht mindestens {MIN_LAENGE} Zeichen.")
    if len(password) > MAX_LAENGE:
        raise ValueError(f"Das Passwort darf höchstens {MAX_LAENGE} Zeichen haben.")
    salt = secrets.token_bytes(16)
    digest = _hash(password, salt)
    with _lock:
        _save({"passwort": {"salz": base64.b64encode(salt).decode(),
                            "hash": base64.b64encode(digest).decode()}, "geraete": {}})


def remove_password() -> None:
    """Ohne Passwort laesst der Heimnetz-Eingang niemanden mehr herein."""
    with _lock:
        _save({"geraete": {}})


def _check(password: str) -> bool:
    entry = _load().get("passwort")
    if not isinstance(entry, dict) or len(password) > MAX_LAENGE:
        return False
    try:
        salt, want = base64.b64decode(entry["salz"]), base64.b64decode(entry["hash"])
    except (KeyError, ValueError, TypeError):
        return False
    return hmac.compare_digest(_hash(password, salt), want)


class Bremse:
    """Fuenf Fehlversuche sind frei, danach verdoppelt sich die Wartezeit.

    Je Absender und zusaetzlich ueber alle zusammen: hinter Docker Desktop haben
    alle Geraete dieselbe Adresse, in einem Netz ohne diese Maske koennte einer
    seine Adresse wechseln. Angemeldete Geraete sind davon nicht betroffen.
    """
    FREI = 5
    FREI_ALLE = 20
    ERSTE = 30
    MAX = 900
    VERGISST = 3600

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._stand: dict[str, tuple[int, float]] = {}     # Absender -> (Fehlversuche, letzter)

    def wartet(self, peer: str) -> int:
        return max(self._rest(peer, self.FREI), self._rest("*", self.FREI_ALLE))

    def _rest(self, key: str, frei: int) -> int:
        n, last = self._stand.get(key, (0, 0.0))
        if n < frei:
            return 0
        pause = min(self.MAX, self.ERSTE * 2 ** min(n - frei, 10))
        return max(0, int(last + pause - self._clock() + 0.999))

    def zaehlt(self, peer: str) -> None:
        now = self._clock()
        self._stand = {k: v for k, v in self._stand.items() if now - v[1] < self.VERGISST}
        for key in (peer, "*"):
            self._stand[key] = (self._stand.get(key, (0, 0.0))[0] + 1, now)

    def gelungen(self, peer: str) -> None:
        self._stand.pop(peer, None)
        self._stand.pop("*", None)


bremse = Bremse()
_login_lock = threading.Lock()


class ZuOft(Exception):  # noqa: N818 -- ein Wartegrund, kein Fehler
    def __init__(self, seconds: int):
        super().__init__(f"Zu viele Versuche. Bitte {seconds} Sekunden warten.")
        self.seconds = seconds


def login(password: str, peer: str, agent: str = "") -> str | None:
    """Den Schluessel fuer dieses Geraet, oder None bei falschem Passwort.

    Einer nach dem anderen: sonst kaemen hundert gleichzeitige Versuche alle
    noch vor der Bremse durch, und jeder kostet 32 MB.
    """
    with _login_lock:
        wait = bremse.wartet(peer)
        if wait:
            raise ZuOft(wait)
        bremse.zaehlt(peer)
        if not _check(password):
            return None
        bremse.gelungen(peer)
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with _lock:
        data = json.loads(json.dumps(_load()))
        devices = {k: v for k, v in data.get("geraete", {}).items() if now - v.get("zuletzt", 0) < GILT}
        devices[_token_key(token)] = {"name": device_name(agent), "seit": now, "zuletzt": now}
        newest = sorted(devices.items(), key=lambda kv: kv[1].get("zuletzt", 0))[-MAX_GERAETE:]
        data["geraete"] = dict(newest)
        _save(data)
    return token


def session(token: str | None) -> tuple[bool, bool]:
    """(angemeldet, Cookie erneuern). Benutzt verlaengert, einmal am Tag."""
    if not token:
        return False, False
    data = _load()
    entry = data.get("geraete", {}).get(_token_key(token))
    now = int(time.time())
    if not data.get("passwort") or not entry or now - entry.get("zuletzt", 0) >= GILT:
        return False, False
    if now - entry["zuletzt"] < 86400:
        return True, False
    with _lock:
        data = json.loads(json.dumps(_load()))
        entry = data.get("geraete", {}).get(_token_key(token))
        if not entry:
            return False, False
        entry["zuletzt"] = now
        try:
            _save(data)
        except OSError as e:        # Platte voll: angemeldet bleibt angemeldet
            logger.warning("Anmeldung nicht verlaengert: %s", e)
    return True, True


def logout(token: str | None) -> None:
    with _lock:
        data = json.loads(json.dumps(_load()))
        if token and data.get("geraete", {}).pop(_token_key(token), None):
            _save(data)


def logout_all() -> int:
    with _lock:
        data = json.loads(json.dumps(_load()))
        n = len(data.get("geraete", {}))
        if n:
            data["geraete"] = {}
            _save(data)
    return n


def devices() -> list[dict]:
    now = time.time()
    rows = [v for v in _load().get("geraete", {}).values() if now - v.get("zuletzt", 0) < GILT]
    return sorted(rows, key=lambda v: -v.get("zuletzt", 0))


def device_name(agent: str) -> str:
    for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android-Gerät"),
                       ("Windows", "Windows-Rechner"), ("Macintosh", "Mac oder iPad"), ("Linux", "Linux-Rechner")):
        if mark in agent:
            return name
    return "Unbekanntes Gerät"


# --------------------------------------------------------------------------
# Adresse fuer das Handy
# --------------------------------------------------------------------------

def pc_port() -> int:
    """Unter welchem Port PhotoVault am Rechner selbst laeuft (nur zum Anzeigen)."""
    raw = os.environ.get("PHOTOVAULT_PC_PORT", "").strip()
    return int(raw) if raw.isdigit() else 8000


def public_port() -> int | None:
    """Der Port, den das Handy anspricht; None heisst: Heimnetz ist aus."""
    raw = os.environ.get("PHOTOVAULT_LAN_PORT", "").strip()
    return int(raw) if raw.isdigit() and 0 < int(raw) < 65536 else None


def addresses() -> list[str]:
    """Unter welchen Adressen dieser Rechner im Heimnetz steht.

    Aus dem Container und aus WSL ist das nicht zu sehen. Das Startskript misst
    es auf dem Rechner selbst und legt es neben die Einstellungen.
    """
    port = public_port()
    if port is None:
        return []
    try:
        lines = settings.settings_path().with_name("heimnetz-adressen.txt").read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return []
    ips = [t for t in (z.strip() for z in lines.splitlines()) if private_ip(t) and not _is_loopback_name(t)]
    return [f"http://{ip}:{port}/" for ip in dict.fromkeys(ips) if ":" not in ip]
