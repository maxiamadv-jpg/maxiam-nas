"""
site_deploy.py — MAXIAM NAS · sito web su Aruba (FTP)

  scarica()   copia il sito online nella cartella di lavoro  nas_storage/sito_web
  pubblica()  backup della versione online, poi invio dei soli file cambiati
  ripristina(nome_backup)  rimette online un backup

Usa lftp (FTP con TLS quando il server lo permette). Le credenziali stanno solo in
nas.conf sul telefono (FTP_HOST, FTP_USER, FTP_PASS, FTP_DIR) e la password viene
passata a lftp tramite variabile d'ambiente, mai sulla riga di comando.
Per sicurezza "pubblica" NON cancella file online: i file rimossi in locale vanno
eliminati a mano (o con FileBrowser dopo un nuovo scarica()).
"""
import json, os, shutil, subprocess, threading, time
from pathlib import Path

import nas_common as nc

STATE = nc.STATE_DIR / "site_deploy.json"
_lock = threading.Lock()
KEEP_BACKUPS = 10


def dirs():
    base = Path(nc.cfg("NAS_STORAGE", str(nc.HOME)))
    work, backups = base / "sito_web", base / "sito_web_backup"
    work.mkdir(parents=True, exist_ok=True)
    backups.mkdir(parents=True, exist_ok=True)
    return work, backups


def configured():
    return all(nc.cfg(k, "") for k in ("FTP_HOST", "FTP_USER", "FTP_PASS"))


def _state(**kw):
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        st = {}
    st.update(kw)
    STATE.write_text(json.dumps(st))
    return st


def state():
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        st = {}
    _, backups = dirs()
    st["backups"] = sorted((d.name for d in backups.iterdir() if d.is_dir()), reverse=True)[:KEEP_BACKUPS]
    st["configured"] = configured()
    st["host"] = nc.cfg("FTP_HOST", "")
    st["user"] = nc.cfg("FTP_USER", "")
    st["dir"] = nc.cfg("FTP_DIR", "")
    return st


def _lftp(script: str, timeout=1800):
    """Esegue comandi lftp. Ritorna (ok, output)."""
    if not shutil.which("lftp"):
        return False, "lftp non installato (si installa col prossimo aggiornamento, o: pkg install lftp)"
    head = ("set cmd:fail-exit yes; set net:timeout 20; set net:max-retries 2; set net:reconnect-interval-base 5; "
            "set ftp:ssl-allow yes; set ssl:verify-certificate no; set ftp:passive-mode yes; "
            f"open -u '{nc.cfg('FTP_USER')}' --env-password '{nc.cfg('FTP_HOST')}'; ")
    env = dict(os.environ, LFTP_PASSWORD=nc.cfg("FTP_PASS", ""))
    try:
        p = subprocess.run(["lftp", "-c", head + script], capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False, "Tempo scaduto"
    out = (p.stdout + p.stderr).strip()
    out = out.replace(nc.cfg("FTP_PASS", "") or "\0", "***")
    return p.returncode == 0, out[-1500:]


def remote_dir():
    """Cartella del sito sul server: FTP_DIR se impostata, altrimenti la deduce (Aruba: www.dominio o radice)."""
    d = nc.cfg("FTP_DIR", "")
    if d:
        return d
    ok, out = _lftp("cls -1 /", timeout=60)
    if not ok:
        return "/"
    names = [n.strip().strip("/") for n in out.splitlines()]
    for n in names:
        if n.startswith("www.") or n in ("public_html", "htdocs", "httpdocs"):
            return "/" + n
    return "/"


def test():
    ok, out = _lftp("cls -1 /", timeout=60)
    return ok, ("Connessione riuscita. Contenuto: " + ", ".join(out.split()[:12])) if ok else ("Connessione fallita: " + out[-300:])


def _prune(backups: Path):
    for d in sorted((d for d in backups.iterdir() if d.is_dir()), reverse=True)[KEEP_BACKUPS:]:
        shutil.rmtree(d, ignore_errors=True)


def _backup(rd):
    _, backups = dirs()
    dest = backups / time.strftime("%Y%m%d_%H%M%S")
    ok, out = _lftp(f"mirror --parallel=3 --no-perms '{rd}' '{dest}'")
    if ok:
        _prune(backups)
    else:
        shutil.rmtree(dest, ignore_errors=True)
    return ok, dest.name, out


def _run(job, fn):
    if not _lock.acquire(blocking=False):
        return False, "Un'altra operazione sul sito è in corso"
    _state(running=job, started=time.strftime("%d/%m %H:%M:%S"), result="")

    def work():
        try:
            ok, msg = fn()
        except Exception as e:
            ok, msg = False, f"Errore: {e}"
        nc.log("sito", f"{job}: {'OK' if ok else 'ERRORE'} — {msg[:300]}")
        _state(running="", result=("✅ " if ok else "❌ ") + msg[:600], finished=time.strftime("%d/%m %H:%M:%S"))
        _lock.release()

    threading.Thread(target=work, daemon=True).start()
    return True, f"{job} avviato"


def scarica():
    def fn():
        rd = remote_dir()
        work, _ = dirs()
        ok, out = _lftp(f"mirror --parallel=3 --no-perms '{rd}' '{work}'")
        n = sum(1 for _ in work.rglob("*") if _.is_file())
        return ok, (f"Sito scaricato da {rd}: {n} file in sito_web" if ok else out)
    return _run("Scarica sito", fn)


def pubblica():
    def fn():
        work, _ = dirs()
        if not any(work.iterdir()):
            return False, "La cartella sito_web è vuota: prima usa 'Scarica sito'"
        rd = remote_dir()
        ok, name, out = _backup(rd)
        if not ok:
            return False, "Backup della versione online fallito, pubblicazione annullata: " + out[-300:]
        ok, out = _lftp(f"mirror -R -v --only-newer --parallel=3 --no-perms --exclude-glob .* '{work}' '{rd}'")
        sent = sum(1 for l in out.splitlines() if l.startswith("Transferring file"))
        return ok, (f"Pubblicato su {rd} ({sent} file inviati). Backup precedente: {name}" if ok else out)
    return _run("Pubblica", fn)


def ripristina(name):
    def fn():
        _, backups = dirs()
        src = backups / Path(name).name
        if not src.is_dir():
            return False, "Backup non trovato"
        rd = remote_dir()
        ok, out = _lftp(f"mirror -R --parallel=3 --no-perms '{src}' '{rd}'")
        return ok, (f"Ripristinato il backup {src.name} su {rd}" if ok else out)
    return _run("Ripristina", fn)


def save_config(host, user, password, rdir):
    import re
    host = host.strip().removeprefix("ftp://").removeprefix("ftps://").strip("/")
    if not re.match(r"^[\w.-]+(:\d+)?$", host) or not user.strip():
        return False, "Server o utente non validi"
    if "'" in user or "'" in rdir or '"' in password:
        return False, "Caratteri non ammessi (apici)"
    lines = nc.CONF_FILE.read_text(encoding="utf-8").splitlines()
    vals = {"FTP_HOST": host, "FTP_USER": user.strip(), "FTP_DIR": rdir.strip()}
    if password:
        vals["FTP_PASS"] = password
    lines = [l for l in lines if l.split("=", 1)[0].strip() not in vals]
    lines += [f'{k}="{v}"' for k, v in vals.items()]
    nc.CONF_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(nc.CONF_FILE, 0o600)
    return True, "Dati FTP salvati"
