#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
#  aggiorna.sh — aggiornamento automatico MAXIAM NAS da GitHub
#
#  bash aggiorna.sh          controlla e installa una nuova versione, se c'è
#  bash aggiorna.sh --force  reinstalla la versione attuale (prima installazione)
#  bash aggiorna.sh --loop   controlla ogni ora (usato dal servizio "updater")
#
#  Sicurezza: tocca SOLO i programmi (~/nas/app, ~/start_all.sh).
#  Non modifica mai i dati, nas.conf, le password o il database di FileBrowser.
#  Se dopo l'aggiornamento un servizio non riparte, torna alla versione precedente.
# =============================================================================
set -uo pipefail
REPO="$HOME/nas/repo"
LOG="$HOME/nas/update.log"
BRANCH="main"
INTERVAL=3600

log(){ echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG"; }
notify(){ termux-notification --id nas-update --title "MAXIAM NAS" --content "$1" >/dev/null 2>&1 || true; }

if [[ "${1:-}" == "--loop" ]]; then
  # Il ciclo esegue ogni volta una copia nuova dello script: gli aggiornamenti di questo file valgono subito.
  sleep 60
  while true; do bash "$REPO/aggiorna.sh"; sleep "$INTERVAL"; done
fi

cd "$REPO" || { log "ERR: $REPO non esiste"; exit 1; }

check_code(){
  local ok=0 f
  for f in app/*.py; do python -m py_compile "$f" 2>>"$LOG" || ok=1; done
  for f in aggiorna.sh scripts/*.sh; do bash -n "$f" 2>>"$LOG" || ok=1; done
  return $ok
}

install_files(){
  command -v lftp >/dev/null 2>&1 || pkg install -y lftp >>"$LOG" 2>&1 || log "WARN: lftp non installato"
  mkdir -p "$HOME/nas/app"
  local f tmp
  for f in app/*.py; do
    tmp="$HOME/nas/app/.$(basename "$f").new"
    cp "$f" "$tmp" && mv -f "$tmp" "$HOME/nas/app/$(basename "$f")"     # sostituzione atomica
  done
  cp scripts/start_all.sh "$HOME/.start_all.new" && chmod +x "$HOME/.start_all.new" && mv -f "$HOME/.start_all.new" "$HOME/start_all.sh"
  cp scripts/setup_nas.sh "$HOME/setup_nas.sh" 2>/dev/null || true
}

restart_app(){
  tmux kill-session -t nas-guardian 2>/dev/null || true
  tmux kill-session -t nas-watcher  2>/dev/null || true
  tmux kill-session -t nas-monitor  2>/dev/null || true
  tmux kill-session -t nas-prezzi   2>/dev/null || true
  sleep 1
  bash "$HOME/start_all.sh" start >/dev/null 2>&1 || true
  sleep 8
  tmux has-session -t nas-guardian 2>/dev/null && tmux has-session -t nas-watcher 2>/dev/null
}

OLD="$(git rev-parse HEAD)"
if [[ "${1:-}" != "--force" ]]; then
  git fetch --depth 1 -q origin "$BRANCH" 2>>"$LOG" || { log "Rete non disponibile, riprovo più tardi"; exit 0; }
  NEW="$(git rev-parse FETCH_HEAD)"
  [[ "$OLD" == "$NEW" ]] && exit 0
  log "Nuova versione trovata: ${OLD:0:7} -> ${NEW:0:7}"
  git reset -q --hard "$NEW"
else
  NEW="$OLD"
  log "Installazione forzata della versione ${NEW:0:7}"
fi

if ! check_code; then
  log "ERR: codice non valido nella nuova versione, la scarto"
  git reset -q --hard "$OLD"
  notify "Aggiornamento scartato (codice non valido)"
  exit 1
fi

install_files
if restart_app; then
  log "OK: versione ${NEW:0:7} installata ($(git log -1 --format=%s))"
  notify "Aggiornato: $(git log -1 --format=%s)"
else
  if [[ "$OLD" != "$NEW" ]]; then
    log "ERR: i servizi non ripartono, torno alla versione ${OLD:0:7}"
    git reset -q --hard "$OLD"
    install_files
    restart_app
    notify "Aggiornamento annullato: ripristinata la versione precedente"
  else
    log "ERR: i servizi non ripartono (vedi: tmux attach -t nas-guardian)"
  fi
  exit 1
fi
