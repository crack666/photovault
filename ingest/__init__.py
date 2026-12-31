"""PhotoVault Ingest Pipeline."""
from __future__ import annotations


def _enable_heic() -> bool:
    """Pillow das Format der iPhones beibringen; False, wenn das Paket fehlt.

    Hier und nicht an den Stellen, die Bilder oeffnen: davon gibt es ein
    Dutzend (Einlesen, Vorschaubild, Zuschnitt, Beschreibung, Werkzeuge), und
    jede, die es vergisst, haelt die Datei fuer kaputt. Bis 31.12.2026 vergassen
    es alle: Der Scanner zaehlte HEIC mit, im Index standen die Fotos ohne
    Vorschaubild und ohne Gesichter.
    """
    try:
        from pi_heif import register_heif_opener
    except ImportError:     # aeltere eigene venv: alles andere laeuft weiter
        return False
    register_heif_opener(thumbnails=False)
    return True


#: Ob HEIC lesbar ist (`pipeline._unread_heic` holt frueher Unlesbares nach).
HEIC = _enable_heic()
