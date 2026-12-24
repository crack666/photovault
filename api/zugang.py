"""Heimnetz-Passwort im Terminal setzen, fuer Rechner ohne Bildschirm.

    docker compose exec api python -m api.zugang

Die Eingabe ist nicht zu sehen und steht weder in der Befehlszeile noch im Protokoll.
"""
from __future__ import annotations

import getpass
import sys

from api import heimnetz


def main() -> int:
    if not sys.stdin.isatty():
        print("Bitte direkt in einem Terminal aufrufen.", file=sys.stderr)
        return 2
    first = getpass.getpass("Neues Passwort fuer das Heimnetz: ")
    if first != getpass.getpass("Noch einmal: "):
        print("Die beiden Eingaben sind verschieden, nichts geaendert.", file=sys.stderr)
        return 1
    try:
        heimnetz.set_password(first)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print("Gespeichert. Alle Geraete melden sich jetzt mit diesem Passwort an.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
