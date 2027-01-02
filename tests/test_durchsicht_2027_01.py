"""Wege, auf denen ein Foto, ein Name oder ein Schluessel verloren ging.

Durchsicht vom 02.01.2027. Zwei Tests sind Gegenproben: eine echte Kopie und eine
Datei mit nur verstellter Zeit werden weiter geloescht. Die anderen schlugen vor
der Korrektur an. Alle Dateien sind Attrappen unter `tmp_path`, Qdrant laeuft im
Speicher.
"""
import os
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from PIL import Image
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from api.routes import albums, setup, sources, trash, upload
from ingest import exif_writer, relocate, settings
from ingest import sources as book
from ingest.identity import content_hash, photo_uid_for, point_id_for


@pytest.fixture
def welt(tmp_path, monkeypatch):
    q = QdrantClient(":memory:")
    for name, cfg in (("photos", {"clip": VectorParams(size=4, distance=Distance.COSINE)}),
                      ("faces", VectorParams(size=4, distance=Distance.COSINE))):
        q.create_collection(name, vectors_config=cfg)
    root = tmp_path / "photo"
    root.mkdir()
    monkeypatch.setenv("PHOTOVAULT_PHOTO_ROOT", str(root))
    liste = tmp_path / "sources.txt"
    monkeypatch.setenv("PHOTOVAULT_SOURCES", str(liste))
    monkeypatch.setattr(sources, "FILE", str(liste))
    monkeypatch.setattr(trash, "TRASH_LOG", tmp_path / "logs")
    monkeypatch.setattr(trash, "drop_cached", lambda *a, **kw: 0)
    monkeypatch.setattr("ingest.reembed.rebuild_text_vectors", lambda *a, **kw: {})
    for m in (trash, albums, upload):
        monkeypatch.setattr(m, "client", lambda: q)
    return q, root


def _foto(q, pfad, kennung=None, **extra):
    """Ein Eintrag, wie das Einlesen ihn hinterlaesst."""
    uid = photo_uid_for(kennung or str(pfad))
    pid = point_id_for(uid)
    if os.path.exists(pfad):
        extra = {"content_sha256": content_hash(str(pfad)), "file_mtime": datetime.fromtimestamp(
            os.stat(pfad).st_mtime, tz=timezone.utc).isoformat(), **extra}
    q.upsert("photos", [PointStruct(id=pid, vector={}, payload={
        "photo_id": uid, "file_path": str(pfad), "folder_name": pfad.parent.name, **extra})])
    return pid


def _datei(pfad, inhalt=b"bild"):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_bytes(inhalt)
    return pfad


def _eintrag(q, pid):
    return q.retrieve("photos", [pid])[0].payload


def _leeren(**kw):
    return trash.empty_trash(trash.EmptyTrashRequest(confirm=True, **kw))


class TestPapierkorbLeeren:
    def test_zweiter_eintrag_am_selben_pfad_behaelt_seine_datei(self, welt):
        q, root = welt
        f = _datei(root / "a.jpg")
        weg = _foto(q, f, kennung="alt", trashed_at="2027-01-01")
        bleibt = _foto(q, f, person_names=["Mia"])
        out = _leeren()
        assert f.exists()
        assert (out["deleted"], out["files"], out["shared"]) == (1, 0, 1)
        assert not q.retrieve("photos", [weg]) and q.retrieve("photos", [bleibt])

    def test_dieselbe_datei_ueber_eine_verknuepfung(self, welt):
        q, root = welt
        f = _datei(root / "Fotos/a.jpg")
        try:
            (root / "Link").symlink_to(root / "Fotos", target_is_directory=True)
        except OSError:
            pytest.skip("keine Verknuepfungen hier")
        _foto(q, root / "Link/a.jpg", trashed_at="2027-01-01")
        _foto(q, f)
        assert _leeren()["shared"] == 1
        assert f.exists()

    def test_echte_kopie_wird_weiter_geloescht(self, welt):
        q, root = welt
        f, kopie = _datei(root / "a.jpg"), _datei(root / "Kopie/a.jpg")
        _foto(q, f)
        _foto(q, kopie, trashed_at="2027-01-01")
        out = _leeren()
        assert (out["files"], out["shared"]) == (1, 0)
        assert f.exists() and not kopie.exists()

    def test_anderes_foto_am_selben_pfad_bleibt_liegen(self, welt):
        """Die Kamera zaehlt wieder von vorn, die Karte kommt ueber den Ordner."""
        q, root = welt
        f = _datei(root / "IMG_0001.jpg")
        _foto(q, f, trashed_at="2027-01-01")
        _datei(f, b"ein ganz anderes Bild")
        os.utime(f, (1_000_000_000, 1_000_000_000))
        out = _leeren()
        assert f.exists()
        assert out["deleted"] == 0 and "ersetzt" in out["failed"][0]["error"]

    def test_nur_die_dateizeit_ist_anders(self, welt):
        """Zurueckgespielte Sicherung, Zeitumstellung auf FAT: derselbe Inhalt."""
        q, root = welt
        f = _datei(root / "a.jpg")
        _foto(q, f, trashed_at="2027-01-01")
        os.utime(f, (1_000_000_000, 1_000_000_000))
        assert _leeren()["files"] == 1
        assert not f.exists()

    def test_ja_gilt_nur_fuer_die_bestaetigte_zahl(self, welt):
        q, root = welt
        for name in ("a.jpg", "b.jpg"):
            _foto(q, _datei(root / name), trashed_at="2027-01-01")
        with pytest.raises(HTTPException) as e:
            _leeren(expected=1)
        assert e.value.status_code == 409
        assert (root / "a.jpg").exists() and (root / "b.jpg").exists()
        assert _leeren(expected=2)["deleted"] == 2


class TestAlbumUmbenennen:
    def _umbenennen(self, src, name):
        return albums.rename(albums.RenameRequest(path=str(src), new_name=name, dry_run=False))

    def test_unterordner_mit_eigenem_namen_ziehen_mit(self, welt):
        q, root = welt
        oben = _foto(q, _datei(root / "Kroatien/1.jpg"))
        tag = _foto(q, _datei(root / "Kroatien/Tag 1/2.jpg"), person_names=["Mia"])
        kamera = _foto(q, _datei(root / "Kroatien/100MSDCF/3.jpg"), folder_name="Kroatien")
        assert self._umbenennen(root / "Kroatien", "Kroatien 2015")["migrated"] == 3
        for pid, album in ((oben, "Kroatien 2015"), (tag, "Tag 1"), (kamera, "Kroatien 2015")):
            p = _eintrag(q, pid)
            assert os.path.isfile(p["file_path"])
            assert p["folder_name"] == album

    def test_ausschluss_darunter_gilt_weiter(self, welt):
        q, root = welt
        _foto(q, _datei(root / "Urlaub/1.jpg"))
        _datei(root / "Urlaub/Privat/2.jpg", b"x" * 64)
        with open(sources.FILE, "w", encoding="utf-8") as fh:
            fh.write(f"# Kopf\n{root}   # 2 Bilder\n-{root}/Urlaub/Privat  # geht keinen an\n"
                     f"# {root}/Urlaub/Alt\n{root}/Urlaubsreise\n")
        self._umbenennen(root / "Urlaub", "Urlaub 2015")
        with open(sources.FILE, encoding="utf-8") as fh:
            assert fh.read() == (
                f"# Kopf\n{root}   # 2 Bilder\n-{root}/Urlaub 2015/Privat  # geht keinen an\n"
                f"# {root}/Urlaub 2015/Alt\n{root}/Urlaubsreise\n")

    def test_name_den_die_liste_nicht_haelt_bewegt_nichts(self, welt):
        q, root = welt
        _foto(q, _datei(root / "Urlaub/1.jpg"))
        with open(sources.FILE, "w", encoding="utf-8") as fh:
            fh.write(f"{root}/Urlaub\n")
        with pytest.raises(HTTPException) as e:
            self._umbenennen(root / "Urlaub", "Urlaub #1")
        assert e.value.status_code == 400
        assert (root / "Urlaub/1.jpg").exists()
        assert [x.path for x in book.read(sources.FILE).entries] == [f"{root}/Urlaub"]


def test_verschieben_hoert_auf_wenn_der_index_nicht_antwortet(welt, monkeypatch):
    q, root = welt
    ids = [_foto(q, _datei(root / f"Handy/{i}.jpg", bytes([i]))) for i in range(4)]
    echt, n = relocate.migrate_photo, []

    def wackelig(*a, **kw):
        n.append(1)
        if len(n) > 1:
            raise ConnectionError("Qdrant weg")
        return echt(*a, **kw)

    monkeypatch.setattr(relocate, "migrate_photo", wackelig)
    out = relocate.move_photos(q, ids, root / "Ziel", folder_name="Ziel", dry_run=False)
    assert len(list((root / "Ziel").iterdir())) == 2
    assert len(list((root / "Handy").iterdir())) == 2
    assert out["ok"] is False and out["migrated"] == 1 and len(out["failed"]) == 3


def test_aufraeumen_laesst_handarbeit_stehen(welt):
    from tools import repair_missing

    q, root = welt
    _datei(root / "Fotos/da.jpg")
    namen = _foto(q, root / "Fotos/weg.jpg", person_names=["Mia"])
    leer = _foto(q, root / "Fotos/auch-weg.jpg")
    out = repair_missing.run(q, apply=True)
    assert (out["gone"], out["protected"]) == (1, 1)
    assert q.retrieve("photos", [namen]) and not q.retrieve("photos", [leer])


class TestAufDiePlatte:
    def test_exif_kopie_geht_erst_wenn_das_bild_geschrieben_ist(self, tmp_path, monkeypatch):
        f = tmp_path / "a.jpg"
        Image.new("RGB", (32, 32)).save(f)
        echt, gesichert = os.fsync, []

        def fsync(fd):
            gesichert.append((os.fstat(fd).st_ino, exif_writer.backup_path(str(f)).exists()))
            return echt(fd)

        monkeypatch.setattr(os, "fsync", fsync)
        assert exif_writer.write_caption(str(f), "Ein Boot", dry_run=False)["written"]
        assert (os.stat(f).st_ino, True) in gesichert

    def _handy(self, root):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        with open(sources.FILE, "w", encoding="utf-8") as fh:
            fh.write(f"{root}\n")
        app = FastAPI()
        app.include_router(upload.router, prefix="/u")
        return lambda data: TestClient(app).post(
            "/u?name=IMG_1.jpg", content=data,
            headers={"content-type": "application/octet-stream"}).json()

    def test_gespeichert_heisst_auf_der_platte(self, welt, monkeypatch):
        _, root = welt
        _datei(root / "x.jpg")
        echt, n = os.fsync, []
        monkeypatch.setattr(os, "fsync", lambda fd: (n.append(os.fstat(fd).st_size), echt(fd))[1])
        assert self._handy(root)(b"vom handy")["saved"] == "IMG_1.jpg"
        assert n == [len(b"vom handy")]

    def test_am_rechner_ueberschrieben_heisst_nicht_schon_da(self, welt):
        q, root = welt
        f = _datei(root / "IMG_1.jpg", b"original")
        _foto(q, f)
        schick = self._handy(root)
        assert schick(b"original")["already"] == "da"
        _datei(f, b"zugeschnitten")
        os.utime(f, (1_000_000_000, 1_000_000_000))
        assert schick(b"original")["saved"] == "IMG_1.jpg"


def test_schluessel_geht_nicht_an_einen_anderen_anbieter(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOTOVAULT_SETTINGS", str(tmp_path / "settings.json"))
    settings.reset_cache()

    def waehle(url, key=None):
        setup.save_llm(setup.LlmRequest(mode="openai", url=url, key=key))
        return settings.load()["llm"]["key"]

    assert waehle("https://eins.example/v1", "nur-fuer-eins") == "nur-fuer-eins"
    assert waehle("https://eins.example/v1/") == "nur-fuer-eins"
    assert waehle("https://zwei.example/v1") == ""
    settings.reset_cache()
