"""Ein Lauf, der stirbt, sagt warum.

Bis 31.12.2026 merkte es niemand: Starb er vor der ersten Meldung, stand im
Assistenten fuer immer "startet …"; nahm ihm das System den Speicher weg, galt
er noch zwei Minuten als laufend und danach als "stale".
"""
import socket
import sys
import threading

import pytest
from fastapi import HTTPException
from qdrant_client import QdrantClient

from api.routes import jobs as route
from ingest.jobs import JobTracker, job_point_id, list_jobs


@pytest.fixture
def q(monkeypatch, tmp_path):
    c = QdrantClient(":memory:")
    monkeypatch.setattr(route, "client", lambda: c)
    monkeypatch.setattr(route, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(route, "missing_requirements", lambda spec: "")
    monkeypatch.setattr(route.time, "sleep", lambda s: None)
    return c


def _start(monkeypatch, code: str, job="ingest", **kw):
    """`POST /run`, aber statt des Einlesens laeuft dieses Stueck Python."""
    monkeypatch.setattr(route, "build_argv", lambda *a, **k: [sys.executable, "-c", code])
    out = route.run_job(route.RunRequest(job=job, **kw))
    return route._children[out["pid"]][1]


def _bis_vermerkt():
    for t in threading.enumerate():
        if getattr(t, "_target", None) is route._watch:
            t.join(20)
    assert not route._children


def test_stirbt_vor_der_ersten_meldung(q, monkeypatch):
    _start(monkeypatch, "raise SystemExit('Source path not found: /host/nas/fotos')")
    _bis_vermerkt()
    [job] = list_jobs(q)
    assert job["kind"] == "ingest" and job["status"] == "error"
    assert job["phase"].endswith("Source path not found: /host/nas/fotos")


def test_alter_lauf_mit_derselben_pid_verdeckt_den_absturz_nicht(q, monkeypatch):
    """Nach einem Neustart des Containers beginnen die PIDs von vorn: Der neue Lauf trug die Nummer eines alten,
    der Absturz galt als dessen Sache, und im Assistenten stand wieder fuer immer "startet ..."."""
    alt = JobTracker(q, kind="ingest")
    alt.started_at -= 3600
    alt.finish("done", phase="fertig")
    warten = threading.Event()
    monkeypatch.setattr(route.time, "sleep", lambda s: warten.wait(20))
    p = _start(monkeypatch, "raise SystemExit('Source path not found')")
    q.set_payload(route.COLLECTION, {"pid": p.pid, "host": socket.gethostname()},
                  points=[job_point_id(alt.job_id)], wait=True)
    warten.set()
    _bis_vermerkt()
    neu, davor = list_jobs(q)
    assert neu["status"] == "error" and neu["phase"].endswith("Source path not found")
    assert davor["status"] == "done" and davor["phase"] == "fertig"


@pytest.mark.skipif(sys.platform == "win32", reason="Signale gibt es nur unter POSIX")
def test_vom_system_beendet_heisst_speicher(q, monkeypatch):
    p = _start(monkeypatch, "import time; time.sleep(60)")
    lauf = JobTracker(q, kind="ingest")
    lauf._state.update(total=500, processed=120)
    lauf._write("running")
    q.set_payload(route.COLLECTION, {"pid": p.pid, "host": socket.gethostname()},
                  points=[job_point_id(lauf.job_id)], wait=True)
    p.kill()
    _bis_vermerkt()
    [job] = list_jobs(q)
    assert job["status"] == "error" and job["phase"] == route.OUT_OF_MEMORY
    assert job["processed"] == 120


@pytest.mark.skipif(sys.platform == "win32", reason="Signale gibt es nur unter POSIX")
def test_von_hand_beendet_ist_kein_absturz(q, monkeypatch):
    p = _start(monkeypatch, "import time; time.sleep(60)")
    route._aborted.add(p.pid)
    p.kill()
    _bis_vermerkt()
    assert list_jobs(q) == [] and not route._aborted


def test_ein_guter_lauf_bekommt_keinen_eintrag(q, monkeypatch):
    _start(monkeypatch, "pass")
    _bis_vermerkt()
    assert list_jobs(q) == []


def test_zweiter_klick_startet_nichts_auch_bevor_sich_der_erste_meldet(q, monkeypatch):
    p = _start(monkeypatch, "import sys; sys.stdin.read(); import time; time.sleep(60)")
    try:
        assert list_jobs(q) == []
        with pytest.raises(HTTPException) as e:
            route.run_job(route.RunRequest(job="ingest"))
        assert e.value.status_code == 409
    finally:
        route._aborted.add(p.pid)
        p.kill()
        _bis_vermerkt()


def test_gescheiterte_dateien_stehen_mit_grund_da():
    from ingest.parallel import run_parallel

    class Rec:
        def __init__(self, path):
            self.file_path = path

    def lesen(path, *_):
        if path == "a":
            raise OSError("Freigabe weg")
        return Rec(path)

    def schreiben(batch):
        raise RuntimeError("Platte voll")

    fehler = []
    stats = run_parallel(["a", "b"], io_workers=1, write_workers=1, gpu_batch=4,
                         build_record=lesen, gpu_step=lambda b: None, finish=schreiben,
                         on_error=lambda p, w: fehler.append((p, w)))
    assert stats.errors == 2
    assert sorted(fehler) == [("a", "Freigabe weg"), ("b", "Platte voll")]
