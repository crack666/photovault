"""Prüfen, ob Persönliches ins Repository gerät.

Ein Foto-Archiv ist voller Namen von Menschen, die nie gefragt wurden, ob sie
in einem öffentlichen Repository auftauchen wollen. Beim Schreiben von Tests
und Dokumentation greift man aber genau nach diesen Namen — sie sind die
Beispiele, die zur Hand liegen. In dieser Codebasis standen so 176 Stellen in
33 Dateien, bevor jemand hinsah.

Der Kniff: **die Prüfung kennt die echten Namen**, weil sie im laufenden Index
stehen. Eine handgepflegte Liste veraltet mit jedem neuen Label; Qdrant ist
immer aktuell.

    python -m tools.privacy_check              # alle versionierten Dateien
    python -m tools.privacy_check --staged     # nur was im Commit landet
    python -m tools.privacy_check --message F  # eine Commit-Nachricht
    python -m tools.privacy_check --text F     # beliebiger Text, "-" = stdin
    python -m tools.privacy_check --install    # als Git-Hooks einrichten

**Auch die Commit-Nachricht wird geprüft.** Sie ist Teil dessen, was ein
öffentliches Repository zeigt, und beim Beschreiben einer Änderung greift man
erst recht nach dem konkreten Beispiel — genau so ist hier eine echte Adresse
in eine Commit-Nachricht geraten.

Ist Qdrant nicht erreichbar, greift `.privacy-denylist` — eine lokale Kopie der
Namen, die selbst nicht versioniert wird.

**Issues und Pull Requests zaehlen mit.** Ein Commit-Hook sieht sie nie: sie
gehen per `gh` direkt an GitHub, und bei einem oeffentlichen Repository sind
sie in dem Moment oeffentlich, in dem sie entstehen. Am 27.10.2026 stand so
ein echter Name in einem Issue-Text, waehrend Code und Commits sauber waren.
Dafuer ist `--text` da, und `tools/gh-privat` haengt es vor `gh`.

Nachtraegliches Pruefen hilft hier nicht: ein einmal veroeffentlichter Text
steht auch nach dem Bearbeiten noch in der Versionsgeschichte des Issues, die
jeder lesen kann. Geprueft wird **vor** dem Absenden oder gar nicht.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

#: Von der Pruefung erzeugt: Kopie der Namen aus dem Index.
DENYLIST = ".privacy-denylist"

#: Von Hand gepflegt: alles Private, das kein Personenname ist -- Strassen,
#: Arbeitgeber, Vereine, Spitznamen. Die Namensliste kommt aus dem Index und
#: kann so etwas nicht wissen. Wird nie ueberschrieben, nie versioniert.
EXTRA_TERMS = ".privacy-terms"

#: Von Hand gepflegt: Namensbestandteile, die zugleich gewoehnliche Woerter
#: sind. Nachnamen werden in Bestandteile zerlegt, damit "Behr" auch ohne
#: Vornamen auffaellt -- deutsche Nachnamen sind aber oft Alltagswoerter
#: ("Baum", "Beck", "Fuchs"), und dann schlaegt die Pruefung bei jedem
#: Fachbegriff an. Was hier steht, wird *nur als Einzelteil* durchgelassen:
#: der vollstaendige Name trifft weiter. Nicht versioniert -- eine Liste, die
#: verraet welche Alltagswoerter Nachnamen im Archiv sind, waere selbst ein
#: Leck.
ALLOW_TERMS = ".privacy-allow"

#: Muster, die unabhaengig vom Bestand nie ins Repository gehoeren.
PATTERNS: list[tuple[str, str]] = [
    (r"sk-[A-Za-z0-9_\-]{16,}", "API-Schluessel"),
    (r"(?i)\b(password|passwd|passwort)\s*[:=]\s*['\"][^'\"]{3,}", "Passwort im Klartext"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "privater Schluessel"),
    (r"\b192\.168\.\d{1,3}\.\d{1,3}\b", "private IP-Adresse"),
    (r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", "private IP-Adresse"),
    (r"\b[\w.+-]+@[\w-]+\.[a-z]{2,}\b", "E-Mail-Adresse"),
    (r"\bfritz\.box\b", "Router-Hostname"),
]

#: Beispieladressen aus RFC 5737 und die Signatur der Commits.
ALLOWED = re.compile(
    r"192\.0\.2\.\d+|198\.51\.100\.\d+|203\.0\.113\.\d+"
    r"|noreply@anthropic\.com|cursoragent@cursor\.com"
)

#: Hier sind Treffer erwartbar und harmlos.
SKIP_FILES = {DENYLIST, EXTRA_TERMS, ALLOW_TERMS, "tools/privacy_check.py"}
SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".ico", ".pdf", ".zip", ".onnx")

#: Welcher Git-Hook womit prueft.
HOOKS = {
    "pre-commit": "--staged",
    # Git uebergibt den Pfad zur Nachrichtendatei als erstes Argument.
    "commit-msg": '--message "$1"',
}


def _git(*args: str) -> list[str]:
    out = subprocess.run(["git", *args], capture_output=True, encoding="utf-8",
                         errors="replace")
    return [line for line in out.stdout.split("\n") if line.strip()]


def _write_denylist(names: set[str]) -> None:
    """Namen lokal ablegen, damit die Pruefung auch ohne Qdrant greift."""
    try:
        with open(DENYLIST, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Von tools/privacy_check.py erzeugt. Nicht versionieren.\n")
            for name in sorted(names):
                fh.write(name + "\n")
    except OSError:
        pass


def names_from_index(url: str | None = None) -> tuple[set[str], str]:
    """Personennamen aus dem laufenden Index. Zweiter Wert: woher sie kommen."""
    try:
        from qdrant_client import QdrantClient

        client = QdrantClient(url=url or os.environ.get("QDRANT_URL", "http://localhost:6333"))
        found: set[str] = set()
        offset = None
        while True:
            batch, offset = client.scroll(
                collection_name="faces", limit=512, offset=offset,
                with_payload=["person_name"], with_vectors=False,
            )
            for point in batch:
                name = (point.payload or {}).get("person_name")
                if name and not name.startswith("_"):
                    found.add(name)
            if offset is None:
                break
        found.discard("Übersprungen")
        found.discard("Ignoriert")
        if found:
            _write_denylist(found)
            return found, "Index"
    except Exception:
        pass
    for path in _denylist_paths():
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                cached = {ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")}
            if cached:
                return cached, f"{path} (Index nicht erreichbar)"
    return set(), ""


def _denylist_paths() -> list[str]:
    """Die eigene Liste, sonst die des urspruenglichen Checkouts.

    Ein Worktree (`git worktree add`) hat keine eigene `.privacy-denylist`,
    sie ist nicht versioniert. Laeuft der Hook dort unter einem Python ohne
    `qdrant_client` (Windows-Git mit Windows-Python), fiel die Namenspruefung
    bis 07.12.2026 still auf "nur Muster" zurueck, obwohl der urspruengliche Checkout
    die Liste hatte.
    """
    return _lokale_pfade(DENYLIST)


def _lokale_pfade(name: str) -> list[str]:
    """`name` hier, dahinter derselbe Name im urspruenglichen Checkout.

    Gilt fuer alle drei unversionierten Listen. Bis 09.12.2026 fiel nur die
    Namensliste auf den urspruenglichen Checkout zurueck; `.privacy-allow` und
    `.privacy-terms` fehlten in jedem Worktree. Gemessen 09.12.2026: 21
    Fehlalarme auf erlaubte Alltagswoerter, die der urspruengliche Checkout
    nicht meldet; eine `.privacy-terms` waere dort ebenso nicht gesucht worden.
    """
    paths = [name]
    common = _git("rev-parse", "--path-format=absolute", "--git-common-dir")
    if common:
        main = os.path.join(os.path.dirname(common[0].rstrip("/\\")), name)
        if os.path.abspath(main) != os.path.abspath(name):
            paths.append(main)
    return paths


def _erste_vorhandene(name: str) -> str | None:
    return next((p for p in _lokale_pfade(name) if os.path.exists(p)), None)


def extra_terms() -> set[str]:
    """Selbst gepflegte Begriffe aus `.privacy-terms`."""
    pfad = _erste_vorhandene(EXTRA_TERMS)
    if not pfad:
        return set()
    with open(pfad, encoding="utf-8") as fh:
        return {ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")}


def allowed_parts() -> set[str]:
    """Namensbestandteile aus `.privacy-allow`, klein geschrieben."""
    pfad = _erste_vorhandene(ALLOW_TERMS)
    if not pfad:
        return set()
    with open(pfad, encoding="utf-8") as fh:
        return {ln.strip().lower() for ln in fh
                if ln.strip() and not ln.lstrip().startswith("#")}


#: Wie `ingest.face_cluster.person_id_from_name` (hier ohne dessen Importe: der
#: Hook laeuft auch unter einem Python ohne numpy), dazu die Grossbuchstaben.
_UMLAUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
                         "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
                         "á": "a", "à": "a", "é": "e", "è": "e"})


def _kennungen(name: str) -> set[str]:
    """Der volle Name, wie er in Kennungen und Dateinamen steht: `kim-quastel`.

    Bis 27.12.2026 suchte die Pruefung nur die Schreibweise mit Leerzeichen und
    grossen Anfangsbuchstaben. Beispiele aus dem Index tragen aber die
    `person_id`. Ein einzelner Vorname bleibt draussen: klein geschrieben ist er
    zu oft ein gewoehnliches Wort.
    """
    klein = name.lower()
    return {trenner.join(form.split()) for form in (klein, klein.translate(_UMLAUT))
            for trenner in "-_. "} if len(name.split()) > 1 else set()


def terms_from(names: set[str]) -> list[str]:
    """Voller Name, seine Kennungen und Bestandteile, laengste zuerst."""
    terms = set(names).union(*(_kennungen(n) for n in names))
    allow = allowed_parts()
    for name in names:
        for part in name.split():
            # Kurze Teile ("von", "de") wuerden zu viel Rauschen erzeugen.
            if len(part) <= 3:
                continue
            # Alltagswoerter nur als Einzelteil durchlassen. Der volle Name
            # bleibt in `terms` -- wer "Kim Baum" schreibt, wird erwischt,
            # wer den Ausdrucksbaum erklaert, nicht.
            if part.lower() in allow:
                continue
            terms.update({part, part.translate(_UMLAUT)})
    # Selbstgepflegte Begriffe bleiben unzerlegt -- sie in Teile zu schneiden
    # erzeugt nur Fehlalarme.
    terms |= extra_terms()
    return sorted(terms, key=len, reverse=True)


class GitFehler(RuntimeError):
    """Git lief, aber nicht erfolgreich -- die Dateiliste ist dann unbekannt."""


def _git_bytes(*args: str) -> bytes:
    out = subprocess.run(["git", *args], capture_output=True)
    if out.returncode != 0:
        raise GitFehler(out.stderr.decode("utf-8", "replace").strip()
                        or f"git {args[0]} endete mit {out.returncode}")
    return out.stdout


def files_to_check(staged: bool) -> list[str]:
    """Die zu pruefenden Dateien; `GitFehler`, wenn Git sie nicht liefern kann.

    Bis 09.12.2026 schluckte `_git` den Fehler, und die Pruefung meldete
    "Nichts zu prüfen." mit Exit 0. Real: ein unter Windows angelegter Worktree,
    in WSL geprueft -- die `.git`-Datei nennt einen `D:/`-Pfad, `git ls-files`
    scheitert, und kein einziger Name wurde gesucht.

    `-z`, weil Git Pfade mit Umlaut sonst als `"\\303\\244.md"` ausgibt; so eine
    Datei gibt es nicht, und sie blieb bis 10.12.2026 still ungeprueft.
    `--no-renames`, weil eine umbenannte *und* geaenderte Datei sonst als `R`
    gilt und durch den Filter fiel.
    """
    args = ["diff", "--cached", "--name-only", "--no-renames", "--diff-filter=ACM", "-z"] \
        if staged else ["ls-files", "-z"]
    paths = [os.fsdecode(p) for p in _git_bytes(*args).split(b"\0") if p]
    return [p for p in paths
            if p not in SKIP_FILES and not p.lower().endswith(SKIP_SUFFIXES)]


def _aus_dem_index(path: str) -> bytes:
    """Was committet wird. Der Arbeitsbaum kann schon wieder anders aussehen."""
    return _git_bytes("show", f":{path}")


def _von_platte(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def scan(paths: list[str], terms: list[str],
         lesen=_von_platte) -> list[tuple[str, int, str, str]]:
    hits: list[tuple[str, int, str, str]] = []
    # Wortgrenze, aber `_` trennt: `foto_erna_quaestel_01.jpg` ging bis 30.12.2026
    # durch, weil `\b` den Unterstrich zum Wort zaehlt.
    compiled = [(re.compile(r"(?<![^\W_])" + re.escape(t) + r"(?![^\W_])"), t) for t in terms]
    patterns = [(re.compile(p), why) for p, why in PATTERNS]

    for path in paths:
        try:
            roh = lesen(path)
        except OSError:
            continue
        # Ein einzelnes Byte, das kein UTF-8 ist, nahm bis 10.12.2026 die ganze
        # Datei aus der Pruefung.
        for no, line in enumerate(roh.decode("utf-8", "replace").splitlines(), 1):
            for rx, term in compiled:
                if rx.search(line):
                    hits.append((path, no, f"Name „{term}“", line.strip()[:90]))
                    break
            for rx, why in patterns:
                m = rx.search(line)
                if m and not ALLOWED.search(m.group(0)):
                    hits.append((path, no, why, line.strip()[:90]))
    return hits


def hook_script(arg: str) -> str:
    """Git-Hook, der python3 findet — `python` gibt es unter Linux oft nicht."""
    return (
        "#!/bin/sh\n"
        "# Von tools/privacy_check.py eingerichtet.\n"
        'cd "$(git rev-parse --show-toplevel)" || exit 1\n'
        'if [ -n "$VIRTUAL_ENV" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then\n'
        '  PY="$VIRTUAL_ENV/bin/python"\n'
        "elif [ -x .venv/bin/python ]; then\n"
        "  PY=.venv/bin/python\n"
        'elif [ -x "$HOME/.venvs/photovault/bin/python" ]; then\n'
        '  PY="$HOME/.venvs/photovault/bin/python"\n'
        "elif command -v python3 >/dev/null 2>&1; then\n"
        "  PY=python3\n"
        "elif command -v python >/dev/null 2>&1; then\n"
        "  PY=python\n"
        "else\n"
        '  echo "Privacy-Check: kein Python gefunden (python3 oder python)."\n'
        '  echo "Abgebrochen. Mit --no-verify erzwingbar, wenn es ein Fehlalarm ist."\n'
        "  exit 1\n"
        "fi\n"
        f'"$PY" -m tools.privacy_check {arg} || {{\n'
        '  echo "Abgebrochen. Mit --no-verify erzwingbar, wenn es ein Fehlalarm ist."\n'
        "  exit 1\n"
        "}\n"
    )


def install_hook() -> int:
    # `--git-path hooks` statt `--git-dir`: in einem Worktree ist das
    # `.git/worktrees/<name>`, und Hooks dort fuehrt Git nie aus.
    root = (_git("rev-parse", "--git-path", "hooks") or [".git/hooks"])[0]
    for name, arg in HOOKS.items():
        hook = os.path.join(root, name)
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(hook_script(arg))
        try:
            os.chmod(hook, 0o755)
        except OSError:
            pass
        print(f"Hook eingerichtet: {hook}")
    return 0


def _report(hits: list[tuple[str, int, str, str]], headline: str, with_path: bool) -> None:
    print(f"{len(hits)} Fundstelle(n) {headline}:")
    print()
    for path, no, why, text in hits[:60]:
        print(f"  {path}:{no}  {why}" if with_path else f"  Zeile {no}: {why}")
        print(f"      {text}")
    if len(hits) > 60:
        print(f"  … und {len(hits) - 60} weitere")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="Nur was im Commit landet")
    parser.add_argument("--message", metavar="DATEI",
                        help="Eine Commit-Nachricht pruefen (fuer den commit-msg-Hook)")
    parser.add_argument("--text", metavar="DATEI",
                        help="Beliebigen Text pruefen, \"-\" liest von der "
                             "Standardeingabe (Issue- und PR-Texte vor dem Absenden)")
    parser.add_argument("--install", action="store_true", help="Als Git-Hooks einrichten")
    parser.add_argument("--qdrant-url", default=None)
    args = parser.parse_args()

    # Windows-Python schreibt in eine Pipe (Hook, `| tail`) mit cp1252. Ein
    # Fundtext mit "→" brach den Bericht bis 09.12.2026 mit UnicodeEncodeError
    # ab -- der Exit war zwar ungleich 0, die Fundstellen aber halb verloren.
    for strom in (sys.stdout, sys.stderr):
        if hasattr(strom, "reconfigure"):
            strom.reconfigure(errors="backslashreplace")

    if args.install:
        return install_hook()

    names, source = names_from_index(args.qdrant_url)
    extra = extra_terms()
    terms = terms_from(names)

    if args.message or args.text:
        quelle = args.message or args.text
        wo = "in der Commit-Nachricht" if args.message else "im Text"
        tmp = None
        if quelle == "-":
            import tempfile

            tmp = tempfile.NamedTemporaryFile(
                "wb", suffix=".txt", delete=False)
            # Bytes: Windows-Python laese die Pipe als cp1252, und ein Name mit
            # Umlaut waere darin nicht wiederzufinden.
            tmp.write(sys.stdin.buffer.read())
            tmp.close()
            quelle = tmp.name
        elif not os.path.isfile(quelle):
            print(f"Nichts geprüft, Datei fehlt: {quelle}")
            return 2
        try:
            hits = scan([quelle], terms)
        finally:
            if tmp:
                os.unlink(tmp.name)
        if not hits:
            if args.text:
                print(f"{len(names)} Personennamen geprueft. Nichts gefunden.")
            return 0
        _report(hits, wo, with_path=False)
        print()
        print("Bitte umformulieren.")
        return 1

    try:
        paths = files_to_check(args.staged)
        if not paths:
            print("Nichts zu prüfen.")
            return 0
        hits = scan(paths, terms, _aus_dem_index if args.staged else _von_platte)
    except GitFehler as err:
        print(f"Git liefert die Dateien nicht, nichts geprüft: {err}")
        return 2

    scope = "im Commit" if args.staged else "im Repository"
    zusatz = f" + {len(extra)} eigene Begriffe" if extra else ""
    if names:
        print(f"{len(names)} Personennamen aus {source}{zusatz}, "
              f"{len(paths)} Dateien {scope} geprüft.")
    else:
        print(f"Keine Namensliste verfügbar — nur Muster{zusatz} geprüft "
              f"({len(paths)} Dateien {scope}).")
        print(f"Für die Namensprüfung muss Qdrant laufen oder {DENYLIST} vorhanden sein.")

    if not hits:
        print("Nichts gefunden.")
        return 0

    print()
    _report(hits, scope, with_path=True)
    print()
    print("Bitte durch erfundene Namen ersetzen. Beispiele in tests/ zeigen, wie.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
