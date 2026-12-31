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


def _ps_funktionen(namen: list[str], code: str, tmp_path: Path) -> str:
    """Einzelne Funktionen aus start.ps1 laufen lassen, ohne das Skript zu starten.

    Docker und alles andere, was wirkt, ersetzt `code` durch eigene Funktionen.
    """
    liste = ",".join(f"'{n}'" for n in namen)
    datei = tmp_path / "probe.ps1"
    datei.write_text("\ufeff" + f"""
try {{ [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) }} catch {{ Write-Verbose "ohne Konsole" }}
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{_to_windows(ROOT / "start.ps1")}', [ref]$null, [ref]$null)
$fns = $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in @({liste}) }}, $true)
foreach ($f in $fns) {{ Invoke-Expression $f.Extent.Text }}
function Say($m) {{ Write-Host "say $m" }}
function Ok($m) {{ Write-Host "ok $m" }}
function Warn($m) {{ Write-Host "warn $m" }}
function Bad($m) {{ Write-Host "bad $m" }}
{code}
""", encoding="utf-8")
    out = subprocess.run([_powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _to_windows(datei)],
                         capture_output=True, encoding="utf-8", errors="replace")
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout.replace("\r\n", "\n")


#: (Freigabe eingetragen?, klappt es mit NAS?, klappt es ohne?) -> (Ergebnis, Versuche)
NAS_FAELLE = [
    (True, True, True, "ja", ["nas"]),
    (True, False, True, "ja", ["nas", "ohne"]),       # NAS aus oder Passwort falsch
    (True, False, False, "nein", ["nas", "ohne"]),    # es lag an etwas anderem
    (False, False, False, "nein", ["ohne"]),           # keine Freigabe: kein zweiter Versuch
]


class TestFreigabeKlemmt:
    """Ein falsches NAS-Passwort legte PhotoVault still, und zwar bei jedem Start
    wieder: ohne Container keine Seite, auf der man es berichtigen kann."""

    @pytest.mark.skipif(not _bash(), reason="bash fehlt")
    @pytest.mark.parametrize("eingetragen, mit, ohne, ergebnis, versuche", NAS_FAELLE)
    def test_sh(self, tmp_path, eingetragen, mit, ohne, ergebnis, versuche):
        (tmp_path / "nas.yml").write_text("type: cifs\n" if eingetragen else "services: {}\n", encoding="utf-8")
        (tmp_path / "env").write_text(f"COMPOSE_FILE={'x:data/nas-volumes.yml' if eingetragen else 'x'}\n", encoding="utf-8")
        skript = f"""
say() {{ :; }}; warn() {{ :; }}
NAS_FILE="{tmp_path}/nas.yml"; ENV_FILE="{tmp_path}/env"
compose() {{ echo "$*" >> "{tmp_path}/args"
  if grep -q nas-volumes "$ENV_FILE"; then echo nas; return {int(not mit)}; else echo ohne; return {int(not ohne)}; fi; }}
eval "$(tr -d '\\r' < start.sh | sed -n '/^set_env() {{/,/^}}/p;/^set_compose_files() {{/,/^}}/p;/^verbund_starten() {{/,/^}}/p')"
if verbund_starten --no-build; then echo ja; else echo nein; fi
"""
        out = subprocess.run([_bash(), "-c", skript], capture_output=True, text=True, check=True, cwd=str(ROOT))
        assert out.stdout.split() == [*versuche, ergebnis]
        assert set((tmp_path / "args").read_text().splitlines()) == {"up -d --no-build"}

    @pytest.mark.skipif(not _powershell(), reason="Windows PowerShell fehlt")
    @pytest.mark.parametrize("eingetragen, mit, ohne, ergebnis, versuche", NAS_FAELLE)
    def test_ps1(self, tmp_path, eingetragen, mit, ohne, ergebnis, versuche):
        (tmp_path / "nas.yml").write_text("type: cifs\n" if eingetragen else "services: {}\n", encoding="utf-8")
        out = _ps_funktionen(["Set-ComposeFiles", "Start-Verbund"], f"""
$NasFile = '{_to_windows(tmp_path / "nas.yml")}'
$script:files = '{"nas-volumes" if eingetragen else ""}'
function Set-EnvValue($k, $v) {{ if ($k -eq 'COMPOSE_FILE') {{ $script:files = $v }} }}
function Compose {{ Write-Host "args $args"
  if ($script:files -match 'nas-volumes') {{ Write-Host 'try nas'; $global:LASTEXITCODE = {int(not mit)} }}
  else {{ Write-Host 'try ohne'; $global:LASTEXITCODE = {int(not ohne)} }} }}
$r = Start-Verbund @('--no-build')
if ($r -eq $true) {{ Write-Host 'try ja' }} else {{ Write-Host 'try nein' }}
""", tmp_path)
        zeilen = out.splitlines()
        assert [z[4:] for z in zeilen if z.startswith("try ")] == [*versuche, ergebnis]
        assert {z for z in zeilen if z.startswith("args ")} == {"args up -d --no-build"}


class TestPortSpaeterBelegt:
    """Beim ersten Start war 11434 frei, danach hat jemand Ollama selbst installiert:
    `compose up` scheiterte ab da jedes Mal."""

    FAELLE = [       # (belegte Ports, davon eigene) -> OLLAMA_PORT danach
        ([], [], "11434"),
        ([11434], [11434], "11434"),              # unser eigener Container laeuft
        ([11434, 11435], [], "11436"),
    ]

    @pytest.mark.skipif(not _bash(), reason="bash fehlt")
    @pytest.mark.parametrize("belegt, eigene, danach", FAELLE)
    def test_sh(self, tmp_path, belegt, eigene, danach):
        env = tmp_path / "env"
        env.write_text("API_PORT=8000\nOLLAMA_PORT=11434\n", encoding="utf-8")
        skript = f"""
warn() {{ echo "$*"; }}; ENV_FILE="{env}"
docker() {{ case "$*" in {' '.join(f'*publish={p}*) echo c1 ;;' for p in eigene)} *publish=*) : ;; esac; }}
eval "$(tr -d '\\r' < start.sh | sed -n '/^free_port() /p;/^env_value() /p;/^set_env() {{/,/^}}/p;/^port_pruefen() {{/,/^}}/p')"
port_free() {{ case " {' '.join(map(str, belegt))} " in *" $1 "*) return 1 ;; esac; return 0; }}
port_pruefen OLLAMA_PORT 11434 "das mitgelieferte Ollama"
"""
        out = subprocess.run([_bash(), "-c", skript], capture_output=True, text=True, check=True, cwd=str(ROOT))
        assert env.read_text() == f"API_PORT=8000\nOLLAMA_PORT={danach}\n"
        assert bool(out.stdout) == (danach != "11434")

    @pytest.mark.skipif(not _powershell(), reason="Windows PowerShell fehlt")
    @pytest.mark.parametrize("belegt, eigene, danach", FAELLE)
    def test_ps1(self, tmp_path, belegt, eigene, danach):
        env = tmp_path / "env"
        env.write_text("API_PORT=8000\nOLLAMA_PORT=11434\n", encoding="utf-8")
        eigen = " ".join(f"if (\"$args\" -match 'publish={p}') {{ 'c1' }}" for p in eigene)
        out = _ps_funktionen(["Read-EnvFile", "Set-EnvValue", "Get-FreePort", "Test-OwnPort", "Repair-Port"], f"""
$EnvFile = '{_to_windows(env)}'
function docker {{ {eigen} }}
function Test-PortFree([int]$Port) {{ return $Port -notin @({','.join(map(str, belegt))}) }}
Repair-Port 'OLLAMA_PORT' 11434 'das mitgelieferte Ollama'
""", tmp_path)
        assert env.read_text().split() == ["API_PORT=8000", f"OLLAMA_PORT={danach}"]
        assert ("warn" in out) == (danach != "11434")


@pytest.mark.skipif(not _powershell(), reason="Windows PowerShell fehlt")
class TestFremderWindowsPc:
    def test_ordner_mit_klammern_umlaut_und_leerzeichen(self, tmp_path):
        """`Set-Location` las "[neu]" als Suchmuster und blieb im falschen Ordner."""
        repo = tmp_path / "Bilder für Früher & später [neu] (1)"
        repo.mkdir()
        shutil.copy(ROOT / "start.ps1", repo / "start.ps1")
        out = _ps_funktionen([], f"""
function docker {{ Write-Host "docker $args in $((Get-Location).ProviderPath)" }}
& '{_to_windows(repo / "start.ps1")}' status
""", tmp_path)
        assert f"docker compose ps in {_to_windows(repo)}\n" in out

    def test_umlaute_in_der_env_ueberleben_den_start(self, tmp_path):
        env = tmp_path / "env"
        env.write_text("# Für mich\nPHOTOVAULT_UPLOAD_DIR=/host/d/Bilder für später\nAPI_PORT=8000\n", encoding="utf-8")
        _ps_funktionen(["Read-EnvFile", "Set-EnvValue"], f"""
$EnvFile = '{_to_windows(env)}'
Set-EnvValue 'API_PORT' '8001'
Set-EnvValue 'NEU' (Read-EnvFile)['PHOTOVAULT_UPLOAD_DIR']
""", tmp_path)
        assert env.read_bytes()[:3] != b"\xef\xbb\xbf"
        assert env.read_text(encoding="utf-8").splitlines() == [
            "# Für mich", "PHOTOVAULT_UPLOAD_DIR=/host/d/Bilder für später", "API_PORT=8001",
            "NEU=/host/d/Bilder für später"]

    def test_gesperrte_laufwerke_bleiben_draussen(self, tmp_path):
        out = _ps_funktionen(["Get-FixedDrives"], """
function Get-CimInstance { [pscustomobject]@{ DeviceID = 'D:'; FileSystem = 'NTFS' }
  [pscustomobject]@{ DeviceID = 'E:'; FileSystem = $null }; [pscustomobject]@{ DeviceID = 'C:'; FileSystem = 'NTFS' } }
Write-Host ((Get-FixedDrives) -join ',')
""", tmp_path)
        assert out.strip() == "C,D"

    @pytest.mark.parametrize("namen, eigene", [
        (None, False),                              # WSL nie benutzt: kein Schluessel
        ([], False),
        (["docker-desktop"], False),
        (["docker-desktop", "Ubuntu"], True),
    ])
    def test_wsl_wird_nur_gefragt_wenn_es_ein_linux_gibt(self, tmp_path, namen, eigene):
        """Ohne WSL wartet wsl.exe eine Minute auf eine Taste, die niemand sieht."""
        punkte = "\n".join(
            f"$o = [pscustomobject]@{{}}; $o | Add-Member ScriptMethod GetValue {{ '{n}' }}; $o" for n in namen or [])
        out = _ps_funktionen(["Test-WslDistro"], f"""
function Test-Path {{ return ${str(namen is not None).lower()} }}
function Get-ChildItem {{ {punkte} }}
Write-Host (Test-WslDistro)
""", tmp_path)
        assert out.strip() == str(eigene)


def test_start_bat_sagt_wenn_die_zip_nicht_entpackt_ist():
    """Aus der ZIP heraus gestartet, legt der Explorer nur start.bat in den Temp-Ordner."""
    text = (ROOT / "start.bat").read_text(encoding="ascii")
    assert text.index('if not exist "%~dp0start.ps1"') < text.index("powershell.exe -NoProfile")


@pytest.mark.skipif(not _bash(), reason="bash fehlt")
@pytest.mark.parametrize("vorher, aussetzer, versuche, bau", [
    ("", 2, 3, False),       # erstes Mal, zwei Aussetzer: der dritte Versuch klappt
    ("", 9, 3, True),
    ("alt", 9, 1, False),    # etwas ist da: nicht warten, damit starten
])
def test_erster_download_ueberlebt_einen_aussetzer(tmp_path, vorher, aussetzer, versuche, bau):
    skript = f"""
say() {{ :; }}; warn() {{ :; }}; ok() {{ :; }}; bad() {{ :; }}; sleep() {{ :; }}
api_gpu=0; IMAGE_REPO=x
docker() {{ [ "$1 $2" = "image inspect" ] && echo "{vorher}"; return 0; }}
compose() {{ case "$1" in config) echo photovault:latest ;; build) echo bau >> "{tmp_path}/a" ;;
  pull) echo pull >> "{tmp_path}/a"; [ "$(grep -c pull "{tmp_path}/a")" -gt {aussetzer} ] ;; esac; }}
eval "$(tr -d '\\r' < start.sh | sed -n '/^update_image() {{/,/^}}/p')"
update_image
"""
    subprocess.run([_bash(), "-c", skript], capture_output=True, text=True, check=True, cwd=str(ROOT))
    assert (tmp_path / "a").read_text().split() == ["pull"] * versuche + ["bau"] * bau
