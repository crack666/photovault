"""Der Server: ein Eingang fuer diesen Rechner, auf Wunsch einer fuers Heimnetz.

    python -m api.server                                   nur dieser Rechner
    python -m api.server --lan-host 0.0.0.0 --lan-port N   dazu das Heimnetz

Ein Prozess mit zwei Ports statt zweier Server: Laeufe, Zwischenspeicher und die
Bremse gegen Passwort-Raten gibt es so nur einmal. Durch welchen Port ein Aufruf
kam, entscheidet ueber die Anmeldung (`api/heimnetz.py`).
"""
from __future__ import annotations

import argparse
import os
import socket
import sys

import uvicorn


def _listen(host: str, port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "posix":      # unter Windows hiesse es: Port mit einem anderen teilen
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
    except OSError:
        s.close()
        raise
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m api.server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--lan-host", default="0.0.0.0")
    ap.add_argument("--lan-port", type=int, default=0)
    args = ap.parse_args(argv)

    os.environ.pop("PHOTOVAULT_LAN_INNEN", None)
    os.environ.setdefault("PHOTOVAULT_PC_PORT", str(args.port))
    try:
        sockets = [_listen(args.host, args.port)]
    except OSError as e:
        print(f"Port {args.port} auf {args.host} geht nicht: {e}", file=sys.stderr)
        return 1
    if args.lan_port:
        try:
            sockets.append(_listen(args.lan_host, args.lan_port))
            os.environ["PHOTOVAULT_LAN_INNEN"] = str(args.lan_port)
        except OSError as e:        # am Rechner selbst soll es trotzdem laufen
            os.environ.pop("PHOTOVAULT_LAN_PORT", None)
            print(f"Heimnetz bleibt aus, Port {args.lan_port} geht nicht: {e}", file=sys.stderr)
    # Ohne proxy_headers: sonst duerfte ein Aufruf ueber einen Portproxy per
    # Kopfzeile behaupten, er kaeme von anderswo.
    server = uvicorn.Server(uvicorn.Config("api.main:app", proxy_headers=False))
    server.run(sockets=sockets)
    return 0 if server.started else 3


if __name__ == "__main__":
    sys.exit(main())
