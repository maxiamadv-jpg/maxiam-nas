#!/data/data/com.termux/files/usr/bin/python
"""
site_monitor.py — MAXIAM NAS · controllo dei siti web

Ogni CHECK_EVERY secondi controlla i siti elencati in ~/nas/config/siti.txt
(uno per riga). Se un sito non risponde per 2 controlli di fila, invia una notifica:
  - sul telefono NAS (termux-notification)
  - sul tuo telefono tramite ntfy (app gratuita), se NTFY_TOPIC è impostato in nas.conf
Quando il sito torna online arriva una seconda notifica.
Lo stato è salvato in ~/nas/run/sites.json (letto dall'app sulla porta 8090).
"""
import json, ssl, subprocess, time, urllib.error, urllib.request
from pathlib import Path

import nas_common as nc

SITES_FILE = nc.HOME / "nas/config/siti.txt"
STATE_FILE = nc.STATE_DIR / "sites.json"
CHECK_EVERY = 600          # 10 minuti
FAILS_BEFORE_ALERT = 2     # evita falsi allarmi per un singolo errore di rete
UA = "Mozilla/5.0 (Linux; Android 14) MAXIAM-NAS-Monitor/1.0"


def sites():
    if not SITES_FILE.exists():
        return []
    out = []
    for line in SITES_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        u = line.split("#", 1)[0].strip().rstrip("/") or line   # il frammento (#home) non conta
        if u:
            out.append(u if u.startswith("http") else "https://" + u)
    return list(dict.fromkeys(out))


def check(url):
    t0 = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=20, context=ssl.create_default_context()) as r:
            r.read(2048)
            return {"ok": 200 <= r.status < 400, "code": r.status, "ms": int((time.time() - t0) * 1000), "error": ""}
    except urllib.error.HTTPError as e:
        return {"ok": e.code < 500 and e.code not in (404, 410), "code": e.code, "ms": int((time.time() - t0) * 1000), "error": f"HTTP {e.code}"}
    except ssl.SSLCertVerificationError as e:
        return {"ok": False, "code": 0, "ms": 0, "error": f"Certificato SSL non valido: {e.reason}"}
    except Exception as e:
        reason = getattr(e, "reason", e)
        return {"ok": False, "code": 0, "ms": 0, "error": str(reason)[:120]}


def internet_ok():
    for u in ("https://www.google.com/generate_204", "https://1.1.1.1"):
        try:
            urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=8)
            return True
        except Exception:
            continue
    return False


def notify(title, msg, urgent=False):
    nc.log("monitor", f"NOTIFICA: {title} — {msg}")
    subprocess.run(["termux-notification", "--id", "nas-monitor", "--title", title, "--content", msg],
                   capture_output=True, timeout=15) if Path("/data/data/com.termux").exists() else None
    topic = nc.cfg("NTFY_TOPIC", "")
    if topic:
        try:
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=msg.encode("utf-8"),
                                         headers={"Title": title.encode("utf-8").decode("latin-1", "ignore"),
                                                  "Priority": "high" if urgent else "default",
                                                  "Tags": "rotating_light" if urgent else "white_check_mark"})
            urllib.request.urlopen(req, timeout=15)
        except Exception as e:
            nc.log("monitor", f"ntfy non raggiungibile: {e}")


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def main():
    nc.log("monitor", "Controllo siti avviato")
    if not SITES_FILE.exists():                      # primo avvio: sito già indicato dall'utente
        SITES_FILE.parent.mkdir(parents=True, exist_ok=True)
        SITES_FILE.write_text("https://www.fitfun.it\n", encoding="utf-8")
    state = load_state()
    while True:
        try:
            current = sites()
            state = {u: state.get(u, {}) for u in current}
            if current and internet_ok():
                for u in current:
                    r = check(u)
                    s = state[u]
                    s.update(r, last=time.strftime("%d/%m %H:%M"))
                    if r["ok"]:
                        if s.get("alerted"):
                            down_for = int((time.time() - s.get("down_since", time.time())) / 60)
                            notify("✅ Sito di nuovo online", f"{u} risponde di nuovo (era giù da circa {down_for} min)")
                        s.update(fails=0, alerted=False, down_since=None)
                    else:
                        s["fails"] = s.get("fails", 0) + 1
                        s.setdefault("down_since", time.time())
                        if s["down_since"] is None:
                            s["down_since"] = time.time()
                        if s["fails"] >= FAILS_BEFORE_ALERT and not s.get("alerted"):
                            notify("🚨 Sito non raggiungibile", f"{u} — {r['error'] or 'nessuna risposta'}", urgent=True)
                            s["alerted"] = True
            elif current:
                nc.log("monitor", "Internet assente sul NAS: controllo rimandato")
            STATE_FILE.write_text(json.dumps(state))
        except Exception as e:
            nc.log("monitor", f"Errore nel ciclo: {e}")
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
