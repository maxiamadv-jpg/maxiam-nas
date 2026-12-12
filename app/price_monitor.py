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
CHECK_EVERY = 3 * 3600
HISTORY_MAX = 3000          # ~1 anno di controlli ogni 3 ore
DAY = 86400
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


def deals(page):
    """Segnali di offerta nella pagina (Amazon soprattutto): coupon, prezzo di listino, offerte a tempo."""
    d = {}
    m = re.search(r"(?:coupon|buono)[^<]{0,80}?(\d{1,2})\s*%", page, re.I)
    if m:
        d["coupon_pct"] = int(m.group(1))
    else:
        m = re.search(r"(?:coupon|buono)[^<]{0,80}?(\d+(?:,\d{2})?)\s*€", page, re.I)
        if m:
            d["coupon_eur"] = to_float(m.group(1))
    m = (re.search(r'(?:Prezzo consigliato|Prezzo precedente|Prezzo di listino)[\s\S]{0,300}?<span class="a-offscreen">\s*([\d.,]+)', page, re.I)
         or re.search(r'a-text-price[^>]*>\s*<span class="a-offscreen">\s*([\d.,]+)', page, re.I))
    if m and to_float(m.group(1)):
        d["list_price"] = to_float(m.group(1))
    for key, pat in (("lampo", r"Offerta Lampo|Lightning Deal"), ("a_tempo", r"Offerta a tempo|Offerta limitata|Limited time deal"),
                     ("evento", r"Offerta (?:Black Friday|Cyber Monday|Prime Day|Festa delle Offerte Prime)")):
        if re.search(pat, page, re.I):
            d[key] = True
    if re.search(r"Attualmente non disponibile|Non disponibile\.", page, re.I):
        d["non_disponibile"] = True
    return d


def _pct(vals, q):
    v = sorted(vals)
    i = (len(v) - 1) * q
    lo = int(i)
    return v[lo] + (v[min(lo + 1, len(v) - 1)] - v[lo]) * (i - lo)


def analyze(history, price, extra):
    """Statistiche e consiglio di acquisto. history = [[timestamp, prezzo], ...]."""
    now = time.time()
    eff = price
    if extra.get("coupon_pct"):
        eff = round(price * (1 - extra["coupon_pct"] / 100), 2)
    elif extra.get("coupon_eur"):
        eff = round(max(price - extra["coupon_eur"], 0), 2)
    allv = [p for _, p in history]
    span_days = (history[-1][0] - history[0][0]) / DAY if len(history) > 1 else 0
    a = {"effective": eff, "points": len(allv), "days": round(span_days, 1)}
    for label, days in (("30", 30), ("90", 90)):
        v = [p for t, p in history if now - t <= days * DAY]
        if v:
            a[f"min{label}"], a[f"max{label}"], a[f"avg{label}"] = min(v), max(v), round(sum(v) / len(v), 2)
    a["min_all"], a["max_all"] = min(allv), max(allv)
    a["median"] = round(_pct(allv, 0.5), 2)
    t_min = max(t for t, p in history if p == a["min_all"])
    a["min_date"] = time.strftime("%d/%m/%Y", time.localtime(t_min))
    week = [p for t, p in history if now - t <= 7 * DAY]
    a["trend"] = "in calo" if len(week) > 2 and week[-1] < week[0] * 0.98 else "in salita" if len(week) > 2 and week[-1] > week[0] * 1.02 else "stabile"
    if extra.get("list_price") and extra["list_price"] > price:
        a["sconto_listino"] = round((1 - price / extra["list_price"]) * 100)

    if len(allv) < 6 or span_days < 3:
        a["verdict"], a["level"] = "📊 Raccolta dati", "info"
        a["why"] = f"Storico di {a['days']} giorni: servono almeno 3 giorni per un consiglio affidabile."
        if a.get("sconto_listino", 0) >= 20:
            a["why"] += f" Intanto: −{a['sconto_listino']}% sul prezzo consigliato."
    elif eff <= a["min_all"] * 1.01:
        a["verdict"], a["level"] = "🟢 Minimo storico: compra", "ok"
        a["why"] = f"È il prezzo più basso registrato in {a['days']:.0f} giorni."
    elif eff <= _pct(allv, 0.2):
        a["verdict"], a["level"] = "🟢 Ottimo prezzo", "ok"
        a["why"] = f"Tra i prezzi più bassi del periodo (minimo {a['min_all']:.2f} € il {a['min_date']})."
    elif eff <= a["median"]:
        a["verdict"], a["level"] = "🟡 Prezzo nella media", "mid"
        rel = "sotto la media" if eff < a["median"] * 0.99 else "in linea con la media"
        a["why"] = f"Prezzo {rel} ({a['median']:.2f} €), ma il minimo è stato {a['min_all']:.2f} € il {a['min_date']}."
    else:
        a["verdict"], a["level"] = "🔴 Aspetta", "bad"
        a["why"] = f"Più caro del solito: {eff - a['min_all']:.2f} € sopra il minimo ({a['min_all']:.2f} € il {a['min_date']})."
    if extra.get("non_disponibile"):
        a["verdict"], a["level"], a["why"] = "⚪ Non disponibile", "info", "Il prodotto risulta esaurito."
    return a


def check_all(items, state):
    for it in items:
        url, target = it["url"], it.get("target")
        s = state.setdefault(url, {"history": []})
        try:
            page = fetch(url)
            if "captcha" in page.lower() and "amazon" in page.lower()[:5000]:
                raise ValueError("Amazon ha chiesto un captcha: riprovo al prossimo giro")
            price, title = extract(page)
            if price is None:
                raise ValueError("prezzo non trovato nella pagina")
            extra = deals(page)
        except Exception as e:
            s.update(error=str(e)[:120], last=time.strftime("%d/%m %H:%M"))
            nc.log("prezzi", f"{url}: {e}")
            continue
        old = s.get("analysis", {})
        prev = s.get("price")
        s.update(price=price, title=title or s.get("title", ""), error="", last=time.strftime("%d/%m %H:%M"), deals=extra)
        s["history"] = (s["history"] + [[int(time.time()), price]])[-HISTORY_MAX:]
        s["min"] = min(p for _, p in s["history"])
        a = analyze(s["history"], price, extra)
        s["analysis"] = a
        name = (title or url)[:60]
        eff = a["effective"]
        coupon = f" (con coupon: {eff:.2f} €)" if eff < price else ""
        if target and eff <= target and not s.get("target_hit"):
            notify("🎯 Prezzo obiettivo raggiunto", f"{name}: {price:.2f} €{coupon} — obiettivo {target:.2f} €\n{url}", urgent=True)
            s["target_hit"] = True
        elif target and eff > target:
            s["target_hit"] = False
        if a["level"] == "ok" and old.get("level") != "ok" and a["points"] >= 6:
            notify(a["verdict"], f"{name}: {price:.2f} €{coupon}. {a['why']}\n{url}", urgent=True)
        elif prev and price < prev * 0.97:
            notify("📉 Prezzo sceso", f"{name}: da {prev:.2f} € a {price:.2f} € (−{(prev - price) / prev * 100:.0f}%){coupon}\n{url}")
        if extra.get("lampo") and old.get("lampo_notified"):
            a["lampo_notified"] = True
        elif extra.get("lampo"):
            notify("⚡ Offerta lampo", f"{name}: {price:.2f} € — offerta a tempo, dura poco!\n{url}", urgent=True)
            a["lampo_notified"] = True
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
