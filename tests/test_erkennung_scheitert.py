"""Eine gescheiterte Erkennung ist nicht "kein Gesicht".

`FaceEmbedder.process` fing jeden Fehler ab (Grafikspeicher voll, Modell nicht
ladbar) und gab null Gesichter zurueck. Der Lauf stempelte das Foto als fertig,
und kein spaeterer Lauf sah es wieder an.
"""
from __future__ import annotations

import threading

import pytest

from ingest.caption_pass import Photo
from ingest.face_embedder import FaceEmbedder


class _App:
    def __init__(self, fehler=None):
        self.fehler = fehler

    def get(self, bgr):
        if self.fehler:
            raise self.fehler
        return []


def _embedder(app):
    e = FaceEmbedder("/nirgends")
    e._app = app
    return e


def _lauf(monkeypatch, embedder, photos):
    from ingest import face_pass

    monkeypatch.setattr(face_pass, "select_photos", lambda *a, **k: photos)
    monkeypatch.setattr(face_pass, "load_video_frames", lambda *a, **k: [(0.0, _bild())])

    class Client:
        stempel: list = []

        def set_payload(self, **kw):
            self.stempel.append(kw["payload"])

    class Writer:
        def upsert_faces(self, record):
            pass

    c = Client()
    c.stempel = []
    aus: dict = {}

    def los():
        try:
            aus["stats"] = face_pass.run(c, track=False, embedder=embedder, writer=Writer(),
                                         matcher=object(), io_workers=2)
        except Exception as e:
            aus["fehler"] = e
    t = threading.Thread(target=los, daemon=True)
    t.start()
    t.join(20)
    assert not t.is_alive(), "der Lauf haengt"
    return aus, c.stempel


def _bild():
    from PIL import Image

    return Image.new("RGB", (32, 32))


def _videos(n):
    return [Photo(i, {"file_path": f"/v{i}.mp4", "photo_id": f"v{i}", "kind": "video"})
            for i in range(n)]


def test_kein_gesicht_ist_ein_ergebnis():
    got = _embedder(_App()).process("/x.jpg", image=_bild())
    assert got["count"] == 0 and not got.get("error")


def test_ein_fehler_ist_als_solcher_zu_erkennen():
    got = _embedder(_App(RuntimeError("CUDA out of memory"))).process("/x.jpg", image=_bild())
    assert "out of memory" in got["error"]


def test_nachlauf_stempelt_gescheiterte_clips_nicht(monkeypatch):
    aus, stempel = _lauf(monkeypatch, _embedder(_App(RuntimeError("CUDA out of memory"))),
                         _videos(1))
    assert stempel == []
    assert aus["stats"]["failed"] == 1 and aus["stats"]["processed"] == 0


def test_nachlauf_haengt_nicht_wenn_das_modell_nicht_laedt(monkeypatch):
    """Der GPU-Faden starb, die Leser warteten fuer immer auf Platz in der Queue."""
    class Kaputt:
        def _ensure_loaded(self):
            raise RuntimeError("Modell nicht ladbar")

    aus, stempel = _lauf(monkeypatch, Kaputt(), _videos(40))
    assert "nicht ladbar" in str(aus["fehler"])
    assert stempel == []


def test_fliessband_schreibt_gescheiterte_nicht_als_fertig():
    from ingest.parallel import run_parallel

    class R:
        def __init__(self, fp):
            self.file_path = fp

    def gpu(batch):
        for r in batch:
            if r.file_path == "b":
                r._gpu_error = "CUDA out of memory"
    fertig: list = []
    stats = run_parallel(["a", "b", "c"], io_workers=1, write_workers=1, gpu_batch=3,
                         build_record=lambda fp, *_: R(fp), gpu_step=gpu,
                         finish=lambda batch: fertig.extend(r.file_path for r in batch))
    assert sorted(fertig) == ["a", "c"]
    assert (stats.processed, stats.errors) == (2, 1)


def test_neuerkennung_loescht_bei_fehler_nichts(tmp_path):
    from tools import faces_reorient as fr

    p = tmp_path / "q.jpg"
    bild = _bild()
    exif = bild.getexif()
    exif[0x0112] = 6
    bild.save(p, exif=exif)

    class Client:
        def scroll(self, **kw):
            alt = type("P", (), {"id": "f1", "payload": {"box": [1, 1, 9, 9]}})()
            return [alt], None
    punkt = type("P", (), {"id": "p", "payload": {"file_path": str(p), "photo_id": "u"}})()
    befund, plan = fr.plan_photo(Client(), _embedder(_App(RuntimeError("weg"))), punkt)
    assert befund == "Erkennung gescheitert" and plan is None


def test_ingest_unterscheidet_fehler_und_leeres_foto():
    from ingest.pipeline import _faces_of

    assert _faces_of(_embedder(_App()), "/x.jpg", image=_bild())["count"] == 0
    with pytest.raises(RuntimeError, match="OOM"):
        _faces_of(_embedder(_App(RuntimeError("OOM"))), "/x.jpg", image=_bild())
