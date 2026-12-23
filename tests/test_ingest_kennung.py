"""Der Ingest liest die eingefrorene Kennung, statt sie aus dem Pfad zu rechnen.

Seit ein verschobenes Foto seinen Punkt behaelt, passt dessen ID nicht mehr zum
Pfad. Der Ingest rechnete trotzdem weiter mit `sha256(Pfad)`: ein verschobenes
Foto kam beim naechsten Lauf ein zweites Mal in den Index (ohne Namen), und eine
neue Datei am frei gewordenen Pfad galt als schon eingelesen -- oder ueberschrieb
mit `--no-resume` das verschobene Foto samt Namen.

Qdrant laeuft hier im Speicher des Tests, nie auf 6333.
"""
import hashlib

import pytest
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from ingest.identity import point_id_for, photo_uid_for
from ingest.pipeline import IngestConfig, IngestPipeline, PhotoRecord, _load_image
from ingest.qdrant_writer import QdrantWriter
from ingest.relocate import migrate_photo, recognize_moved


@pytest.fixture
def q():
    c = QdrantClient(":memory:")
    c.create_collection("photos", vectors_config={
        "face": VectorParams(size=512, distance=Distance.COSINE),
        "clip": VectorParams(size=768, distance=Distance.COSINE),
        "text": VectorParams(size=4, distance=Distance.COSINE),
    })
    c.create_collection("faces", vectors_config=VectorParams(size=4, distance=Distance.COSINE))
    return c


def _einlesen(q, path, **extra):
    uid = photo_uid_for(str(path))
    q.upsert("photos", [PointStruct(id=point_id_for(uid), vector={}, payload={
        "photo_id": uid, "photo_uid": uid, "file_path": str(path), **extra})])
    return uid


def _pipeline():
    return IngestPipeline(IngestConfig(source="/x", skip_caption=True))


class TestVerschobenesFoto:
    def test_wird_nicht_noch_einmal_eingelesen(self, q, tmp_path):
        alt, neu = tmp_path / "Dump/IMG_1.jpg", tmp_path / "Fotos/IMG_1.jpg"
        _einlesen(q, alt, person_names=["Mia"])
        migrate_photo(q, old_path=str(alt), new_path=str(neu), folder_name="Fotos")
        w = QdrantWriter.on(q)
        assert _pipeline()._drop_already_indexed(w, [str(neu)]) == []

    def test_neue_datei_am_alten_pfad_wird_eingelesen(self, q, tmp_path):
        alt, neu = tmp_path / "Dump/IMG_1.jpg", tmp_path / "Fotos/IMG_1.jpg"
        _einlesen(q, alt, person_names=["Mia"])
        migrate_photo(q, old_path=str(alt), new_path=str(neu), folder_name="Fotos")
        w = QdrantWriter.on(q)
        assert _pipeline()._drop_already_indexed(w, [str(alt)]) == [str(alt)]

    def test_neue_datei_am_alten_pfad_ueberschreibt_es_nicht(self, q, tmp_path):
        alt, neu = tmp_path / "Dump/IMG_1.jpg", tmp_path / "Fotos/IMG_1.jpg"
        for f, inhalt in ((alt, b"zweites"), (neu, b"erstes")):
            f.parent.mkdir(parents=True)
            f.write_bytes(inhalt)
        uid = _einlesen(q, alt, person_names=["Mia"])
        migrate_photo(q, old_path=str(alt), new_path=str(neu), folder_name="Fotos")
        p, w = _pipeline(), QdrantWriter.on(q)
        p._resolve_uids(w, [str(alt), str(neu)])

        assert p._uid(str(neu)) == uid                  # behaelt seine Kennung
        assert p._uid(str(alt)) != uid                  # bekommt eine eigene
        assert p._load_preserved(w, [str(alt)]) == {}   # und keine fremden Namen
        assert p._load_preserved(w, [str(neu)])[uid]["person_names"] == ["Mia"]

        w.upsert(PhotoRecord(photo_id=p._uid(str(alt)), file_path=str(alt)))
        assert q.count("photos").count == 2
        erstes = q.retrieve("photos", [point_id_for(uid)])[0].payload
        assert erstes["file_path"] == str(neu) and erstes["person_names"] == ["Mia"]
        # Und beim naechsten Lauf sind beide bekannt.
        assert p._drop_already_indexed(w, [str(alt), str(neu)]) == []

    def test_zurueckgewanderte_datei_behaelt_ihren_punkt(self, q, tmp_path):
        alt = tmp_path / "IMG_1.jpg"
        alt.write_bytes(b"erstes")
        uid = _einlesen(q, alt, content_sha256=hashlib.sha256(b"erstes").hexdigest())
        migrate_photo(q, old_path=str(alt), new_path=str(tmp_path / "weg/IMG_1.jpg"),
                      folder_name="weg")
        p = _pipeline()
        p._resolve_uids(QdrantWriter.on(q), [str(alt)])
        assert p._uid(str(alt)) == uid


def test_abbruch_zwischen_foto_und_gesichtern_bleibt_nachholbar(q):
    """Der Foto-Punkt ist das Fertig-Zeichen fuer `--resume`. Steht er vor den
    Gesichtern im Index, fehlen sie nach einem Abbruch fuer immer."""
    class _GesichterWeg:
        def __init__(self, c):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def upsert(self, collection_name, **kw):
            if collection_name == "faces":
                raise RuntimeError("abgebrochen")
            return self._c.upsert(collection_name, **kw)

    path = "/p/1.jpg"
    rec = PhotoRecord(photo_id=photo_uid_for(path), file_path=path)
    rec.faces = [{"embedding": [1.0, 0, 0, 0], "box": [0, 0, 9, 9]}]
    with pytest.raises(RuntimeError):
        QdrantWriter.on(_GesichterWeg(q)).upsert(rec)
    assert _pipeline()._drop_already_indexed(QdrantWriter.on(q), [path]) == [path]


def test_netzaussetzer_ist_kein_unlesbares_foto(monkeypatch):
    import errno

    from PIL import Image

    def weg(*a, **kw):
        raise OSError(errno.EHOSTDOWN, "Host is down")

    monkeypatch.setattr(Image, "open", weg)
    with pytest.raises(OSError):
        _load_image("/mnt/photo/a.jpg")


def test_von_hand_gesetztes_datum_ueberlebt_neu_einlesen(q):
    from ingest.pipeline import _apply_accepted_date

    path = "/p/scan.png"        # PNG: das Datum passt nicht ins EXIF
    _einlesen(q, path, date="1987-06-01", taken_at="1987-06-01T00:00:00",
              date_source="accepted", date_confidence=1.0)
    prior = _pipeline()._load_preserved(QdrantWriter.on(q), [path])[photo_uid_for(path)]
    rec = PhotoRecord(photo_id="x", file_path=path, date="2024-01-01",
                      date_source="file_time", taken_at="2024-01-01T08:00:00Z")
    _apply_accepted_date(rec, prior)
    assert (rec.date, rec.date_source) == ("1987-06-01", "accepted")
    assert rec.taken_at == "1987-06-01T00:00:00"


def test_geratenes_datum_wird_nicht_festgehalten(q):
    path = "/p/a.png"
    _einlesen(q, path, date="2020-01-01", date_source="file_time", caption_de="x")
    prior = _pipeline()._load_preserved(QdrantWriter.on(q), [path])[photo_uid_for(path)]
    assert "date" not in prior


def test_foto_mit_geschriebener_beschreibung_wird_nach_umzug_erkannt(q, tmp_path):
    """Eine Beschreibung im EXIF aendert die Bytes. Blieb der alte Hash stehen,
    war das Foto nach einem Umzug im Explorer ein neues -- ohne Namen."""
    from PIL import Image

    from ingest.caption_pass import Photo, _write_file_captions

    alt = tmp_path / "a.jpg"
    Image.new("RGB", (32, 32), "red").save(alt)
    uid = _einlesen(q, alt, content_sha256=hashlib.sha256(alt.read_bytes()).hexdigest(),
                    caption_de="Ein Boot", caption_source="llm", person_names=["Mia"])
    punkt = q.retrieve("photos", [point_id_for(uid)])[0]
    stats: dict = {}
    _write_file_captions([Photo(punkt.id, punkt.payload)], stats, client=q)
    assert stats["exif_written"] == 1

    neu = tmp_path / "Album" / "a.jpg"
    neu.parent.mkdir()
    alt.rename(neu)
    bleibt, erkannt = recognize_moved(q, [str(neu)])
    assert bleibt == [] and len(erkannt) == 1


def test_waehrend_des_laufs_gesperrte_beschreibung_bleibt(q):
    """Der Lauf waehlt am Anfang aus und schreibt Stunden spaeter."""
    from ingest.caption_pass import Photo, _write_captions

    path = "/p/1.jpg"
    uid = _einlesen(q, path)
    foto = Photo(point_id_for(uid), {"file_path": path})
    foto.caption_de = "Zwei Personen."
    q.set_payload("photos", {"caption_de": "Oma im Garten", "caption_locked": True},
                  points=[point_id_for(uid)])
    assert _write_captions(q, "photos", [foto]) == []
    assert q.retrieve("photos", [point_id_for(uid)])[0].payload["caption_de"] == "Oma im Garten"


def test_umbenennen_trifft_auch_fotos_im_papierkorb(q, monkeypatch):
    from api.routes import persons

    uid = _einlesen(q, "/p/1.jpg", person_ids=["mia"], person_names=["Mia"],
                    trashed_at="2026-12-01T00:00:00+00:00")
    q.upsert("faces", [PointStruct(id=1, vector=[1.0, 0, 0, 0], payload={
        "photo_id": uid, "person_id": "mia", "person_name": "Mia"})])
    monkeypatch.setattr(persons, "client", lambda: q)
    monkeypatch.setattr(persons, "rebuild_text_vectors", lambda *a, **kw: {})
    persons.rename_person("mia", persons.RenameRequest(name="Mia Wolf"))
    assert q.retrieve("photos", [point_id_for(uid)])[0].payload["person_ids"] == ["mia-wolf"]


class TestUnmoeglicheDaten:
    @pytest.mark.parametrize("name", [
        "IMG-20181399-WA0001.jpg", "scan_2015-30-12.jpg", "20150231_120000.jpg",
    ])
    def test_kein_tag_den_es_nicht_gibt(self, name):
        from datetime import date

        from ingest.folder_parser import FolderParser
        from ingest.normalizer import Normalizer

        rec = PhotoRecord(photo_id="x", file_path=f"/p/Album/{name}",
                          file_mtime="2016-05-04T10:00:00+00:00")
        fd = FolderParser().parse(rec.file_path)
        rec.folder_name, rec.date_hint = fd["folder_name"], fd["date_hint"]
        rec.date_hint_source = fd["date_hint_source"]
        Normalizer().normalize(rec)
        date.fromisoformat(rec.date)

    @pytest.mark.parametrize("inhalt", [b"[1, 2]", b'{"date_range": {"start": 2015}}',
                                        b'{"location": "K\xf6ln"}', b'{"date_range": null}'])
    def test_kaputte_beidatei_kostet_das_foto_nicht(self, tmp_path, inhalt):
        from ingest.folder_parser import FolderParser

        (tmp_path / "_photovault.json").write_bytes(inhalt)
        assert FolderParser().parse(str(tmp_path / "a.jpg"))["folder_name"]


def test_unlesbarer_dateiname_kippt_den_lauf_nicht(tmp_path):
    """Ein Name in Latin-1 (alte Linux-Platte) ist kein gueltiges UTF-8."""
    import os

    from ingest.scanner import NASScanner

    (tmp_path / "gut.jpg").write_bytes(b"x" * 64)
    try:
        with open(os.path.join(os.fsencode(tmp_path), b"Gr\xfc\xdfe.jpg"), "wb") as fh:
            fh.write(b"x" * 64)
    except OSError:
        pytest.skip("Dateisystem nimmt nur UTF-8")
    files = NASScanner(str(tmp_path)).scan()
    assert [os.path.basename(f) for f in files] == ["gut.jpg"]
    _ = [f.encode("utf-8") for f in files]


class TestAufraeumenOhneArchiv:
    def test_nas_weg_heisst_nicht_foto_weg(self, q, tmp_path, monkeypatch):
        from tools import repair_missing

        root = tmp_path / "photo"
        root.mkdir()                       # leerer Mountpunkt
        monkeypatch.setenv("PHOTOVAULT_PHOTO_ROOT", str(root))
        _einlesen(q, root / "Fotos/1.jpg", person_names=["Mia"])
        with pytest.raises(SystemExit):
            repair_missing.run(q, apply=True)
        assert q.count("photos").count == 1


class TestDatumUebernehmen:
    def _client(self, monkeypatch, q):
        from api.routes import photos

        monkeypatch.setenv("PHOTOVAULT_TZ", "Europe/Berlin")
        monkeypatch.setattr(photos, "client", lambda: q)
        monkeypatch.setattr(photos, "rebuild_text_vectors", lambda *a, **kw: {})
        return photos

    def test_spaet_am_abend_bleibt_es_derselbe_tag(self, q, tmp_path, monkeypatch):
        """`23:30Z` aus dem EXIF ist Ortszeit. Als UTC gelesen wurde beim
        Bestaetigen der Folgetag daraus -- an Silvester das naechste Jahr."""
        from datetime import datetime

        from PIL import Image

        from ingest.exif_writer import write_capture_time

        f = tmp_path / "IMG-20181231-WA0001.jpg"
        Image.new("RGB", (16, 16)).save(f)
        write_capture_time(str(f), datetime(2018, 12, 31, 23, 30), source="filename", dry_run=False)
        uid = _einlesen(q, f, date="2018-12-31", taken_at="2018-12-31T23:30:00Z",
                        date_source="filename")
        out = self._client(monkeypatch, q).accept_date(point_id_for(uid))
        assert (out["date"], out["taken_at"]) == ("2018-12-31", "2018-12-31T23:30:00")

    def test_kurzform_landet_als_ganzer_tag_im_index(self, q, monkeypatch):
        photos = self._client(monkeypatch, q)
        uid = _einlesen(q, "/p/a.png")
        out = photos.set_date(point_id_for(uid), photos.SetDateRequest(date="2008-4-1", time="9:05"))
        assert (out["date"], out["taken_at"]) == ("2008-04-01", "2008-04-01T09:05:00")

    def test_geschriebene_datei_bleibt_wiedererkennbar(self, q, tmp_path, monkeypatch):
        from PIL import Image

        photos = self._client(monkeypatch, q)
        f = tmp_path / "a.jpg"
        Image.new("RGB", (16, 16)).save(f)
        uid = _einlesen(q, f, content_sha256="alt")
        photos.set_date(point_id_for(uid), photos.SetDateRequest(date="2008-04-01"))
        p = q.retrieve("photos", [point_id_for(uid)])[0].payload
        assert p["file_sha256"] == hashlib.sha256(f.read_bytes()).hexdigest()
