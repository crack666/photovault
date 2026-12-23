"""`tools.thumbs --warm` legt dieselben Bilder an wie die Oberflaeche -- und
`--prune` wirft nichts weg, was es nicht beurteilen konnte."""
from __future__ import annotations

import io

import pytest
from PIL import Image

import api.thumbs as cache
from api.qdrant_util import FACES, PHOTOS
from tools import thumbs

FARBE = {0.0: "red", 2.5: "blue"}


class _Q:
    def __init__(self, photos=(), faces=(), kaputt=False):
        self.daten = {PHOTOS: list(photos), FACES: list(faces)}
        self.kaputt = kaputt

    def scroll(self, collection_name, **kw):
        if self.kaputt and collection_name == FACES:
            raise ConnectionError("Zeitablauf")
        return [type("P", (), {"payload": p})() for p in self.daten[collection_name]], None


@pytest.fixture
def ort(tmp_path, monkeypatch):
    import ingest.video as video

    for m in (cache, thumbs):
        monkeypatch.setattr(m, "CACHE_DIR", tmp_path / "neu")
        monkeypatch.setattr(m, "LEGACY_CACHE", tmp_path / "neu")
    monkeypatch.setattr(video, "frame_image",
                        lambda p, ss=0.0: Image.new("RGB", (64, 64), FARBE[ss]))
    monkeypatch.setattr(video, "poster_image",
                        lambda p, duration=None: Image.new("RGB", (64, 64), "red"))
    return tmp_path / "neu"


def _blau(data: bytes) -> bool:
    r, g, b = Image.open(io.BytesIO(data)).convert("RGB").getpixel((5, 5))
    return b > 200 and r < 60


def test_gesicht_aus_dem_video_kommt_vom_richtigen_moment(ort, monkeypatch):
    """Es lag der Ausschnitt des Posters im Cache: gleicher Kasten, anderes Bild --
    und beim Benennen sah man einen anderen Menschen."""
    monkeypatch.setattr(thumbs, "client", lambda: _Q(faces=[
        {"file_path": "/v.mp4", "box": [5, 5, 40, 40], "content_sha256": "h", "frame_ss": 2.5}]))
    assert thumbs.warm_faces() == 1
    assert _blau(next(ort.rglob("*_160.jpg")).read_bytes())


def test_route_zeigt_den_richtigen_moment_und_holt_ihn_nur_einmal(ort, monkeypatch):
    """Bis 24.12.2026 lief ffmpeg bei jedem Abruf, auch wenn die Kachel da war."""
    import api.routes.faces as route
    import ingest.video as video

    geholt = []
    monkeypatch.setattr(video, "frame_image", lambda p, ss=0.0: (
        geholt.append(ss), Image.new("RGB", (64, 64), FARBE[ss]))[1])
    punkt = type("P", (), {"payload": {"file_path": "/v.mp4", "box": [5, 5, 40, 40],
                                       "content_sha256": "h", "frame_ss": 2.5}})()
    monkeypatch.setattr(route, "client", lambda: type("Q", (), {
        "retrieve": lambda self, **kw: [punkt]})())
    assert _blau(route.face_crop("x", size=160).body)
    assert _blau(route.face_crop("x", size=160).body)
    assert geholt == [2.5]


def test_zuschnitt_aus_video_ohne_zeitpunkt_scheitert_laut(ort):
    """Still das Poster zu nehmen war der Fehler aus #90."""
    with pytest.raises(ValueError):
        cache.get_thumb("/v.mp4", size=160, box=[5, 5, 40, 40])
    assert not list(ort.rglob("*.jpg"))


def test_videokachel_zeigt_den_gewaehlten_frame(ort, monkeypatch):
    monkeypatch.setattr(thumbs, "client", lambda: _Q(photos=[
        {"file_path": "/v.mp4", "content_sha256": "h", "poster_ss": 2.5}]))
    zus = thumbs.report([160])
    assert thumbs.warm(zus, [160]) == 1
    assert _blau(next(ort.rglob("*_160.jpg")).read_bytes())


@pytest.mark.parametrize("q", [
    _Q(photos=[{"file_path": "/a.jpg"}], kaputt=True),   # Gesichter nicht lesbar
    _Q(),                                                # leerer Index
])
def test_aufraeumen_laesst_im_zweifel_alles_liegen(ort, monkeypatch, q):
    kachel = ort / "ab" / ("ab" * 32 + "_160.jpg")
    kachel.parent.mkdir(parents=True)
    kachel.write_bytes(b"x")
    monkeypatch.setattr(thumbs, "client", lambda: q)
    assert thumbs.prune(thumbs.report([160])) == 0
    assert kachel.is_file()
