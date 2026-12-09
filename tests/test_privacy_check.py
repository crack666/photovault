import sys

from tools import privacy_check
from tools.privacy_check import hook_script


def test_hook_finds_python3_when_python_is_missing():
    text = hook_script("--staged")
    assert "command -v python3" in text
    assert '"$PY" -m tools.privacy_check --staged' in text
    assert text.startswith("#!/bin/sh")


class TestAllowedParts:
    """Alltagswoerter als Namensbestandteil durchlassen -- aber nur die.

    Nachnamen werden zerlegt, damit einer auch ohne Vornamen auffaellt.
    Deutsche Nachnamen sind aber oft Alltagswoerter, und dann schlaegt die
    Pruefung bei jedem Fachbegriff an -- viermal in Folge an derselben Stelle,
    was dazu verleitet, entweder die Prosa zu verbiegen oder `--no-verify` zu
    nehmen. Beides ist schlechter als eine ausdrueckliche Ausnahme.

    Die Grenze: das Einzelteil ist erlaubt, der vollstaendige Name nie.
    """

    def _terms(self, tmp_path, monkeypatch, allow_lines, names):
        import tools.privacy_check as pc

        allow = tmp_path / "allow"
        allow.write_text("\n".join(allow_lines), encoding="utf-8")
        monkeypatch.setattr(pc, "ALLOW_TERMS", str(allow))
        monkeypatch.setattr(pc, "EXTRA_TERMS", str(tmp_path / "fehlt"))
        return set(pc.terms_from(names))

    def test_erlaubtes_einzelteil_faellt_weg(self, tmp_path, monkeypatch):
        terms = self._terms(tmp_path, monkeypatch, ["Quastel"], {"Kim Quastel"})
        assert "Quastel" not in terms

    def test_voller_name_bleibt(self, tmp_path, monkeypatch):
        # Sonst waere ein Eintrag ein Freibrief statt einer Ausnahme.
        terms = self._terms(tmp_path, monkeypatch, ["Quastel"], {"Kim Quastel"})
        assert "Kim Quastel" in terms

    def test_andere_bestandteile_bleiben(self, tmp_path, monkeypatch):
        terms = self._terms(tmp_path, monkeypatch, ["Quastel"], {"Zelda Quastel"})
        assert "Zelda" in terms

    def test_gross_klein_egal(self, tmp_path, monkeypatch):
        terms = self._terms(tmp_path, monkeypatch, ["quastel"], {"Kim Quastel"})
        assert "Quastel" not in terms

    def test_kommentare_und_leerzeilen(self, tmp_path, monkeypatch):
        terms = self._terms(
            tmp_path, monkeypatch, ["# nur ein Hinweis", "", "  Quastel  "], {"Kim Quastel"})
        assert "Quastel" not in terms

    def test_ohne_datei_aendert_sich_nichts(self, tmp_path, monkeypatch):
        import tools.privacy_check as pc

        monkeypatch.setattr(pc, "ALLOW_TERMS", str(tmp_path / "gibtsnicht"))
        monkeypatch.setattr(pc, "EXTRA_TERMS", str(tmp_path / "auchnicht"))
        terms = set(pc.terms_from({"Kim Quastel"}))
        assert {"Kim Quastel", "Quastel"} <= terms

    def test_die_liste_selbst_wird_nie_geprueft(self):
        import tools.privacy_check as pc

        assert pc.ALLOW_TERMS in pc.SKIP_FILES


class TestTextPruefung:
    """`--text` fuer Issue- und PR-Texte.

    Der Commit-Hook sieht sie nie: sie gehen per `gh` direkt an GitHub, und
    bei einem oeffentlichen Repository sind sie oeffentlich, sobald sie
    entstehen. Am 27.10.2026 stand so ein echter Name in einem Issue-Text,
    waehrend Code und Commits sauber waren.

    Nachtraegliches Pruefen hilft dort nicht -- ein veroeffentlichter Text
    steht auch nach dem Bearbeiten noch in der Versionsgeschichte des Issues.
    Darum muss die Pruefung **vor** dem Absenden greifen, und darum ist der
    Rueckgabewert das Wesentliche: `tools/gh-privat` entscheidet daran, ob es
    `gh` ueberhaupt aufruft.
    """

    def _lauf(self, tmp_path, monkeypatch, inhalt, namen=("Erfundene Person",)):
        datei = tmp_path / "text.md"
        datei.write_text(inhalt, encoding="utf-8")
        monkeypatch.setattr(privacy_check, "names_from_index",
                            lambda *a, **k: (list(namen), "Test"))
        monkeypatch.setattr(privacy_check, "extra_terms", lambda *a, **k: set())
        monkeypatch.setattr(sys, "argv", ["pv", "--text", str(datei)])
        return privacy_check.main()

    def test_name_im_text_sperrt(self, tmp_path, monkeypatch, capsys):
        rc = self._lauf(tmp_path, monkeypatch,
                        "Gemessen an der Gruppe Erfundene Person.\n")
        assert rc == 1, "ein Fund muss != 0 liefern, sonst sendet der Vorbau trotzdem"
        assert "Bitte umformulieren" in capsys.readouterr().out

    def test_sauberer_text_geht_durch(self, tmp_path, monkeypatch):
        rc = self._lauf(tmp_path, monkeypatch,
                        "Gemessen an der groessten Gruppe.\n")
        assert rc == 0

    def test_teil_eines_wortes_ist_kein_treffer(self, tmp_path, monkeypatch):
        """Wortgrenzen: sonst meldet jeder Dateiname mit einer Silbe darin."""
        rc = self._lauf(tmp_path, monkeypatch, "Erfundenes Verfahren.\n")
        assert rc == 0


def test_worktree_nimmt_die_liste_des_urspruenglichen_checkouts(tmp_path, monkeypatch):
    """Ohne Qdrant greift im Worktree die Liste des ursprünglichen Checkouts.

    Sie ist nicht versioniert und fehlt darum in jedem `git worktree add`.
    Unter Windows-Git mit Windows-Python (ohne `qdrant_client`) lief die
    Namenspruefung dort sonst still nur auf Muster.
    """
    import builtins
    import shutil
    import subprocess

    import pytest

    if not shutil.which("git"):
        pytest.skip("git fehlt")
    main, wt = tmp_path / "main", tmp_path / "wt"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(git + ["init", "-q", str(main)], check=True)
    subprocess.run(git + ["-C", str(main), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(git + ["-C", str(main), "worktree", "add", "-q", str(wt)], check=True)
    (main / privacy_check.DENYLIST).write_text("# Kopf\nErfundene Person\n", encoding="utf-8")

    echt = builtins.__import__

    def ohne_qdrant(name, *a, **k):
        if name.startswith("qdrant_client"):
            raise ImportError(name)
        return echt(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", ohne_qdrant)
    monkeypatch.chdir(wt)
    names, source = privacy_check.names_from_index()
    assert names == {"Erfundene Person"}
    assert "(Index nicht erreichbar)" in source


def test_git_fehler_ist_kein_nichts_zu_pruefen(tmp_path, monkeypatch, capsys):
    """Scheitert Git, sperrt die Pruefung, statt still Exit 0 zu melden.

    Ein unter Windows angelegter Worktree hat in `.git` einen `D:/`-Pfad; in
    WSL scheitert dort `git ls-files`. Bis 09.12.2026 hiess das "Nichts zu
    prüfen." und Exit 0 -- auch als pre-commit-Hook.
    """
    (tmp_path / ".git").write_text("gitdir: /gibt/es/nicht\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(privacy_check, "names_from_index", lambda url=None: (set(), ""))
    for staged in ([], ["--staged"]):
        monkeypatch.setattr(sys, "argv", ["privacy_check", *staged])
        assert privacy_check.main() == 2
        assert "nichts geprüft" in capsys.readouterr().out


def test_worktree_nimmt_auch_erlaubte_und_eigene_begriffe_mit(tmp_path, monkeypatch):
    """`.privacy-allow` und `.privacy-terms` gelten auch im Worktree.

    Bis 09.12.2026 fiel nur die Namensliste auf den urspruenglichen Checkout
    zurueck. Im Worktree meldete die Pruefung darum 21 Alltagswoerter, die der
    Checkout erlaubt -- und eigene Begriffe haette sie dort nicht gesucht.
    """
    import shutil
    import subprocess

    import pytest

    if not shutil.which("git"):
        pytest.skip("git fehlt")
    main, wt = tmp_path / "main", tmp_path / "wt"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(git + ["init", "-q", str(main)], check=True)
    subprocess.run(git + ["-C", str(main), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(git + ["-C", str(main), "worktree", "add", "-q", str(wt)], check=True)
    (main / privacy_check.ALLOW_TERMS).write_text("Quastel\n", encoding="utf-8")
    (main / privacy_check.EXTRA_TERMS).write_text("Erfundene Gasse\n", encoding="utf-8")

    monkeypatch.chdir(wt)
    terms = set(privacy_check.terms_from({"Kim Quastel"}))
    assert "Quastel" not in terms
    assert {"Kim Quastel", "Erfundene Gasse"} <= terms


def test_bericht_bricht_in_cp1252_nicht_ab(tmp_path, monkeypatch):
    """Ein Fundtext mit "→" darf den Bericht unter Windows nicht abbrechen.

    Windows-Python schreibt in eine Pipe mit cp1252; bis 09.12.2026 endete
    der Bericht dort mit UnicodeEncodeError mitten in den Fundstellen.
    """
    import io

    datei = tmp_path / "text.md"
    datei.write_text("Erfundene Person → Ziel\n", encoding="utf-8")
    roh = io.BytesIO()
    strom = io.TextIOWrapper(roh, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", strom)
    monkeypatch.setattr(privacy_check, "names_from_index",
                        lambda *a, **k: ({"Erfundene Person"}, "Test"))
    monkeypatch.setattr(privacy_check, "extra_terms", lambda *a, **k: set())
    monkeypatch.setattr(sys, "argv", ["pv", "--text", str(datei)])
    assert privacy_check.main() == 1
    strom.flush()
    assert b"Bitte umformulieren." in roh.getvalue()
