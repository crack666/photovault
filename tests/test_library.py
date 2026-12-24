"""Zeitstrahl, Alben, Doppelte, Herunterladen (#99).

Der heikle Teil sind die Doppelten: Was hier als Kopie gilt, legt ein Knopf in
den Papierkorb, und der wird irgendwann geleert.
"""
import io
import os
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.main import app
from api.routes import library


class _Q:
    def __init__(self, photos):
        self.photos = photos

    def scroll(self, **kw):
        return [SimpleNamespace(id=i, payload=p) for i, p in self.photos.items()], None


@pytest.fixture
def bestand(monkeypatch, tmp_path):
    photos = {}
    monkeypatch.setenv("PHOTOVAULT_PHOTO_ROOT", str(tmp_path))
    monkeypatch.setattr(library, "client", lambda: _Q(photos))
    library.forget()

    def add(pid, folder="Harz 2024", inhalt=b"x", datei=True, **payload):
        path = tmp_path / folder / payload.pop("name", f"{pid}.jpg")
        if datei:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(inhalt)
        photos[pid] = {"file_path": str(path), "folder_name": folder,
                       "date": "2024-09-21", "content_sha256": inhalt.hex(), **payload}
        library.forget()
        return path

    yield add
    library.forget()


class TestZeitstrahl:
    def test_neueste_zuerst_und_ohne_datum_ans_ende(self, bestand):
        bestand("alt", inhalt=b"1", date="2019-01-01")
        bestand("ohne", inhalt=b"2", date=None)
        bestand("neu", inhalt=b"3", date="2026-08-01")
        r = library.timeline()
        assert [i["id"] for i in r["items"]] == ["neu", "alt", "ohne"]
        assert [(y["year"], y["offset"]) for y in r["years"]] == [("2026", 0), ("2019", 1), ("", 2)]

    def test_seiten_schliessen_aneinander_an(self, bestand):
        for n in range(5):
            bestand(f"p{n}", inhalt=bytes([n]), date=f"2024-01-0{n + 1}")
        ids = [i["id"] for o in (0, 2, 4) for i in library.timeline(limit=2, offset=o)["items"]]
        assert ids == ["p4", "p3", "p2", "p1", "p0"]

    def test_nach_dem_einlesen_kommt_der_neue_stand(self, bestand):
        bestand("a", inhalt=b"1")
        assert library.timeline()["total"] == 1
        library.client().photos["b"] = {"date": "2026-01-01", "content_sha256": "neu"}
        assert library.timeline()["total"] == 1
        assert library.timeline(fresh=True)["total"] == 2

    def test_filter(self, bestand):
        bestand("video", inhalt=b"1", kind="video")
        bestand("wa", inhalt=b"2", name="IMG-20240921-WA0001.jpg")
        bestand("foto", inhalt=b"3")
        assert [i["id"] for i in library.timeline(media="video")["items"]] == ["video"]
        assert {i["id"] for i in library.timeline(own=True)["items"]} == {"video", "foto"}

    def test_album_zeigt_auch_was_woanders_doppelt_liegt(self, bestand):
        bestand("a", "Harz 2024", person_ids=["zelda"])
        bestand("b", "Best of")
        assert len(library.timeline()["items"]) == 1
        assert [i["id"] for i in library.timeline(album="Best of")["items"]] == ["b"]
        assert {a["name"]: a["count"] for a in library.albums()["albums"]} == {"Harz 2024": 1, "Best of": 1}

    def test_sammelordner_sind_kein_album(self, bestand):
        bestand("a", "Camera")
        bestand("b", "Backup alt", inhalt=b"2")
        assert library.albums()["albums"] == []


class TestDoppelte:
    def test_die_mit_handarbeit_bleibt(self, bestand):
        bestand("leer", "Harz 2024")
        bestand("benannt", "Camera", person_ids=["zelda"])
        g, = library.duplicates()["groups"]
        assert g["keep"]["id"] == "benannt"

    def test_ohne_handarbeit_bleibt_die_im_album(self, bestand):
        bestand("sicherung", "Backup alt")
        bestand("album", "Harz 2024")
        r = library.duplicates()
        g, = r["groups"]
        assert (g["keep"]["id"], [c["id"] for c in g["copies"]]) == ("album", ["sicherung"])
        assert g["copies"][0]["extra"] == "" and r["copies"] == 1

    def test_eintrag_ohne_datei_ist_kein_original(self, bestand):
        """Sonst landete die einzige vorhandene Datei als „Doppel“ im Papierkorb."""
        bestand("geist", "Harz 2024", datei=False, person_ids=["zelda"])
        bestand("da", "Camera")
        assert library.duplicates()["groups"] == []

    def test_dieselbe_datei_unter_zwei_namen_ist_kein_doppel(self, bestand, tmp_path):
        original = bestand("a", "Harz 2024")
        zweit = bestand("b", "Camera", datei=False)
        zweit.parent.mkdir()
        os.link(original, zweit)
        assert library.duplicates()["groups"] == []

    def test_andere_schreibweise_desselben_pfads_ist_kein_doppel(self, bestand, monkeypatch):
        bestand("a", "Camera")
        library._rows()[0]["file_path"] = "/x/Camera/a.jpg"
        rows = [*library._rows(), {**library._rows()[0], "id": "b", "file_path": "/x/camera/A.JPG"}]
        monkeypatch.setattr(library, "_rows", lambda fresh=False: rows)
        zahl = iter(range(9))
        monkeypatch.setattr(library, "_stat", lambda r: SimpleNamespace(st_dev=1, st_ino=next(zahl), st_size=1))
        assert library.duplicates()["groups"] == []

    def test_zweimal_eingebundene_freigabe_bleibt_vom_sammelknopf_weg(self, bestand, monkeypatch):
        """Beide Pfade zeigen auf dieselbe Datei; nur das Geraet sieht anders aus."""
        bestand("a", "Camera")
        bestand("b", "Zweit/Camera", datei=False, name="a.jpg", folder_name="Camera")
        geraet = iter([1, 2])
        monkeypatch.setattr(library, "_stat", lambda r: SimpleNamespace(
            st_dev=next(geraet), st_ino=7, st_size=1))
        g, = library.duplicates()["groups"]
        assert "zweimal eingebunden" in g["copies"][0]["extra"]

    @pytest.mark.parametrize("name, album", [("Alt Ruppin 2012", True), ("Backup alt", False), ("Fotos alt", False)])
    def test_was_als_album_gilt(self, name, album):
        assert library._is_album(name) is album

    def test_seit_dem_einlesen_geaendert_ist_kein_doppel(self, bestand):
        bestand("a", "Harz 2024")
        bestand("b", "Camera").write_bytes(b"laenger als vorher")
        assert library.duplicates()["groups"] == []

    @pytest.mark.parametrize("kopie, folder", [
        ({"annotations": ["Omas Garten"], "person_ids": []}, "Camera"),
        ({"person_ids": []}, "Best of"),
    ])
    def test_was_nur_an_der_kopie_haengt_wird_genannt(self, bestand, kopie, folder):
        bestand("a", "Harz 2024", person_ids=["zelda", "bodo"])
        bestand("b", folder, **kopie)
        g, = library.duplicates()["groups"]
        assert g["keep"]["id"] == "a" and g["copies"][0]["extra"]


class TestHerunterladen:
    def _zip(self, **params):
        r = TestClient(app, base_url="http://localhost").get("/api/library/download", params=params)
        assert r.status_code == 200, r.text
        return r, zipfile.ZipFile(io.BytesIO(r.content))

    def test_album_mit_umlaut(self, bestand):
        bestand("a", "Türkei 2012", inhalt=b"bild")
        r, z = self._zip(album="Türkei 2012")
        assert z.testzip() is None and z.read("a.jpg") == b"bild"
        assert "T%C3%BCrkei%202012.zip" in r.headers["content-disposition"]

    def test_gleiche_namen_ueberschreiben_sich_nicht(self, bestand):
        bestand("a", "Harz 2024", inhalt=b"1", name="IMG_1.jpg")
        bestand("b", "Kreta 2024", inhalt=b"2", name="IMG_1.JPG")
        _, z = self._zip(ids="a,b")
        # Auf Windows wären IMG_1.jpg und IMG_1.JPG beim Entpacken dieselbe Datei.
        assert len({n.casefold() for n in z.namelist()}) == 2
        assert {z.read(n) for n in z.namelist()} == {b"1", b"2"}

    def test_fehlende_datei_wird_im_archiv_genannt(self, bestand):
        bestand("a", inhalt=b"1")
        bestand("weg", inhalt=b"2", datei=False)
        _, z = self._zip(ids="a,weg")
        assert "weg.jpg" in z.read("NICHT DABEI.txt").decode()

    def test_nichts_ausserhalb_der_bibliothek(self, bestand, monkeypatch, tmp_path):
        bestand("a")
        monkeypatch.setenv("PHOTOVAULT_PHOTO_ROOT", str(tmp_path / "anderswo"))
        with pytest.raises(HTTPException) as e:
            library.download(ids="a")
        assert e.value.status_code == 404
