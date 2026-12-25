"""Modelle holen (#107): Fortschritt und Abbruch muessen im Assistenten ankommen."""
import io
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ingest import model_download as md


class _Job:
    def __init__(self):
        self.phases, self.state, self.ended = [], {}, None

    def update(self, force=False, **fields):
        self.state.update(fields)
        self.phases.append(self.state.get("phase"))

    def finish(self, status, **fields):
        self.state.update(fields)
        self.ended = status


def _part(name, size, chunks):
    return md.Part(name, lambda: size, lambda on_bytes: [on_bytes(c) for c in chunks])


def _offline(*_):
    raise ConnectionError("no route to host")


def test_zeigt_geladene_und_gesamte_groesse():
    job = _Job()
    md.fetch_missing([_part("Gesichter", 500_000_000, [500_000_000]), None,
                      _part("Szenen", 1_500_000_000, [750_000_000] * 2)], job)
    assert job.phases[:4] == [f"Modelle laden: {n} von 2,0 GB" for n in ("0,0", "0,5", "1,2", "2,0")]
    assert (job.ended, job.state["download"]) == (None, {})


def test_ohne_internet_steht_da_was_fehlt():
    job = _Job()
    with pytest.raises(md.ModelsMissing):
        md.fetch_missing([md.Part("Gesichter", _offline, _offline)], job)
    assert job.ended == "error"
    assert job.state["phase"] == (
        "Es fehlen die Modelle für Gesichter. Der Download ist gescheitert, meistens fehlt dann "
        "das Internet. „Jetzt einlesen“ versucht es erneut.")


def test_volle_platte_heisst_nicht_internet():
    def voll(_):
        raise OSError(md.errno.ENOSPC, "No space left on device")

    job = _Job()
    with pytest.raises(md.ModelsMissing):
        md.fetch_missing([md.Part("Szenen", lambda: 1_700_000_000, voll)], job)
    assert "(1,7 GB). Auf dem Laufwerk ist dafür zu wenig Platz." in job.state["phase"]


def test_xet_zaehlt_empfangen_und_geschrieben_nicht_doppelt(monkeypatch, tmp_path):
    hub = pytest.importorskip("huggingface_hub")
    pytest.importorskip("open_clip")
    from ingest.scene_tagger import IMAGE_MODELS

    def download(_repo, _file, *, tqdm_class, **_):
        bar = tqdm_class(total=100, initial=0)
        bar.update_transfer(60)
        bar.update(40)
        bar.update_transfer(30)
        bar.update(60)

    monkeypatch.setattr(hub, "hf_hub_download", download)
    seen = []
    md.scene_part(str(tmp_path), IMAGE_MODELS["clip"]).fetch(seen.append)
    assert sum(seen) == 100


@pytest.fixture
def server():
    """Attrappe des Downloads; `cut` bricht nach so vielen Bytes ab."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in md.FACE_FILES:
            z.writestr(f, b"modell" * 1000)
    body = buf.getvalue()

    class Handler(BaseHTTPRequestHandler):
        cut = None

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()

        def do_GET(self):
            self.do_HEAD()
            self.wfile.write(body[: Handler.cut])

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/buffalo_l.zip", Handler, len(body)
    srv.shutdown()
    srv.server_close()


def test_abgebrochener_download_wird_beim_naechsten_mal_nachgeholt(tmp_path, server):
    """Ein halb leerer Ordner galt insightface als vollstaendig, fuer immer."""
    url, handler, length = server
    target = tmp_path / "models" / "buffalo_l"
    handler.cut = 500
    with pytest.raises(md.ModelsMissing):
        md.fetch_missing([md.face_part(str(tmp_path), url)], _Job())
    assert not target.exists()

    handler.cut = None
    part, seen = md.face_part(str(tmp_path), url), []
    part.fetch(seen.append)
    assert sum(seen) == part.size() == length
    assert sorted(p.name for p in target.iterdir()) == sorted(md.FACE_FILES)
    assert [p.name for p in target.parent.iterdir()] == ["buffalo_l"]
    assert md.face_part(str(tmp_path), url) is None
