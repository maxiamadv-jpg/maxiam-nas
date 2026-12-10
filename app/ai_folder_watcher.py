#!/data/data/com.termux/files/usr/bin/python
"""
ai_folder_watcher.py — MAXIAM Edge-NAS · Step 2

Controlla la cartella inbox_ai ogni 10 secondi. Per ogni file .txt / .md / .pdf:
  1. estrae il testo (pdftotext per i PDF)
  2. accende l'IA solo se serve (Smart Sleep)
  3. genera riassunto strutturato + tag (documenti lunghi: riassunto a blocchi)
  4. salva <data>_<nome>.md in archivio_ai e sposta l'originale in archivio_ai/originali
  5. dopo LLAMA_IDLE_TIMEOUT secondi senza lavoro spegne l'IA e libera la RAM
"""
import html, re, shutil, subprocess, time, traceback, zipfile
from datetime import datetime
from pathlib import Path

import nas_common as nc

EXTS = {".txt", ".md", ".pdf", ".docx", ".epub"}
CHUNK_CHARS = 4000      # ~1100-1300 token: entra nel contesto 2048 con la risposta
MAX_CHUNKS = 8          # oltre, si riassumono solo le prime ~32.000 lettere
POLL = 10
SETTLE = 15             # secondi di "silenzio" prima di toccare un file (upload in corso)

SYSTEM = ("Sei un archivista preciso. Rispondi sempre in italiano, in modo conciso e fedele al testo. "
          "Non inventare informazioni che non sono nel testo.")


def extract_text(p: Path) -> str:
    if p.suffix.lower() == ".pdf":
        out = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(p), "-"],
                             capture_output=True, text=True, timeout=300)
        if out.returncode != 0:
            raise RuntimeError(f"pdftotext: {out.stderr.strip()[:200]}")
        text = out.stdout
    elif p.suffix.lower() == ".docx":
        with zipfile.ZipFile(p) as z:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
        xml = re.sub(r"</w:p>", "\n\n", xml)
        xml = re.sub(r"<w:tab/>", " ", xml)
        text = html.unescape(re.sub(r"<[^>]+>", "", xml))
    elif p.suffix.lower() == ".epub":
        parts = []
        with zipfile.ZipFile(p) as z:
            for n in sorted(z.namelist()):
                if n.lower().endswith((".xhtml", ".html", ".htm")):
                    h = z.read(n).decode("utf-8", "replace")
                    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", "", h)
                    h = re.sub(r"(?i)</(p|div|h\d|li)>", "\n\n", h)
                    parts.append(html.unescape(re.sub(r"<[^>]+>", "", h)))
        text = "\n\n".join(parts)
    else:
        text = p.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def chunks(text: str):
    parts, cur = [], ""
    for para in text.split("\n\n"):
        while len(para) > CHUNK_CHARS:            # paragrafo enorme: taglio netto
            parts.append(cur + para[:CHUNK_CHARS]); cur = ""
            para = para[CHUNK_CHARS:]
        if len(cur) + len(para) > CHUNK_CHARS:
            parts.append(cur); cur = ""
        cur += para + "\n\n"
    if cur.strip():
        parts.append(cur)
    return [c for c in parts if c.strip()]


def clean(s: str) -> str:
    return re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()


def wait_cool():
    tmax = nc.cfg("TEMP_MAX_C", 42, float)
    while True:
        t = nc.temperature()
        if not t or t < tmax - 2:
            return
        nc.log("watcher", f"Temperatura {t:.1f}°C: pausa di raffreddamento")
        nc.stop_llama()
        time.sleep(120)


def digest(text: str):
    """Ritorna (testo_da_usare, troncato). Documenti lunghi: note per blocchi distribuiti."""
    parts = chunks(text)
    truncated = len(parts) > MAX_CHUNKS
    if truncated:
        # campiona blocchi distribuiti su TUTTO il documento (non solo l'inizio/indice)
        step = (len(parts) - 1) / (MAX_CHUNKS - 1)
        parts = [parts[round(i * step)] for i in range(MAX_CHUNKS)]
    if len(parts) == 1:
        return parts[0], False
    notes = []
    for i, c in enumerate(parts, 1):
        wait_cool()
        nc.log("watcher", f"  blocco {i}/{len(parts)}")
        notes.append(clean(nc.chat([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Riassumi in 4-6 punti elenco le idee e i fatti principali di questa parte di documento. Se è solo un indice o un sommario, scrivi soltanto: (indice).\n\n{c}"}],
            max_tokens=220)))
    return "\n".join(n for n in notes if "(indice)" not in n)[:CHUNK_CHARS], truncated


def summarize(text: str, name: str) -> str:
    source, truncated = digest(text)
    wait_cool()
    prompt = (f"Documento: {name}\n\nTesto:\n{source}\n\n"
              "Produci ESATTAMENTE questo formato Markdown:\n"
              "## Sintesi\n(3-5 frasi)\n\n## Punti chiave\n- ...\n- ...\n- ...\n\n"
              "## Tag\n#tag1 #tag2 #tag3 #tag4 #tag5\n\n## Tipo documento\n(una parola: es. libro, saggio, capitolo, contratto, fattura, articolo, nota, email)")
    out = clean(nc.chat([{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": prompt}], max_tokens=450))
    if truncated:
        out += f"\n\n*Nota: documento lungo ({len(text):,} caratteri), analizzati {MAX_CHUNKS} estratti distribuiti dall'inizio alla fine.*".replace(",", ".")
    return out


SOCIAL_SYSTEM = ("Sei un social media manager italiano esperto di crescita personale ed editoria. "
                 "Scrivi in italiano naturale, coinvolgente, senza esagerazioni e senza inventare fatti che non sono nel testo.")


def social_posts(text: str, name: str) -> str:
    source, _ = digest(text)
    wait_cool()
    base = f"Contenuto di partenza ({name}):\n{source[:3000]}\n\n"
    posts = []
    specs = [
        ("Instagram", "Scrivi UN post Instagram: frase d'apertura forte, 3 brevi paragrafi con qualche emoji, "
                      "una domanda finale per i commenti, poi una riga con 15 hashtag pertinenti in italiano (mix di popolari e di nicchia).", 420),
        ("Facebook", "Scrivi UN post Facebook più disteso (120-180 parole), tono caldo e riflessivo, "
                     "chiusura con invito all'azione, poi 5 hashtag.", 380),
        ("X / Threads", "Scrivi UN post breve per X/Threads: massimo 260 caratteri, incisivo, con 2-3 hashtag.", 120),
    ]
    for title, instr, mt in specs:
        wait_cool()
        nc.log("watcher", f"  post {title}")
        posts.append(f"## {title}\n\n" + clean(nc.chat(
            [{"role": "system", "content": SOCIAL_SYSTEM},
             {"role": "user", "content": base + instr + " Rispondi solo con il testo del post."}],
            max_tokens=mt, temperature_=0.7)))
    return "\n\n".join(posts)


def unique(dest: Path) -> Path:
    if not dest.exists():
        return dest
    i = 2
    while (d := dest.with_name(f"{dest.stem}_{i}{dest.suffix}")).exists():
        i += 1
    return d


def process(p: Path, archive: Path, mode: str = "riassunto"):
    t0 = time.time()
    nc.log("watcher", f"Elaboro: {p.name}")
    text = extract_text(p)
    if len(text) < 30:
        raise RuntimeError("testo vuoto o quasi (PDF scansionato senza testo?)")
    ok, why = nc.start_llama()
    if not ok:
        raise TemporaryError(why)
    summary = social_posts(text, p.name) if mode == "social" else summarize(text, p.name)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    suffix = "_post-social" if mode == "social" else ""
    md = unique(archive / f"{stamp}_{p.stem}{suffix}.md")
    md.write_text(
        f"# {p.name}\n\n"
        f"*Elaborato il {datetime.now():%d/%m/%Y %H:%M} · {len(text):,} caratteri · {time.time() - t0:.0f} s*\n\n"
        f"{summary}\n", encoding="utf-8")
    (archive / "originali").mkdir(exist_ok=True)
    shutil.move(str(p), str(unique(archive / "originali" / p.name)))
    nc.log("watcher", f"Fatto: {md.name} ({time.time() - t0:.0f} s)")


class TemporaryError(Exception):
    """Errore che si risolve da solo (RAM, temperatura): si riprova più tardi."""


def main():
    inbox = Path(nc.cfg("INBOX_DIR"))
    inbox_social = inbox.parent / "inbox_social"
    archive = Path(nc.cfg("ARCHIVE_DIR"))
    errors = archive / "errori"
    for d in (inbox, inbox_social, archive, errors):
        d.mkdir(parents=True, exist_ok=True)
    nc.log("watcher", f"Avviato. Inbox: {inbox}")
    retry_after = 0.0

    while True:
        try:
            now = time.time()
            queue = sorted(((f, mode) for d, mode in ((inbox, "riassunto"), (inbox_social, "social"))
                            for f in d.iterdir()
                            if f.is_file() and f.suffix.lower() in EXTS
                            and not f.name.startswith(".")
                            and now - f.stat().st_mtime > SETTLE),
                           key=lambda fm: fm[0].stat().st_mtime)
            if queue and now >= retry_after:
                for f, mode in queue:
                    try:
                        process(f, archive, mode)
                    except TemporaryError as e:
                        nc.log("watcher", f"Rimandato ({e}); nuovo tentativo tra 5 minuti")
                        retry_after = time.time() + 300
                        break
                    except Exception as e:
                        nc.log("watcher", f"ERRORE su {f.name}: {e}")
                        nc.log("watcher", traceback.format_exc(limit=3))
                        shutil.move(str(f), str(unique(errors / f.name)))
                        (errors / f"{f.name}.errore.txt").write_text(str(e), encoding="utf-8")

            # Smart Sleep: spegne l'IA quando non serve più
            if (not nc.cfg("LLAMA_AUTOSTART", 0, int)
                    and nc.llama_status() != "spento"
                    and nc.idle_seconds() > nc.cfg("LLAMA_IDLE_TIMEOUT", 300, int)):
                nc.log("watcher", "IA inattiva: spengo e libero la RAM")
                nc.stop_llama()
        except Exception as e:
            nc.log("watcher", f"Errore nel ciclo: {e}")
        time.sleep(POLL)


if __name__ == "__main__":
    main()
