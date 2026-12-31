"""Fotoarchiv erreichbar oder nicht — und was daraus folgt."""
from pathlib import Path

import pytest

from api.archive import media_http_error, why_unavailable


class TestWhyUnavailable:
    def test_leerer_unmounted_ordner_ist_weg(self, tmp_path, monkeypatch):
        monkeypatch.setattr("api.archive.photo_root", lambda: str(tmp_path))
        monkeypatch.setattr("api.archive.os.path.ismount", lambda p: False)
        assert "nicht gemountet" in (why_unavailable() or "")

    def test_gefuellter_lokaler_ordner_ist_da(self, tmp_path, monkeypatch):
        (tmp_path / "Fotos").mkdir()
        monkeypatch.setattr("api.archive.photo_root", lambda: str(tmp_path))
        monkeypatch.setattr("api.archive.os.path.ismount", lambda p: False)
        assert why_unavailable() is None

    def test_mount_ist_da(self, tmp_path, monkeypatch):
        monkeypatch.setattr("api.archive.photo_root", lambda: str(tmp_path))
        monkeypatch.setattr("api.archive.os.path.ismount", lambda p: True)
        assert why_unavailable() is None

    def test_fremde_datei_ist_kein_archivproblem(self, tmp_path, monkeypatch):
        monkeypatch.setattr("api.archive.photo_root", lambda: "/mnt/photo")
        assert why_unavailable(str(tmp_path / "x.jpg")) is None

    def test_datei_unter_der_wurzel_erbt_den_befund(self, tmp_path, monkeypatch):
        monkeypatch.setattr("api.archive.photo_root", lambda: str(tmp_path))
        monkeypatch.setattr("api.archive.os.path.ismount", lambda p: False)
        assert why_unavailable(str(tmp_path / "Fotos" / "a.jpg"))


class TestEineQuelleFehlt:
    """Laufwerke und Freigabe unter /host: ist nur das NAS weg, steht /host noch da.
    Bis 31.12.2026 hiess das „Datei fehlt“, und der Vermerk blieb am Foto kleben."""

    def _quellen(self, tmp_path, monkeypatch):
        platte, nas = tmp_path / "d" / "Fotos", tmp_path / "nas" / "fotos"
        platte.mkdir(parents=True)
        (platte / "a.jpg").write_bytes(b"x")
        liste = tmp_path / "sources.txt"
        liste.write_text(f"{platte}\n{nas}\n", encoding="utf-8")
        monkeypatch.setenv("PHOTOVAULT_SOURCES", str(liste))
        monkeypatch.setattr("api.archive.photo_root", lambda: str(tmp_path))
        return platte, nas

    def test_foto_auf_der_fehlenden_quelle_ist_nicht_erreichbar(self, tmp_path, monkeypatch):
        platte, nas = self._quellen(tmp_path, monkeypatch)
        assert media_http_error(FileNotFoundError(), str(nas / "b.jpg")).status_code == 503
        assert media_http_error(FileNotFoundError(), str(platte / "weg.jpg")).status_code == 404

    def test_und_bekommt_keinen_vermerk(self, tmp_path, monkeypatch):
        from fastapi import HTTPException

        from api.routes import photos

        _, nas = self._quellen(tmp_path, monkeypatch)
        vermerkt = []

        class Q:
            def retrieve(self, **kw):
                return [type("P", (), {"payload": {"file_path": str(nas / "b.jpg")}})()]

            def set_payload(self, **kw):
                vermerkt.append(kw["payload"])

        monkeypatch.setattr(photos, "client", Q)
        with pytest.raises(HTTPException) as e:
            photos.photo_thumb("x")
        assert e.value.status_code == 503 and vermerkt == []
