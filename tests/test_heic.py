"""iPhones speichern HEIC. Der Scanner zaehlte solche Dateien mit, lesen konnte
sie nichts: kein Vorschaubild, kein Gesicht, "unlesbar" im Index.

Das Testbild ist erzeugt (64 x 48, links blau, rechts rot, Ausrichtung 6).
"""
import base64
import io

import pytest
from PIL import Image
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

import ingest
from ingest.identity import photo_uid_for, point_id_for
from ingest.pipeline import IngestConfig, IngestPipeline, _load_image
from ingest.qdrant_writer import QdrantWriter

BILD = base64.b64decode("""
AAAAHGZ0eXBoZWljAAAAAG1pZjFoZWljbWlhZgAAAchtZXRhAAAAAAAAACFoZGxyAAAAAAAAAABwaWN0AAAAAAAAAAAA
AAAAAAAAADRpbG9jAAAAAERAAAIAAQAAAAAB7AABAAAAAAAAAHEAAgAAAAACXQABAAAAAAAAAG4AAAA4aWluZgAAAAAA
AgAAABVpbmZlAgAAAAABAABodmMxAAAAABVpbmZlAgAAAQACAABFeGlmAAAAAA5waXRtAAAAAAABAAABB2lwcnAAAADm
aXBjbwAAAHZodmNDAQNwAAAAkAAAAAAAHvAA/P34+AAADwNgAAEAGEABDAH//wNwAAADAJAAAAMAAAMAHroCQGEAAQAq
QgEBA3AAAAMAkAAAAwAAAwAeoCCBBZbq5Ka5uAhoMCAAAAMDIAAAAwAhYgABAAZEAcFzwIkAAAATY29scm5jbHgAAQAN
AAaAAAAAFGlzcGUAAAAAAAAAQAAAAEAAAAAoY2xhcAAAAEAAAAABAAAAMAAAAAEAAAAAAAAAAv////AAAAACAAAAEHBp
eGkAAAAAAwgICAAAAAlpcm90AwAAABlpcG1hAAAAAAAAAAEAAQaBAgMFhIYAAAAaaXJlZgAAAAAAAAAOY2RzYwACAAEA
AQAAAOdtZGF0AAAAbSgBrwngOSMkv//8Eq/e/2QO//4rmcE4/cw///4qbrf+6wXUV2VhWyBv6lTxeL5SqdaxKkdyIbLV
+IlkDVv6jxuISpfOYu4pdoI2JSdB9o1xMk4xjV6Xq42tUwV22zmAd3qM1/NUlN/4RXdfGzAAAAAGRXhpZgAATU0AKgAA
AAgAAwEPAAIAAAALAAAAMgESAAMAAAABAAYAAIdpAAQAAAABAAAAPgAAAABUZXN0a2FtZXJhAAAAAZADAAIAAAAUAAAA
UAAAAAAyMDI0OjA3OjA1IDEyOjM0OjU2AA==""")

braucht_heic = pytest.mark.skipif(not ingest.HEIC, reason="pi-heif fehlt: pip install -e .")


@pytest.fixture
def foto(tmp_path):
    p = tmp_path / "IMG_0001.HEIC"
    p.write_bytes(BILD)
    return str(p)


def _oben_blau_unten_rot(im):
    b, r = im.getpixel((im.width // 2, 6)), im.getpixel((im.width // 2, im.height - 6))
    return b[2] > 150 > b[0] and r[0] > 150 > r[2]


@braucht_heic
def test_einlesen_sieht_das_bild_aufrecht_und_kennt_die_aufnahmezeit(foto):
    from ingest.exif_extractor import ExifExtractor

    raw, rgb, warnung = _load_image(foto)
    assert warnung is None
    assert rgb.size == (48, 64) and _oben_blau_unten_rot(rgb)
    assert ExifExtractor().extract(foto, image=raw)["datetime"] == "2024-07-05T12:34:56Z"


@braucht_heic
def test_vorschaubild(foto):
    from api.thumbs import make_thumb

    data, warnung = make_thumb(foto, size=160)
    im = Image.open(io.BytesIO(data))
    assert warnung is None and im.format == "JPEG"
    assert im.size == (48, 64) and _oben_blau_unten_rot(im)


def _index(tmp_path, **payload):
    q = QdrantClient(":memory:")
    q.create_collection("photos", vectors_config={"text": VectorParams(size=4, distance=Distance.COSINE)})
    out = []
    for name in ("alt.HEIC", "alt.jpg"):
        path = str(tmp_path / name)
        uid = photo_uid_for(path)
        q.upsert("photos", [PointStruct(id=point_id_for(uid), vector={}, payload={
            "photo_uid": uid, "file_path": path, **payload})])
        out.append(path)
    return QdrantWriter.on(q), out


def test_frueher_unlesbares_heic_kommt_noch_einmal_dran(tmp_path, monkeypatch):
    pipe = IngestPipeline(IngestConfig(source="/x", skip_caption=True))
    w, (heic, jpg) = _index(tmp_path, file_warning="unreadable")
    monkeypatch.setattr("ingest.pipeline.HEIC", True)
    assert pipe._drop_already_indexed(w, [heic, jpg]) == [heic]
    # Ohne das Paket aenderte ein zweiter Durchgang nichts.
    monkeypatch.setattr("ingest.pipeline.HEIC", False)
    assert pipe._drop_already_indexed(w, [heic, jpg]) == []


def test_gelesenes_heic_bleibt_fertig(tmp_path, monkeypatch):
    monkeypatch.setattr("ingest.pipeline.HEIC", True)
    pipe = IngestPipeline(IngestConfig(source="/x", skip_caption=True))
    w, dateien = _index(tmp_path)
    assert pipe._drop_already_indexed(w, dateien) == []
