#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
#  setup_nas.sh — MAXIAM Edge-NAS · Step 1
#  Samsung Galaxy A52s 5G (SD 778G, aarch64) · Termux non-root · SSD exFAT
#
#  Cosa fa (idempotente, si può rilanciare):
#   1. Verifica ambiente (Termux, aarch64, Termux:API)
#   2. Rileva l'SSD esterno e il percorso scrivibile Android/data/com.termux
#   3. Crea la struttura dati sull'SSD
#   4. Installa i pacchetti Termux
#   5. Scarica FileBrowser (linux-arm64) e lo configura
#   6. Compila llama.cpp ottimizzato per Cortex-A78/A55 (ARMv8.2 + dotprod + fp16)
#   7. Scrive la configurazione ~/nas/config/nas.conf
#
#  REGOLA CHIAVE: exFAT non supporta permessi di esecuzione né symlink.
#  -> Binari, script e database SQLite/Bolt restano nella memoria INTERNA ($HOME/nas).
#  -> Sull'SSD vanno solo DATI: media, documenti, modelli GGUF, archivi, log.
# =============================================================================
set -Eeuo pipefail

# ---------------------------------------------------------------- costanti ---
NAS_HOME="$HOME/nas"                       # memoria interna (eseguibile)
BIN_DIR="$NAS_HOME/bin"
CONF_DIR="$NAS_HOME/config"
SRC_DIR="$NAS_HOME/src"
CONF_FILE="$CONF_DIR/nas.conf"
SETUP_LOG="$NAS_HOME/setup_$(date +%Y%m%d_%H%M%S).log"

FB_PORT=8080
GUARDIAN_PORT=8090
LLAMA_PORT=8081
SSH_PORT=8022

SSD_SUBDIRS=(media documenti inbox_ai archivio_ai modelli_gguf logs)
PKGS=(openssh python tmux cmake clang make git termux-api jq curl wget tar
      ninja binutils termux-services procps coreutils findutils)

mkdir -p "$NAS_HOME" "$BIN_DIR" "$CONF_DIR" "$SRC_DIR"

# ------------------------------------------------------------------- log -----
c_ok='\033[1;32m'; c_warn='\033[1;33m'; c_err='\033[1;31m'; c_info='\033[1;36m'; c_off='\033[0m'
_log() { local lvl="$1" col="$2"; shift 2
         printf "%b[%s] %-5s%b %s\n" "$col" "$(date +%H:%M:%S)" "$lvl" "$c_off" "$*" | tee -a "$SETUP_LOG"; }
info() { _log INFO "$c_info" "$@"; }
ok()   { _log OK   "$c_ok"   "$@"; }
warn() { _log WARN "$c_warn" "$@"; }
die()  { _log ERR  "$c_err"  "$@"; exit 1; }
trap 'die "Errore alla riga $LINENO (comando: $BASH_COMMAND). Log: $SETUP_LOG"' ERR

step() { printf "\n%b==> %s%b\n" "$c_info" "$*" "$c_off" | tee -a "$SETUP_LOG"; }

# ============================================================ 1. AMBIENTE ===
step "1/7 Verifica ambiente"
[[ -n "${PREFIX:-}" && -d /data/data/com.termux ]] || die "Questo script va eseguito dentro Termux."
[[ "$(uname -m)" == "aarch64" ]] || die "Architettura $(uname -m) non supportata: serve aarch64."
[[ "$(id -u)" -ne 0 ]] || warn "Stai eseguendo come root: lo stack è pensato per non-root."
ok "Termux su $(uname -m), Android SDK $(getprop ro.build.version.sdk 2>/dev/null || echo '?')"

# ============================================================ 2. PACCHETTI ==
step "2/7 Installazione pacchetti Termux"
info "Aggiornamento repository (può richiedere qualche minuto)…"
yes | pkg update  -y >>"$SETUP_LOG" 2>&1 || warn "pkg update ha restituito avvisi (vedi log)."
yes | pkg upgrade -y >>"$SETUP_LOG" 2>&1 || warn "pkg upgrade ha restituito avvisi (vedi log)."
pkg install -y "${PKGS[@]}" >>"$SETUP_LOG" 2>&1 || die "Installazione pacchetti fallita (vedi $SETUP_LOG)."
ok "Pacchetti installati: ${PKGS[*]}"

# Termux:API: il pacchetto CLI non basta, serve anche l'app Termux:API (F-Droid).
if timeout 15 termux-battery-status >/dev/null 2>&1; then
  ok "Termux:API raggiungibile."
else
  warn "termux-battery-status non risponde: installa l'app 'Termux:API' dallo STESSO store di Termux (F-Droid/GitHub)."
fi

# ============================================================ 3. SSD ========
step "3/7 Rilevamento SSD esterno"
# termux-setup-storage fa creare ad Android la cartella app-specifica su OGNI
# volume rimovibile e crea i link ~/storage/external-N -> /storage/<UUID>/Android/data/com.termux/files
if [[ ! -d "$HOME/storage" ]] || ! ls "$HOME"/storage/external-* >/dev/null 2>&1; then
  info "Eseguo termux-setup-storage: CONCEDI il permesso nel popup Android."
  termux-setup-storage || true
  sleep 6
fi

detect_ssd() {
  local cand real uuid
  # Metodo A: link creati da termux-setup-storage (il più affidabile)
  for cand in "$HOME"/storage/external-*; do
    [[ -e "$cand" ]] || continue
    real="$(readlink -f "$cand")"
    [[ "$real" == /storage/emulated/* ]] && continue
    if touch "$real/.nas_probe" 2>/dev/null; then rm -f "$real/.nas_probe"; echo "$real"; return 0; fi
  done
  # Metodo B: scansione di /storage/<UUID> (formato XXXX-XXXX tipico di exFAT/FAT)
  for cand in /storage/*; do
    uuid="$(basename "$cand")"
    [[ "$uuid" =~ ^[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}$ || "$uuid" =~ ^[0-9A-Fa-f-]{8,}$ ]] || continue
    real="$cand/Android/data/com.termux/files"
    mkdir -p "$real" 2>/dev/null || true
    if touch "$real/.nas_probe" 2>/dev/null; then rm -f "$real/.nas_probe"; echo "$real"; return 0; fi
  done
  return 1
}

if ! SSD_APPDIR="$(detect_ssd)"; then
  # Android non espone le unità USB (OTG) alle app tramite percorsi di file:
  # sono raggiungibili solo con lo Storage Access Framework. Ripiego sulla memoria interna.
  warn "Unità USB non accessibile da Termux (limite di Android, non un guasto)."
  warn "Uso la memoria interna del telefono: /storage/emulated/0/NAS_MAXIAM"
  SSD_APPDIR="/storage/emulated/0/NAS_MAXIAM"
  mkdir -p "$SSD_APPDIR" || die "Impossibile creare $SSD_APPDIR: esegui termux-setup-storage e concedi il permesso."
fi
SSD_UUID="$(echo "$SSD_APPDIR" | cut -d/ -f3)"; [[ "$SSD_UUID" == emulated ]] && SSD_UUID="interna"
NAS_STORAGE="$SSD_APPDIR/nas_storage"
ok "SSD UUID=$SSD_UUID  ->  $NAS_STORAGE"

FS_TYPE="$(df -T "$SSD_APPDIR" 2>/dev/null | awk 'NR==2{print $2}' || true)"
info "Filesystem rilevato: ${FS_TYPE:-sconosciuto (Android lo espone via FUSE/sdcardfs)}"
warn "ATTENZIONE: i dati in Android/data/com.termux vengono CANCELLATI se disinstalli Termux. Fai backup."

# ============================================================ 4. STRUTTURA ==
step "4/7 Creazione struttura dati sull'SSD"
for d in "${SSD_SUBDIRS[@]}"; do mkdir -p "$NAS_STORAGE/$d"; done
mkdir -p "$NAS_STORAGE/media"/{foto,video,musica} "$NAS_STORAGE/logs"/{services,ai}
echo "MAXIAM Edge-NAS — creato il $(date -Iseconds)" > "$NAS_STORAGE/.nas_marker"
ok "Cartelle: ${SSD_SUBDIRS[*]}"
df -h "$NAS_STORAGE" | tee -a "$SETUP_LOG"

# ============================================================ 5. FILEBROWSER =
step "5/7 FileBrowser (linux-arm64)"
if [[ -x "$BIN_DIR/filebrowser" ]]; then
  ok "FileBrowser già presente: $("$BIN_DIR/filebrowser" version 2>/dev/null | head -1)"
else
  info "Recupero ultima release da GitHub…"
  FB_URL="$(curl -fsSL https://api.github.com/repos/filebrowser/filebrowser/releases/latest \
           | jq -r '.assets[] | select(.name=="linux-arm64-filebrowser.tar.gz") | .browser_download_url')"
  [[ -n "$FB_URL" && "$FB_URL" != "null" ]] || die "Asset linux-arm64 di FileBrowser non trovato."
  tmp="$(mktemp -d)"
  curl -fL --retry 3 -o "$tmp/fb.tar.gz" "$FB_URL"
  tar -xzf "$tmp/fb.tar.gz" -C "$tmp"
  install -m 755 "$tmp/filebrowser" "$BIN_DIR/filebrowser"
  rm -rf "$tmp"
  ok "FileBrowser installato: $("$BIN_DIR/filebrowser" version 2>/dev/null | head -1)"
fi

FB_DB="$NAS_HOME/filebrowser.db"          # DB in memoria interna: exFAT + lock Bolt = rischio corruzione
if [[ ! -f "$FB_DB" ]]; then
  FB_ADMIN_PASS="$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 16)"
  "$BIN_DIR/filebrowser" -d "$FB_DB" config init >>"$SETUP_LOG" 2>&1
  "$BIN_DIR/filebrowser" -d "$FB_DB" config set \
      --address 0.0.0.0 --port "$FB_PORT" --root "$NAS_STORAGE" \
      --log "$NAS_STORAGE/logs/services/filebrowser.log" >>"$SETUP_LOG" 2>&1
  "$BIN_DIR/filebrowser" -d "$FB_DB" users add admin "$FB_ADMIN_PASS" --perm.admin >>"$SETUP_LOG" 2>&1
  umask 077; printf 'utente: admin\npassword: %s\n' "$FB_ADMIN_PASS" > "$CONF_DIR/filebrowser_credentials.txt"
  ok "FileBrowser configurato. Credenziali in $CONF_DIR/filebrowser_credentials.txt (cambiale al primo accesso)."
else
  "$BIN_DIR/filebrowser" -d "$FB_DB" config set --root "$NAS_STORAGE" >>"$SETUP_LOG" 2>&1 || true
  ok "Database FileBrowser esistente: root aggiornata su $NAS_STORAGE"
fi

# ============================================================ 6. LLAMA.CPP ==
step "6/7 Compilazione llama.cpp (ARMv8.2-A + dotprod + fp16, OpenMP)"
LLAMA_SRC="$SRC_DIR/llama.cpp"
if [[ -d "$LLAMA_SRC/.git" ]]; then
  info "Aggiorno sorgenti…"; git -C "$LLAMA_SRC" pull --ff-only >>"$SETUP_LOG" 2>&1 || warn "git pull fallito, uso i sorgenti presenti."
else
  git clone --depth 1 https://github.com/ggml-org/llama.cpp "$LLAMA_SRC" >>"$SETUP_LOG" 2>&1
fi

# Snapdragon 778G = 1xA78@2.4 + 3xA78@2.2 + 4xA55@1.9 -> armv8.2-a con dotprod e fp16.
# GGML_NATIVE=OFF + arch esplicita: build riproducibile e indipendente dal core su cui gira clang.
# LLAMA_CURL=OFF: i modelli li scarichiamo noi, niente dipendenza libcurl nel binario.
JOBS=4   # non 8: con 8 job clang può saturare la RAM e Android uccide Termux
cmake -S "$LLAMA_SRC" -B "$LLAMA_SRC/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DGGML_NATIVE=OFF \
  -DGGML_CPU_ARM_ARCH="armv8.2-a+dotprod+fp16" \
  -DGGML_OPENMP=ON \
  -DLLAMA_CURL=OFF \
  -DLLAMA_BUILD_TESTS=OFF \
  -DLLAMA_BUILD_EXAMPLES=OFF \
  -DLLAMA_BUILD_SERVER=ON >>"$SETUP_LOG" 2>&1 || die "cmake fallito (vedi $SETUP_LOG)."
info "Compilo con $JOBS job (10-25 minuti; tieni il telefono in carica e lo schermo acceso)…"
termux-wake-lock 2>/dev/null || true
cmake --build "$LLAMA_SRC/build" --config Release -j "$JOBS" --target llama-server llama-cli >>"$SETUP_LOG" 2>&1 \
  || die "Compilazione fallita (vedi $SETUP_LOG)."
for b in llama-server llama-cli; do install -m 755 "$LLAMA_SRC/build/bin/$b" "$BIN_DIR/$b"; done
"$BIN_DIR/llama-server" --version >>"$SETUP_LOG" 2>&1 && ok "llama-server pronto in $BIN_DIR"

# ============================================================ 7. CONFIG =====
step "7/7 Scrittura configurazione"
[[ -f "$CONF_FILE" ]] && cp "$CONF_FILE" "$CONF_FILE.bak.$(date +%s)"
cat > "$CONF_FILE" <<EOF
# MAXIAM Edge-NAS — generato da setup_nas.sh il $(date -Iseconds)
NAS_HOME="$NAS_HOME"
BIN_DIR="$BIN_DIR"
SSD_UUID="$SSD_UUID"
SSD_APPDIR="$SSD_APPDIR"
NAS_STORAGE="$NAS_STORAGE"
LOG_DIR="$NAS_STORAGE/logs/services"
MODELS_DIR="$NAS_STORAGE/modelli_gguf"
INBOX_DIR="$NAS_STORAGE/inbox_ai"
ARCHIVE_DIR="$NAS_STORAGE/archivio_ai"
FB_DB="$FB_DB"

SSH_PORT=$SSH_PORT
FB_PORT=$FB_PORT
GUARDIAN_PORT=$GUARDIAN_PORT
LLAMA_PORT=$LLAMA_PORT

# --- Motore IA (on-demand, gestito dallo Step 2) ---
# Nome del file .gguf dentro modelli_gguf (Q4_K_M, 1.0-1.5 GB consigliati)
LLAMA_MODEL=""
LLAMA_CTX=2048
LLAMA_THREADS=4          # solo i 4 core A78: i core A55 rallentano il token rate
LLAMA_AUTOSTART=0        # 0 = Smart Sleep (avvio su richiesta), 1 = sempre attivo
LLAMA_IDLE_TIMEOUT=300   # secondi di inattività prima dello spegnimento (Step 2)

# --- Soglie di protezione ---
TEMP_MAX_C=42            # sopra questa temperatura batteria l'IA viene fermata
RAM_MIN_FREE_MB=900      # RAM disponibile minima per avviare l'IA
EOF
ok "Configurazione: $CONF_FILE"

IP_LAN="$(ip -4 addr show wlan0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 || true)"
cat <<EOF | tee -a "$SETUP_LOG"

============================================================================
 SETUP COMPLETATO
============================================================================
 Dati NAS (SSD)    : $NAS_STORAGE
 Binari (interno)  : $BIN_DIR
 Configurazione    : $CONF_FILE

 PROSSIMI PASSI
 1) Password SSH:          passwd
 2) Copia un modello .gguf in:  $NAS_STORAGE/modelli_gguf
    e imposta LLAMA_MODEL in $CONF_FILE
 3) Avvio servizi:         ./start_all.sh start
 4) Accesso (LAN ${IP_LAN:-<ip-telefono>}):
      FileBrowser  http://${IP_LAN:-<ip>}:$FB_PORT
      SSH          ssh -p $SSH_PORT $(whoami)@${IP_LAN:-<ip>}
 5) Configura Android come indicato nel README (batteria, phantom process).
============================================================================
EOF
