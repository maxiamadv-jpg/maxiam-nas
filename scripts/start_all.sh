#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
#  start_all.sh — MAXIAM Edge-NAS · avvio, stop, stato e watchdog
#
#  Uso:  ./start_all.sh start | stop | restart | status | attach <servizio>
#
#  Ogni servizio gira in una sessione tmux dedicata ("nas-<nome>") dentro un
#  ciclo supervisore: se il processo termina viene riavviato con backoff
#  esponenziale (5s -> 10s -> … max 120s). Se crasha più di 10 volte in 10 minuti
#  il supervisore si ferma per non scaricare la batteria e lo segnala nei log.
# =============================================================================
set -Eeuo pipefail

CONF_FILE="$HOME/nas/config/nas.conf"
[[ -f "$CONF_FILE" ]] || { echo "Config mancante: esegui prima ./setup_nas.sh"; exit 1; }
# shellcheck source=/dev/null
source "$CONF_FILE"

SELF="$(readlink -f "$0")"
APP_DIR="$NAS_HOME/app"                    # Step 2: nas_guardian.py, ai_folder_watcher.py
mkdir -p "$APP_DIR"

c_ok='\033[1;32m'; c_warn='\033[1;33m'; c_err='\033[1;31m'; c_off='\033[0m'
ok()   { printf "%b[OK]%b   %s\n" "$c_ok" "$c_off" "$*"; }
warn() { printf "%b[WARN]%b %s\n" "$c_warn" "$c_off" "$*"; }
err()  { printf "%b[ERR]%b  %s\n" "$c_err" "$c_off" "$*" >&2; }

# ----------------------------------------------------- definizione servizi ---
# nome|comando  (il comando gira in foreground: è il supervisore a gestirlo)
services() {
  echo "sshd|sshd -D -p $SSH_PORT"
  echo "filebrowser|$BIN_DIR/filebrowser -d $FB_DB"
  if [[ -f "$APP_DIR/nas_guardian.py" ]]; then
    echo "guardian|python $APP_DIR/nas_guardian.py"
  fi
  if [[ -f "$APP_DIR/ai_folder_watcher.py" ]]; then
    echo "watcher|python $APP_DIR/ai_folder_watcher.py"
  fi
  if [[ -f "$APP_DIR/site_monitor.py" ]]; then
    echo "monitor|python $APP_DIR/site_monitor.py"
  fi
  if [[ -f "$APP_DIR/price_monitor.py" ]]; then
    echo "prezzi|python $APP_DIR/price_monitor.py"
  fi
  if [[ -f "$NAS_HOME/repo/aggiorna.sh" ]]; then
    echo "updater|bash $NAS_HOME/repo/aggiorna.sh --loop"
  fi
  if [[ "${LLAMA_AUTOSTART:-0}" == "1" && -n "${LLAMA_MODEL:-}" ]]; then
    echo "llama|$BIN_DIR/llama-server -m $LLAMA_MODEL -c $LLAMA_CTX -t $LLAMA_THREADS --host 127.0.0.1 --port $LLAMA_PORT"
  fi
}

# ----------------------------------------------------------- supervisore ---
# Eseguito DENTRO tmux: ./start_all.sh _supervise <nome> <comando…>
supervise() {
  local name="$1"; shift
  local cmd="$*" log="$LOG_DIR/$name.log"
  local backoff=5 crashes=() now
  set +e
  while true; do
    if [[ ! -d "$NAS_STORAGE" ]]; then
      echo "[$(date -Iseconds)] SSD non disponibile, attendo 30s…" >> "$HOME/nas/watchdog.log"
      sleep 30; continue
    fi
    echo "[$(date -Iseconds)] START $name: $cmd" >> "$log"
    local t0; t0=$(date +%s)
    bash -c "exec $cmd" >> "$log" 2>&1
    local rc=$?
    now=$(date +%s)
    echo "[$(date -Iseconds)] EXIT $name rc=$rc dopo $((now - t0))s" >> "$log"

    # finestra crash 10 minuti
    crashes+=("$now"); local recent=()
    for t in "${crashes[@]}"; do (( now - t < 600 )) && recent+=("$t"); done
    crashes=("${recent[@]}")
    if (( ${#crashes[@]} > 10 )); then
      echo "[$(date -Iseconds)] $name: troppi crash, supervisore in pausa 15 min" >> "$log"
      termux-notification --id "nas-$name" --title "NAS: $name instabile" \
        --content "Crash ripetuti, vedi logs/services/$name.log" 2>/dev/null || true
      sleep 900; crashes=(); backoff=5; continue
    fi
    # se è rimasto su più di 2 minuti consideriamo il crash isolato
    if (( now - t0 > 120 )); then backoff=5; else backoff=$(( backoff * 2 > 120 ? 120 : backoff * 2 )); fi
    sleep "$backoff"
  done
}

# ---------------------------------------------------------------- azioni ---
wait_ssd() {
  local i
  for i in $(seq 1 24); do
    [[ -f "$NAS_STORAGE/.nas_marker" ]] && return 0
    warn "SSD non ancora montato ($i/24), attendo 5s…"; sleep 5
  done
  err "SSD non trovato in $NAS_STORAGE. Controlla l'hub USB-C e rilancia."; exit 1
}

start_all() {
  wait_ssd
  mkdir -p "$LOG_DIR"
  termux-wake-lock && ok "Wake-lock attivo"
  local line name cmd
  while IFS='|' read -r name cmd; do
    if tmux has-session -t "nas-$name" 2>/dev/null; then
      ok "$name già attivo"; continue
    fi
    tmux new-session -d -s "nas-$name" "$SELF _supervise $name $cmd"
    ok "$name avviato (tmux: nas-$name)"
  done < <(services)
  [[ -f "$APP_DIR/nas_guardian.py" ]] || warn "Dashboard non ancora installata (arriva con lo Step 2)."
  echo; status_all
}

stop_all() {
  local s
  for s in $(tmux ls -F '#S' 2>/dev/null | grep '^nas-' || true); do
    tmux kill-session -t "$s" && ok "fermato $s"
  done
  pkill -f "llama-server" 2>/dev/null || true
  termux-wake-unlock 2>/dev/null || true
  ok "Wake-lock rilasciato"
}

status_all() {
  printf "%-12s %-8s %s\n" SERVIZIO STATO PORTA
  local name cmd port st
  while IFS='|' read -r name cmd; do
    case "$name" in sshd) port=$SSH_PORT;; filebrowser) port=$FB_PORT;;
      guardian) port=$GUARDIAN_PORT;; llama) port=$LLAMA_PORT;; *) port=-;; esac
    if tmux has-session -t "nas-$name" 2>/dev/null; then st="${c_ok}ATTIVO${c_off}"; else st="${c_err}FERMO${c_off}"; fi
    printf "%-12s %b   %s\n" "$name" "$st" "$port"
  done < <(services)
  echo
  df -h "$NAS_STORAGE" | awk 'NR==2{print "SSD: "$3" usati / "$2" ("$5"), liberi "$4}'
  free -m | awk '/Mem:/{print "RAM: "$7" MB disponibili su "$2" MB"}'
  termux-battery-status 2>/dev/null | jq -r '"Batteria: \(.percentage)% · \(.temperature)°C · \(.status)"' || true
}

case "${1:-start}" in
  start)      start_all ;;
  stop)       stop_all ;;
  restart)    stop_all; sleep 2; start_all ;;
  status)     status_all ;;
  attach)     tmux attach -t "nas-${2:?specifica il servizio}" ;;
  _supervise) shift; supervise "$@" ;;
  *) echo "Uso: $0 {start|stop|restart|status|attach <servizio>}"; exit 1 ;;
esac
