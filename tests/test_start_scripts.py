"""Die Startskripte, soweit sie Logik haben: die Override-Datei.

Alles andere in start.sh / start.ps1 ist Ablauf gegen Docker und den
Browser -- das prueft nur die Testmaschine. Aber welche Ordner *beschreibbar*
in den Container kommen, ist die Grenze, die der Kernel zieht, und die darf
nicht an einem Tippfehler im Skript haengen: nur aktive Quellen, nur
existierende, nur unterhalb der eingebundenen Orte, nie ein Ort selbst.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _bash() -> str | None:
    return shutil.which("bash")


def _powershell() -> str | None:
    # Unter WSL liegt Windows PowerShell per Interop im PATH; sonst nirgends.
    return shutil.which("powershell.exe") or shutil.which("powershell")


@pytest.mark.skipif(not _bash(), reason="bash fehlt")
class TestStartSh:
    def _emit(self, sources: Path, gpu: str, roots: list[Path]) -> str:
        out = subprocess.run(
            [_bash(), str(ROOT / "start.sh"), "--emit-override", str(sources), gpu, *map(str, roots)],
            capture_output=True, text=True, check=True, cwd=str(ROOT),
        )
        return out.stdout

    def test_nur_aktive_existierende_quellen_unter_den_orten_werden_beschreibbar(self, tmp_path):
        home = tmp_path / "home"
        media = tmp_path / "media"
        (home / "x" / "Bilder").mkdir(parents=True)
        (media / "usb").mkdir(parents=True)
        (home / "x" / "Alt$neu").mkdir()
        src = tmp_path / "sources.txt"
        src.write_text("\n".join([
            "# Kopf",
            f"/host{home}/x/Bilder      # 12 Bilder",
            f"/host{home}/x/Alt$neu",           # Compose liest $neu als Variable
            f"-/host{home}/x/Bilder/Screens",   # Ausschluss: kein Schreibrecht noetig
            f"#/host{media}/usb",               # stillgelegt
            f"/host{home}/x/gibtsnicht",        # existiert nicht
            "/host/nirgends/x",                 # ausserhalb der Orte
            f"/host{home}",                     # ein Ort selbst: nie ganz beschreibbar
            "/mnt/photo/alt",                   # alter Stil ohne /host
        ]) + "\n", encoding="utf-8")
        yaml = self._emit(src, "0", [home, media])
        assert yaml.count("read_only: true") == 2
        assert f'source: "{home}"' in yaml and f'target: "/host{home}"\n' in yaml
        rw = [l.strip() for l in yaml.splitlines() if l.strip().startswith("source:")]
        assert rw == [f'source: "{home}"', f'source: "{media}"', f'source: "{home}/x/Bilder"',
                      f'source: "{home}/x/Alt$$neu"']
        assert f'target: "/host{home}/x/Alt$$neu"\n' in yaml
        assert "nvidia" not in yaml

    def test_doppelpunkt_und_anfuehrungszeichen_im_pfad_bleiben_gueltiges_yaml(self, tmp_path):
        """Ungequotet las YAML ``Teil 1: Anfang`` als Schluessel, und ein ``"``
        im Pfad beendete den Wert -- beides legte den ganzen Verbund lahm."""
        yaml_mod = pytest.importorskip("yaml")
        home = tmp_path / "home"
        namen = ["Teil 1: Anfang", 'Zitat "x"', "Rueck\\strich"]
        for n in namen:
            (home / n).mkdir(parents=True)
        src = tmp_path / "sources.txt"
        src.write_text("".join(f"/host{home}/{n}\n" for n in namen), encoding="utf-8")
        d = yaml_mod.safe_load(self._emit(src, "0", [home]))
        vols = d["services"]["api"]["volumes"]
        assert [v["source"] for v in vols] == [str(home)] + [f"{home}/{n}" for n in namen]
        assert [v["target"] for v in vols] == [f"/host{v['source']}" for v in vols]

    def test_gpu_reservierung_nur_auf_wunsch_und_dann_fuer_beide(self, tmp_path):
        """Ollama fuer die Beschreibungen, die API fuer Gesichter und CLIP --
        wer eine Karte hat, soll sie fuer beides nutzen koennen."""
        src = tmp_path / "sources.txt"
        src.write_text("", encoding="utf-8")
        mit = self._emit(src, "1", [tmp_path])
        assert mit.count("driver: nvidia") == 2
        assert mit.index("  ollama:") < mit.index("  api:") < mit.index("    volumes:")
        assert "driver: nvidia" not in self._emit(src, "0", [tmp_path])


@pytest.mark.skipif(not _powershell(), reason="Windows PowerShell fehlt")
class TestStartPs1:
    def _emit(self, sources: Path, out: Path, drives: str, gpu: bool = False, lan: str = "") -> str:
        # WSL reicht Umgebungsvariablen nur an Windows-Programme weiter, die in
        # WSLENV stehen -- sonst kaeme der Schalter nie an.
        env = {**os.environ, "PHOTOVAULT_TEST_GPU": "1" if gpu else "", "PHOTOVAULT_TEST_LAN": lan,
               "WSLENV": (os.environ.get("WSLENV", "") + ":PHOTOVAULT_TEST_GPU:PHOTOVAULT_TEST_LAN").strip(":")}
        win = lambda p: _to_windows(p)
        subprocess.run(
            [_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", win(ROOT / "start.ps1"),
             "-EmitOverride", win(sources), "-OutFile", win(out), "-Drives", drives],
            capture_output=True, text=True, check=True, env=env,
        )
        return out.read_text(encoding="utf-8")

    def test_laufwerke_lesend_gewaehlte_ordner_beschreibbar(self, tmp_path):
        src = tmp_path / "sources.txt"
        src.write_text("\n".join([
            "/host/d/Fotos/Alben   # 4812 Bilder",
            "/host/d/Alt$neu",
            "-/host/d/Fotos/Alben/Screenshots",
            "#/host/c/still",
            "/host/c/Users/x/Bilder M\u00fcller",
            "/host/e",              # ganzes Laufwerk: nein
            "/mnt/photo/alt",
        ]) + "\n", encoding="utf-8")
        out = tmp_path / "override.yml"
        yaml = self._emit(src, out, "C,D")
        assert out.read_bytes()[:3] != b"\xef\xbb\xbf"   # kein BOM
        assert yaml.count("read_only: true") == 2
        assert 'source: "C:/"' in yaml and "target: /host/c\n" in yaml
        assert 'source: "D:/Fotos/Alben"' in yaml and "target: /host/d/Fotos/Alben" in yaml
        assert 'source: "C:/Users/x/Bilder M\u00fcller"' in yaml
        assert 'source: "D:/Alt$$neu"' in yaml and "target: /host/d/Alt$$neu" in yaml
        assert "Screenshots" not in yaml and "still" not in yaml and "E:/" not in yaml
        assert "nvidia" not in yaml

    def test_heimnetz_nur_auf_wunsch_und_nur_der_eingang_mit_passwort(self, tmp_path):
        src = tmp_path / "sources.txt"
        src.write_text("", encoding="utf-8")
        assert "ports:" not in self._emit(src, tmp_path / "a.yml", "C")
        an = self._emit(src, tmp_path / "b.yml", "C", lan="8044")
        assert '- "0.0.0.0:8044:8001"' in an and 'PHOTOVAULT_LAN_PORT: "8044"' in an and ":8000" not in an

    def test_gpu_reservierung_nur_mit_gemessener_karte_und_dann_fuer_beide(self, tmp_path):
        src = tmp_path / "sources.txt"
        src.write_text("", encoding="utf-8")
        mit = self._emit(src, tmp_path / "a.yml", "C", gpu=True)
        assert mit.count("driver: nvidia") == 2
        assert mit.index("  ollama:") < mit.index("  api:") < mit.index("    volumes:")
        assert "driver: nvidia" not in self._emit(src, tmp_path / "b.yml", "C", gpu=False)


@pytest.mark.skipif(not _bash(), reason="bash fehlt")
@pytest.mark.parametrize("have, kopie, erwartet", [
    ("qdrant/qdrant:v1.18.3", "0", ["ok", "QI="]),
    # Ohne Sicherung kein Umzug: die alte Fassung bleibt gesetzt.
    ("qdrant/qdrant:v1.18.3", "1", ["bad", "QI=qdrant/qdrant:v1.18.3"]),
    ("qdrant/qdrant:neu", "1", ["QI="]),  # kein Wechsel, nichts zu tun
])
def test_vor_einem_qdrant_wechsel_wird_gesichert(have, kopie, erwartet):
    skript = f"""
say() {{ :; }}; ok() {{ echo ok; }}; bad() {{ echo bad; }}
compose() {{ case "$1" in ps) echo c1;; config) echo qdrant/qdrant:neu;; esac; }}
docker() {{ case "$1" in inspect) echo {have};; run) return {kopie};; esac; }}
eval "$(sed -n '/^qdrant_sichern() {{/,/^}}/p' start.sh | tr -d '\r')"
unset QDRANT_IMAGE; qdrant_sichern; echo "QI=$QDRANT_IMAGE"
"""
    out = subprocess.run([_bash(), "-c", skript], capture_output=True, text=True,
                         check=True, cwd=str(ROOT))
    assert out.stdout.split() == erwartet


@pytest.mark.skipif(not _bash(), reason="bash fehlt")
@pytest.mark.parametrize("docker_exit, schalter, erwartet", [
    ("0", "1", "24576"),
    ("1", "1", "0"),      # Karte da, aber Docker sieht sie nicht
    ("0", "0", "0"),      # PHOTOVAULT_GPU=0
])
def test_wizard_bekommt_nur_speicher_den_docker_nutzen_kann(tmp_path, docker_exit, schalter, erwartet):
    env = tmp_path / "env"
    env.write_text(f"PHOTOVAULT_GPU={schalter}\nGPU_VRAM_MB=7\n", encoding="utf-8")
    skript = f"""
say() {{ :; }}; warn() {{ :; }}; uname() {{ echo Linux; }}
vram_mb() {{ echo 24576; }}; driver_major() {{ echo 590; }}
docker() {{ echo "GPU 0: x"; return {docker_exit}; }}
ENV_FILE="{env}"; MIN_DRIVER=580
eval "$(tr -d '\r' < start.sh | sed -n '/^set_env() {{/,/^if \\[ "$api_gpu"/p' | sed '$d')"
"""
    subprocess.run([_bash(), "-c", skript], capture_output=True, text=True, check=True, cwd=str(ROOT))
    assert f"GPU_VRAM_MB={erwartet}\n" in env.read_text(encoding="utf-8")


def test_start_ps1_traegt_den_speicher_erst_nach_der_docker_probe_ein():
    text = (ROOT / "start.ps1").read_text(encoding="utf-8")
    assert text.index("-not (Test-DockerGpu)") < text.index('Set-EnvValue "GPU_VRAM_MB"')


def _to_windows(p: Path) -> str:
    """Unter WSL braucht powershell.exe Windows-Pfade; sonst ist der Pfad schon einer."""
    s = str(p)
    if s.startswith("/mnt/") and len(s) > 6 and s[5].isalpha() and s[6] == "/":
        return f"{s[5].upper()}:{s[6:]}"
    if s.startswith("/") and shutil.which("wslpath"):
        try:
            return subprocess.run(["wslpath", "-w", s], capture_output=True, text=True, check=True).stdout.strip()
        except Exception:
            return s
    return s


def _erste_env(skript: str, muster: str) -> dict[str, str]:
    """Die Zeilen KEY=wert, die ein Startskript beim ersten Start in die .env schreibt."""
    import re

    text = (ROOT / skript).read_text(encoding="utf-8")
    return dict(re.findall(muster, text, flags=re.M))


def test_env_example_ist_die_env_der_startskripte():
    # Die Vorlage sagt von sich, sie zeige, was die Startskripte eintragen. Vom
    # 19.09. bis 11.12.2026 tat sie das nicht: sie nagelte OLLAMA_URL auf den
    # Host fest (der Wizard konnte die Adresse dann nicht aendern), waehrend die
    # Skripte laengst das Ollama aus dem Buendel einschalteten. Niemand merkt
    # das, solange alle ueber start.bat kommen.
    sh = _erste_env("start.sh", r'^\s+echo "([A-Z_]+)=([^"]*)"$')
    ps = _erste_env("start.ps1", r'^\s+"([A-Z_]+)=([^"]*)",?$')
    vorlage = {}
    for zeile in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if zeile and not zeile.startswith("#"):
            key, _, wert = zeile.partition("=")
            vorlage[key] = wert
    assert sh.keys() == ps.keys() == vorlage.keys()
    # Ports waehlen die Skripte frei ($api, $qd, $ol); alles andere ist fest.
    fest = {k: v for k, v in sh.items() if not v.startswith("$")}
    assert fest == {k: vorlage[k] for k in fest} == {k: ps[k] for k in fest}
    assert "COMPOSE_PROFILES" in fest
    # Die Ports der Vorlage sind die, bei denen die Skripte zu suchen anfangen.
    # Sonst passt `cp .env.example .env` nicht zu Compose-Vorgaben und README.
    import re

    sh_text = (ROOT / "start.sh").read_text(encoding="utf-8")
    ps_text = (ROOT / "start.ps1").read_text(encoding="utf-8")
    for key, wert in sh.items():
        if not wert.startswith("$"):
            continue
        var = wert[1:]
        sh_start = re.search(rf'\b{var}="\$\(free_port (\d+)\)"', sh_text)
        ps_start = re.search(rf"\${var} = Get-FreePort (\d+)", ps_text)
        assert sh_start and ps_start, key
        assert vorlage[key] == sh_start.group(1) == ps_start.group(1), key


@pytest.mark.skipif(not _powershell(), reason="Windows PowerShell fehlt")
def test_ps1_ein_einzelner_ordner_zaehlt_als_ordner():
    """PowerShell 5.1 packt eine Liste mit einem Eintrag aus, und das Objekt darin
    hat kein `.Count`: mit genau einem Fotoordner meldete start.bat "keine Ordner",
    und die Einrichtung wartete vergeblich auf den Neustart."""
    import re

    text = (ROOT / "start.ps1").read_text(encoding="utf-8")
    zuweisungen = re.findall(r"^\$chosen = (.*Write-Override.*)$", text, flags=re.M)
    assert len(zuweisungen) == 2
    for ausdruck in zuweisungen:
        code = ("function Write-Override { $c = @([pscustomobject]@{ Host = 'x' }); return $c }; "
                f"$chosen = {ausdruck}; $chosen.Count")
        out = subprocess.run([_powershell(), "-NoProfile", "-Command", code],
                             capture_output=True, text=True, check=True)
        assert out.stdout.strip() == "1"


DOCKER_ATTRAPPE = """#!/usr/bin/env bash
# Images sind Dateien unter $LAGER: Name -> Kennung.
datei() { echo "$LAGER/$(printf '%s' "$1" | tr '/:' '__')"; }
echo "$*" >> "$LAGER/aufrufe"
case "$*" in
  "compose config --images api") echo "ghcr.io/crack666/photovault:$(grep '^PHOTOVAULT_IMAGE_TAG=' .env | cut -d= -f2)" ;;
  "compose pull api") [ -f "$LAGER/registry" ] || exit 1; cp "$LAGER/registry" "$(datei ghcr.io/crack666/photovault:latest)" ;;
  "compose build api") exit 1 ;;
  "image inspect"*) f="$(datei "${@: -1}")"; [ -f "$f" ] && cat "$f" ;;
  "tag "*) cp "$(datei "$2")" "$(datei "$3")" ;;
  "rmi "*) rm "$(datei "$2")" ;;
esac
"""


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="braucht Linux")
class TestFassungen:
    """Laden, ohne Internet starten, zurueck und wieder nach vorn -- mit einer
    Attrappe statt Docker."""

    @pytest.fixture
    def lauf(self, tmp_path):
        repo, bin_, lager, home = (tmp_path / n for n in ("repo", "bin", "lager", "home"))
        for d in (repo, bin_, lager, home):
            d.mkdir()
        text = (ROOT / "start.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
        (repo / "start.sh").write_text(text, encoding="utf-8", newline="\n")
        stumm = "#!/usr/bin/env bash\nexit 0\n"
        for name, inhalt in {"docker": DOCKER_ATTRAPPE, "xdg-open": stumm, "open": stumm,
                             "nvidia-smi": "#!/usr/bin/env bash\nexit 1\n",
                             "curl": '#!/usr/bin/env bash\necho \'{"setup":{"step":"done"}}\'\n'}.items():
            (bin_ / name).write_text(inhalt, encoding="utf-8", newline="\n")
            (bin_ / name).chmod(0o755)

        def start(*args):
            out = subprocess.run([_bash(), "start.sh", *args], cwd=repo, capture_output=True, text=True,
                                 env={"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(home), "USER": "niemand",
                                      "LAGER": str(lager)})
            return out.returncode, out.stdout

        start.registry = lambda kennung: (lager / "registry").write_text(kennung)
        start.offline = lambda: (lager / "registry").unlink()
        start.tag = lambda: dict(z.split("=", 1) for z in (repo / ".env").read_text().splitlines()
                                 if "=" in z and z[0] != "#")["PHOTOVAULT_IMAGE_TAG"]
        start.vorher = lambda: (lager / "ghcr.io_crack666_photovault_vorher").read_text()
        return start

    def test_ohne_internet_startet_die_vorhandene_fassung(self, lauf):
        assert lauf()[0] == 1                    # nichts da, nichts erreichbar
        lauf.registry("eins")
        assert lauf()[0] == 0
        lauf.offline()
        code, text = lauf()
        assert code == 0 and "vorhandenen Fassung" in text

    def test_zurueck_bleibt_bis_aktuell(self, lauf):
        lauf.registry("eins")
        lauf()
        assert lauf("zurueck")[0] == 1           # noch kein Update gewesen
        lauf.registry("zwei")
        assert "zurueck" in lauf()[1]
        assert lauf.vorher() == "eins"
        assert lauf("zurueck")[0] == 0 and lauf.tag() == "vorher"
        assert lauf()[0] == 0 and lauf.tag() == "vorher"      # Doppelklick aktualisiert nicht wieder
        assert lauf("aktuell")[0] == 0 and lauf.tag() == "latest"
        assert lauf.vorher() == "eins"


def test_start_sh_kommt_mit_bash_3_2_aus():
    """macOS bringt bash 3.2 mit. Mit `mapfile` brach start.sh dort ab, bevor ein
    Ordner eingebunden war (nachgestellt 25.12.2026 im Image bash:3.2)."""
    import re

    code = "\n".join(z.split("#", 1)[0] for z in (ROOT / "start.sh").read_text(encoding="utf-8").splitlines())
    assert not re.search(r"\b(mapfile|readarray|declare -A|local -A)\b|\$\{\w+(,,|\^\^)", code)
