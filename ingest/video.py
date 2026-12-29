"""ffmpeg als Grenze: Probe, Poster, spaeter Frames und Ton.

Die Originale bleiben unangetastet. Was hier entsteht, landet im lokalen
Cache (Vorschaubild) oder im Speicher -- nie neben der Datei auf dem NAS.
Ohne ffmpeg gibt es Metadaten aus Pfad und Dateizeit, aber kein Poster.
"""
from __future__ import annotations

import errno
import json
import logging
import os
import shutil
import subprocess
from io import BytesIO
from typing import Any

from ingest.netfs import is_transient

logger = logging.getLogger(__name__)

FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")


class VideoToolMissing(RuntimeError):
    """ffmpeg/ffprobe nicht im PATH."""


#: Netzfehler, die ffmpeg im Klartext nennt. `EIO` fehlt mit Absicht: das meldet
#: ffmpeg auch bei kaputten Dateien, und die wuerden dann ewig wiederholt.
_NET_ERRNOS = (errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ENETDOWN, errno.ENETUNREACH,
               errno.ENETRESET, errno.ECONNRESET, errno.ECONNABORTED, errno.ETIMEDOUT,
               errno.ESTALE)


def _io_error(file_path: str, stderr: str = "") -> OSError | None:
    """Liegt es an der Datei selbst (weg, Netz weg) statt an ihrem Inhalt?

    ffmpeg endet in beiden Faellen nur mit einem Exit-Code. Bis 27.12.2026 galt
    deshalb jeder Fehler als kaputtes Video: `retry_io` lief nie an, ein
    NAS-Aussetzer liess Videos ohne Bildvektor im Index, die `--resume` fuer
    erledigt hielt, und fehlende Videos meldete die Oberflaeche als unlesbar.
    """
    try:
        with open(file_path, "rb") as fh:
            fh.read(1)
    except OSError as e:
        return e
    # Die Freigabe kann schon wieder da sein, wenn wir nachsehen.
    for code in _NET_ERRNOS:
        if os.strerror(code) in stderr:
            return OSError(code, os.strerror(code), file_path)
    return None


def have_ffmpeg() -> bool:
    return bool(shutil.which(FFMPEG) and shutil.which(FFPROBE))


def probe(file_path: str) -> dict[str, Any]:
    """Dauer, Codec, Container-Zeit -- oder leeres Dict, wenn nichts geht.

    Ein Aussetzer der Freigabe wirft, sonst stuende das Video fuer immer ohne
    Dauer im Index.
    """
    if not shutil.which(FFPROBE):
        raise VideoToolMissing("ffprobe nicht gefunden")
    try:
        raw = subprocess.run(
            [
                FFPROBE, "-hide_banner", "-loglevel", "error",
                "-print_format", "json", "-show_format", "-show_streams",
                file_path,
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning("ffprobe failed for %s: %s", file_path, e)
        return {}
    if raw.returncode != 0:
        err = _io_error(file_path, raw.stderr or "")
        if err is not None and is_transient(err):
            raise err
        logger.warning("ffprobe exit %s for %s: %s", raw.returncode, file_path,
                       (raw.stderr or "")[:200])
        return {}
    try:
        data = json.loads(raw.stdout or "{}")
    except json.JSONDecodeError:
        return {}
    fmt = data.get("format") or {}
    duration = None
    try:
        duration = float(fmt.get("duration") or 0) or None
    except (TypeError, ValueError):
        duration = None
    codec = None
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video":
            codec = stream.get("codec_name")
            if duration is None:
                try:
                    duration = float(stream.get("duration") or 0) or None
                except (TypeError, ValueError):
                    pass
            break
    tags = fmt.get("tags") or {}
    created = tags.get("creation_time") or tags.get("com.apple.quicktime.creationdate")
    return {"duration": duration, "codec": codec, "created": created}


#: Drei Einzelbilder fuer Captions -- Anfang, Mitte, Ende.
FRAME_RATIOS = (0.1, 0.5, 0.9)


def poster_offset(duration: float | None, ratio: float = 0.1) -> float:
    """Nicht Frame 0: der ist oft schwarz oder ein Blitz."""
    if not duration or duration <= 0:
        return 0.0
    if duration < 3:
        return 0.0
    return max(0.0, min(duration * ratio, duration - 0.15))


def sample_offsets(duration: float | None) -> list[float]:
    """Wo die Caption-Frames sitzen.

    Kurze Clips sind ein Bild -- drei mal dasselbe Frame waere nur dreimal
    Ollama fuer denselben Satz. Ab drei Sekunden lohnen Anfang, Mitte, Ende.
    """
    if not duration or duration <= 0:
        return [0.0]
    if duration < 3:
        return [poster_offset(duration)]
    seen: set[float] = set()
    out: list[float] = []
    for ratio in FRAME_RATIOS:
        ss = round(poster_offset(duration, ratio), 3)
        if ss in seen:
            continue
        seen.add(ss)
        out.append(ss)
    return out or [0.0]


def frame_jpeg(file_path: str, ss: float = 0.0) -> bytes:
    """Ein Einzelbild als JPEG in den Speicher -- nie neben das Original."""
    if not shutil.which(FFMPEG):
        raise VideoToolMissing("ffmpeg nicht gefunden")
    try:
        raw = subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-ss", f"{ss:.3f}", "-i", file_path,
                "-frames:v", "1", "-f", "image2pipe", "-vcodec", "mjpeg",
                "-",
            ],
            capture_output=True, timeout=90, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"ffmpeg frame failed: {e}") from e
    if raw.returncode != 0 or not raw.stdout:
        err = (raw.stderr or b"").decode("utf-8", "replace")
        if (cause := _io_error(file_path, err)) is not None:
            raise cause
        raise RuntimeError(f"ffmpeg frame exit {raw.returncode}: {err[:200]}")
    return raw.stdout


def poster_jpeg(file_path: str, duration: float | None = None) -> bytes:
    if duration is None:
        duration = probe(file_path).get("duration")
    return frame_jpeg(file_path, poster_offset(duration))


def sample_jpegs(file_path: str, duration: float | None = None) -> list[bytes]:
    """Anfang/Mitte/Ende als JPEG-Bytes, ohne Datei auf dem NAS."""
    if duration is None:
        duration = probe(file_path).get("duration")
    return [frame_jpeg(file_path, ss) for ss in sample_offsets(duration)]


def poster_image(file_path: str, duration: float | None = None):
    from PIL import Image

    data = poster_jpeg(file_path, duration)
    return Image.open(BytesIO(data))


def frame_image(file_path: str, ss: float = 0.0):
    """Einzelbild als PIL -- fuer Gesichter auf dem Frame, das sie zeigt."""
    from PIL import Image

    return Image.open(BytesIO(frame_jpeg(file_path, ss)))


def sample_images(file_path: str, duration: float | None = None) -> list[tuple[float, Any]]:
    """Anfang/Mitte/Ende als (Zeitpunkt, PIL) -- Originale bleiben unangetastet."""
    if duration is None:
        duration = probe(file_path).get("duration")
    return [(ss, frame_image(file_path, ss)) for ss in sample_offsets(duration)]
