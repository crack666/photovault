"""Laufende und vergangene Jobs — ansehen, aufräumen, anstoßen.

Die langen Läufe (Vision-Captions, Text-Vektoren, Karte) dauern Stunden und
liefen bisher nur im Terminal. Wer sie von der Fortschrittsseite aus starten
kann, braucht dafür keine Shell auf dem Rechner mit den Fotos.

**Was gestartet werden darf, steht in `RUNNABLE` und nirgends sonst.** Die
Oberfläche hat keine Anmeldung und ist über Tailscale auch von außerhalb
erreichbar; diese Liste ist die einzige Schranke. Aufgerufen wird ohne Shell
(`Popen` mit Argumentliste), und jedes Argument entsteht hier aus einem
getippten Feld — nie aus einer Zeichenkette des Aufrufers.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.capabilities import UNCHECKED, llm_models, missing
from api.qdrant_util import client
from ingest.jobs import (
    COLLECTION,
    JobTracker,
    cmdline_is_job,
    list_jobs,
    mark_job_status,
    pid_alive,
    proc_cmdline,
    terminate_group,
)

logger = logging.getLogger(__name__)
router = APIRouter()

ROOT = Path(__file__).resolve().parent.parent.parent
LOG_DIR = Path(os.environ.get("PHOTOVAULT_JOB_LOGS", ROOT / "logs"))


class Runnable(BaseModel):
    """Ein Lauf, der von der Oberfläche aus gestartet werden darf."""

    module: str
    label: str
    note: str
    #: Kind-Kennung, unter der der Lauf in der Liste erscheint. Läuft schon
    #: einer davon, wird kein zweiter gestartet.
    kind: str
    #: Braucht Ollama und damit die Grafikkarte.
    gpu: bool = False
    #: Feste Schalter, die dieser Lauf immer braucht. `tools/thumbs.py`
    #: berichtet ohne `--warm` nur und erzeugt nichts -- ein Knopf "Anlegen",
    #: der nichts anlegt, ist schlimmer als kein Knopf.
    argv: tuple[str, ...] = ()
    #: Welche Schalter das Werkzeug wirklich kennt. `atlas_build` hat keinen
    #: Trockenlauf -- ihm einen mitzugeben ließe den Start unerklärlich
    #: scheitern, mit dem Fehler im Protokoll statt in der Antwort.
    flags: tuple[str, ...] = ()
    #: Python-Pakete, die vorhanden sein müssen. `umap-learn` ist ein
    #: Zusatzpaket; ohne es startet der Lauf, läuft fünf Sekunden und stirbt
    #: mit einer klaren Meldung — im Protokoll, das niemand ansieht.
    needs_modules: tuple[str, ...] = ()
    #: Modellrollen (`caption`, `embed`), die ein gezogenes Modell brauchen.
    #: Welcher Name dahinter steht, entscheidet sich zur Laufzeit -- der
    #: Setup-Wizard kann ihn aendern, ohne dass die API neu startet. Ohne
    #: Grafikkarte hat mancher gar kein Ollama, und dann ist „gestartet"
    #: eine Lüge.
    needs_kinds: tuple[str, ...] = ()
    #: Was zu tun ist, wenn etwas fehlt.
    hint: str = ""
    #: Der Lauf liest `sources.txt` (PHOTOVAULT_SOURCES). Ohne aktive Quelle
    #: waere „gestartet" wieder eine Behauptung ohne Deckung.
    needs_sources: bool = False
    #: Platz in der empfohlenen Reihenfolge nach neuen Fotos. Sechs Knoepfe
    #: nebeneinander sagen nicht, welcher zuerst dran ist; die Abhaengigkeit
    #: stand bisher nur zwischen den Zeilen der Notizen.
    step: int = 0
    #: Wann dieser Schritt faellig ist — eine Zeile, in der Sprache dessen,
    #: der davorsitzt, nicht in der des Programms.
    when: str = ""
    #: Was der Schritt dem Archiv bringt. Ohne das bleibt die Reihenfolge eine
    #: Anweisung statt einer Begruendung.
    gives: str = ""
    #: Woran dieser Schritt wirklich haengt. Eine Nummernfolge allein liest
    #: sich als Kette, in der jedes Glied auf das vorige wartet -- genau so
    #: wurde sie auch verstanden ("man haette erst 1, 2, 3 laufen lassen
    #: sollen und dann die Namen vergeben"). Schritt 3 ist aber keine
    #: Voraussetzung fuer Schritt 4: die Gesichtsausschnitte zum Benennen
    #: erzeugt `/api/faces/{id}/crop` selbst.
    needs: str = ""


def sources_path() -> Path:
    """Dieselbe Datei, die die Haken unter den Knoepfen bearbeiten."""
    raw = os.environ.get("PHOTOVAULT_SOURCES", "sources.txt")
    p = Path(raw)
    return p if p.is_absolute() else ROOT / p


def sources_ready() -> str:
    """Warum Einlesen jetzt nicht geht — oder leer, wenn es geht."""
    path = sources_path()
    if not path.is_file():
        return (f"Keine sources.txt ({path}). Unten einen Ordner als Quelle "
                "hinzufügen.")
    try:
        from ingest import sources as src

        book = src.read(str(path))
    except Exception as e:
        return f"sources.txt nicht lesbar: {e}"
    if not any(e.enabled and not e.exclude for e in book.entries):
        return "Keine aktive Quelle. Unten mindestens einen Ordner anhaken."
    return ""


RUNNABLE: dict[str, Runnable] = {
    "ingest": Runnable(
        module="ingest.pipeline", kind="ingest", gpu=True,
        argv=("--skip-caption",),
        flags=("dry_run", "limit"),
        needs_sources=True,
        hint="Unten die Ordner als Quelle anhaken.",
        label="Neue Dateien einlesen",
        step=1,
        needs="Voraussetzung für alles Weitere.",
        when="Immer zuerst, sobald Dateien dazugekommen sind.",
        gives="Datum, Herkunft, Gesichter und Szene je Foto.",
        note="Ordner unten, nur was noch nicht im Index liegt. Fotos: Gesichter "
             "und CLIP. Videos: nur Poster. Beschreibungen und Video-Gesichter "
             "sind die Läufe daneben — dazwischen Namen unter Wer ist das?",
    ),
    "faces": Runnable(
        module="ingest.face_pass", kind="faces", gpu=True,
        argv=("--kind", "video"),
        flags=("dry_run", "limit"),
        hint="insightface auf der Grafikkarte. Nicht zusammen mit Captions oder Embeddings.",
        label="Gesichter in Videos finden",
        step=2,
        needs="Braucht Schritt 1.",
        when="Nach dem Einlesen, wenn Videos dabei waren.",
        gives="Personen, die nur im Film vorkommen, nicht im Standbild.",
        note="Nach dem Einlesen. ffmpeg holt Frames parallel in den Speicher, "
             "insightface läuft auf einem Thread — Namen vergibt niemand still.",
    ),
    "caption": Runnable(
        module="ingest.caption_pass", kind="caption", gpu=True,
        flags=("dry_run", "limit"),
        needs_kinds=("caption",),
        label="Bildbeschreibungen erzeugen",
        step=5,
        needs="Braucht Schritt 4. Ohne Namen werden die Sätze deutlich blasser.",
        when="Erst wenn die Namen sitzen — sie gehen als Kontext mit hinein.",
        gives="Ein deutscher Satz je Foto, im Index und in der Datei.",
        note="Erst wenn die Namen sitzen. Vision-Modell über Medien ohne "
             "Beschreibung. Stunden, nicht Minuten.",
    ),
    "reembed": Runnable(
        module="tools.reembed_all", kind="reembed", gpu=True,
        flags=("dry_run", "limit"),
        needs_kinds=("embed",),
        label="Text-Vektoren neu bauen",
        step=6,
        needs="Braucht Schritt 5 — oder neue Namen aus Schritt 4.",
        when="Nach neuen Beschreibungen, Namen oder Notizen.",
        gives="Die Freitextsuche findet das Neue.",
        note="Nach neuen Captions, Namen, Notizen — oder wenn sich die Regel geändert hat.",
    ),
    "thumbs": Runnable(
        module="tools.thumbs", kind="thumbs",
        argv=("--warm",),
        flags=(),
        label="Vorschaubilder anlegen",
        step=3,
        needs="Braucht Schritt 1 — sonst nichts. Blockiert Schritt 4 nicht: "
              "die Gesichtsausschnitte zum Benennen entstehen von allein.",
        when="Nach dem Einlesen — jederzeit, auch nebenher.",
        gives="Raster, Karte und Listen laufen ohne Netzlaufwerk.",
        note="Erzeugt die fehlenden Kacheln fuer Raster, Karte und Listen. Liest "
             "jedes Original einmal -- ueber ein Netzlaufwerk ist das der langsame "
             "Teil. Danach kommt das Blaettern ohne das Netzlaufwerk aus; die "
             "Grossansicht holt das Original weiterhin nach, und Videos streamen "
             "ohnehin von dort.",
    ),
    "image_space": Runnable(
        module="tools.reembed_image", kind="image-space", gpu=True,
        argv=("--mit-tags",),
        flags=("dry_run", "limit"),
        needs_modules=("open_clip", "transformers"),
        hint="pip install -e . (oder das aktuelle Docker-Image)",
        label="Bildsuche auf SigLIP 2 umstellen",
        step=8,
        needs="Braucht Schritt 1. Einmalig für Bestände, die vor dem Wechsel eingelesen wurden.",
        when="Einmal nach dem Update; später nur, wenn oben Fotos ohne siglip2-Vektor stehen.",
        gives="„Mehr davon“, Karte und Szenen-Tags treffen deutlich besser.",
        note="Rechnet jeden Bildvektor neu und legt ihn neben den alten; Namen, Notizen und "
             "Beschreibungen bleiben unberührt, und der alte Vektor bleibt als Rückweg. "
             "Fortsetzbar. Lädt beim ersten Mal rund 4,5 GB Gewichte. Mit Grafikkarte etwa "
             "16 Fotos/s, ohne sehr langsam — dann lieber lassen, die Suche läuft mit CLIP weiter. "
             "Danach Schritt 7, damit die Karte zur Suche passt.",
    ),
    "atlas": Runnable(
        module="tools.atlas_build", kind="atlas",
        flags=("limit",),
        needs_modules=("umap", "sklearn"),
        hint="pip install -e '.[atlas]'",
        label="Karte neu rechnen",
        step=7,
        needs="Läuft auch ohne Schritt 5 — dann heißen die Kontinente nach "
              "Szenen-Tags statt nach den Beschreibungen.",
        when="Zuletzt — die Kontinente werden aus den Beschreibungen benannt.",
        gives="Das Archiv als eine Karte, mit Lasso-Auswahl.",
        note="UMAP über die Bildvektoren, reine Rechenarbeit auf der CPU. Kein Trockenlauf.",
    ),
}

#: Arten, die sich die Grafikkarte teilen müssten.
GPU_KINDS = frozenset(r.kind for r in RUNNABLE.values() if r.gpu)


def missing_requirements(spec: Runnable, models: Any = UNCHECKED) -> str:
    """Was fehlt, damit dieser Lauf durchkommt? Leerer Text heißt: nichts.

    Vorher meldete die Oberfläche „gestartet (PID 81423)", der Lauf las vier
    Sekunden lang Vektoren und starb dann an einem fehlenden Zusatzpaket --
    sichtbar nur im Protokoll. Wer keine Grafikkarte hat, trifft genau darauf,
    und für den ist eine Absage mit Grund mehr wert als ein falscher Erfolg.

    Die Prüfung selbst steht in `api.capabilities` — dieselbe, die die
    Oberfläche fragt. Zwei Wahrheiten darüber, was diese Installation kann,
    wären eine zu viel.
    """
    blocked = missing(
        modules=spec.needs_modules, kinds=spec.needs_kinds,
        hint=spec.hint, have_models=models,
    )
    if blocked:
        return blocked
    if spec.needs_sources:
        return sources_ready()
    return ""


@router.get("")
def all_jobs(limit: int = 20, offset: int = 0, kind: Optional[str] = None) -> dict:
    """Jobs, neueste zuerst, seitenweise.

    Sortiert wird über *alle* Einträge und erst danach geschnitten. Vorher
    holte die Liste `limit` beliebige Punkte aus Qdrant und sortierte nur die
    — „neueste zuerst" galt damit nur, solange es weniger Jobs gab als das
    Limit.
    """
    jobs = list_jobs(client(), limit=10_000)
    if kind:
        jobs = [j for j in jobs if j.get("kind") == kind]
    running = [j for j in jobs if j.get("status") == "running"]
    page = jobs[offset : offset + max(1, limit)]
    return {
        "jobs": page,
        "running": len(running),
        "total": len(jobs),
        "offset": offset,
        "limit": limit,
        "returned": len(page),
        "kinds": sorted({j.get("kind") or "?" for j in jobs}),
        # Einmal nach Ollama fragen, nicht je Lauf.
        "runnable": _runnable_state(running),
    }


def _runnable_state(running: list[dict]) -> list[dict]:
    models = llm_models() if any(r.needs_kinds for r in RUNNABLE.values()) else None
    out = []
    for key, r in RUNNABLE.items():
        blocked = missing_requirements(r, models)
        out.append({
            "id": key, "label": r.label, "note": r.note, "gpu": r.gpu,
            "dry_run": "dry_run" in r.flags,
            "busy": any(j.get("kind") == r.kind for j in running),
            "ready": not blocked,
            "blocked": blocked,
            "step": r.step, "when": r.when, "gives": r.gives,
            "needs": r.needs,
        })
    # Nach Reihenfolge, nicht nach Eintragung: die Seite soll von oben nach
    # unten lesbar sein wie eine Anleitung.
    out.sort(key=lambda d: (d["step"] or 99, d["label"]))
    return out


@router.get("/cost/thumbs")
def thumb_cost() -> dict:
    """Was "Vorschaubilder anlegen" kosten wuerde -- vorher, nicht hinterher.

    Ein Knopf, der einen Lauf ueber 14.593 Dateien startet, muss sagen was
    er vorhat. Gerechnet wird aus dem, was schon im Cache liegt: der
    Mittelwert je Groesse mal die Zahl der fehlenden Kacheln.
    """
    from api.thumbs import CACHE_DIR
    from tools.thumbs import ATLAS_SIZES, cache_soll, scan, zaehle

    q = client()
    # Ueber `cache_soll`, nicht ueber `digest(file_path)`: seit der Cache
    # unter dem Inhalts-Hash liegt, ist der Pfad-Digest der falsche
    # Schluessel. Die Seite haette hier 29.174 fehlende Kacheln gemeldet und
    # zu einem Lauf ueber alle 14.593 Originale eingeladen, der nichts
    # gebracht haette.
    je_foto, gueltig = cache_soll(q)
    da = scan(CACHE_DIR, ATLAS_SIZES)

    je_groesse, fehlend, kosten, belegt = [], 0, 0.0, 0
    for s in ATLAS_SIZES:
        z = zaehle(da[s], je_foto, gueltig)
        gut = z["gut"]
        b = sum(v[1] for v in gut.values())
        schnitt = b / len(gut) if gut else 0
        fehlt = len(z["fehlt"])
        je_groesse.append({"size": s, "have": len(gut), "missing": fehlt,
                           "bytes": b, "avg": round(schnitt)})
        fehlend += fehlt
        kosten += fehlt * schnitt
        belegt += b

    return {
        "photos": len(je_foto),
        "sizes": je_groesse,
        "missing": fehlend,
        "bytes_missing": round(kosten),
        "bytes_present": belegt,
        "cache_dir": str(CACHE_DIR),
        "note": "Karte und Listen brauchen 160 und 320 px. Die Grossansicht "
                "(1280) entsteht bei Bedarf -- fuer alle waeren das rund 2,4 GB.",
    }


@router.get("/{job_id}")
def one_job(job_id: str) -> dict:
    for job in list_jobs(client(), limit=10_000):
        if job.get("job_id") == job_id:
            return job
    raise HTTPException(404, "Job nicht gefunden")


@router.post("/{job_id}/abort")
def abort_job(job_id: str) -> dict:
    """Lauf beenden. Dieselbe Prozessgruppe, nativ und im Container.

    Der Start setzt `start_new_session=True`: der Python-Lauf ist Leiter
    seiner Gruppe, ffmpeg-Kinder gehoeren dazu. SIGTERM an die Gruppe —
    kein `pkill`, kein `docker kill`. PID 1 im Container ist uvicorn;
    den prueft `cmdline_is_job` und lehnt ihn ab.

    Laeuft der Eintrag auf einem anderen Host (Compose-Container vs.
    `start-local.sh`), steht die PID in der anderen Namespace. Dann
    abbrechen, wo der Lauf wirklich gestartet wurde.
    """
    q = client()
    job = next((j for j in list_jobs(q, limit=10_000) if j.get("job_id") == job_id), None)
    if job is None:
        raise HTTPException(404, "Job nicht gefunden")
    status = job.get("status")
    if status not in ("running", "stale"):
        raise HTTPException(409, f"Der Lauf läuft nicht mehr ({status}).")

    host = str(job.get("host") or "")
    here = socket.gethostname()
    if host and host != here:
        raise HTTPException(
            409,
            f"Dieser Lauf läuft auf {host}, nicht hier ({here}). "
            "Beenden dort, wo er gestartet wurde — nativ und Docker "
            "teilen sich keine Prozess-IDs.",
        )

    try:
        pid = int(job.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0

    signalled = False
    if pid > 1 and pid_alive(pid):
        cmd = proc_cmdline(pid)
        kind = str(job.get("kind") or "")
        if not cmd:
            raise HTTPException(
                409,
                "Prozess lebt, aber die Kommandozeile ist hier nicht lesbar. "
                "Abbruch verweigert.",
            )
        if not cmdline_is_job(cmd, kind):
            raise HTTPException(
                409,
                "Die PID gehört nicht zu diesem Lauf — Abbruch verweigert, "
                "damit nicht der API-Prozess stirbt.",
            )
        _aborted.add(pid)
        try:
            terminate_group(pid)
            signalled = True
        except ProcessLookupError:
            signalled = False
        except PermissionError as e:
            raise HTTPException(500, f"Kein Recht, den Lauf zu beenden: {e}") from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

        deadline = time.time() + 2.0
        while pid_alive(pid) and time.time() < deadline:
            time.sleep(0.1)
        if pid_alive(pid):
            try:
                terminate_group(pid, sig=getattr(signal, "SIGKILL", signal.SIGTERM))
            except (ProcessLookupError, PermissionError, ValueError, OSError):
                logger.warning("SIGKILL for job %s pid %s failed", job_id, pid)

    mark_job_status(q, job_id, "aborted", phase="aborted")
    logger.info("Job %s aborted (pid %s, signalled=%s)", job_id, pid, signalled)
    return {"aborted": job_id, "pid": pid or None, "signalled": signalled}


@router.delete("/{job_id}")
def forget_job(job_id: str) -> dict:
    """Einen Eintrag aus der Liste nehmen.

    Nur den Eintrag — der Lauf selbst ist längst vorbei. Ein *laufender* Job
    wird nicht gelöscht: sonst verschwindet die Anzeige, während der Prozess
    weiterarbeitet, und niemand sieht mehr, was passiert.
    """
    q = client()
    for job in list_jobs(q, limit=10_000):
        if job.get("job_id") != job_id:
            continue
        if job.get("status") == "running":
            raise HTTPException(409, "Der Lauf läuft noch — erst beenden, dann aufräumen.")
        try:
            from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

            q.delete(
                collection_name=COLLECTION,
                points_selector=FilterSelector(filter=Filter(must=[
                    FieldCondition(key="job_id", match=MatchValue(value=job_id))
                ])),
                wait=True,
            )
        except Exception as e:
            logger.exception("Job delete failed")
            raise HTTPException(500, f"Löschen fehlgeschlagen: {e}") from e
        return {"deleted": job_id}
    raise HTTPException(404, "Job nicht gefunden")


class PruneRequest(BaseModel):
    """Nach Kategorie, nicht nach Zustandsnamen.

    Im Bestand stehen Zustände aus mehreren Programmgenerationen -- `done`,
    `succeeded`, `partial`, `done-with-errors`. Eine Namensliste hier haette
    41 von 47 Eintraegen nicht angefasst, ohne das zu sagen. Es gibt genau eine
    verlaessliche Trennung: laeuft noch, oder laeuft nicht mehr.
    """

    #: `aborted` = von Hand beendet oder ohne Lebenszeichen (`stale`).
    #: `finished` = alles, was nicht mehr laeuft.
    what: Literal["aborted", "finished"] = "aborted"
    #: Nur Einträge, die älter sind als so viele Stunden. 0 = alle.
    older_than_hours: float = 0.0
    #: Die jüngsten N je Art immer behalten -- man will sehen, was zuletzt lief.
    keep_per_kind: int = Field(3, ge=0)


def doomed_jobs(
    jobs: list[dict], what: str, older_than_hours: float, keep_per_kind: int,
    now: float | None = None,
) -> list[str]:
    """Welche Einträge dürfen weg? Ohne Qdrant, damit die Regel prüfbar ist.

    `jobs` kommt neueste-zuerst herein -- daran haengt, welche drei je Art
    stehen bleiben.
    """
    cutoff = (now or time.time()) - older_than_hours * 3600 if older_than_hours else None
    kept_per_kind: dict[str, int] = {}
    doomed: list[str] = []
    for job in jobs:
        kind = job.get("kind") or "?"
        seen = kept_per_kind.get(kind, 0)
        status = job.get("status")
        if what == "finished":
            removable = status != "running"
        else:
            removable = status in ("stale", "aborted")
        too_young = cutoff is not None and (job.get("updated_at") or 0) > cutoff
        if seen < keep_per_kind or not removable or too_young:
            kept_per_kind[kind] = seen + 1
            continue
        doomed.append(job.get("job_id"))
    return doomed


@router.post("/prune")
def prune_jobs(req: PruneRequest) -> dict:
    """Abgeschlossene und abgebrochene Einträge wegräumen.

    Die Liste wächst mit jedem Lauf und jedem Abbruch; nach ein paar Wochen
    stehen dort fünfzig Zeilen, von denen zwei interessieren.
    """
    q = client()
    jobs = list_jobs(q, limit=10_000)
    doomed = doomed_jobs(jobs, req.what, req.older_than_hours, req.keep_per_kind)

    if not doomed:
        return {"deleted": 0, "kept": len(jobs)}
    try:
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchAny

        q.delete(
            collection_name=COLLECTION,
            points_selector=FilterSelector(filter=Filter(must=[
                FieldCondition(key="job_id", match=MatchAny(any=doomed))
            ])),
            wait=True,
        )
    except Exception as e:
        logger.exception("Job prune failed")
        raise HTTPException(500, f"Aufräumen fehlgeschlagen: {e}") from e
    return {"deleted": len(doomed), "kept": len(jobs) - len(doomed)}


class RunRequest(BaseModel):
    job: Literal["ingest", "faces", "caption", "reembed", "thumbs", "atlas", "image_space"]
    #: Trockenlauf, wo das Werkzeug einen anbietet -- zählt und schätzt, schreibt nichts.
    dry_run: bool = False
    #: Obergrenze, um in Häppchen zu arbeiten.
    limit: Optional[int] = Field(None, ge=1, le=1_000_000)


def build_argv(spec: Runnable, *, dry_run: bool, limit: Optional[int]) -> list[str]:
    """Die Kommandozeile. Alles entsteht hier, nichts kommt vom Aufrufer durch.

    Kein `shell=True`, keine Zeichenkette -- eine Liste, deren Inhalt aus
    `RUNNABLE` und aus getippten Feldern stammt. Ein Schalter, den das Werkzeug
    nicht kennt, wird weggelassen statt weitergereicht: sonst scheitert der
    Start unerklaerlich, mit dem Fehler im Protokoll statt in der Antwort.
    """
    argv = [sys.executable, "-m", spec.module, *spec.argv]
    if spec.needs_sources:
        argv += ["--sources-file", str(sources_path())]
    if dry_run and "dry_run" in spec.flags:
        argv.append("--dry-run")
    if limit and "limit" in spec.flags:
        argv += ["--limit", str(int(limit))]
    return argv


#: Laeufe dieses Servers, die noch leben: PID -> (Art, Prozess). Bis ein Lauf
#: sich in der Liste meldet, vergehen Sekunden; ein zweiter Klick startete in
#: der Zeit einen zweiten.
_children: dict[int, tuple[str, subprocess.Popen]] = {}
#: Von Hand beendet: das ist kein Absturz.
_aborted: set[int] = set()

OUT_OF_MEMORY = ("Der Lauf wurde vom System beendet, meistens weil der Arbeitsspeicher nicht "
                 "gereicht hat. Andere Programme schließen und noch einmal starten: "
                 "Er macht dort weiter, wo er aufgehört hat.")


def _why_died(code: int, log_path: Path) -> str:
    """Ein Satz fuer den Menschen: Speicher, sonst die letzte Zeile des Protokolls."""
    if code == -signal.SIGKILL:
        return OUT_OF_MEMORY
    try:
        with log_path.open("rb") as fh:
            fh.seek(max(0, log_path.stat().st_size - 4096))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        lines = []
    last = next((z.strip() for z in reversed(lines) if z.strip()), "")
    return f"Der Lauf ist abgebrochen: {last[:240]}" if last else f"Der Lauf ist abgebrochen (Code {code})."


def _watch(proc: subprocess.Popen, kind: str, log_path: Path, listed: bool = True, begun: float = 0.0) -> None:
    """Auf das Ende warten und einen Absturz in die Liste schreiben.

    `begun`: die Zeit unmittelbar vor dem Start. PIDs fangen nach jedem Neustart
    des Containers wieder klein an; ein alter Eintrag mit derselben Nummer ist
    nicht dieser Lauf.

    Stirbt ein Lauf, bevor er sich meldet (Freigabe weg, Paket fehlt), stand im
    Assistenten fuer immer "startet …". Nimmt ihm das System den Speicher weg,
    hiess es zwei Minuten lang "laeuft" und danach "stale", ohne Grund.
    """
    code = proc.wait()
    try:
        if code == 0 or not listed or proc.pid in _aborted:
            return
        why = _why_died(code, log_path)
        logger.warning("Lauf %s (pid %s) endete mit %s: %s", kind, proc.pid, code, why)
        time.sleep(1)       # der letzte Eintrag des Laufs ist vielleicht noch unterwegs
        q = client()
        here = socket.gethostname()
        mine = next((j for j in list_jobs(q, limit=10_000)
                     if j.get("pid") == proc.pid and j.get("host") == here
                     and j["started_at"] >= begun), None)
        if mine is None:
            JobTracker(q, kind=kind).finish("error", phase=why)
        elif mine.get("status") in ("running", "stale"):
            mark_job_status(q, mine["job_id"], "error", phase=why)
    except Exception:
        logger.exception("Ende des Laufs %s nicht vermerkt", kind)
    finally:
        _children.pop(proc.pid, None)
        _aborted.discard(proc.pid)


@router.post("/run")
def run_job(req: RunRequest) -> dict:
    """Einen Lauf starten. Losgelöst, damit er die Anfrage überlebt."""
    spec = RUNNABLE[req.job]
    if req.dry_run and "dry_run" not in spec.flags:
        raise HTTPException(400, f"{spec.label}: kennt keinen Trockenlauf.")
    blocked = missing_requirements(spec)
    if blocked:
        raise HTTPException(503, f"{spec.label}: {blocked}")

    running = [j for j in list_jobs(client(), limit=10_000) if j.get("status") == "running"]
    busy = {j.get("kind") for j in running}
    busy |= {kind for kind, p in list(_children.values()) if p.poll() is None}
    if spec.kind in busy:
        raise HTTPException(409, f"{spec.label}: läuft bereits.")
    if spec.gpu and busy & GPU_KINDS:
        raise HTTPException(
            409,
            "Ein anderer Lauf belegt die Grafikkarte. Zwei gleichzeitig machen "
            "beide langsamer, nicht schneller.",
        )

    argv = build_argv(spec, dry_run=req.dry_run, limit=req.limit)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"{req.job}-{int(time.time())}.log"
    env = os.environ.copy()
    env["PHOTOVAULT_JOB_CHILD"] = "1"
    begun = time.time()
    try:
        with log_path.open("ab") as log:
            proc = subprocess.Popen(  # noqa: S603 -- feste Liste, keine Shell
                argv, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True, env=env,
            )
    except Exception as e:
        logger.exception("Job start failed")
        raise HTTPException(500, f"Start fehlgeschlagen: {e}") from e

    _children[proc.pid] = (spec.kind, proc)
    threading.Thread(target=_watch, args=(proc, spec.kind, log_path, not req.dry_run, begun),
                     daemon=True).start()
    logger.info("Job %s gestartet (pid %s): %s", req.job, proc.pid, " ".join(argv))
    return {
        "started": req.job,
        "pid": proc.pid,
        "log": str(log_path),
        "note": "Der Fortschritt erscheint in dieser Liste, sobald der Lauf sich meldet."
                if not req.dry_run else
                "Trockenlauf — das Ergebnis steht nur im Protokoll, nicht in der Liste.",
    }
