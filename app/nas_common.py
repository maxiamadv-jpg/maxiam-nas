"""
nas_common.py — funzioni condivise da nas_guardian.py e ai_folder_watcher.py
MAXIAM Edge-NAS · Step 2

Gestisce: configurazione, stato dispositivo (batteria/temperatura/RAM/spazio),
servizi tmux e il ciclo di vita on-demand di llama-server ("Smart Sleep").
Solo libreria standard di Python: niente pacchetti da compilare su Termux.
"""
import json, os, shutil, signal, subprocess, time, urllib.request, urllib.error
from pathlib import Path

HOME = Path.home()
CONF_FILE = HOME / "nas/config/nas.conf"
STATE_DIR = HOME / "nas/run"
STATE_DIR.mkdir(parents=True, exist_ok=True)
LLAMA_PID = STATE_DIR / "llama.pid"
LLAMA_ACTIVITY = STATE_DIR / "llama.activity"
LLAMA_LOCK = STATE_DIR / "llama.lock"


# ------------------------------------------------------------------ config --
def load_conf() -> dict:
    """Legge nas.conf (formato KEY="valore", commenti con #)."""
    conf = {}
    if CONF_FILE.exists():
        for line in CONF_FILE.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                conf[k.strip()] = v.strip().strip('"').strip("'")
    return conf


def cfg(key, default=None, cast=str):
    v = load_conf().get(key, "")
    if v == "":
        return default
    try:
        return cast(v)
    except ValueError:
        return default


def log(component: str, msg: str):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    logdir = cfg("LOG_DIR")
    if logdir:
        try:
            p = Path(logdir).parent / "ai"
            p.mkdir(parents=True, exist_ok=True)
            with open(p / f"{component}.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


# ------------------------------------------------------- stato dispositivo --
def run(cmd, timeout=10) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


_batt_cache = {"t": 0, "v": None}


def battery() -> dict:
    """termux-battery-status è lento (~1s): cache di 20 secondi."""
    if time.time() - _batt_cache["t"] < 20 and _batt_cache["v"]:
        return _batt_cache["v"]
    out = run(["termux-battery-status"], timeout=15)
    try:
        v = json.loads(out)
    except ValueError:
        v = {}
    _batt_cache.update(t=time.time(), v=v)
    return v


def temperature() -> float:
    t = battery().get("temperature")
    return float(t) if t is not None else 0.0


def ram() -> dict:
    info = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0]) // 1024  # MB
    except OSError:
        pass
    return {"total_mb": info.get("MemTotal", 0), "available_mb": info.get("MemAvailable", 0)}


def disk() -> dict:
    path = cfg("NAS_STORAGE", str(HOME))
    try:
        u = shutil.disk_usage(path)
        return {"total_gb": round(u.total / 1e9, 1), "used_gb": round(u.used / 1e9, 1),
                "free_gb": round(u.free / 1e9, 1), "pct": round(u.used * 100 / u.total, 1)}
    except OSError:
        return {"total_gb": 0, "used_gb": 0, "free_gb": 0, "pct": 0}


# ------------------------------------------------------------------ servizi --
SERVICES = ["sshd", "filebrowser", "guardian", "watcher", "monitor", "prezzi"]


def service_running(name: str) -> bool:
    try:
        return subprocess.run(["tmux", "has-session", "-t", f"nas-{name}"],
                              capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def restart_service(name: str) -> bool:
    """Riavvia un servizio (non il guardian stesso, che servirebbe la risposta)."""
    if name not in SERVICES or name == "guardian":
        return False
    subprocess.run(["tmux", "kill-session", "-t", f"nas-{name}"], capture_output=True)
    time.sleep(1)
    subprocess.Popen(["bash", str(HOME / "start_all.sh"), "start"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


# ------------------------------------------------------------- llama-server --
def llama_url(path=""):
    return f"http://127.0.0.1:{cfg('LLAMA_PORT', 8081, int)}{path}"


def model_path():
    m = cfg("LLAMA_MODEL", "")
    if not m:
        return None
    p = Path(m) if m.startswith("/") else Path(cfg("MODELS_DIR", "")) / m
    return p if p.exists() else None


def llama_healthy() -> bool:
    try:
        with urllib.request.urlopen(llama_url("/health"), timeout=2) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _pid():
    try:
        pid = int(LLAMA_PID.read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def llama_status() -> str:
    if llama_healthy():
        return "attivo"
    if _pid():
        return "in avvio"
    return "spento"


def touch_activity():
    LLAMA_ACTIVITY.write_text(str(time.time()))


def idle_seconds() -> float:
    try:
        return time.time() - float(LLAMA_ACTIVITY.read_text())
    except (OSError, ValueError):
        return 1e9


def can_start_llama():
    """Ritorna (ok, motivo). Protegge RAM e temperatura."""
    if not model_path():
        return False, "Nessun modello configurato (LLAMA_MODEL in nas.conf)"
    need = cfg("RAM_MIN_FREE_MB", 900, int)
    avail = ram()["available_mb"]
    if avail and avail < need:
        return False, f"RAM insufficiente: {avail} MB liberi, servono {need} MB"
    tmax = cfg("TEMP_MAX_C", 42, float)
    t = temperature()
    if t and t >= tmax:
        return False, f"Temperatura troppo alta: {t:.1f}°C (limite {tmax:.0f}°C)"
    return True, "ok"


def start_llama(wait=True, timeout=180):
    """Avvia llama-server se spento. Ritorna (ok, messaggio)."""
    touch_activity()
    if llama_healthy():
        return True, "già attivo"
    if not _pid():
        ok, why = can_start_llama()
        if not ok:
            return False, why
        binp = Path(cfg("BIN_DIR", str(HOME / "nas/bin"))) / "llama-server"
        logf = open(Path(cfg("LOG_DIR", str(STATE_DIR))) / "llama.log", "a")
        cmd = [str(binp), "-m", str(model_path()),
               "-c", str(cfg("LLAMA_CTX", 2048, int)),
               "-t", str(cfg("LLAMA_THREADS", 4, int)),
               "--host", "127.0.0.1", "--port", str(cfg("LLAMA_PORT", 8081, int)),
               "--parallel", "1"]
        p = subprocess.Popen(cmd, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        LLAMA_PID.write_text(str(p.pid))
    if not wait:
        return True, "avvio in corso"
    t0 = time.time()
    while time.time() - t0 < timeout:
        if llama_healthy():
            return True, "avviato"
        if not _pid():
            return False, "llama-server si è chiuso durante l'avvio (vedi logs/services/llama.log)"
        time.sleep(2)
    return False, "timeout di avvio"


def stop_llama():
    pid = _pid()
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(20):
            if not _pid():
                break
            time.sleep(0.5)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    LLAMA_PID.unlink(missing_ok=True)
    return True


def chat(messages, max_tokens=400, temperature_=0.3, timeout=600) -> str:
    touch_activity()
    body = json.dumps({"messages": messages, "max_tokens": max_tokens,
                       "temperature": temperature_, "stream": False}).encode()
    req = urllib.request.Request(llama_url("/v1/chat/completions"), data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    touch_activity()
    return data["choices"][0]["message"]["content"].strip()
