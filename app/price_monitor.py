#!/data/data/com.termux/files/usr/bin/python
"""
price_monitor.py — MAXIAM NAS · monitoraggio prezzi

Controlla ogni CHECK_EVERY i prodotti in ~/nas/config/prezzi.json
([{"url": ..., "target": 99.0}, ...]) e manda una notifica (telefono NAS + ntfy) quando:
  - il prezzo scende rispetto all'ultimo controllo
  - il prezzo arriva sotto il prezzo obiettivo (se impostato)
Il prezzo si legge dai dati strutturati della pagina (schema.org JSON-LD, microdati,
meta og/product), usati dalla maggior parte dei negozi online, più regole per Amazon.
Storico in ~/nas/run/prezzi_state.json (ultimi 60 valori per prodotto).
"""
import gzip, html, json, re, time, urllib.request
from pathlib import Path

import nas_common as nc
from site_monitor import notify, internet_ok

ITEMS_FILE = nc.HOME / "nas/config/prezzi.json"
STATE_FILE = nc.STATE_DIR / "prezzi_state.json"
CHECK_EVERY = 4 * 3600
UA = ("Mozilla/5.0 (Linux; Android 14; SM-A528B) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36")


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _get(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept-Language": "it-IT,it;q=0.9", "Accept-Encoding": "gzip",
        "Accept": "text/html,application/xhtml+xml"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(3_000_000)
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return r.geturl(), data.decode(r.headers.get_content_charset() or "utf-8", "replace")


ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d|d)/([A-Z0-9]{10})(?:[/?]|$)")


def fetch(url):
    """Scarica la pagina. I link Amazon (anche brevi a.co / amzn.eu) diventano amazon.it/dp/ASIN."""
    final, page = _get(url)
    if re.search(r"(^|\.)(a\.co|amzn\.(eu|to))/", url) or "amazon." in final:
        m = ASIN.search(final) or ASIN.search(page) or re.search(r'"asin"\s*:\s*"([A-Z0-9]{10})"', page)
        if m:
            dom = re.search(r"amazon\.(it|de|fr|es|com|co\.uk)", final)
            canon = f"https://www.amazon.{dom.group(1) if dom else 'it'}/dp/{m.group(1)}"
            if canon != final:
                final, page = _get(canon)
    return page


def to_float(v):
    if v is None:
        return None
    s = str(v).strip().replace(" ", "").replace("€", "").replace("EUR", "").strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s) or re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(".", "").replace(",", ".")          # formato italiano 1.299,90
    else:
        s = s.replace(",", "")
    try:
        f = float(s)
        return f if 0 < f < 1_000_000 else None
    except ValueError:
        return None


def _jsonld_prices(obj, out):
    if isinstance(obj, list):
        for o in obj:
            _jsonld_prices(o, out)
    elif isinstance(obj, dict):
        if "offers" in obj:
            _jsonld_prices(obj["offers"], out)
        if "@graph" in obj:
            _jsonld_prices(obj["@graph"], out)
        for k in ("price", "lowPrice"):
            if k in obj:
                out.append(to_float(obj[k]))
        if "priceSpecification" in obj:
            _jsonld_prices(obj["priceSpecification"], out)


def extract(page):
    """Ritorna (prezzo, titolo) o (None, titolo)."""
    t = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    title = re.sub(r"^Amazon\.\w+(\.\w+)?\s*:\s*", "", html.unescape(re.sub(r"\s+", " ", t.group(1))).strip())[:90] if t else ""
    prices = []
    # Amazon: il prezzo da pagare (non quello barrato né il "consigliato")
    for pat in (r'priceToPay[^>]*>\s*<span class="a-offscreen">\s*([\d.,]+)',
                r'apex-pricetopay-value[^>]*>\s*<span class="a-offscreen">\s*([\d.,]+)',
                r'id="(?:corePrice|apex)[^"]*"[\s\S]{0,1500}?<span class="a-offscreen">\s*([\d.,]+)',
                r'"priceAmount"\s*:\s*([\d.]+)'):
        m = re.search(pat, page, re.I)
        if m and to_float(m.group(1)):
            return to_float(m.group(1)), title
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            _jsonld_prices(json.loads(block.strip()), prices)
        except ValueError:
            continue
    for pat in (r'itemprop=["\']price["\'][^>]*content=["\']([^"\']+)',
                r'content=["\']([^"\']+)["\'][^>]*itemprop=["\']price["\']',
                r'property=["\'](?:product:price:amount|og:price:amount)["\'][^>]*content=["\']([^"\']+)',
                r'<span class="a-offscreen">\s*([\d.,]+)\s*(?:&nbsp;)?€'):            # Amazon, ultima risorsa
        prices += [to_float(x) for x in re.findall(pat, page, re.I)]
    prices = [p for p in prices if p]
    return (prices[0] if prices else None), title


def check_all(items, state):
    for it in items:
        url, target = it["url"], it.get("target")
        s = state.setdefault(url, {"history": []})
        try:
            page = fetch(url)
            if "captcha" in page.lower() and "amazon" in url:
                raise ValueError("Amazon ha chiesto un captcha: riprovo al prossimo giro")
            price, title = extract(page)
            if price is None:
                raise ValueError("prezzo non trovato nella pagina")
        except Exception as e:
            s.update(error=str(e)[:120], last=time.strftime("%d/%m %H:%M"))
            nc.log("prezzi", f"{url}: {e}")
            continue
        prev = s.get("price")
        s.update(price=price, title=title or s.get("title", ""), error="", last=time.strftime("%d/%m %H:%M"))
        s["history"] = (s["history"] + [[int(time.time()), price]])[-60:]
        s["min"] = min(p for _, p in s["history"])
        name = (title or url)[:60]
        if target and price <= target and not s.get("target_hit"):
            notify("🎯 Prezzo obiettivo raggiunto", f"{name}: {price:.2f} € (obiettivo {target:.2f} €)\n{url}", urgent=True)
            s["target_hit"] = True
        elif target and price > target:
            s["target_hit"] = False
        if prev and price < prev - 0.009:
            notify("📉 Prezzo sceso", f"{name}: da {prev:.2f} € a {price:.2f} € (−{(prev - price) / prev * 100:.0f}%)\n{url}")
        time.sleep(5)          # gentile con i negozi


def main():
    nc.log("prezzi", "Monitoraggio prezzi avviato")
    while True:
        try:
            items = load(ITEMS_FILE, [])
            state = load(STATE_FILE, {})
            state = {it["url"]: state.get(it["url"], {"history": []}) for it in items}
            if items and internet_ok():
                check_all(items, state)
            STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
        except Exception as e:
            nc.log("prezzi", f"Errore nel ciclo: {e}")
        # controllo immediato se la lista cambia
        mtime = ITEMS_FILE.stat().st_mtime if ITEMS_FILE.exists() else 0
        for _ in range(CHECK_EVERY // 30):
            time.sleep(30)
            if ITEMS_FILE.exists() and ITEMS_FILE.stat().st_mtime != mtime:
                break


if __name__ == "__main__":
    main()
