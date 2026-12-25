"""Die Modelle fuers Einlesen holen und dabei sagen, wie weit es ist (#107).

insightface und open_clip laden beim ersten Gebrauch selbst, melden den Stand
aber nur ins Terminal. Im Assistenten stand dann minutenlang "loading models",
und ein Abbruch stand nur im Protokoll. Hier werden dieselben Dateien vorher an
dieselbe Stelle gelegt; die Bibliotheken finden sie dann vor.
"""
from __future__ import annotations

import errno
import logging
import os
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

#: Was `FaceEmbedder` aus dem Paket wirklich benutzt (Erkennung, Einbettung).
FACE_FILES = ("det_10g.onnx", "w600k_r50.onnx")

#: Kommt so lange nichts mehr an, gilt die Verbindung als weg. Unter den 120 s,
#: nach denen `list_jobs` einen stillen Lauf fuer tot haelt.
TIMEOUT = 60

RETRY = "„Jetzt einlesen“ versucht es erneut."


class ModelsMissing(RuntimeError):
    """Ein Modell fehlt und war nicht zu holen; der Text ist fuer den Menschen."""


@dataclass
class Part:
    name: str
    size: Callable[[], int]
    #: Laedt und ruft fuer jedes Stueck die Rueckmeldung mit dessen Bytes auf.
    fetch: Callable[[Callable[[int], None]], None]


def face_part(model_dir: str, url: str | None = None) -> Part | None:
    """Die Gesichtsmodelle, oder None, wenn sie daliegen."""
    target = Path(model_dir).expanduser() / "models" / "buffalo_l"
    if all((target / f).is_file() for f in FACE_FILES):
        return None
    if url is None:
        from insightface.utils.storage import BASE_REPO_URL

        url = f"{BASE_REPO_URL}/buffalo_l.zip"

    import requests

    def size() -> int:
        r = requests.head(url, allow_redirects=True, timeout=TIMEOUT)
        r.raise_for_status()
        return int(r.headers.get("content-length") or 0)

    def fetch(on_bytes: Callable[[int], None]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".laden-") as tmp:
            archive = Path(tmp) / "modell.zip"
            with requests.get(url, stream=True, timeout=TIMEOUT) as r, archive.open("wb") as out:
                r.raise_for_status()
                for chunk in r.iter_content(1 << 20):
                    out.write(chunk)
                    on_bytes(len(chunk))
            # Erst auspacken, dann hinlegen: liegt der Ordner einmal da, haelt
            # insightface ihn fuer vollstaendig, auch wenn er halb leer ist.
            target.mkdir(exist_ok=True)
            with zipfile.ZipFile(archive) as z:
                for member in z.namelist():
                    name = os.path.basename(member)
                    if name.endswith(".onnx"):
                        os.replace(z.extract(member, tmp), target / name)

    return Part("Gesichter", size, fetch)


def scene_part(model_dir: str, spec) -> Part | None:
    """Das Bildmodell fuer Szenen und Bildsuche, oder None, wenn es daliegt."""
    from huggingface_hub import (
        get_hf_file_metadata,
        hf_hub_download,
        hf_hub_url,
        try_to_load_from_cache,
    )
    from open_clip.constants import HF_SAFE_WEIGHTS_NAME as FILE
    from open_clip.pretrained import get_pretrained_cfg
    from tqdm import tqdm

    repo = (get_pretrained_cfg(spec.name, spec.pretrained).get("hf_hub") or "").strip("/")
    if not repo or isinstance(try_to_load_from_cache(repo, FILE, cache_dir=model_dir), str):
        return None

    def size() -> int:
        return int(get_hf_file_metadata(hf_hub_url(repo, FILE)).size or 0)

    def fetch(on_bytes: Callable[[int], None]) -> None:
        class Counter(tqdm):
            """Zeichnet nichts, zaehlt nur. Ein fortgesetzter Download faengt bei `initial` an.

            Ueber Xet meldet huggingface_hub dieselben Bytes zweimal, empfangen und
            geschrieben. Es gilt, was weiter ist; ohne `update_transfer` legte es
            dafuer einen zweiten Zaehler an, und die Summe waere das Doppelte.
            """

            def __init__(self, *args, **kw):
                kw["disable"] = True
                super().__init__(*args, **kw)
                self.written, self.received, self.told = int(kw.get("initial") or 0), 0, 0
                self._tell()

            def _tell(self):
                now = max(self.written, self.received)
                on_bytes(now - self.told)
                self.told = now

            def update(self, n=1):
                self.written += int(n or 0)
                self._tell()

            def update_transfer(self, n):
                self.received += int(n or 0)
                self._tell()

            def set_transfer_postfix_str(self, *_args, **_kw):
                pass

        hf_hub_download(repo, FILE, cache_dir=model_dir, tqdm_class=Counter)

    return Part("Szenen", size, fetch)


def gb(n: float) -> str:
    return f"{n / 1e9:.1f}".replace(".", ",")


def fetch_missing(parts: list[Part | None], job) -> None:
    """Fehlende Modelle laden; `job` zeigt geladene und gesamte Groesse.

    Scheitert es, endet der Lauf mit einem Satz, den der Assistent zeigt.
    """
    missing = [p for p in parts if p]
    if not missing:
        return
    done = total = 0

    def show(force: bool = False) -> None:
        # Ohne Groessenangabe des Servers bleibt nur das Geladene.
        of = f" von {gb(total)}" if total else ""
        job.update(force=force, phase=f"Modelle laden: {gb(min(done, total or done))}{of} GB",
                   download={"done": done, "total": total})

    def on_bytes(n: int) -> None:
        nonlocal done
        done += n
        show()

    try:
        sizes = [p.size() for p in missing]
        total = sum(sizes) if all(sizes) else 0
        show(force=True)
        for part in missing:
            logger.info("Modell laden: %s", part.name)
            part.fetch(on_bytes)
    except Exception as e:
        logger.exception("Modelle nicht geladen")
        names = " und ".join(p.name for p in missing)
        if getattr(e, "errno", None) == errno.ENOSPC:
            why = "Auf dem Laufwerk ist dafür zu wenig Platz."
        else:
            why = "Der Download ist gescheitert, meistens fehlt dann das Internet."
        size = f" ({gb(total)} GB)" if total else ""
        message = f"Es fehlen die Modelle für {names}{size}. {why} {RETRY}"
        job.finish("error", phase=message, download={})
        raise ModelsMissing(message) from e
    job.update(force=True, download={})
