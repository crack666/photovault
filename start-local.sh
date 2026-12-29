#!/usr/bin/env bash
# PhotoVault lokal starten -- venv statt Docker-Verbund.
#
# Es gibt zwei Betriebsmodi, und sie sind nicht dasselbe:
#
#   start.sh        der Weg fuer neue Nutzer. Baut einen eigenen
#                   Docker-Verbund mit eigenem Qdrant, haengt den Fotoordner
#                   als /photos hinein und fragt beim ersten Mal, wo er
#                   liegt. Fuer eine frische Maschine richtig. Auf einer
#                   Maschine mit ~/.venvs/photovault (oder RUNTIME=local
#                   in ~/.config/photovault/runtime) reicht start.sh:
#                   es reicht an dieses Skript weiter.
#
#   start-local.sh  dieser hier. Nimmt die venv unter ~/.venvs/photovault,
#                   das Qdrant aus dem ai-stack und die Fotos unter
#                   /mnt/photo. Das ist die Installation, die auf dieser
#                   Maschine laeuft und deren Index auf /mnt/photo-Pfade
#                   zeigt -- start.sh wuerde daneben einen zweiten,
#                   anders konfigurierten Stapel hochziehen.
#
# Fragt nichts. Was schon laeuft, bleibt laufen; was fehlt, wird benannt.
#
#   ./start-local.sh            starten (oder melden, dass es laeuft)
#   ./start-local.sh status     nur nachsehen
#   ./start-local.sh stop       beenden
#   ./start-local.sh restart    beenden und neu starten
#   ./start-local.sh logs       die letzten Zeilen zeigen
#   ./start-local.sh lan        auch vom Handy im Heimnetz, mit Passwort (startet neu)
#   ./start-local.sh lan-aus    wieder nur auf diesem Rechner (startet neu)
#   ./start-local.sh tool redate_album_year --help
#                               ein Werkzeug aus tools/ in der Umgebung des Servers
set -u

cd "$(dirname "$0")" || exit 1

# Optionale Maschineneinstellungen. Liegen unter ~/.config, nicht im Repo.
# Windows-Datei unter /mnt/c/Users/<du>/... gilt, falls WSL kein eigenes
# ~/.config/photovault hat.
_load_runtime() {
    local f line key val
    for f in \
        "${HOME}/.config/photovault/runtime" \
        "/mnt/c/Users/${USER}/.config/photovault/runtime"
    do
        [ -f "${f}" ] || continue
        while IFS= read -r line || [ -n "${line}" ]; do
            line="${line%$'\r'}"   # im Windows-Editor geschrieben
            case "${line}" in
                ''|\#*) continue ;;
            esac
            key="${line%%=*}"
            val="${line#*=}"
            case "${key}" in
                PHOTO_DIR|API_PORT|API_HOST|QDRANT_URL|LITELLM_URL|PHOTOVAULT_LLM|PHOTOVAULT_HOSTS|PHOTOVAULT_UPLOAD_DIR|OLLAMA_URL|PHOTOVAULT_LAN_PORT|VENV)
                    eval "if [ -z \"\${${key}:-}\" ]; then ${key}=\"\${val}\"; fi"
                    ;;
            esac
        done < "${f}"
        break
    done
}
_load_runtime
unset -f _load_runtime

PHOTO_DIR="${PHOTO_DIR:-/mnt/photo}"
API_HOST="${API_HOST:-127.0.0.1}"
API_PORT="${API_PORT:-8000}"
QDRANT_URL="${QDRANT_URL:-http://127.0.0.1:6333}"
VENV="${VENV:-$HOME/.venvs/photovault}"
LOG="logs/uvicorn.log"
# Heimnetz: an, solange es diese Datei gibt (`lan` legt sie an).
LAN_FLAG="data/heimnetz.an"
LAN_PUBLIC="${PHOTOVAULT_LAN_PORT:-8044}"
unset PHOTOVAULT_LAN_PORT

# Wo die Vorschaubilder liegen.
#
# Die Voreinstellung im Code ist `data/thumbs` im Projektordner -- richtig
# fuer den Container, wo ein benanntes Volume darunter liegt. Hier nicht:
# der Projektordner liegt auf /mnt/d, also NTFS ueber 9p, und das ist
# gemessen viermal langsamer als die Linux-Platte (0,89 ms gegen 3,62 ms je
# Kachel). Bei 14.593 Kacheln sind das 13 Sekunden gegen 53.
#
# Wer es anders will, setzt PHOTOVAULT_THUMB_CACHE selbst.
export PHOTOVAULT_THUMB_CACHE="${PHOTOVAULT_THUMB_CACHE:-$HOME/.cache/photovault-thumbs}"

# LiteLLM ist der einzige Weg zu den Modellen: Captions = Pool `local`,
# Embeddings = `embedder`. Welches Gewicht dahinter liegt, steht nur in der
# LiteLLM-Config. Ollama direkt ginge am GPU-Tor vorbei (photovault#19).
#
# Was aus der Datei oben kommt, muss auch beim Server ankommen: ohne `export`
# pruefte dieses Skript das eingestellte Qdrant, und der Server schrieb auf
# localhost:6333.
export QDRANT_URL
[ -n "${PHOTOVAULT_LLM:-}" ] && export PHOTOVAULT_LLM
[ -n "${OLLAMA_URL:-}" ] && export OLLAMA_URL
[ -n "${PHOTOVAULT_HOSTS:-}" ] && export PHOTOVAULT_HOSTS
[ -n "${PHOTOVAULT_UPLOAD_DIR:-}" ] && export PHOTOVAULT_UPLOAD_DIR
export LITELLM_URL="${LITELLM_URL:-http://127.0.0.1:4000}"
if [ "${PHOTOVAULT_LLM:-}" != "ollama" ]; then
    # Pool-Namen; Ollama direkt kennt sie nicht und nimmt seine eigenen Vorgaben.
    export PHOTOVAULT_CAPTION_MODEL="${PHOTOVAULT_CAPTION_MODEL:-local}"
    export PHOTOVAULT_EMBED_MODEL="${PHOTOVAULT_EMBED_MODEL:-embedder}"
    export PHOTOVAULT_CAPTION_NUM_CTX="${PHOTOVAULT_CAPTION_NUM_CTX:-0}"
fi
if [ -z "${LITELLM_MASTER_KEY:-}" ]; then
    _ai_env="${AI_STACK_ENV:-/mnt/d/ai/ai-stack/.env}"
    if [ -f "${_ai_env}" ]; then
        _line=$(grep -E '^LITELLM_MASTER_KEY=' "${_ai_env}" | tail -n1 || true)
        _val="${_line#LITELLM_MASTER_KEY=}"
        _val="${_val#\"}"; _val="${_val%\"}"
        _val="${_val#\'}"; _val="${_val%\'}"
        export LITELLM_MASTER_KEY="${_val}"
    fi
    unset _ai_env _line _val
fi

# Und derselbe Ort als Merkzettel neben den Daten.
#
# Ein `export` gilt nur fuer die Prozesse, die dieses Skript startet. Ein
# spaeter direkt aufgerufenes `python -m tools.thumbs` erbt ihn nicht --
# es fiel auf `data/thumbs` zurueck und hat beim Umbenennen 29.083 Kacheln
# dorthin geschoben, wo der Server sie nicht mehr fand. Der Merkzettel
# macht die Wahl unabhaengig davon, wer gerade wie gestartet wurde.
mkdir -p data
printf '%s\n' "${PHOTOVAULT_THUMB_CACHE}" > data/thumbs.path

ok()   { printf '  \033[32m*\033[0m %s\n' "$1"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; }
bad()  { printf '  \033[31mx\033[0m %s\n' "$1"; }

laeuft() { curl -sf -m 2 -o /dev/null "http://${API_HOST}:${API_PORT}/"; }
# Nur der Server aus diesem Ordner: `uvicorn api.main:app` heisst in vielen
# Projekten so, und `stop` beendete sie bis 23.12.2026 alle mit.
pids() {
    local p
    for p in $(pgrep -f "uvicorn api.main:app|-m api.server" 2>/dev/null); do
        # Derselbe Ordner, nicht derselbe Text: Haengt WSL /mnt/d neu ein, heisst
        # der Ordner des laufenden Servers danach `/repos/...`, und `stop` fand
        # ihn nicht mehr (gemessen 26.12.2026).
        [ "/proc/${p}/cwd" -ef . ] || continue
        case "$(basename "$(readlink "/proc/${p}/exe" 2>/dev/null)")" in
            python*) echo "${p}" ;;
        esac
    done
}

# --- Voraussetzungen ---------------------------------------------------------

pruefe_venv() {
    if [ ! -x "${VENV}/bin/python" ]; then
        bad "Keine venv unter ${VENV}"
        echo "     Anlegen: README, Abschnitt 'Ohne Docker entwickeln' (torch und"
        echo "     onnxruntime-gpu muessen zueinander passen)"
        echo "     (nicht ins Repo legen: /mnt/d ist NTFS ueber 9p und macht"
        echo "      den Modell-Ladevorgang um Minuten langsamer)"
        return 1
    fi
    ok "venv: ${VENV}"
}

pruefe_fotos() {
    if mountpoint -q "${PHOTO_DIR}" 2>/dev/null; then
        ok "Fotos: ${PHOTO_DIR} ($(ls -1 "${PHOTO_DIR}" 2>/dev/null | wc -l) Eintraege)"
        return 0
    fi
    # Der Mount steht in /etc/fstab mit `nofail` -- nach einem WSL-Neustart
    # ist er weg, wenn das NAS beim Boot noch nicht da war. WSL startet ihn
    # ueber /usr/local/sbin/photovault-mount.sh nach; hier nur nachholen,
    # und zwar mit `sudo -n`, damit nicht-interaktive Starts nicht an einer
    # Passwortabfrage haengen.
    #
    # `sudo -n` setzt eine NOPASSWD-Regel voraus -- ohne sie scheitert der
    # Aufruf sofort und still, und der Zweig unten meldet "Mount
    # fehlgeschlagen", obwohl nur die Berechtigung fehlt. Auf crackdesk
    # gemessen 2026-09-17 per `sudo -n -l`:
    #     (root) NOPASSWD: /usr/bin/mount /mnt/photo, /usr/bin/umount /mnt/photo
    # Auf einer frischen Maschine muss diese Zeile erst in /etc/sudoers.d/
    # stehen; sie gehoert nicht ins Repo, weil sie Maschinenzustand ist.
    warn "${PHOTO_DIR} ist nicht gemountet -- hole das nach"
    if sudo -n mount "${PHOTO_DIR}" 2>/dev/null && mountpoint -q "${PHOTO_DIR}"; then
        ok "Fotos: ${PHOTO_DIR} nachgemountet"
        return 0
    fi
    bad "Mount fehlgeschlagen -- laeuft das NAS? (Eintrag: /etc/fstab)"
    echo "     Ohne Fotos startet die Oberflaeche trotzdem: der Index liegt in"
    echo "     Qdrant, nur Vorschaubilder und neue Laeufe brauchen die Dateien."
    return 0   # kein Abbruch: lesen geht ohne Mount
}

pruefe_qdrant() {
    if curl -sf -m 3 -o /dev/null "${QDRANT_URL}/"; then
        local n
        n=$(curl -sf -m 5 "${QDRANT_URL}/collections/photos" \
            | python3 -c 'import sys,json;print(json.load(sys.stdin)["result"]["points_count"])' 2>/dev/null)
        ok "Qdrant: ${QDRANT_URL}${n:+ (${n} Fotos im Index)}"
        n=$("${VENV}/bin/python" -m api.qdrant_version 2>/dev/null)
        [ -n "${n}" ] && warn "${n}"
        return 0
    fi
    warn "Qdrant antwortet nicht -- versuche den Container zu starten"
    docker start qdrant >/dev/null 2>&1
    for _ in $(seq 1 15); do
        curl -sf -m 2 -o /dev/null "${QDRANT_URL}/" && { ok "Qdrant: gestartet"; return 0; }
        sleep 1
    done
    bad "Kein Qdrant. Ohne es gibt es keinen Index -- die Oberflaeche bleibt leer."
    echo "     Der Container gehoert zum ai-stack, nicht zu PhotoVault:"
    echo "     cd /mnt/d/ai/ai-stack && docker compose up -d qdrant"
    return 1
}

pruefe_cache() {
    local d="${PHOTOVAULT_THUMB_CACHE}"
    if [ -d "${d}" ]; then
        local n b
        n=$(find "${d}" -name "*.jpg" 2>/dev/null | wc -l)
        b=$(du -sm "${d}" 2>/dev/null | cut -f1)
        ok "Vorschaubilder: ${d} (${n} Kacheln, ${b} MB)"
    else
        warn "Vorschaubilder: ${d} -- noch leer, wird beim ersten Ansehen gefuellt"
    fi
}

pruefe_litellm() {
    if [ "${PHOTOVAULT_LLM:-}" = "ollama" ]; then
        # Ausdruecklich gewaehlt (photovault#26): Ollama direkt, ohne GPU-Tor.
        local url="${OLLAMA_URL:-http://127.0.0.1:11434}"
        if curl -sf -m 3 -o /dev/null "${url}/api/tags"; then
            ok "Ollama direkt: ${url} (PHOTOVAULT_LLM=ollama, kein GPU-Tor)"
        else
            warn "Ollama antwortet nicht (${url}) -- Bildbeschreibungen bleiben gesperrt, die Suche vergleicht nur Woerter"
        fi
        return
    fi
    if curl -sf -m 3 -o /dev/null "${LITELLM_URL}/health/liveliness"; then
        ok "LiteLLM: ${LITELLM_URL}"
    else
        # Kein Fehler: alles ausser Bildbeschreibungen und der Suche nach dem Sinn
        # funktioniert ohne. Die Oberflaeche sperrt die betroffenen Felder
        # selbst und sagt warum.
        warn "LiteLLM antwortet nicht -- Bildbeschreibungen bleiben gesperrt, die Suche vergleicht nur Woerter"
    fi
}

# WSL im NAT-Modus steht hinter Windows: das Handy erreicht nur Windows, und
# das reicht einen Port nach 127.0.0.1 weiter. Ein anderer Port als draussen,
# sonst streiten sich Weiterleitung und WSL um denselben.
wsl_nat() {
    grep -qi microsoft /proc/version 2>/dev/null || return 1
    [ "$(wslinfo --networking-mode 2>/dev/null || echo nat)" != "mirrored" ]
}
lan_addresses() {
    if grep -qi microsoft /proc/version 2>/dev/null; then
        powershell.exe -NoProfile -Command '(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway }).IPv4Address.IPAddress' 2>/dev/null </dev/null | tr -d '\r'
    else
        ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p'
    fi
}
lan_hinweis() {
    ok "Heimnetz: an, Port ${LAN_PUBLIC}, nur mit Passwort. Adresse und QR-Code: http://localhost:${API_PORT}/heimnetz"
    wsl_nat || return 0
    echo "     Einmalig noetig, in einer PowerShell als Administrator:"
    echo "       netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=${LAN_PUBLIC} connectaddress=127.0.0.1 connectport=$((LAN_PUBLIC + 1))"
    echo "       New-NetFirewallRule -DisplayName 'PhotoVault Heimnetz' -Direction Inbound -Protocol TCP -LocalPort ${LAN_PUBLIC} -Profile Private -RemoteAddress LocalSubnet -Action Allow"
    echo "     Zuruecknehmen: netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=${LAN_PUBLIC}"
    echo "                    Remove-NetFirewallRule -DisplayName 'PhotoVault Heimnetz'"
}

# --- Befehle -----------------------------------------------------------------

tu_status() {
    if laeuft; then
        ok "PhotoVault laeuft: http://${API_HOST}:${API_PORT}  (PID $(pids | tr '\n' ' '))"
    else
        local p; p=$(pids)
        if [ -n "${p}" ]; then
            warn "Prozess da (PID ${p}), antwortet aber nicht -- siehe ${LOG}"
        else
            echo "  PhotoVault laeuft nicht."
        fi
    fi
}

tu_stop() {
    local p; p=$(pids)
    if [ -z "${p}" ]; then echo "  Laeuft nicht."; return 0; fi
    echo "  beende ${p}"
    kill ${p} 2>/dev/null
    for _ in $(seq 1 10); do
        [ -z "$(pids)" ] && { ok "beendet"; return 0; }
        sleep 1
    done
    warn "reagiert nicht, erzwinge"
    kill -9 $(pids) 2>/dev/null
}

tu_start() {
    echo
    echo "  PhotoVault (lokal)"
    echo "  =================="
    echo
    if laeuft; then
        ok "Laeuft schon: http://${API_HOST}:${API_PORT}"
        echo
        echo "  Neustart mit:  ./start-local.sh restart"
        return 0
    fi
    pruefe_venv || return 1
    pruefe_fotos
    pruefe_qdrant || return 1
    pruefe_cache
    pruefe_litellm
    echo
    mkdir -p logs
    local lan=()
    if [ -e "${LAN_FLAG}" ]; then
        export PHOTOVAULT_LAN_PORT="${LAN_PUBLIC}"
        lan_addresses > data/heimnetz-adressen.txt
        if wsl_nat; then lan=(--lan-host 127.0.0.1 --lan-port "$((LAN_PUBLIC + 1))")
        else lan=(--lan-host 0.0.0.0 --lan-port "${LAN_PUBLIC}"); fi
    fi
    nohup "${VENV}/bin/python" -m api.server \
        --host "${API_HOST}" --port "${API_PORT}" ${lan[@]+"${lan[@]}"} >> "${LOG}" 2>&1 &
    disown
    printf '  starte '
    for _ in $(seq 1 40); do
        laeuft && { echo " ok"; echo; ok "http://${API_HOST}:${API_PORT}"; [ -e "${LAN_FLAG}" ] && lan_hinweis; return 0; }
        printf '.'
        sleep 1
    done
    echo
    bad "Nach 40 Sekunden keine Antwort. Letzte Zeilen:"
    tail -n 20 "${LOG}" | sed 's/^/     /'
    return 1
}

# Ein Werkzeug mit denselben Adressen, Modellnamen und demselben LiteLLM-Zugang
# wie der Server. Von Hand gestartet fehlt der Zugang, und die Suchvektoren
# scheiterten daran (#100). Nur Module aus tools/ und ingest/, kein beliebiger
# Befehl: der Schluessel steht in der Umgebung und soll nicht per `env` im
# Terminal landen.
tu_tool() {
    local name="${1:-}"
    [ $# -gt 0 ] && shift
    case "${name}" in ''|*.*|*/*) ;; *) name="tools.${name}" ;; esac
    if ! [[ "${name}" =~ ^(tools|ingest)(\.[A-Za-z0-9_]+)+$ ]] || [ ! -f "${name//.//}.py" ]; then
        bad "Kein Werkzeug: ${name:-(kein Name)}. Beispiel: ./start-local.sh tool redate_album_year --help"
        return 2
    fi
    pruefe_venv >&2 || return 1
    exec "${VENV}/bin/python" -m "${name}" "$@"
}

case "${1:-start}" in
    tool)    shift; tu_tool "$@" ;;
    start)   tu_start ;;
    stop)    tu_stop ;;
    restart) tu_stop; tu_start ;;
    status)  tu_status ;;
    lan)     touch "${LAN_FLAG}"; tu_stop; tu_start ;;
    lan-aus) rm -f "${LAN_FLAG}"; tu_stop; tu_start ;;
    logs)    tail -n "${2:-40}" "${LOG}" ;;
    *)       echo "  Bekannt: start | stop | restart | status | logs | lan | lan-aus | tool"; exit 2 ;;
esac
