"""start-local.sh: die Maschineneinstellungen kommen an, und `stop` trifft nur PhotoVault."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    not shutil.which("bash") or not Path("/proc/self/cwd").exists(), reason="braucht Linux")


def _repo(tmp_path: Path) -> Path:
    d = tmp_path / "repo"
    d.mkdir()
    text = (ROOT / "start-local.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    (d / "start-local.sh").write_text(text, encoding="utf-8", newline="\n")
    return d


def _umgebung(tmp_path: Path, runtime: str) -> dict:
    home = tmp_path / "home"
    (home / ".config/photovault").mkdir(parents=True)
    (home / ".config/photovault/runtime").write_bytes(runtime.encode())
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PHOTOVAULT_", "LITELLM", "OLLAMA", "QDRANT", "API_"))}
    return {**env, "HOME": str(home), "USER": "niemand", "AI_STACK_ENV": "/nirgends"}


def _kindumgebung(tmp_path: Path, runtime: str) -> dict:
    """Was ein Prozess erbt, den das Skript startet."""
    d = _repo(tmp_path)
    s = (d / "start-local.sh").read_text(encoding="utf-8")
    (d / "probe.sh").write_text(s[:s.index("ok()   {")] + "\nenv\n", encoding="utf-8")
    out = subprocess.run(["bash", "probe.sh"], cwd=d, env=_umgebung(tmp_path, runtime),
                         capture_output=True, text=True, check=True).stdout
    return dict(z.split("=", 1) for z in out.splitlines() if "=" in z)


def test_qdrant_adresse_kommt_beim_server_an(tmp_path):
    """Geprueft wurde die eingestellte Adresse, geschrieben auf localhost:6333."""
    env = _kindumgebung(tmp_path, "QDRANT_URL=http://127.0.0.1:7777\n")
    assert env.get("QDRANT_URL") == "http://127.0.0.1:7777"


def test_eigener_hostname_kommt_beim_server_an(tmp_path):
    """Die 403-Seite verweist auf `PHOTOVAULT_HOSTS`; aus der Datei kam es nie an."""
    env = _kindumgebung(tmp_path, "PHOTOVAULT_HOSTS=fotos.example.org\n")
    assert env.get("PHOTOVAULT_HOSTS") == "fotos.example.org"


def test_windows_zeilenenden_in_der_datei(tmp_path):
    env = _kindumgebung(tmp_path, "RUNTIME=local\r\nQDRANT_URL=http://127.0.0.1:7777\r\n")
    assert env.get("QDRANT_URL") == "http://127.0.0.1:7777"


def test_ollama_direkt_bekommt_keine_pool_namen(tmp_path):
    env = _kindumgebung(tmp_path, "PHOTOVAULT_LLM=ollama\nOLLAMA_URL=http://127.0.0.1:9\n")
    assert env.get("PHOTOVAULT_LLM") == "ollama" and env.get("OLLAMA_URL") == "http://127.0.0.1:9"
    assert "PHOTOVAULT_CAPTION_MODEL" not in env and "PHOTOVAULT_EMBED_MODEL" not in env


def test_stop_meint_keinen_fremden_server(tmp_path):
    """`uvicorn api.main:app` heisst in vielen Projekten so, und `stop` beendete sie
    alle. Gefragt wird nur, wen es treffen wuerde -- beendet wird hier nichts."""
    d = _repo(tmp_path)
    s = (d / "start-local.sh").read_text(encoding="utf-8")
    zeile = s[s.index("pids()"):s.index("# --- Voraussetzungen")]
    fremd = tmp_path / "anderes"
    fremd.mkdir()
    ruf = [sys.executable, "-c", "import time; time.sleep(60)", "uvicorn api.main:app"]
    eigener = subprocess.Popen(ruf, cwd=d)
    anderer = subprocess.Popen(ruf, cwd=fremd)
    try:
        time.sleep(0.5)
        out = subprocess.run(["bash", "-c", f"{zeile}\npids  # uvicorn api.main:app"], cwd=d,
                             capture_output=True, text=True).stdout
        assert out.split() == [str(eigener.pid)]
    finally:
        for p in (eigener, anderer):
            p.kill()
            p.wait()


def _tool(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    d = _repo(tmp_path)
    (d / "tools").mkdir()
    (d / "tools/__init__.py").write_text("")
    (d / "tools/probe.py").write_text(
        "import os, sys\n"
        "print(os.environ['LITELLM_MASTER_KEY'] == 'erfunden', os.environ['QDRANT_URL'], sys.argv[1:])\n"
        "sys.exit(3)\n")
    stack = tmp_path / "stack.env"
    stack.write_text('LITELLM_MASTER_KEY="erfunden"\n')
    venv = tmp_path / "venv/bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(sys.executable)
    env = {**_umgebung(tmp_path, "QDRANT_URL=http://127.0.0.1:7777\n"),
           "AI_STACK_ENV": str(stack), "VENV": str(tmp_path / "venv")}
    return subprocess.run(["bash", "start-local.sh", "tool", *args], cwd=d, env=env,
                          capture_output=True, text=True)


def test_werkzeug_bekommt_die_umgebung_des_servers(tmp_path):
    """Von Hand gestartet fehlte der LiteLLM-Zugang, die Suchvektoren blieben alt (#100)."""
    r = _tool(tmp_path, "probe", "--datei", "a b.jsonl")
    assert r.stdout == "True http://127.0.0.1:7777 ['--datei', 'a b.jsonl']\n"
    assert r.returncode == 3, "der Fehler des Werkzeugs muss ankommen"
    assert "erfunden" not in r.stdout + r.stderr


@pytest.mark.parametrize("name", ["", "env", "gibt_es_nicht", "http.server", "../probe", "tools.probe;env"])
def test_tool_startet_nur_eigene_werkzeuge(tmp_path, name):
    r = _tool(tmp_path, name)
    assert r.returncode == 2 and "erfunden" not in r.stdout + r.stderr
