#!/data/data/com.termux/files/usr/bin/python
"""
nas_guardian.py — MAXIAM NAS · App web installabile (porta 8090)

Schede:  Stato (batteria, temperatura, RAM, spazio, servizi, IA)
         Carica (invio file a inbox_ai per il riassunto automatico)
         Riassunti (lettura dei riassunti in archivio_ai)
Installabile sul telefono da Chrome: menu ⋮ → "Aggiungi a schermata Home".
Protetta da password (utente "admin", GUARDIAN_PASS in nas.conf).
Solo libreria standard di Python.
"""
import base64, hmac, json, re, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import nas_common as nc
import site_deploy as sd

SITES_FILE = nc.HOME / "nas/config/siti.txt"
SITES_STATE = nc.STATE_DIR / "sites.json"


def sites_status():
    try:
        st = json.loads(SITES_STATE.read_text())
    except (OSError, ValueError):
        st = {}
    lst = []
    if SITES_FILE.exists():
        for line in SITES_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                u = line.split("#", 1)[0].strip().rstrip("/")
                u = u if u.startswith("http") else "https://" + u
                x = st.get(u, {})
                lst.append({"url": u, "ok": x.get("ok"), "ms": x.get("ms"), "error": x.get("error", ""), "last": x.get("last", "in attesa")})
    return lst


def edit_sites(url, add=True):
    url = url.strip().split("#", 1)[0].strip().rstrip("/")
    if not url:
        return False, "Indirizzo vuoto"
    if not url.startswith("http"):
        url = "https://" + url
    if not re.match(r"^https?://[\w.-]+(:\d+)?(/[\w./%~-]*)?$", url):
        return False, "Indirizzo non valido"
    SITES_FILE.parent.mkdir(parents=True, exist_ok=True)
    cur = [l.strip().split("#", 1)[0].strip().rstrip("/") for l in (SITES_FILE.read_text().splitlines() if SITES_FILE.exists() else []) if l.strip() and not l.strip().startswith("#")]
    cur = [c if c.startswith("http") else "https://" + c for c in cur]
    if add:
        if url in cur:
            return False, "Sito già presente"
        cur.append(url)
    else:
        cur = [c for c in cur if c != url]
    SITES_FILE.write_text("\n".join(cur) + "\n", encoding="utf-8")
    return True, ("Aggiunto: " if add else "Rimosso: ") + url + (" · primo controllo entro 10 minuti" if add else "")


PRICES_FILE = nc.HOME / "nas/config/prezzi.json"
PRICES_STATE = nc.STATE_DIR / "prezzi_state.json"


def _jload(p, d):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return d


def prices_status():
    st = _jload(PRICES_STATE, {})
    out = []
    for it in _jload(PRICES_FILE, []):
        x = st.get(it["url"], {})
        h = x.get("history", [])
        step = max(1, len(h) // 80)                       # al massimo ~80 punti per il grafico
        spark = [p for _, p in h[::step]] + ([h[-1][1]] if h and (len(h) - 1) % step else [])
        out.append({"url": it["url"], "target": it.get("target"), "price": x.get("price"), "min": x.get("min"),
                    "title": x.get("title", ""), "error": x.get("error", ""), "last": x.get("last", "in attesa"),
                    "a": x.get("analysis", {}), "deals": x.get("deals", {}), "spark": spark})
    return out


def edit_prices(url, target=None, add=True):
    url = url.strip()
    if add and not re.match(r"^https?://[^\s'\"<>]+$", url):
        return False, "Incolla il link completo del prodotto (https://…)"
    items = _jload(PRICES_FILE, [])
    if add:
        if any(i["url"] == url for i in items):
            return False, "Prodotto già monitorato"
        try:
            t = float(str(target).replace(",", ".")) if target not in (None, "") else None
        except ValueError:
            return False, "Prezzo obiettivo non valido"
        items.append({"url": url, "target": t})
    else:
        items = [i for i in items if i["url"] != url]
    PRICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRICES_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    return True, ("Prodotto aggiunto: primo controllo entro 1 minuto" if add else "Prodotto rimosso")


def ensure_ntfy_topic():
    if not nc.cfg("NTFY_TOPIC", ""):
        import secrets
        with open(nc.CONF_FILE, "a", encoding="utf-8") as f:
            f.write(f'\nNTFY_TOPIC="maxiam-nas-{secrets.token_hex(6)}"\n')

MAX_UPLOAD = 300 * 1024 * 1024          # 300 MB
ALLOWED = {".pdf", ".txt", ".md", ".docx", ".epub"}
ICON192 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAMAAAADACAIAAADdvvtQAAADgUlEQVR4Xu3dQU4bWRRA0aLV0wwySvbUS8l6einZU5YRtSwxSCOrxMXvf8rnDKFA1NOt+tj+4JcvX78d8F5/vfcL4T8CIhEQiYBIBEQiIBIBkQiIREAkAiIREImASAREIiASAZEIiERAJAIiERCJgEgERCIgEgGRCIhEQCQCIhEQiYBIBEQiIBIBkQiIREAkAiIREImASAREIiASAZEIiERAJH+nr87++fdX/h4cP398XzWFl1VvdSCdD7ckozVLmHoeYclUFwS05DyfxPxspwOaP8NnMzzh0YCGz+1pTc55NCCuZy6gycuCsWnPBcQlCYhEQCQCIhEQiYBIBEQiIJLF+4F49cdmjLFnAiMBrffmPp7bB/fPyBK22P1dYPc/uwMBrXSmjzPHLLTvErbP4PZfRxZyB1rm/BVy/sh5AiIREImASAREIqBlzj+4O3/kvH0fxu88NV65A6105iI5c8xCAlrsfh+b13McGy9hz+NWiVfjSfa/2bzJEkYiIBIBkQiIREAkAiIREImASOYC2nlf5vWMTXsuIC5pNKCxy+LJTc55NKD/v2TIh5us5zjGA9LQQw3XsyYgDT3IfD3Hse7NVm4+6R6G3SxJ52bZu/VwDdO/RHMxAiIREImASAREIiASAZEIiERAJAIiERCJgEgERCIgksX/4s5+oA/xjPuBpPPhlmS0ZglTzyMsmeqCgJac55OYn+10QPNn+GyGJzwa0PC5Pa3JOY8GxPXMBTR5WTA27bmAuCQBkQiIREAkAiIREImASAREsng/EK+8Xxjv9OY+ntsHx55QfjdL2GL3d4Hd/+wO9l3C9pnd424DZ87x54/vj/sBOncgEgEtc+b2c3P+yHkCIhEQiYBIBLTM+cdW54+ct+/D+J2nxit3oJXOXCRnjllIQIvd72Pzeo5j4yXsedwq8WIqyf43mzdZwkgERCIgEgGRCIhEQCQCIhEQiYBI5gLaeV/m9YxNey4gLmk0oLHL4slNznk0oM3/wOAaJus5jvGANPRQw/WsCUhDDzJfz3EcL1++fnvQ+ZzxSTfB7GZJOjeLA+Kzm/4lmosREImASAREIiASAZEIiERAJAIiERCJgEgERCIgEgGRCIhEQCQCIhEQiYBIBEQiIBIBkQiIREAkAiIREImASAREIiASAZEIiERAJAIiERCJgEgERCIgEgGRCIhEQCS/ARubm/Hl60N0AAAAAElFTkSuQmCC")
ICON512 = base64.b64decode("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")

MANIFEST = {
    "name": "MAXIAM NAS", "short_name": "MAXIAM NAS", "start_url": "/", "scope": "/",
    "display": "standalone", "background_color": "#0d1117", "theme_color": "#0d1117",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}

PAGE = r"""<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0d1117"><meta name="mobile-web-app-capable" content="yes">
<link rel="manifest" href="/manifest.json" crossorigin="use-credentials"><link rel="icon" href="/icon-192.png">
<title>MAXIAM NAS</title>
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#30363d;--txt:#e6edf3;--mut:#8b949e;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--acc:#58a6ff}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--txt);padding-bottom:84px}
header{position:sticky;top:0;z-index:5;background:rgba(13,17,23,.92);backdrop-filter:blur(8px);padding:14px 16px 10px;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--line)}
h1{font-size:18px;margin:0}h1 b{color:var(--acc)}#upd{color:var(--mut);font-size:12px}
.tab{display:none;padding:14px 16px;gap:12px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}.tab.on{display:grid}
.c{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 16px}
.c h2{font-size:12px;text-transform:uppercase;letter-spacing:1px;color:var(--mut);margin:0 0 10px;font-weight:600}
.big{font-size:27px;font-weight:700}.sub{color:var(--mut);font-size:13px}
.bar{height:8px;background:#21262d;border-radius:6px;overflow:hidden;margin:8px 0 4px}.bar i{display:block;height:100%;background:var(--acc);transition:width .6s}
.row{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:9px 0;border-top:1px solid var(--line)}.row:first-of-type{border-top:0}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:8px;background:var(--bad)}.dot.on{background:var(--ok)}.dot.mid{background:var(--warn)}
button,.btn{background:#21262d;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:9px 14px;font:inherit;font-size:14px;cursor:pointer;text-decoration:none;display:inline-block}
button:active{transform:scale(.97)}.p{background:var(--acc)!important;border-color:var(--acc)!important;color:#0d1117!important;font-weight:600}button:disabled{opacity:.45}
.btns{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
nav{position:fixed;bottom:0;left:0;right:0;display:flex;background:#0d1117;border-top:1px solid var(--line);padding:6px 0 calc(6px + env(safe-area-inset-bottom))}
nav button{flex:1;background:none;border:0;color:var(--mut);font-size:12px;padding:6px 0;display:flex;flex-direction:column;align-items:center;gap:2px}
nav button svg{width:24px;height:24px}nav button.on{color:var(--acc)}
.in{display:block;width:100%;margin:0 0 8px;background:#0d1117;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:10px 12px;font:inherit}
.drop{border:2px dashed var(--line);border-radius:14px;padding:28px 14px;text-align:center;color:var(--mut)}
.drop.hl{border-color:var(--acc);color:var(--txt)}
.item{padding:12px 0;border-top:1px solid var(--line);cursor:pointer}.item:first-child{border-top:0}.item b{display:block;word-break:break-all}
.prog{height:6px;background:#21262d;border-radius:4px;overflow:hidden;margin-top:6px}.prog i{display:block;height:100%;width:0;background:var(--ok);transition:width .2s}
#view{position:fixed;inset:0;background:var(--bg);z-index:10;overflow:auto;display:none;padding:0 18px 40px}
#view.on{display:block}#view .top{position:sticky;top:0;background:var(--bg);padding:14px 0;border-bottom:1px solid var(--line);display:flex;gap:10px;align-items:center}
#vbody h1{font-size:20px;word-break:break-all}#vbody h2{font-size:16px;color:var(--acc);margin:20px 0 6px}#vbody li{margin:4px 0}
.tag{display:inline-block;background:#1f2a37;color:var(--acc);border-radius:20px;padding:2px 10px;margin:3px 4px 3px 0;font-size:13px}
#toast{position:fixed;left:50%;bottom:90px;transform:translateX(-50%);background:#21262d;border:1px solid var(--line);padding:10px 16px;border-radius:10px;opacity:0;transition:opacity .3s;max-width:90%;z-index:20;pointer-events:none}
#toast.s{opacity:1}
</style></head><body>
<header><h1>MAXIAM <b>NAS</b></h1><span id="upd">…</span></header>

<section class="tab on" id="t-stato">
 <div class="c"><h2>Batteria</h2><div class="big" id="bp">–</div><div class="bar"><i id="bb"></i></div><div class="sub" id="bs">–</div></div>
 <div class="c"><h2>Temperatura</h2><div class="big" id="tp">–</div><div class="sub" id="ts">–</div></div>
 <div class="c"><h2>Spazio NAS</h2><div class="big" id="dp">–</div><div class="bar"><i id="db"></i></div><div class="sub" id="ds">–</div></div>
 <div class="c"><h2>RAM</h2><div class="big" id="rp">–</div><div class="bar"><i id="rb"></i></div><div class="sub" id="rs">–</div></div>
 <div class="c"><h2>Intelligenza artificiale</h2>
  <div class="row"><span><span class="dot" id="ld"></span><span id="ls">–</span></span><span class="sub" id="lm"></span></div>
  <div class="row"><span>In coda</span><b id="lq">–</b></div>
  <div class="btns"><button class="p" onclick="act('/api/llama/start')">Accendi IA</button><button onclick="act('/api/llama/stop')">Spegni IA</button></div></div>
 <div class="c" style="grid-column:1/-1"><h2>Siti monitorati</h2><div id="sites" class="sub">–</div>
  <div class="btns"><input id="newsite" placeholder="es. www.fitfun.it" inputmode="url" style="flex:1;min-width:0;background:#0d1117;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:9px 12px;font:inherit">
  <button class="p" onclick="siteAdd()">Aggiungi</button></div>
  <div class="sub" id="ntfy" style="margin-top:10px"></div></div>
 <div class="c" style="grid-column:1/-1"><h2>Prezzi monitorati</h2><div id="prezzi" class="sub">–</div>
  <input class="in" id="p-url" placeholder="Link del prodotto (Amazon, negozio online…)" inputmode="url" style="margin-top:10px">
  <div class="btns" style="margin-top:0"><input class="in" id="p-target" placeholder="Avvisami sotto € (facoltativo)" inputmode="decimal" style="flex:1;min-width:0;margin:0">
  <button class="p" onclick="priceAdd()">Aggiungi</button></div></div>
 <div class="c"><h2>Servizi</h2><div id="sv"></div>
  <div class="btns"><a class="btn" id="fb" target="_blank">Apri FileBrowser ↗</a></div></div>
</section>

<section class="tab" id="t-carica">
 <div class="c"><h2>Cosa vuoi ottenere?</h2>
  <div class="btns" style="margin:0 0 12px"><button class="p" id="m-riassunto" onclick="setMode('riassunto')">📝 Riassunto</button><button id="m-social" onclick="setMode('social')">📣 Post social</button></div>
  <div class="sub" id="mdesc" style="margin-bottom:10px">Sintesi, punti chiave e tag del documento.</div>
  <label class="drop" id="drop"><input type="file" id="file" accept=".pdf,.docx,.epub,.txt,.md" multiple hidden>
   <div style="font-size:34px">⬆</div><b>Tocca per scegliere i file</b><div class="sub">PDF, DOCX, EPUB, TXT o MD · il riassunto arriva in pochi minuti</div></label>
  <div id="ups"></div></div>
 <div class="c"><h2>In coda adesso</h2><div id="queue" class="sub">–</div></div>
</section>

<section class="tab" id="t-riass">
 <div class="c" style="grid-column:1/-1"><h2>Riassunti e post</h2><div id="list" class="sub">–</div></div>
</section>

<section class="tab" id="t-sito">
 <div class="c" style="grid-column:1/-1"><h2>Sito web (Aruba)</h2>
  <div id="sito-on" style="display:none">
   <div class="row"><span>Server</span><b id="s-host"></b></div>
   <div class="row"><span>Cartella online</span><b id="s-dir"></b></div>
   <div class="btns"><button onclick="act('/api/sito/scarica')">⬇ Scarica sito</button><button class="p" onclick="if(confirm('Pubblicare le modifiche online? Prima verrà fatto un backup.'))act('/api/sito/pubblica')">⬆ Pubblica modifiche</button></div>
   <div class="sub" id="s-run" style="margin-top:12px"></div>
   <div class="sub" style="margin-top:10px">Modifica i file nella cartella <b>sito_web</b> (FileBrowser), poi tocca Pubblica: vengono inviati solo i file cambiati.</div>
   <div class="btns"><button onclick="act('/api/sito/test')">Prova connessione</button><button onclick="$('sito-form').style.display='block'">Modifica dati FTP</button><a class="btn" id="fbsito" target="_blank">Apri sito_web ↗</a></div>
  </div>
  <div id="sito-form" style="display:none;margin-top:12px">
   <div class="sub" style="margin-bottom:8px">Dati FTP: pannello Aruba → Hosting → Gestione FTP. Restano solo su questo telefono.</div>
   <input class="in" id="f-host" placeholder="Server (es. ftp.fitfun.it)"><input class="in" id="f-user" placeholder="Utente FTP">
   <input class="in" id="f-pass" type="password" placeholder="Password FTP"><input class="in" id="f-dir" placeholder="Cartella (vuoto = automatico)">
   <div class="btns"><button class="p" onclick="sitoSave()">Salva e prova</button></div>
  </div>
 </div>
 <div class="c" style="grid-column:1/-1"><h2>Backup del sito online</h2><div id="s-bk" class="sub">–</div></div>
</section>

<div id="view"><div class="top"><button onclick="closeView()">← Indietro</button><button onclick="copyView()">Copia tutto</button></div><div id="vbody"></div></div>

<nav>
 <button class="on" data-t="stato"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg>Stato</button>
 <button data-t="carica"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 16V4m0 0-5 5m5-5 5 5M4 20h16"/></svg>Carica</button>
 <button data-t="sito"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/></svg>Sito</button>
 <button data-t="riass"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 3h9l4 4v14H6zM9 12h7M9 16h7M9 8h3"/></svg>Riassunti</button>
</nav><div id="toast"></div>

<script>
const $=id=>document.getElementById(id);let tab='stato',raw='',mode='riassunto';
function setMode(m){mode=m;$('m-riassunto').classList.toggle('p',m=='riassunto');$('m-social').classList.toggle('p',m=='social');
 $('mdesc').textContent=m=='social'?'Post pronti per Instagram, Facebook e X/Threads, con hashtag.':'Sintesi, punti chiave e tag del documento.'}
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(m){const t=$('toast');t.textContent=m;t.classList.add('s');clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove('s'),3500)}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{tab=b.dataset.t;document.querySelectorAll('nav button').forEach(x=>x.classList.toggle('on',x==b));
 document.querySelectorAll('.tab').forEach(s=>s.classList.toggle('on',s.id=='t-'+tab));load()});
$('fb').href=location.protocol+'//'+location.hostname+':8080';$('fbsito').href=location.protocol+'//'+location.hostname+':8080/files/sito_web/';
async function sitoSave(){toast('Salvo e provo la connessione…');try{const r=await fetch('/api/sito/config',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({host:$('f-host').value,user:$('f-user').value,pass:$('f-pass').value,dir:$('f-dir').value})});const j=await r.json();toast(j.msg);
 if(r.ok){$('sito-form').style.display='none';$('f-pass').value=''}}catch(e){toast('Errore di rete')}load()}
async function act(u){document.querySelectorAll('button').forEach(b=>b.disabled=true);toast('In corso…');
 try{const r=await fetch(u,{method:'POST'});toast((await r.json()).msg)}catch(e){toast('Errore di rete')}
 document.querySelectorAll('button').forEach(b=>b.disabled=false);load()}
async function load(){try{
 const s=await (await fetch('/api/status')).json();
 const b=s.battery;$('bp').textContent=(b.percentage??'–')+'%';$('bb').style.width=(b.percentage||0)+'%';
 $('bs').textContent=({CHARGING:'In carica',DISCHARGING:'A batteria',FULL:'Carica',NOT_CHARGING:'Non in carica (limite)'}[b.status]||b.status||'–');
 const t=b.temperature;$('tp').textContent=t!=null?t.toFixed(1)+'°C':'–';$('tp').style.color=t>=s.temp_max?'var(--bad)':t>=s.temp_max-5?'var(--warn)':'var(--ok)';$('ts').textContent='Limite IA: '+s.temp_max+'°C';
 const d=s.disk;$('dp').textContent=d.free_gb+' GB liberi';$('db').style.width=d.pct+'%';$('ds').textContent=d.used_gb+' / '+d.total_gb+' GB usati';
 const r=s.ram,used=r.total_mb-r.available_mb;$('rp').textContent=r.available_mb+' MB liberi';$('rb').style.width=(r.total_mb?used*100/r.total_mb:0)+'%';$('rs').textContent=used+' / '+r.total_mb+' MB in uso';
 const L=s.llama;$('ld').className='dot '+(L.status=='attivo'?'on':L.status=='in avvio'?'mid':'');$('ls').textContent='IA '+L.status;$('lm').textContent=L.model||'nessun modello';$('lq').textContent=s.queue.length;
 $('sv').innerHTML=Object.entries(s.services).map(([n,on])=>`<div class="row"><span><span class="dot ${on?'on':''}"></span>${n}</span>${n!='guardian'?`<button onclick="act('/api/service/restart/${n}')">Riavvia</button>`:''}</div>`).join('');
 $('sites').innerHTML=s.sites.length?s.sites.map(x=>`<div class="row"><span style="min-width:0;word-break:break-all"><span class="dot ${x.ok===true?'on':x.ok===false?'':'mid'}"></span>${esc(x.url.replace(/^https?:\/\//,''))}<br><span class="sub">${x.ok===true?x.ms+' ms':x.ok===false?esc(x.error):'in attesa'} · ${esc(x.last)}</span></span><button onclick="siteDel('${encodeURIComponent(x.url)}')">✕</button></div>`).join(''):'Nessun sito: aggiungine uno qui sotto.';
 if(s.ntfy)$('ntfy').innerHTML='🔔 Avvisi sul tuo telefono: installa l\'app <b>ntfy</b> e iscriviti all\'argomento <b>'+esc(s.ntfy)+'</b>';
 const eur=v=>v!=null?v.toFixed(2).replace('.',',')+' €':'–';
 const spk=(v,a)=>{if(!v||v.length<2)return'';const W=260,H=44,mn=Math.min(...v),mx=Math.max(...v),r=(mx-mn)||1;
  const pts=v.map((y,i)=>(i*W/(v.length-1)).toFixed(1)+','+(H-4-(y-mn)/r*(H-8)).toFixed(1)).join(' ');
  const ym=a&&a.median!=null?(H-4-(a.median-mn)/r*(H-8)).toFixed(1):null;
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:44px;margin-top:6px">${ym?`<line x1="0" x2="${W}" y1="${ym}" y2="${ym}" stroke="#8b949e" stroke-dasharray="3 4" stroke-width="1"/>`:''}<polyline points="${pts}" fill="none" stroke="#58a6ff" stroke-width="2" stroke-linejoin="round"/></svg>`};
 const col={ok:'var(--ok)',mid:'var(--warn)',bad:'var(--bad)',info:'var(--mut)'};
 $('prezzi').innerHTML=(s.prezzi||[]).length?s.prezzi.map(p=>{const a=p.a||{},d=p.deals||{};
  const badges=[d.coupon_pct?'🏷 coupon −'+d.coupon_pct+'%':'',d.coupon_eur?'🏷 coupon −'+eur(d.coupon_eur):'',a.sconto_listino?'−'+a.sconto_listino+'% sul listino':'',d.lampo?'⚡ offerta lampo':'',d.a_tempo?'⏱ offerta a tempo':'',d.evento?'🎉 evento offerte':''].filter(Boolean);
  return `<div class="row" style="display:block"><div style="display:flex;justify-content:space-between;gap:10px">
  <a href="${esc(p.url)}" target="_blank" style="color:var(--txt);min-width:0;word-break:break-word">${esc(p.title||p.url.replace(/^https?:\/\//,'').slice(0,50))}</a>
  <span style="text-align:right;white-space:nowrap"><b style="font-size:18px">${eur(p.price)}</b>${a.effective!=null&&a.effective<p.price?`<br><span style="color:var(--ok);font-size:13px">${eur(a.effective)} con coupon</span>`:''}</span></div>
  ${p.error?`<div class="sub">⚠ ${esc(p.error)} · ${esc(p.last)}</div>`:`
  ${a.verdict?`<div style="margin-top:6px;font-weight:600;color:${col[a.level]||'var(--txt)'}">${esc(a.verdict)}</div><div class="sub">${esc(a.why||'')}</div>`:''}
  ${badges.length?`<div style="margin-top:4px">${badges.map(b=>`<span class="tag">${esc(b)}</span>`).join('')}</div>`:''}
  ${spk(p.spark,a)}
  <div class="sub">${a.min_all!=null?`min ${eur(a.min_all)} · media ${eur(a.median)} · max ${eur(a.max_all)} · ${esc(a.trend||'')} · ${a.days} gg`:''}${p.target?' · obiettivo '+eur(p.target):''} · ${esc(p.last)}</div>`}
  <div class="btns" style="margin-top:6px"><button onclick="priceDel('${encodeURIComponent(p.url)}')">✕ Rimuovi</button></div></div>`}).join(''):'Nessun prodotto: incolla un link qui sotto.';
 const W=s.sito||{};$('sito-on').style.display=W.configured?'block':'none';if(!W.configured)$('sito-form').style.display='block';
 $('s-host').textContent=(W.user||'')+'@'+(W.host||'');$('s-dir').textContent=W.dir||'automatica';
 $('s-run').innerHTML=W.running?'⏳ '+esc(W.running)+' in corso dalle '+esc(W.started)+'…':(W.result?esc(W.result)+(W.finished?' <span class="sub">('+esc(W.finished)+')</span>':''):'');
 $('s-bk').innerHTML=(W.backups||[]).length?W.backups.map(b=>`<div class="row"><span>${b.replace(/(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})/,'$3/$2/$1 $4:$5')}</span><button onclick="if(confirm('Rimettere online questa versione?'))act('/api/sito/ripristina?name=${b}')">Ripristina</button></div>`).join(''):'Il primo backup viene creato automaticamente alla prima pubblicazione.';
 $('queue').innerHTML=s.queue.length?s.queue.map(q=>`<div class="row"><span>${esc(q)}</span><span class="dot mid"></span></div>`).join(''):'Nessun file in attesa';
 if(tab=='riass'){const l=await (await fetch('/api/summaries')).json();
  $('list').innerHTML=l.length?l.map(i=>`<div class="item" onclick="openView('${encodeURIComponent(i.name)}')"><b>${esc(i.title)}</b><span class="sub">${esc(i.date)}</span></div>`).join(''):'Ancora nessun riassunto: carica un file dalla scheda Carica.'}
 $('upd').textContent=new Date().toLocaleTimeString('it-IT',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
}catch(e){$('upd').textContent='non raggiungibile'}}
function md(t){let h='',inl=false;for(let l of esc(t).split('\n')){
 if(/^- /.test(l)){if(!inl){h+='<ul>';inl=true}h+='<li>'+l.slice(2)+'</li>';continue}if(inl){h+='</ul>';inl=false}
 if(/^# /.test(l))h+='<h1>'+l.slice(2)+'</h1>';else if(/^## /.test(l))h+='<h2>'+l.slice(3)+'</h2>';
 else if(/#\w/.test(l)&&!/[.]\s/.test(l))h+='<p>'+l.split(/\s+/).filter(Boolean).map(w=>w[0]=='#'?'<span class="tag">'+w+'</span>':w).join(' ')+'</p>';
 else if(l.trim())h+='<p>'+l.replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/\*(.+?)\*/g,'<i>$1</i>')+'</p>'}
 return h+(inl?'</ul>':'')}
let secs=[];
async function openView(n){const r=await fetch('/api/summary?name='+n);raw=await r.text();
 secs=raw.split(/\n(?=## )/);
 $('vbody').innerHTML=secs.map((x,i)=>md(x)+(i&&/^## /.test(x)?`<button onclick="copyText(secs[${i}].replace(/^## .*\\n+/,'').trim())">📋 Copia questo testo</button>`:'')).join('');
 $('view').classList.add('on');$('view').scrollTop=0}
function copyText(t){const ok=()=>toast('Copiato: incollalo nel social');
 if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(t).then(ok,()=>fallback(t))}else fallback(t);
 function fallback(t){const a=document.createElement('textarea');a.value=t;a.style.position='fixed';a.style.opacity='0';document.body.appendChild(a);a.focus();a.select();
  try{document.execCommand('copy')?ok():toast('Copia non riuscita')}catch(e){toast('Copia non riuscita')}a.remove()}}
function closeView(){$('view').classList.remove('on')}
function copyView(){copyText(raw)}
async function priceAdd(){const u=$('p-url').value.trim();if(!u)return;await act('/api/prezzi/add?url='+encodeURIComponent(u)+'&target='+encodeURIComponent($('p-target').value.trim()));$('p-url').value='';$('p-target').value=''}
function priceDel(u){if(confirm('Smettere di monitorare questo prodotto?'))act('/api/prezzi/remove?url='+u)}
async function siteAdd(){const u=$('newsite').value.trim();if(!u)return;await act('/api/sites/add?url='+encodeURIComponent(u));$('newsite').value=''}
function siteDel(u){if(confirm('Rimuovere '+decodeURIComponent(u)+'?'))act('/api/sites/remove?url='+u)}
async function upload(files){for(const f of files){
 if(!/\.(pdf|docx|epub|txt|md)$/i.test(f.name)){toast(f.name+': formato non supportato');continue}
 if(f.size>300*1024*1024){toast(f.name+': più di 300 MB');continue}
 const id='u'+Math.random().toString(36).slice(2);$('ups').insertAdjacentHTML('beforeend',`<div class="row" style="display:block"><span>${esc(f.name)}</span><div class="prog"><i id="${id}"></i></div></div>`);
 await new Promise(res=>{const x=new XMLHttpRequest();x.open('PUT','/api/upload?mode='+mode+'&name='+encodeURIComponent(f.name));
  x.upload.onprogress=e=>{if(e.lengthComputable)$(id).style.width=(e.loaded*100/e.total)+'%'};
  x.onload=()=>{let m='';try{m=JSON.parse(x.responseText).msg}catch(e){}toast(m||('Errore '+x.status));if(x.status!=200)$(id).style.background='var(--bad)';res()};
  x.onerror=()=>{toast('Connessione interrotta: riprova (con Tailscale serve la rete attiva)');$(id).style.background='var(--bad)';res()};x.send(f)})}
 load()}
$('file').onchange=e=>{upload([...e.target.files]);e.target.value=''};
const dp=$('drop');['dragover','dragenter'].forEach(ev=>dp.addEventListener(ev,e=>{e.preventDefault();dp.classList.add('hl')}));
['dragleave','drop'].forEach(ev=>dp.addEventListener(ev,()=>dp.classList.remove('hl')));dp.addEventListener('drop',e=>{e.preventDefault();upload([...e.dataTransfer.files])});
load();setInterval(load,5000);
</script></body></html>"""

_busy = threading.Lock()


def _dirs():
    return Path(nc.cfg("INBOX_DIR", "")), Path(nc.cfg("ARCHIVE_DIR", ""))


def _inbox_social():
    return _dirs()[0].parent / "inbox_social"


def status():
    inbox, _ = _dirs()
    queue = []
    for d, tag in ((inbox, ""), (_inbox_social(), " · post social")):
        if d.is_dir():
            queue += sorted(f.name + tag for f in d.glob("*") if f.suffix.lower() in ALLOWED and not f.name.startswith("."))
    mp = nc.model_path()
    return {
        "battery": nc.battery(), "temp_max": nc.cfg("TEMP_MAX_C", 42, float),
        "disk": nc.disk(), "ram": nc.ram(),
        "services": {s: nc.service_running(s) for s in nc.SERVICES},
        "llama": {"status": nc.llama_status(), "model": mp.name if mp else None},
        "queue": queue, "sites": sites_status(), "ntfy": nc.cfg("NTFY_TOPIC", ""), "sito": sd.state(), "prezzi": prices_status(),
    }


def summaries():
    _, archive = _dirs()
    if not archive.is_dir():
        return []
    out = []
    for f in sorted(archive.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)[:100]:
        m = re.match(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})_(.*)", f.stem)
        title, date = (m.group(6), f"{m.group(3)}/{m.group(2)}/{m.group(1)} {m.group(4)}:{m.group(5)}") if m else (f.stem, "")
        if title.endswith("_post-social"):
            title = "📣 " + title[:-12] + " · post social"
        out.append({"name": f.name, "title": title, "date": date})
    return out


def safe_name(name: str) -> str:
    name = Path(name).name                                  # niente percorsi
    name = re.sub(r"[^\w.\- ()àèéìòù]", "_", name).strip(" .")
    return name[:150] or "file"


class H(BaseHTTPRequestHandler):
    server_version = "MaxiamNAS/1.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _auth(self):
        pw = nc.cfg("GUARDIAN_PASS", "")
        if not pw:
            return True
        expected = "Basic " + base64.b64encode(f"admin:{pw}".encode()).decode()
        if hmac.compare_digest(self.headers.get("Authorization", ""), expected):
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="MAXIAM NAS"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _send(self, code, body, ctype="application/json", cache=False):
        data = body if isinstance(body, bytes) else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if not ctype.startswith("image") else ""))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        # risorse pubbliche (servono a Chrome per l'installazione, non contengono dati)
        if url.path == "/manifest.json":
            return self._send(200, MANIFEST, "application/manifest+json")
        if url.path == "/icon-192.png":
            return self._send(200, ICON192, "image/png", cache=True)
        if url.path == "/icon-512.png":
            return self._send(200, ICON512, "image/png", cache=True)
        if not self._auth():
            return
        if url.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html")
        elif url.path == "/api/status":
            self._send(200, status())
        elif url.path == "/api/summaries":
            self._send(200, summaries())
        elif url.path == "/api/summary":
            name = Path(urllib.parse.parse_qs(url.query).get("name", [""])[0]).name
            f = _dirs()[1] / name
            if name.endswith(".md") and f.is_file():
                self._send(200, f.read_text(encoding="utf-8", errors="replace"), "text/plain")
            else:
                self._send(404, {"msg": "Riassunto non trovato"})
        else:
            self._send(404, {"msg": "non trovato"})

    def _drain(self, size):
        """Legge e scarta il corpo della richiesta: senza questo il browser vede 'errore di rete'."""
        left = min(size, MAX_UPLOAD)
        while left > 0:
            chunk = self.rfile.read(min(1 << 20, left))
            if not chunk:
                break
            left -= len(chunk)
        if size > MAX_UPLOAD:
            self.close_connection = True

    def do_PUT(self):
        if not self._auth():
            return
        url = urllib.parse.urlparse(self.path)
        if url.path != "/api/upload":
            return self._send(404, {"msg": "non trovato"})
        name = safe_name(urllib.parse.parse_qs(url.query).get("name", [""])[0])
        size = int(self.headers.get("Content-Length", "0") or 0)
        if Path(name).suffix.lower() not in ALLOWED:
            self._drain(size)
            return self._send(400, {"msg": "Formato non supportato: usa PDF, DOCX, EPUB, TXT o MD"})
        if size <= 0 or size > MAX_UPLOAD:
            self.close_connection = True
            return self._send(413, {"msg": "File vuoto o più grande di 300 MB"})
        mode = urllib.parse.parse_qs(url.query).get("mode", ["riassunto"])[0]
        inbox = _inbox_social() if mode == "social" else _dirs()[0]
        inbox.mkdir(parents=True, exist_ok=True)
        dest = inbox / name
        i = 2
        while dest.exists():
            dest = inbox / f"{Path(name).stem}_{i}{Path(name).suffix}"
            i += 1
        tmp = inbox / f".{dest.name}.part"                 # il watcher ignora i file nascosti
        try:
            with open(tmp, "wb") as fh:
                left = size
                while left:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        raise ConnectionError("upload interrotto")
                    fh.write(chunk)
                    left -= len(chunk)
            tmp.rename(dest)
        except Exception as e:
            tmp.unlink(missing_ok=True)
            self.close_connection = True
            return self._send(500, {"msg": f"Caricamento fallito: {e}"})
        nc.log("guardian", f"Caricato {dest.name} ({size // 1024} KB)")
        what = "post social" if mode == "social" else "riassunto"
        self._send(200, {"msg": f"{dest.name}: {what} in preparazione"})

    def do_POST(self):
        if not self._auth():
            return
        if not _busy.acquire(blocking=False):
            return self._send(429, {"msg": "Operazione già in corso"})
        try:
            if self.path == "/api/llama/start":
                ok, msg = nc.start_llama(wait=True, timeout=120)
                self._send(200 if ok else 409, {"msg": "IA " + msg if ok else msg})
            elif self.path == "/api/llama/stop":
                nc.stop_llama()
                self._send(200, {"msg": "IA spenta, RAM liberata"})
            elif self.path.startswith("/api/sito/"):
                q = urllib.parse.urlparse(self.path)
                act = q.path.rsplit("/", 1)[-1]
                if act == "config":
                    n = int(self.headers.get("Content-Length", "0") or 0)
                    body = json.loads(self.rfile.read(min(n, 10000)) or b"{}")
                    ok, msg = sd.save_config(body.get("host", ""), body.get("user", ""), body.get("pass", ""), body.get("dir", ""))
                    if ok:
                        ok2, msg2 = sd.test()
                        msg = msg + " · " + msg2
                elif act == "test":
                    ok, msg = sd.test()
                elif act == "scarica":
                    ok, msg = sd.scarica()
                elif act == "pubblica":
                    ok, msg = sd.pubblica()
                elif act == "ripristina":
                    ok, msg = sd.ripristina(urllib.parse.parse_qs(q.query).get("name", [""])[0])
                else:
                    ok, msg = False, "Azione sconosciuta"
                self._send(200 if ok else 400, {"msg": msg})
            elif self.path.startswith("/api/prezzi/"):
                q = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(q.query)
                ok, msg = edit_prices(qs.get("url", [""])[0], qs.get("target", [""])[0], add=q.path.endswith("/add"))
                self._send(200 if ok else 400, {"msg": msg})
            elif self.path.startswith("/api/sites/"):
                q = urllib.parse.urlparse(self.path)
                url = urllib.parse.parse_qs(q.query).get("url", [""])[0]
                ok, msg = edit_sites(url, add=q.path.endswith("/add"))
                self._send(200 if ok else 400, {"msg": msg})
            elif self.path.startswith("/api/service/restart/"):
                name = self.path.rsplit("/", 1)[-1]
                ok = nc.restart_service(name)
                self._send(200 if ok else 400, {"msg": f"{name} riavviato" if ok else "Servizio non valido"})
            else:
                self._send(404, {"msg": "non trovato"})
        finally:
            _busy.release()


def main():
    ensure_ntfy_topic()
    port = nc.cfg("GUARDIAN_PORT", 8090, int)
    nc.log("guardian", f"App su http://0.0.0.0:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    main()
