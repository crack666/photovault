"""Passen Qdrant-Client und Qdrant-Server zusammen? (#117)

Qdrant sichert nur eine Nebenversion Abstand zu. Liegen beide weiter
auseinander, schreibt der Client eine englische Zeile ins Protokoll und macht
weiter; wer PhotoVault im Browser benutzt, erfaehrt davon nichts. Hier steht
dieselbe Regel mit der Abhilfe dazu: fuer den Hinweis in der Oberflaeche, das
Protokoll beim Start und `start-local.sh` (`python -m api.qdrant_version`).

Gesperrt wird nichts: gegen 1.18 liefen am 26.12.2026 alle Tests durch.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from importlib.metadata import version


def _minor(text: str) -> tuple[int, int] | None:
    m = re.match(r"v?(\d+)\.(\d+)", text or "")
    return (int(m[1]), int(m[2])) if m else None


def server_version() -> str:
    """Was der Server von sich sagt; leer, wenn er nicht antwortet."""
    url = os.environ.get("QDRANT_URL", "http://localhost:6333").rstrip("/")
    try:
        with urllib.request.urlopen(f"{url}/", timeout=3) as r:
            return str(json.loads(r.read()).get("version") or "")
    except Exception:
        return ""


def mismatch(server: str, client: str) -> str:
    """Satz mit Ursache und Abhilfe; leer, wenn es passt oder unklar ist."""
    s, c = _minor(server), _minor(client)
    if not s or not c or (s[0] == c[0] and abs(s[1] - c[1]) <= 1):
        return ""
    if s < c:
        return (f"Die Datenbank Qdrant ist zu alt: {server}, gebraucht wird mindestens "
                f"{c[0]}.{c[1] - 1}. PhotoVault mit start.bat bzw. start.sh neu starten; das "
                "sichert den Index und hebt die Datenbank an. Meldet es \"Sicherung "
                "fehlgeschlagen\", vorher Platz auf der Platte schaffen. Ein selbst betriebenes "
                "Qdrant nach einer Sicherung Nebenversion für Nebenversion anheben.")
    return (f"Die Datenbank Qdrant ist neuer, als diese Fassung von PhotoVault kennt: {server}, "
            f"vorgesehen ist höchstens {c[0]}.{c[1] + 1}. PhotoVault aktualisieren, die "
            "Datenbank nicht zurücksetzen.")


def hint() -> str:
    return mismatch(server_version(), version("qdrant-client"))


if __name__ == "__main__":
    print(hint())
