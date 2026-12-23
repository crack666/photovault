"""Was PhotoVault an den Originalen aendert, darf nichts kosten.

Papierkorb, EXIF und Verschieben sind die drei Stellen, die Dateien anfassen.
Alle Dateien hier sind Attrappen unter `tmp_path`, Qdrant laeuft im Speicher.
"""
import pytest
from fastapi import HTTPException
from PIL import Image
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from api.routes import albums, events, photos, trash
from ingest import exif_writer
from ingest.identity import point_id_for, photo_uid_for


@pytest.fixture
def welt(tmp_path, monkeypatch):
    q = QdrantClient(":memory:")
    q.create_collection("photos", vectors_config={
        "clip": VectorParams(size=4, distance=Distance.COSINE)})
    q.create_collection("faces", vectors_config=VectorParams(size=4, distance=Distance.COSINE))
    root = tmp_path / "photo"
    root.mkdir()
    monkeypatch.setenv("PHOTOVAULT_PHOTO_ROOT", str(root))
    monkeypatch.setattr(trash, "TRASH_LOG", tmp_path / "logs")
    monkeypatch.setattr(trash, "drop_cached", lambda *a, **kw: 0)
    for m in (trash, albums, photos, events):
        monkeypatch.setattr(m, "client", lambda: q)
    return q, root


def _foto(q, pfad, **extra):
    uid = photo_uid_for(str(pfad))
    pid = point_id_for(uid)
    q.upsert("photos", [PointStruct(id=pid, vector={}, payload={
        "photo_id": uid, "file_path": str(pfad), **extra})])
    q.upsert("faces", [PointStruct(id=pid, vector=[1.0, 0, 0, 0], payload={
        "photo_id": uid, "person_name": "Mia"})])
    return pid


def _leeren():
    return trash.empty_trash(trash.EmptyTrashRequest(confirm=True))


class TestPapierkorb:
    def test_was_nicht_geloescht_werden_konnte_bleibt_im_index(self, welt, monkeypatch):
        q, root = welt
        gut, fest = root / "gut.jpg", root / "fest.jpg"
        for f in (gut, fest):
            f.write_bytes(b"x")
            _foto(q, f, trashed_at="2026-12-01")
        from pathlib import Path

        echt = Path.unlink

        def unlink(self, *a, **kw):
            if self.name == "fest.jpg":
                raise PermissionError("nur lesend eingebunden")
            return echt(self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", unlink)
        out = _leeren()
        assert out["deleted"] == 1 and len(out["failed"]) == 1
        assert [p.payload["file_path"] for p in q.scroll("photos")[0]] == [str(fest)]
        assert q.count("faces").count == 1

    def test_abgehaengtes_archiv_heisst_nicht_geloescht(self, welt):
        q, root = welt                      # Wurzel leer: NAS nicht eingebunden
        _foto(q, root / "Fotos/a.jpg", trashed_at="2026-12-01")
        out = _leeren()
        assert out["deleted"] == 0 and len(out["failed"]) == 1
        assert q.count("photos").count == 1

    def test_abgehaengte_freigabe_unter_der_wurzel(self, welt, tmp_path, monkeypatch):
        """Im Verbund ist `/host` die Wurzel und immer da, die Freigabe nicht."""
        q, root = welt
        (root / "c").mkdir()
        (root / "c/x.txt").write_text("da")
        nas = root / "nas"
        nas.mkdir()
        liste = tmp_path / "sources.txt"
        liste.write_text(f"{root}/c\n{nas}\n", encoding="utf-8")
        monkeypatch.setenv("PHOTOVAULT_SOURCES", str(liste))
        _foto(q, nas / "a.jpg", trashed_at="2026-12-01")
        assert _leeren()["deleted"] == 0
        assert q.count("photos").count == 1

    def test_zwei_laeufe_in_einer_sekunde_behalten_beide_protokolle(self, welt, monkeypatch):
        from datetime import datetime, timezone

        class _Uhr(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

        monkeypatch.setattr(trash, "datetime", _Uhr)
        q, root = welt
        for name in ("a.jpg", "b.jpg"):
            (root / name).write_bytes(b"x")
            _foto(q, root / name, trashed_at="2026-12-01")
            out = _leeren()
        with open(out["log"], encoding="utf-8") as fh:
            text = fh.read()
        assert "a.jpg" in text and "b.jpg" in text


class TestExif:
    def _bild(self, tmp_path):
        f = tmp_path / "a.jpg"
        Image.effect_noise((200, 200), 60).convert("RGB").save(f)
        return f

    def _abbruch(self, monkeypatch, fehler):
        """Wie eine volle Platte: `piexif` oeffnet mit `wb+` und bricht mittendrin ab."""
        import piexif

        def halb(exif, path, *a):
            data = open(path, "rb").read()
            with open(path, "wb") as fh:
                fh.write(data[: len(data) // 2])
                raise fehler

        monkeypatch.setattr(piexif, "insert", halb)

    @pytest.mark.parametrize("fehler", [OSError(28, "No space left"), SystemExit(143)])
    def test_abgebrochenes_schreiben_laesst_das_original_heil(self, tmp_path, monkeypatch, fehler):
        f = self._bild(tmp_path)
        vorher = f.read_bytes()
        self._abbruch(monkeypatch, fehler)
        with pytest.raises((exif_writer.ExifWriteError, SystemExit)):
            exif_writer.write_caption(str(f), "Ein Boot", dry_run=False)
        assert f.read_bytes() == vorher
        assert [p.name for p in tmp_path.iterdir()] == ["a.jpg"]

    def test_nach_hartem_ende_holt_der_naechste_lauf_das_original(self, tmp_path):
        """Strom weg: kein `except` laeuft. Es bleibt die Kopie daneben."""
        f = self._bild(tmp_path)
        vorher = f.read_bytes()
        exif_writer.backup_path(str(f)).write_bytes(vorher)
        f.write_bytes(vorher[:1000])
        from ingest.scanner import NASScanner

        s = NASScanner(str(tmp_path))
        assert s.scan() == [str(f)]
        assert [exif_writer.recover(p) for p in s.unfinished] == [True]
        assert f.read_bytes() == vorher
        assert [p.name for p in tmp_path.iterdir()] == ["a.jpg"]

    def test_heile_datei_wird_nicht_zurueckgedreht(self, tmp_path):
        f = self._bild(tmp_path)
        alt = f.read_bytes()
        exif_writer.write_caption(str(f), "Ein Boot", dry_run=False)
        neu = f.read_bytes()
        kopie = exif_writer.backup_path(str(f))
        kopie.write_bytes(alt)
        assert exif_writer.recover(str(kopie)) is False
        assert f.read_bytes() == neu and not kopie.exists()

    def test_ohne_platz_fuer_die_kopie_wird_nichts_angefasst(self, tmp_path, monkeypatch):
        f = self._bild(tmp_path)
        vorher = f.read_bytes()

        def voll(*a, **kw):
            raise OSError(28, "No space left")

        monkeypatch.setattr(exif_writer, "_write_backup", voll)
        with pytest.raises(exif_writer.ExifWriteError):
            exif_writer.write_caption(str(f), "Ein Boot", dry_run=False)
        assert f.read_bytes() == vorher


class TestGrenzeBeimVerschieben:
    def test_fremder_ordner_wird_nicht_umbenannt(self, welt, tmp_path):
        fremd = tmp_path / "Dokumente"
        fremd.mkdir()
        with pytest.raises(HTTPException) as e:
            albums.rename(albums.RenameRequest(path=str(fremd), new_name="weg", dry_run=False))
        assert e.value.status_code == 403 and fremd.is_dir()

    def test_die_wurzel_selbst_auch_nicht(self, welt):
        _q, root = welt
        with pytest.raises(HTTPException) as e:
            albums.rename(albums.RenameRequest(path=str(root), new_name="weg", dry_run=False))
        assert e.value.status_code == 403 and root.is_dir()

    @pytest.mark.parametrize("weg", ["photos", "events"])
    def test_ziel_ausserhalb_wird_abgelehnt(self, welt, tmp_path, weg):
        q, root = welt
        f = root / "a.jpg"
        f.write_bytes(b"x")
        pid = _foto(q, f)
        ziel = str(root / ".." / "anderswo")
        with pytest.raises(HTTPException) as e:
            if weg == "photos":
                photos.relocate(photos.RelocateRequest(
                    photo_ids=[pid], folder_name="X", dest_parent=ziel, confirm=True))
            else:
                events.shelve(events.ShelveRequest(
                    name="X", photo_ids=[pid], dest_parent=ziel, dry_run=False))
        assert e.value.status_code == 403 and f.is_file()
