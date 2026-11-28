#!/usr/bin/env python3
"""
Surveillance de stock PS5 -> alertes Telegram.

Vérifie chaque page produit de products.json environ toutes les minutes et
envoie une alerte Telegram dès qu'une PS5 est en stock, vendue par l'enseigne
elle-même, à un prix <= max_price.

Variables d'environnement :
  TELEGRAM_BOT_TOKEN   token du robot (@BotFather)
  TELEGRAM_CHAT_ID     ton identifiant de discussion Telegram
  CHECK_INTERVAL_SEC   délai entre deux tours (défaut 30)
  MAX_RUNTIME_MIN      durée max d'une exécution avant de s'arrêter (défaut 340)
  TEST_ALERT           "true" pour envoyer un message de test au démarrage
"""

import html as htmlmod
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from curl_cffi import requests as http  # imite un vrai navigateur Chrome
    IMPERSONATE = {"impersonate": "chrome"}
except ImportError:  # repli si curl_cffi n'est pas installé
    import requests as http
    IMPERSONATE = {}

PARIS = ZoneInfo("Europe/Paris")
HERE = Path(__file__).resolve().parent

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
INTERVAL = int(os.environ.get("CHECK_INTERVAL_SEC", "30"))
SOURCES_EVERY = 2           # sources de secours (canaux, Dealabs) : un tour sur deux
MAX_RUNTIME = float(os.environ.get("MAX_RUNTIME_MIN", "340")) * 60
TEST_ALERT = os.environ.get("TEST_ALERT", "").lower() == "true"

HEARTBEAT_HOUR = 9          # résumé quotidien à 9 h (heure de Paris)
REMINDER_EVERY = 10 * 60    # rappel toutes les 10 min tant que c'est en stock
MAX_REMINDERS = 3
BLOCK_BACKOFF = 5 * 60      # si un site bloque, on le laisse respirer 5 min
ALERT_REPEAT = 3            # l'alerte est envoyée 3 fois pour être sûr que ça sonne

# Vendeur officiel attendu selon le site (évite les vendeurs tiers du type "Electronet")
OFFICIAL_SELLERS = {
    "amazon.fr": "amazon", "fnac.com": "fnac", "darty.com": "darty",
    "boulanger.com": "boulanger", "cdiscount.com": "cdiscount", "e.leclerc": "leclerc",
    "carrefour.fr": "carrefour", "auchan.fr": "auchan", "micromania.fr": "micromania",
    "cultura.com": "cultura",
}
OFFICIAL_NAMES = ["sony", "playstation", "amazon", "fnac", "darty", "boulanger", "cdiscount",
                  "leclerc", "carrefour", "auchan", "micromania", "cultura"]
SUSPECT_WORDS = ["reconditionn", "occasion", "seconde main", "import", "précommande",
                 "precommande", "coque", "skin", "sticker", "support vertical seul",
                 "boîte vide", "boite vide", "photo de", "compatible ps5"]
DELIVERY_DEADLINE = (12, 24)   # 24 décembre
MONTHS = {"novembre": 11, "décembre": 12, "decembre": 12, "janvier": 13, "février": 14, "fevrier": 14}

HEADERS = {
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.6",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

OUT_MARKERS = [
    "rupture de stock", "actuellement indisponible", "stock en ligne épuisé",
    "produit indisponible", "article indisponible", "temporairement indisponible",
    "n'est plus disponible", "plus disponible", "currently unavailable",
    "non disponible à l'achat", "épuisé", "vous ne pouvez pas acheter ces articles",
    "connectez-vous pour acheter", "prochaine sortie",
]
IN_MARKERS = [
    "ajouter au panier", "add to cart", "acheter maintenant", "en stock en ligne",
    "disponible en ligne", "livraison à domicile disponible",
]
BLOCK_MARKERS = [
    "captcha", "datadome", "access denied", "are you a robot",
    "êtes-vous un robot", "request unsuccessful", "cf-chl", "px-captcha",
]


def now():
    return datetime.now(PARIS)


def log(msg):
    print(f"[{now():%d/%m %H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------
def telegram(text, silent=False):
    if not TOKEN or not CHAT_ID:
        log("Telegram non configuré : " + text.replace("\n", " | "))
        return False
    try:
        r = http.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
                "disable_notification": silent,
            },
            timeout=20,
        )
        if r.status_code != 200:
            log(f"Erreur Telegram {r.status_code}: {r.text[:200]}")
            return False
        return True
    except Exception as e:  # noqa: BLE001
        log(f"Erreur Telegram: {e}")
        return False


def alert(text):
    """Envoie l'alerte plusieurs fois (15 s d'écart) sans bloquer la boucle."""
    def run():
        for i in range(ALERT_REPEAT):
            telegram(text if i == 0 else f"🔁 Rappel {i + 1}/{ALERT_REPEAT}\n" + text)
            if i < ALERT_REPEAT - 1:
                time.sleep(15)
    threading.Thread(target=run, daemon=True).start()


# --------------------------------------------------------------------------
# Analyse d'une page produit
# --------------------------------------------------------------------------
def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _to_float(v):
    if v is None:
        return None
    s = str(v).replace(" ", "").replace("\xa0", "").replace(" ", "").replace(",", ".")
    m = re.search(r"\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


def parse_jsonld(page):
    """Lit les données structurées schema.org (présentes sur la plupart des sites)."""
    offers = []
    for raw in re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page, re.S | re.I,
    ):
        try:
            data = json.loads(htmlmod.unescape(raw.strip()))
        except Exception:  # noqa: BLE001
            continue
        for node in _walk(data):
            t = node.get("@type")
            types = t if isinstance(t, list) else [t]
            if not any(x in ("Offer", "AggregateOffer") for x in types):
                continue
            avail = str(node.get("availability", "")).lower()
            price = _to_float(node.get("price") or node.get("lowPrice"))
            seller = node.get("seller")
            seller_name = ""
            if isinstance(seller, dict):
                seller_name = str(seller.get("name", ""))
            elif isinstance(seller, str):
                seller_name = seller
            offers.append({"availability": avail, "price": price, "seller": seller_name.lower()})
    return offers


def page_text(page):
    page = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
    page = re.sub(r"<[^>]+>", " ", page)
    page = htmlmod.unescape(page).replace("’", "'").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", page).lower()


def seller_ok(product, text, offer_seller):
    s = (product.get("seller") or "").lower()
    if not s:
        return True
    if offer_seller and s in offer_seller:
        return True
    patterns = [
        f"vendu par {s}", f"vendu et expédié par {s}", f"vendu & expédié par {s}",
        f"vendu et expédié par : {s}", f"vendu par : {s}", f"expédié et vendu par {s}",
        f"vendu par e.{s}", f"vendu par {s}.fr", f"expédié et vendu par {s}.fr",
        f"vendu et expédié par {s}.fr", f"vendeur {s}",
    ]
    return any(p in text for p in patterns)


def expected_seller(product):
    if product.get("seller"):
        return product["seller"].lower()
    for dom, name in OFFICIAL_SELLERS.items():
        if dom in product["url"]:
            return name
    return ""  # PlayStation Direct : c'est Sony qui vend


def looks_genuine(page, text, offers_brand):
    """Vraie PS5 Sony neuve ? (marque Sony + pas de mot suspect dans le titre)."""
    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    title = page_text(m.group(1)) if m else ""
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S | re.I)
    title += " " + (page_text(h1.group(1)) if h1 else "")
    if any(w in title for w in SUSPECT_WORDS):
        return False, "annonce suspecte (" + title[:60] + ")"
    if not ("ps5" in title or "playstation 5" in title or "playstation®5" in title
            or "playstation" in title):
        return False, "ce n'est pas une page console PS5"
    if "sony" not in offers_brand and "sony" not in title and "sony" not in text[:20000]:
        return False, "marque Sony absente"
    return True, ""


def delivery_check(text):
    """(ok, info). Refuse si la livraison annoncée est après le 20 décembre."""
    if re.search(r"(expédi\w*|livr\w*|disponible)[^.]{0,40}sous\s+(\d+\s*(à|a|-)\s*)?\d+\s*(mois|semaines)", text):
        return False, "livraison annoncée sous plusieurs semaines/mois"
    dates = []
    for m in re.finditer(r"(livr\w*|reçu\w*|recevez\w*|expédi\w*|arrivée)[^.]{0,80}?"
                         r"(\d{1,2})(?:er)?\s+(novembre|d[ée]cembre|janvier|f[ée]vrier)", text):
        dates.append((MONTHS.get(m.group(3).replace("decembre", "décembre").replace("fevrier", "février"), 12),
                      int(m.group(2))))
    if not dates:
        return True, "date de livraison non lue"
    latest = max(dates)
    month, day = latest
    label = f"{day:02d}/{month if month <= 12 else month - 12:02d}"
    if latest > DELIVERY_DEADLINE:
        return False, f"livraison trop tardive ({label})"
    return True, f"livraison estimée {label}"


def analyze(product, page):
    """Retourne (statut, prix, détail). statut: in / out / unknown / blocked."""
    low = page.lower()
    if len(page) < 3000 and any(m in low for m in BLOCK_MARKERS):
        return "blocked", None, "page anti-robot"

    text = page_text(page)
    offers = parse_jsonld(page)
    max_price = float(product["max_price"])
    product = dict(product, seller=expected_seller(product))

    # Retrait magasin seulement (ex. Carrefour) : le site l'affiche même quand
    # aucun magasin n'a de stock -> on n'alerte pas.
    if "indisponible en livraison" in text or ("livraison plus de stock" in text):
        return "out", None, "retrait magasin seulement (stock magasin non confirmé)"

    brands = " ".join(re.findall(r'"brand"\s*:\s*(?:\{[^}]*"name"\s*:\s*)?"([^"]+)"', page)).lower()
    genuine, why = looks_genuine(page, text, brands)
    if not genuine:
        return "out", None, why

    if offers:
        in_stock = [o for o in offers if "instock" in o["availability"]
                    or "limitedavailability" in o["availability"]]
        good = [o for o in in_stock
                if (o["price"] is None or o["price"] <= max_price)
                and seller_ok(product, text, o["seller"])]
        if good:
            prices = [o["price"] for o in good if o["price"] is not None]
            ok, info = delivery_check(text)
            if not ok:
                return "out", None, info
            return "in", (min(prices) if prices else None), info
        if in_stock:
            p = min((o["price"] for o in in_stock if o["price"] is not None), default=None)
            return "out", p, "en stock mais trop cher ou vendeur tiers"
        if any("outofstock" in o["availability"] or "soldout" in o["availability"]
               or "discontinued" in o["availability"] for o in offers):
            return "out", None, "rupture (données produit)"

    # Repli : lecture du texte de la page. Prudence maximale : si une mention de
    # rupture existe quelque part dans la page (même cachée), on considère "rupture".
    raw = htmlmod.unescape(page).replace("’", "'").lower()
    if any(m in text or m in raw for m in OUT_MARKERS):
        return "out", None, "rupture (texte)"
    if any(m in text for m in IN_MARKERS):
        if not seller_ok(product, text, ""):
            return "out", None, "vendeur tiers seulement"
        ok, info = delivery_check(text)
        if not ok:
            return "out", None, info
        return "weak", None, "bouton d'achat détecté, prix à vérifier – " + info
    return "unknown", None, "page illisible"


# --------------------------------------------------------------------------
# Source annexe : canal Telegram public (ex. @radarps5)
# --------------------------------------------------------------------------
def check_channel(ch, seen):
    """Relaie les nouveaux messages d'un canal Telegram public (t.me/s/...)."""
    channel = ch["name"]
    r = http.get(f"https://t.me/s/{channel}", headers=HEADERS, timeout=20, **IMPERSONATE)
    if r.status_code != 200:
        return []
    posts = re.findall(
        r'data-post="' + re.escape(channel) + r'/(\d+)".*?'
        r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
        r.text, re.S,
    )
    key = "tg:" + channel
    first_run = key not in seen
    new = []
    for pid, body in posts:
        pid = int(pid)
        if not first_run and pid <= seen[key]:
            continue
        raw = body.lower()
        txt = page_text(body)
        if any(w in txt for w in ch.get("exclude", []) + SUSPECT_WORDS + ["vendeur tiers", "marketplace"]):
            continue
        if not any(n in raw or n in txt for n in OFFICIAL_NAMES if n not in ("sony", "playstation")):
            continue
        if ch.get("require_any") and not any(w in raw or w in txt for w in ch["require_any"]):
            continue
        prices = [p for p in (_to_float(x) for x in re.findall(r"(\d[\d\s\u202f]*[,.]\d{2})\s*€", txt)) if p]
        if prices and min(prices) > float(ch["max_price"]):
            continue
        new.append((f"https://t.me/{channel}/{pid}", txt))
    ids = [int(p) for p, _ in posts]
    if ids:
        seen[key] = max(ids + [seen.get(key, 0)])
    return [] if first_run else new


def check_listing(src, seen):
    """Surveille une page de liste (ex. recherche Dealabs) : signale les nouveaux liens."""
    r = http.get(src["url"], headers=HEADERS, timeout=25, **IMPERSONATE)
    if r.status_code != 200:
        return []
    key = "list:" + src["url"]
    first_run = key not in seen
    known = seen.setdefault(key, set())
    new = []
    for m in re.finditer(src["link_regex"], r.text):
        link = m.group(0)
        if link in known:
            continue
        known.add(link)
        # contexte autour du lien pour lire le titre et le prix
        ctx = page_text(r.text[max(0, m.start() - 1500): m.end() + 1500])
        title = re.sub(r"-\d+$", "", link.rsplit("/", 1)[-1]).replace("-", " ")
        if not first_run:
            if any(w in ctx for w in src.get("exclude", []) + SUSPECT_WORDS + ["vendeur tiers", "marketplace"]):
                continue
            if not any(n in ctx for n in OFFICIAL_NAMES if n not in ("sony", "playstation")):
                continue
            if src.get("require_any") and not any(w in ctx for w in src["require_any"]):
                continue
            prices = [p for p in (_to_float(x) for x in re.findall(r"(\d[\d\s\u202f]*[,.]\d{2})\s*€", ctx)) if p and p > 100]
            if prices and min(prices) > float(src["max_price"]):
                continue
            url = link if link.startswith("http") else src["base"] + link
            new.append((url, title))
    return new


# --------------------------------------------------------------------------
# Navigateur réel (pour Sony : le stock n'apparaît qu'après exécution de la page)
# --------------------------------------------------------------------------
QUEUE_MARKERS = ["file d'attente", "vous êtes dans la file", "salle d'attente",
                 "you are now in line", "queue-it", "votre place dans la file"]
BUY_WORDS = ["ajouter au panier", "acheter maintenant", "connectez-vous pour acheter"]
VISIBLE_OUT = ["non disponible à l'achat", "actuellement en rupture", "actuellement indisponible",
               "rupture de stock", "vous ne pouvez pas acheter", "prochaine sortie", "épuisé"]


class Browser:
    def __init__(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(channel="chrome", headless=True,
                                                   args=["--disable-blink-features=AutomationControlled"])
        except Exception:  # noqa: BLE001 – Chrome absent : Chromium intégré
            self.browser = self.pw.chromium.launch(headless=True,
                                                   args=["--disable-blink-features=AutomationControlled"])
        self.ctx = self.browser.new_context(locale="fr-FR", timezone_id="Europe/Paris",
                                            viewport={"width": 1366, "height": 900})
        self.ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        self.page = self.ctx.new_page()

    def check(self, product):
        page = self.page
        try:
            page.goto(product["url"], wait_until="domcontentloaded", timeout=45000)
            # laisse le temps au site d'afficher l'état réel du stock
            for _ in range(12):
                page.wait_for_timeout(1000)
                vis = page.evaluate("document.body ? document.body.innerText : ''")
                low = vis.replace("’", "'").lower()
                if any(m in low for m in VISIBLE_OUT + QUEUE_MARKERS + BUY_WORDS):
                    break
            url_now = page.url.lower()
            vis = page.evaluate("document.body ? document.body.innerText : ''")
        except Exception as e:  # noqa: BLE001
            return product, "error", None, f"navigateur: {type(e).__name__}"
        low = vis.replace("’", "'").lower()
        if "queue-it" in url_now or any(m in low for m in QUEUE_MARKERS):
            return product, "in", None, "🚦 FILE D'ATTENTE SONY ACTIVE = remise en stock en cours, fonce !"
        if len(low) < 300 or any(m in low for m in BLOCK_MARKERS):
            return product, "blocked", None, "page anti-robot"
        if any(m in low for m in VISIBLE_OUT):
            return product, "out", None, "rupture (page affichée)"
        try:
            pattern = re.compile("ajouter au panier|acheter maintenant|connectez-vous pour acheter", re.I)
            btn = page.get_by_role("button", name=pattern).first
            if not btn.is_visible(timeout=2000):
                btn = page.get_by_role("link", name=pattern).first
            if btn.is_visible(timeout=2000) and btn.is_enabled():
                label = btn.inner_text(timeout=2000).strip()
                prices = [p for p in (_to_float(x) for x in re.findall(r"(\d{3}[,.]\d{2})", vis)) if p]
                main = prices[0] if prices else None
                if main is not None and main > float(product["max_price"]):
                    return product, "out", main, "prix au-dessus du maximum"
                return product, "weak", main, f"bouton « {label} » actif sur la page"
        except Exception:  # noqa: BLE001
            pass
        return product, "unknown", None, "état non reconnu"

    def close(self):
        try:
            self.browser.close()
            self.pw.stop()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------
# Source annexe : tracker NowInStock (historique Amazon FR)
# --------------------------------------------------------------------------
def check_nowinstock(src, seen):
    r = http.get(src["url"], headers=HEADERS, timeout=25, **IMPERSONATE)
    if r.status_code != 200:
        return []
    txt = page_text(r.text)
    key = "nis:" + src["url"]
    first_run = key not in seen
    known = seen.setdefault(key, set())
    new = []
    for m in re.finditer(r"([a-z]{3} \d{1,2} - \d{1,2}:\d{2} [ap]m) ?est ?amazon fr : console: ([a-z ]+?) "
                         r"in stock(?: for €([\d.,]+))?", txt):
        sig = m.group(0)
        if sig in known:
            continue
        known.add(sig)
        if first_run:
            continue
        model = m.group(2).strip()
        cap = 599.99 if "digital" in model else 899.99 if "pro" in model else 649.99
        price = _to_float(m.group(3)) if m.group(3) else None
        if price is not None and price > cap:
            continue
        new.append(f"Amazon FR – PS5 {model} en stock" + (f" à {fmt_price(price)}" if price else ""))
    return new


# --------------------------------------------------------------------------
# Boucle principale
# --------------------------------------------------------------------------
def fetch(product):
    try:
        r = http.get(product["url"], headers=HEADERS, timeout=25,
                     allow_redirects=True, **IMPERSONATE)
    except Exception as e:  # noqa: BLE001
        return product, "error", None, f"réseau: {type(e).__name__}"
    if r.status_code in (403, 429, 503):
        return product, "blocked", None, f"HTTP {r.status_code}"
    if r.status_code != 200:
        return product, "error", None, f"HTTP {r.status_code}"
    status, price, detail = analyze(product, r.text)
    return product, status, price, detail


def fmt_price(p):
    return f"{p:.2f} €".replace(".", ",") if p is not None else "prix non lu"


def main():
    cfg = json.loads((HERE / "products.json").read_text(encoding="utf-8"))
    products = [p for p in cfg["products"] if p.get("url") and p.get("enabled", True)]
    channels = cfg.get("telegram_channels", [])
    listings = cfg.get("listing_pages", [])
    trackers = cfg.get("nowinstock", [])
    browser_products = [p for p in products if p.get("browser")]
    browser = None
    if browser_products:
        try:
            browser = Browser()
            log(f"Navigateur prêt pour {len(browser_products)} page(s) Sony")
        except Exception as e:  # noqa: BLE001
            log(f"Navigateur indisponible : {e}")
            telegram(f"⚠️ Le navigateur pour Sony n'a pas pu démarrer : {htmlmod.escape(str(e))[:200]}", silent=True)
    if not products:
        sys.exit("Aucun produit actif dans products.json")

    log(f"Démarrage : {len(products)} pages, un tour toutes les {INTERVAL} s")
    if TEST_ALERT:
        telegram("🧪 <b>Test</b> : le robot PS5 fonctionne et peut t'envoyer des alertes.\n"
                 f"{len(products)} pages surveillées.")

    start = time.time()
    state = {}        # url -> {"status", "since", "reminders", "last_alert"}
    blocked_until = {}
    last_check = {}
    stats = {p["url"]: {"ok": 0, "blocked": 0, "error": 0, "unknown": 0, "last": ""} for p in products}
    channel_seen = {}
    heartbeat_sent_for = None
    rounds = 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        while time.time() - start < MAX_RUNTIME:
            t0 = time.time()
            rounds += 1
            todo = [p for p in products
                    if blocked_until.get(p["url"], 0) <= t0
                    and t0 - last_check.get(p["url"], 0) >= p.get("every_sec", 0) - 2]
            for p in todo:
                last_check[p["url"]] = t0
            http_todo = [p for p in todo if not p.get("browser")]
            results = list(pool.map(fetch, http_todo))
            if browser:
                for p in todo:
                    if p.get("browser"):
                        results.append(browser.check(p))

            for product, status, price, detail in results:
                url = product["url"]
                st = stats[url]
                st["last"] = f"{status} – {detail}"
                if status in ("in", "out", "weak"):
                    st["ok"] += 1
                else:
                    st[status if status in st else "error"] += 1
                if status == "blocked":
                    blocked_until[url] = time.time() + BLOCK_BACKOFF

                prev = state.get(url, {"status": "out", "reminders": 0, "last_alert": 0})
                if status == "weak":
                    # Lecture moins sûre : il faut la voir 2 tours de suite avant d'alerter
                    if prev.get("weak_seen") or prev["status"] == "in":
                        status = "in"
                    else:
                        state[url] = dict(prev, weak_seen=True)
                        continue
                if status == "in":
                    first = prev["status"] != "in"
                    due = (not first and prev["reminders"] < MAX_REMINDERS
                           and time.time() - prev["last_alert"] >= REMINDER_EVERY)
                    if first or due:
                        head = "🚨🎮 <b>PS5 EN STOCK</b>" if first else "⏰ <b>Toujours en stock</b>"
                        alert(
                            f"{head}\n\n<b>{htmlmod.escape(product['name'])}</b>\n"
                            f"💶 {fmt_price(price)} (max {fmt_price(float(product['max_price']))})\n"
                            f"ℹ️ {detail}\n"
                            f"🕒 {now():%H:%M:%S}\n\n"
                            f"👉 <a href=\"{url}\">OUVRIR LA PAGE</a>"
                        )
                        log(f"ALERTE {product['name']} {fmt_price(price)}")
                        prev = {"status": "in",
                                "reminders": 0 if first else prev["reminders"] + 1,
                                "last_alert": time.time()}
                    state[url] = prev
                elif status == "out":
                    if prev["status"] == "in":
                        telegram(f"❌ Plus en stock : {htmlmod.escape(product['name'])}", silent=True)
                    state[url] = {"status": "out", "reminders": 0, "last_alert": 0}
                else:
                    state[url] = dict(prev, weak_seen=False)

            if rounds % SOURCES_EVERY == 1 or SOURCES_EVERY == 1:
                for ch in channels:
                    try:
                        for link, txt in check_channel(ch, channel_seen):
                            if "retrait" in txt and "livraison" not in txt:
                                telegram(f"📍 <i>Retrait magasin seulement chez une enseigne (souvent sans stock réel, "
                                         f"magasin non précisé)</i>\n\n{htmlmod.escape(txt[:400])}\n\n👉 {link}",
                                         silent=True)
                                continue
                            alert(f"📡 <b>Alerte relayée de @{ch['name']}</b> (à vérifier vite)\n\n"
                                  f"{htmlmod.escape(txt[:600])}\n\n👉 {link}")
                    except Exception as e:  # noqa: BLE001
                        log(f"Canal {ch['name']}: {e}")
                for src in trackers:
                    try:
                        for line in check_nowinstock(src, channel_seen):
                            alert(f"📡 <b>Tracker NowInStock</b> (à vérifier vite)\n\n{htmlmod.escape(line)}\n\n"
                                  f"👉 {src['url']}")
                    except Exception as e:  # noqa: BLE001
                        log(f"NowInStock: {e}")
                for src in listings:
                    try:
                        for link, title in check_listing(src, channel_seen):
                            alert(f"📡 <b>Nouveau sur {htmlmod.escape(src['name'])}</b> (à vérifier vite)\n\n"
                                  f"{htmlmod.escape(title[:300])}\n\n👉 {link}")
                    except Exception as e:  # noqa: BLE001
                        log(f"Source {src['name']}: {e}")

            # Résumé quotidien : prouve que le robot tourne toujours
            n = now()
            if n.hour == HEARTBEAT_HOUR and heartbeat_sent_for != n.date():
                heartbeat_sent_for = n.date()
                lines = []
                for p in products:
                    s = stats[p["url"]]
                    total = s["ok"] + s["blocked"] + s["error"] + s["unknown"]
                    rate = f"{100 * s['ok'] // total}%" if total else "–"
                    icon = "✅" if total and s["ok"] / total > 0.5 else "⚠️"
                    lines.append(f"{icon} {htmlmod.escape(p['name'])} : lisible {rate}")
                telegram("💓 <b>Robot PS5 actif</b>\n" + "\n".join(lines), silent=True)

            if rounds % 10 == 0:
                summary = ", ".join(f"{p['name'].split('–')[-1].strip()}={stats[p['url']]['last'].split(' ')[0]}"
                                    for p in products)
                log(f"Tour {rounds} : {summary}")

            time.sleep(max(5, INTERVAL - (time.time() - t0)))

    if browser:
        browser.close()
    log("Durée max atteinte, arrêt propre (la prochaine exécution prend le relais).")


if __name__ == "__main__":
    main()
