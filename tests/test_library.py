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
from api.routes import library, trash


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

    def test_dateizeit_ist_kein_datum(self, bestand):
        """#106: ein frisch kopiertes altes Archiv stand als "von heute" ganz oben."""
        bestand("kopiert", inhalt=b"1", date="2026-12-25", date_source="file_time")
        bestand("alt", inhalt=b"2", date="2022-05-01", date_source="exif")
        r = library.timeline()
        assert [(i["id"], i["date_known"]) for i in r["items"]] == [("alt", True), ("kopiert", False)]
        assert [(y["year"], y["count"]) for y in r["years"]] == [("2022", 1), ("", 1)]

    def test_album_datiert_nach_belegten_bildern(self, bestand):
        bestand("a", "Ostsee", b"1", date="2022-05-01", date_source="exif")
        bestand("b", "Ostsee", b"2", date="2026-12-25", date_source="file_time")
        bestand("c", "Harz", b"3", date="2023-07-01", date_source="folder")
        bestand("d", "Scans", b"4", date="2026-12-25", date_source="file_time")
        assert [(a["name"], a["to"], a["cover"]) for a in library.albums()["albums"]] == [
            ("Harz", "2023-07-01", "c"), ("Ostsee", "2022-05-01", "a"), ("Scans", None, "d")]

    @pytest.mark.parametrize("tag", ["4351-00-01", "3920-10-03"])
    def test_unmoeglicher_tag_ist_kein_datum(self, bestand, tag):
        """#113: aus der Uhrzeit im Dateinamen gelesen, stand als neuestes ganz oben."""
        bestand("falsch", "Ostsee", b"1", date=tag, date_source="filename")
        bestand("alt", "Harz", b"2", date="2022-05-01", date_source="exif")
        r = library.timeline()
        assert [(i["id"], i["date_known"]) for i in r["items"]] == [("alt", True), ("falsch", False)]
        assert [(a["name"], a["to"]) for a in library.albums()["albums"]] == [("Harz", "2022-05-01"), ("Ostsee", None)]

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
        monkeypatch.setattr(library, "_stat", lambda r: SimpleNamespace(st_dev=1, st_ino=next(zahl), st_size=1, st_mtime=0))
        assert library.duplicates()["groups"] == []

    def test_zweimal_eingebundene_freigabe_bleibt_vom_sammelknopf_weg(self, bestand, monkeypatch):
        """Beide Pfade zeigen auf dieselbe Datei; nur das Geraet sieht anders aus."""
        bestand("a", "Camera")
        bestand("b", "Zweit/Camera", datei=False, name="a.jpg", folder_name="Camera")
        geraet = iter([1, 2])
        monkeypatch.setattr(library, "_stat", lambda r: SimpleNamespace(
            st_dev=next(geraet), st_ino=7, st_size=1, st_mtime=0))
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

    @pytest.mark.parametrize("seitdem", [
        {"file_sha256": "von PhotoVault beschrieben"},
        {"file_mtime": "2020-01-01T00:00:00+00:00"},
    ])
    def test_gleich_gross_aber_seit_dem_einlesen_geaendert(self, bestand, seitdem):
        """Ein berichtigtes EXIF-Datum aendert den Inhalt, nicht die Groesse.
        `content_sha256` bleibt dabei absichtlich der alte Wert."""
        bestand("a", "Harz 2024")
        bestand("b", "Camera", **seitdem)
        assert library.duplicates()["groups"] == []

    def test_beide_gleich_beschrieben_bleibt_ein_doppel(self, bestand):
        bestand("a", "Harz 2024", file_sha256="neu")
        bestand("b", "Camera", file_sha256="neu")
        assert library.duplicates()["copies"] == 1

    def test_anderes_datum_an_der_kopie_wird_genannt(self, bestand):
        """Ohne EXIF kommt der Tag aus Name oder Dateizeit, und die hat jede Kopie fuer sich."""
        bestand("a", "Harz 2024")
        bestand("b", "Camera", date="2012-08-10")
        g, = library.duplicates()["groups"]
        assert g["keep"]["id"] == "a" and "Datum" in g["copies"][0]["extra"]

    def test_von_hand_gesetztes_datum_ist_handarbeit(self, bestand):
        bestand("a", "Kopien")
        bestand("b", "Camera", date="2012-08-10", date_source="accepted")
        g, = library.duplicates()["groups"]
        assert g["keep"]["id"] == "b" and g["copies"][0]["extra"] == ""

    @pytest.mark.parametrize("daneben", ["b.MOV", "b.AAE", "b.jpg.xmp"])
    def test_begleitdatei_neben_der_kopie_wird_genannt(self, bestand, daneben):
        bestand("a", "Harz 2024", name="b.jpg")
        bestand("b", "Camera", name="b.jpg").with_name(daneben).write_bytes(b"dazu")
        g, = library.duplicates()["groups"]
        assert "daneben" in g["copies"][0]["extra"]

    def test_live_foto_wird_nicht_auf_zwei_ordner_verteilt(self, bestand):
        """Bild bliebe in dem einen, Video im anderen Ordner."""
        bestand("bild-a", "Harz 2024", b"bild", name="IMG_1.HEIC", person_ids=["zelda"])
        bestand("bild-b", "Harz 2025", b"bild", name="IMG_1.HEIC", folder_name="Camera")
        bestand("film-a", "Harz 2024", b"film", name="IMG_1.MOV", folder_name="Camera")
        bestand("film-b", "Harz 2025", b"film", name="IMG_1.MOV", person_ids=["zelda"])
        kopien = [c for g in library.duplicates()["groups"] for c in g["copies"]]
        assert len(kopien) == 2 and all("daneben" in c["extra"] for c in kopien)

    def test_vollstaendiges_zweites_live_foto_darf_ganz_weg(self, bestand):
        for ordner in ("Harz 2024", "Camera"):
            bestand(f"bild {ordner}", ordner, b"bild", name="IMG_1.HEIC")
            bestand(f"film {ordner}", ordner, b"film", name="IMG_1.MOV")
        kopien = [c for g in library.duplicates()["groups"] for c in g["copies"]]
        assert [c["extra"] for c in kopien] == ["", ""]

    def test_freigabe_zweimal_direkt_als_wurzel_eingebunden(self, bestand, monkeypatch):
        bestand("a", "Camera")
        bestand("b", "Zweit", name="a.jpg", folder_name="Camera")
        geraet = iter([1, 2])
        monkeypatch.setattr(library, "_stat", lambda r: SimpleNamespace(
            st_dev=next(geraet), st_ino=7, st_size=1, st_mtime=0))
        g, = library.duplicates()["groups"]
        assert "zweimal eingebunden" in g["copies"][0]["extra"]


class TestVeralteteListe:
    """Die Liste steht offen, waehrend sich der Bestand aendert."""

    @pytest.fixture
    def korb(self, monkeypatch):
        gelegt = []
        monkeypatch.setattr(trash, "client", lambda: SimpleNamespace(
            set_payload=lambda **kw: gelegt.extend(kw["points"])))
        return gelegt

    def test_nur_was_noch_kopie_ist(self, bestand, korb):
        bestand("a", "Harz 2024")
        bestand("b", "Camera")
        r = trash.set_trash(trash.TrashRequest(photo_ids=["b", "a"], copies_only=True))
        assert korb == ["b"] and r == {"trashed": 1, "skipped": 1}

    def test_original_inzwischen_weg(self, bestand, korb):
        original = bestand("a", "Harz 2024")
        bestand("b", "Camera")
        assert library.duplicates()["copies"] == 1
        original.unlink()
        r = trash.set_trash(trash.TrashRequest(photo_ids=["b"], copies_only=True))
        assert korb == [] and r == {"trashed": 0, "skipped": 1}

    def test_ohne_den_schalter_wie_bisher(self, bestand, korb):
        assert trash.set_trash(trash.TrashRequest(photo_ids=["a"])) == {"trashed": 1}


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

    def test_album_enthaelt_auch_was_woanders_doppelt_liegt(self, bestand):
        """Die Ansicht zeigte das Foto, im Archiv fehlte es ohne ein Wort."""
        bestand("a", "Harz 2024", person_ids=["zelda"])
        bestand("b", "Best of")
        _, z = self._zip(album="Best of")
        assert z.namelist() == ["b.jpg"]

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
