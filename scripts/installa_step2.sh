#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
#  installa_step2.sh — MAXIAM Edge-NAS · Step 2 (Dashboard + IA automatica)
#  Uso: bash installa_step2.sh   (dalla cartella dove hai scaricato i file)
# =============================================================================
set -Eeuo pipefail
G='\033[1;32m'; Y='\033[1;33m'; R='\033[1;31m'; C='\033[1;36m'; N='\033[0m'
ok(){ printf "${G}[OK]${N}   %s\n" "$*"; }; info(){ printf "${C}[INFO]${N} %s\n" "$*"; }
warn(){ printf "${Y}[WARN]${N} %s\n" "$*"; }; die(){ printf "${R}[ERR]${N}  %s\n" "$*"; exit 1; }
trap 'die "Errore alla riga $LINENO: $BASH_COMMAND"' ERR

CONF="$HOME/nas/config/nas.conf"; APP="$HOME/nas/app"; MODELS="$HOME/nas/models"
[[ -f "$CONF" ]] || die "Manca $CONF: esegui prima lo Step 1."
SRC="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"

info "1/5 Pacchetti (poppler per leggere i PDF)…"
pkg install -y python poppler >/dev/null 2>&1 || die "Installazione pacchetti fallita."
command -v pdftotext >/dev/null || die "pdftotext non disponibile."
ok "Python $(python -V 2>&1 | cut -d' ' -f2), pdftotext pronti"

info "2/5 Copio i programmi…"
mkdir -p "$APP"
for f in nas_common.py nas_guardian.py ai_folder_watcher.py; do
  src="$(ls -t "$SRC"/${f%.py}*.py 2>/dev/null | head -1)"   # gestisce anche "file (1).py"
  [[ -n "$src" ]] || die "Non trovo $f nella cartella $SRC"
  cp "$src" "$APP/$f"
done
python -m py_compile "$APP"/*.py && ok "Programmi in $APP"

info "3/5 Modello IA: Qwen2.5 1.5B Instruct Q4_K_M (circa 1,1 GB)…"
mkdir -p "$MODELS"
MODEL="$MODELS/qwen2.5-1.5b-instruct-q4_k_m.gguf"
URL="https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"
if [[ -f "$MODEL" && $(stat -c%s "$MODEL") -gt 1000000000 ]]; then
  ok "Modello già presente"
else
  curl -fL --retry 5 -C - -o "$MODEL" "$URL" || die "Download del modello fallito: rilancia lo script, riprende da dove si era fermato."
  ok "Modello scaricato"
fi

info "4/5 Configurazione…"
setkv(){ if grep -q "^$1=" "$CONF"; then sed -i "s|^$1=.*|$1=\"$2\"|" "$CONF"; else echo "$1=\"$2\"" >> "$CONF"; fi; }
setkv LLAMA_MODEL "$MODEL"
if ! grep -q '^GUARDIAN_PASS=' "$CONF"; then
  setkv GUARDIAN_PASS "$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 12)"
fi
ok "nas.conf aggiornato"

info "5/5 Avvio dashboard e IA automatica…"
bash "$HOME/start_all.sh" start >/dev/null 2>&1 || true
sleep 3
for s in guardian watcher; do
  tmux has-session -t "nas-$s" 2>/dev/null && ok "$s attivo" || warn "$s non partito: tmux attach -t nas-$s"
done

PASS="$(grep '^GUARDIAN_PASS=' "$CONF" | cut -d'"' -f2)"
cat <<MSG

============================================================
 STEP 2 COMPLETATO
============================================================
 Dashboard:  http://<ip-telefono>:8090
             utente: admin   password: $PASS
 IA:         metti un .pdf/.txt/.md in  nas_storage/inbox_ai
             il riassunto arriva in     nas_storage/archivio_ai
 Stato servizi:  ~/start_all.sh status
============================================================
MSG
