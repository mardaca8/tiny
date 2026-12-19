"""Search the shops in one real Chromium, one tab per shop, all shops at once.

The browser keeps its profile (and so the Facebook login) in PROFILE_DIR. In the container it runs
on a virtual screen, which you can open with noVNC to log in to Facebook once by hand.

Each shop gives a search address and a way to read its result cards. The cards are found the same way
on every site: the links to an item, each grown to the largest block around it that links to no other
item; that block's text holds the title, price and the rest.
"""

import asyncio
import base64
import json
import os
import re
from urllib.parse import quote_plus

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

PROFILE_DIR = os.environ.get("SHMOTKI_PROFILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "profile")
DEBUG_DIR = os.environ.get("SHMOTKI_DEBUG_DIR") or os.path.dirname(PROFILE_DIR)

# Surfshark's Vilnius server, as in benz ("connectionName" in https://api.surfshark.com/v5/server/clusters).
# It is an HTTPS proxy on port 443.
PROXY_SERVER = "https://lt-vno.prod.surfshark.com:443"


def proxy():
    """The browser's proxy, or None (direct) if SURFSHARK_USER / SURFSHARK_PASS are not set."""
    user, password = os.environ.get("SURFSHARK_USER"), os.environ.get("SURFSHARK_PASS")
    if not user or not password:
        return None
    return {"server": PROXY_SERVER, "username": user, "password": password}

# Runs in the page: [{url, label, alt, lines, img}] for the first `limit` distinct items whose link matches pat.
CARDS_JS = r"""
([pat, limit]) => {
  const re = new RegExp(pat);
  const key = h => h.split('?')[0].split('#')[0];
  const seen = new Set(), out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    if (!re.test(a.href)) continue;
    const k = key(a.href);
    if (seen.has(k)) continue;
    seen.add(k);
    let card = a;
    while (card.parentElement && card.parentElement !== document.body) {
      const p = card.parentElement;
      if ([...p.querySelectorAll('a[href]')].some(x => re.test(x.href) && key(x.href) !== k)) break;
      card = p;
    }
    const img = card.querySelector('img');
    out.push({
      url: a.href,
      label: a.getAttribute('aria-label') || a.title || '',
      alt: img ? (img.alt || '') : '',
      lines: card.innerText.split('\n').map(s => s.trim()).filter(Boolean),
      img: img ? (img.currentSrc || img.src || '') : '',
    });
    if (out.length >= limit) break;
  }
  return out;
}
"""

# Runs in the page: the same as CARDS_JS for cards found by a CSS selector; the card's main link is the one
# with the longest line of text (not a "-15%" badge or an empty picture link).
SELECTOR_CARDS_JS = r"""
([sel, limit]) => [...document.querySelectorAll(sel)].slice(0, limit).map(c => {
  let url = '', label = '';
  for (const a of c.querySelectorAll('a[href]')) {
    for (const line of a.innerText.split('\n').map(s => s.trim())) {
      if (line.length > label.length) { label = line; url = a.href; }
    }
  }
  const img = c.querySelector('img');
  const h = c.querySelector('h1, h2, h3, h4');
  return {url, label, alt: img ? (img.alt || '') : '', heading: h ? h.innerText.trim() : '', data: {...c.dataset},
          lines: c.innerText.split('\n').map(s => s.trim()).filter(Boolean),
          img: img ? (img.currentSrc || img.src || '') : ''};
})
"""

HAS_LINK_JS = "pat => [...document.querySelectorAll('a[href]')].some(a => new RegExp(pat).test(a.href))"

# "Are you a human?" pages (Cloudflare, Vinted's own). They are left for a person to pass in noVNC.
CHALLENGE_RE = re.compile(r"esate žmogus|ar nesate robotas|are you (a )?human|not a robot|verify you are human|"
                          r"just a moment|please wait|attention required|captcha|security check|проверка", re.I)


TURNSTILE_JS = """() => !!document.querySelector('iframe[src*="challenges.cloudflare.com"], .cf-turnstile, '
  + '#challenge-form, input[name="cf-turnstile-response"]')"""


async def is_challenge(page):
    try:
        if await page.evaluate(TURNSTILE_JS):  # Cloudflare's checkbox, also inside an otherwise normal page
            return True
        text = (await page.title()) + "\n" + (await page.evaluate("() => document.body ? document.body.innerText.slice(0, 2000) : ''"))
    except PlaywrightError:
        return False
    return bool(CHALLENGE_RE.search(text))

PRICE_RE = re.compile(r"(\d[\d   .]*(?:,\d{1,2})?)\s*(?:€|EUR\b)")


def parse_price(text):
    """The first euro price in the text as a number: "1 200 €", "8,00 €", "39.73 €", "nuo 86.03 €"."""
    m = PRICE_RE.search(text or "")
    if not m:
        return None
    s = re.sub(r"[   ]", "", m.group(1))
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.search(r"\.\d{3}$", s):
        s = s.replace(".", "")  # 1.200 = one thousand two hundred
    try:
        return float(s)
    except ValueError:
        return None


# Facebook's badges over a card, not its title.
FB_BADGE_RE = re.compile(r"Ką tik sukurtas.*|Just listed|Только что добавлено.*|Siunčiama|Ships to you|Доставка", re.I)


def is_price_line(line):
    return bool(re.fullmatch(r"(nuo\s+)?\d[\d   .,]*\s*(€|EUR\b).*|Nemokamai|Free|Бесплатно", line, re.I))


def item(shop, title, price, url, extra=""):
    return {"shop": shop, "title": re.sub(r"\s+", " ", title or "").strip(), "price": price, "url": url,
            "extra": re.sub(r"\s+", " ", extra or "").strip()}


# --- Shops ------------------------------------------------------------------------------------

def fb_url(q, lo, hi, settings):
    url = f"https://www.facebook.com/marketplace/{settings.get('fb_location', 'vilnius')}/search/?query={quote_plus(q)}"
    if lo:
        url += f"&minPrice={int(lo)}"
    if hi:
        url += f"&maxPrice={int(hi)}"
    return url


def fb_parse(card):
    # Lines: "80 €" [old price "100 €"], title, "Vilnius, VL"
    m = re.search(r"/marketplace/item/(\d+)", card["url"])
    if not m:
        return None
    rest = [s for s in card["lines"] if not is_price_line(s) and not FB_BADGE_RE.fullmatch(s)]
    price_line = next((s for s in card["lines"] if is_price_line(s)), "")
    if not rest:
        return None
    price = 0.0 if re.fullmatch(r"Nemokamai|Free|Бесплатно", price_line, re.I) else parse_price(price_line)
    return item("fb", rest[0], price, f"https://www.facebook.com/marketplace/item/{m.group(1)}/",
                rest[1] if len(rest) > 1 else "")


def skelbiu_url(q, lo, hi, settings):
    url = f"https://www.skelbiu.lt/skelbimai/?keywords={quote_plus(q)}"
    if lo:
        url += f"&cost_min={int(lo)}"
    if hi:
        url += f"&cost_max={int(hi)}"
    return url


def skelbiu_parse(card):
    # Lines: photo count "1", title, "Vilnius, prieš 7 val.", details run together, "60 € 7,7%", "Pirkti dabar"
    lines = [s for s in card["lines"] if not re.fullmatch(r"\d+", s)]
    if not lines:
        return None
    # The place line ends in when: "prieš 7 val.", "šiandien", "vakar", "gruodžio 15 d."; a description may come first.
    title = lines[0]
    place = next((s for s in lines[1:] if re.search(r",\s*(prieš\s|šiandien|vakar|\w+ \d{1,2} d\.)", s)), "")
    price = next((parse_price(s) for s in lines if is_price_line(s)), None)
    return item("skelbiu", title, price, card["url"].split("?")[0], place)


def vinted_url(q, lo, hi, settings):
    url = f"https://www.vinted.lt/catalog?search_text={quote_plus(q)}&currency=EUR"
    if lo:
        url += f"&price_from={int(lo)}"
    if hi:
        url += f"&price_to={int(hi)}"
    return url


def vinted_parse(card):
    # The photo's alt: "Žieminė striukė, prekių ženklas: Zara, būklė: Labai gera, dydis: S, 8.00 €, 9.10 €"
    alt = card["alt"]
    if not alt:
        return None
    title = re.split(r",\s*(prekių ženklas|būklė|dydis):", alt, flags=re.I)[0]
    title = PRICE_RE.split(title)[0].rstrip(", ")
    parts = []
    for key in ("prekių ženklas", "dydis", "būklė"):
        m = re.search(key + r":\s*([^,]+(?:,\s*\d[^,€]*cm)?)", alt, re.I)
        if m:
            parts.append(m.group(1).strip())
    return item("vinted", title, parse_price(alt), card["url"].split("?")[0], " · ".join(parts))


def kaina24_url(q, lo, hi, settings):
    url = f"https://www.kaina24.lt/search?q={quote_plus(q)}"
    if lo:
        url += f"&min_price={int(lo)}"
    if hi:
        url += f"&max_price={int(hi)}"
    return url


def kaina24_parse(card):
    # Lines: title, category, "nuo 27.99 €", "Peržiūrėti", "14 pardavėjų"
    lines = card["lines"]
    if not lines:
        return None
    sellers = next((s for s in lines if re.search(r"\d+\s+pardavėj", s)), "")
    price = next((parse_price(s) for s in lines if is_price_line(s)), None)
    return item("kaina24", lines[0], price, card["url"].split("?")[0], sellers)


def kainos_url(q, lo, hi, settings):
    url = f"https://www.kainos.lt/paieska?q={quote_plus(q)}"
    if lo:
        url += f"&price_from={int(lo)}"
    if hi:
        url += f"&price_to={int(hi)}"
    return url


# kainos.lt puts its results into the page as schema.org data: no need to read the cards.
KAINOS_JS = r"""
() => {
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const data = JSON.parse(s.textContent);
      for (const node of (data['@graph'] || [data])) {
        if (node['@type'] === 'ItemList') return node.itemListElement.map(e => e.item);
      }
    } catch (e) {}
  }
  return null;
}
"""


def kainos_parse(product):
    offers = product.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    n = offers.get("offerCount") or 0
    price = offers.get("lowPrice", offers.get("price"))
    return item("kainos", product.get("name"), float(price) if price is not None else None, product.get("url"),
                f"{n} pardav." if n and n > 1 else "")


# --- Electronics shops: their result cards are found by a CSS selector ("css:...") ------------

def anodas_url(q, lo, hi, settings):
    return f"https://www.anodas.lt/index.php?route=product/search&search={quote_plus(q)}"


def evita_url(q, lo, hi, settings):
    return f"https://www.evita.lt/index.php?route=product/search&search={quote_plus(q)}"


def lemona_url(q, lo, hi, settings):
    return f"https://www.lemona.lt/search.html?query={quote_plus(q)}"


def rcl_url(q, lo, hi, settings):
    return f"https://rcl.lt/products/?q={quote_plus(q)}"


def card_prices(card):
    """Every price on the lines that start with one ("19,00 € Pradinė kaina buvo…15,30 €" holds two);
    not "Be PVM: 10 €", the price without VAT."""
    prices, lines = [], list(card["lines"])
    for i in range(len(lines) - 1):  # "80.51" and "€" on lines of their own (ic24.lt)
        if re.fullmatch(r"\d[\d.,\s]*", lines[i]) and re.fullmatch(r"€|EUR", lines[i + 1]):
            lines[i], lines[i + 1] = lines[i] + " €", ""
    for line in lines:
        if is_price_line(line):
            # not a price per unit: "222,19 € 11,11 € / l" (trodo.lt)
            prices += [parse_price(m.group(0)) for m in PRICE_RE.finditer(line)
                       if not line[m.end():].lstrip().startswith("/")]
    return [p for p in prices if p]


OUT_OF_STOCK_RE = re.compile(r"prekės neturime|nėra sandėlyje|neturime|išparduota|nėra prekyboje|out of stock|"
                             r"sold out|нет в наличии", re.I)


def card_parse(shop, pick=min):
    """A reader for cards found by selector: the title is the card's main link, the price the lowest
    (a sale price under the old one) or, with pick=max, the highest (one piece, not a bulk price)."""
    def parse(card):
        prices = card_prices(card)
        it = item(shop, card["label"], pick(prices) if prices else None, card["url"].split("?")[0])
        if any(OUT_OF_STOCK_RE.search(line) for line in card["lines"]):
            it["out_of_stock"] = True
        return it
    return parse


def pigiausiosdalys_url(q, lo, hi, settings):
    return f"https://www.pigiausiosdalys.lt/lt/akcijos/rezultatai/?search_text={quote_plus(q)}&searchOpt=codeoe"


def pigiausiosdalys_parse(card):
    # The link's heading is only the group ("Alyva varikliui"): the maker and its code tell the part.
    details = dict(re.findall(r"(Gamintojas|Gamintojo kodas):\s*(.+)", "\n".join(card["lines"])))
    title = " ".join(x for x in (card["heading"], details.get("Gamintojas"), details.get("Gamintojo kodas")) if x)
    prices = card_prices(card)
    return item("pigiausiosdalys", title, min(prices) if prices else None, card["data"].get("productlink") or "")


def visitepalai_url(q, lo, hi, settings):
    return f"https://visitepalai.lt/?s={quote_plus(q)}&post_type=product"


def alyva_url(q, lo, hi, settings):
    return f"https://www.alyva.lt/index.php?route=product/search&search={quote_plus(q)}"


def trodo_url(q, lo, hi, settings):
    return f"https://www.trodo.lt/catalogsearch/result?q={quote_plus(q)}&searchby=name"


def ic24_url(q, lo, hi, settings):
    # ic24.lt keeps the search in the path, base64-encoded: /dalys/search=NXczMA== is "5w30".
    return "https://ic24.lt/dalys/search=" + base64.b64encode(q.encode()).decode()


def autoaibe_url(q, lo, hi, settings):
    return f"https://www.autoaibe.lt/search/?q={quote_plus(q)}"


def daliubaze_url(q, lo, hi, settings):
    return f"https://daliubaze.lt/autodalys?sPhrase={quote_plus(q)}"


async def rcl_open_group(page):
    """rcl.lt answers a search with product groups first; open the biggest one to see its products."""
    if await page.query_selector("#search-results [data-type=product]"):
        return
    # The biggest subgroup ("MINIKOMPIUTERIAI (214)") is narrower than the biggest group ("MODULIAI (319)").
    href = await page.evaluate(r"""() => {
      const pick = sel => {
        let best = null, most = -1;
        for (const a of document.querySelectorAll(sel)) {
          const n = parseInt((a.innerText.match(/\((\d+)\)/) || [0, 0])[1]);
          if (n > most) { most = n; best = a.href; }
        }
        return best;
      };
      return pick('#search-result-groups .search-result-group-subgroups a') || pick('#search-result-groups > li > a');
    }""")
    if href:
        await page.goto(href, wait_until="domcontentloaded", timeout=45000)


SHOPS = {
    # key: (name, search address, item link pattern or "css:" card selector, card reader)
    "fb": ("Facebook", fb_url, r"/marketplace/item/\d+", fb_parse),
    "skelbiu": ("Skelbiu", skelbiu_url, r"skelbiu\.lt/skelbimai/.+-\d+\.html", skelbiu_parse),
    "vinted": ("Vinted", vinted_url, r"vinted\.lt/items/\d+", vinted_parse),
    "kaina24": ("Kaina24", kaina24_url, r"kaina24\.lt/p/", kaina24_parse),
    "kainos": ("Kainos", kainos_url, None, kainos_parse),
    "anodas": ("Anodas", anodas_url, "css:.product.clearfix", card_parse("anodas")),
    "rcl": ("RCL", rcl_url, "css:#search-results [data-type=product]", card_parse("rcl", max)),
    "lemona": ("Lemona", lemona_url, "css:[class*='ProductCard-productCard']", card_parse("lemona")),
    "evita": ("Evita", evita_url, "css:.product-thumb", card_parse("evita")),
    "visitepalai": ("Visitepalai", visitepalai_url, "css:.product-inner", card_parse("visitepalai")),
    "alyva": ("Alyva", alyva_url, "css:.product-grid > div", card_parse("alyva")),
    "trodo": ("Trodo", trodo_url, "css:div.product", card_parse("trodo")),
    "pigiausiosdalys": ("Pigiausios dalys", pigiausiosdalys_url, "css:.product-row", pigiausiosdalys_parse),
    "ic24": ("IC24", ic24_url, "css:.cms-price-load", card_parse("ic24")),
    "autoaibe": ("Autoaibe", autoaibe_url, "css:.product-list-wrapper:not(.product-list-results)", card_parse("autoaibe")),
    "daliubaze": ("Daliubaze", daliubaze_url, "css:.products.dalys > .listItem", card_parse("daliubaze")),
}

# Run after the search page opens, before the cards are read.
PREPARE = {"rcl": rcl_open_group}


# --- Browser ----------------------------------------------------------------------------------

class Browser:
    """One Chromium for the life of the program, with a tab per shop that is reused."""

    def __init__(self, headless=False):
        self.headless = headless
        self._pw = None
        self.context = None
        self.pages = {}

    async def start(self):
        if self.context:
            return
        self._pw = self._pw or await async_playwright().start()
        self.context = await self._pw.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=self.headless,  # on the virtual screen; headless Chromium is easier for Facebook to spot
            locale="lt-LT",
            timezone_id="Europe/Vilnius",
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--disable-features=Translate"],
            proxy=proxy(),
        )
        print(f"browser started, {'through ' + PROXY_SERVER if proxy() else 'direct (no proxy)'}", flush=True)
        self.context.on("close", lambda _: self._closed())
        self.pages = {}

    def _closed(self):
        self.context, self.pages = None, {}

    async def close(self):
        if self.context:
            await self.context.close()
        if self._pw:
            await self._pw.stop()
        self.context, self._pw = None, None

    async def page(self, shop):
        page = self.pages.get(shop)
        if page is None or page.is_closed():
            blank = [p for p in self.context.pages if p.url in ("about:blank", "") and p not in self.pages.values()]
            page = blank[0] if blank else await self.context.new_page()
            self.pages[shop] = page
        return page

    async def fb_logged_in(self):
        await self.start()
        return any(c["name"] == "c_user" for c in await self.context.cookies("https://www.facebook.com"))

    async def search(self, shop, query, lo=None, hi=None, settings=None, limit=15, wait_s=20):
        """{"items": [...], "url": search address, "error": text or ""} for one shop."""
        settings = settings or {}
        name, make_url, pattern, parse = SHOPS[shop]
        url = make_url(query, lo, hi, settings)
        result = {"shop": shop, "name": name, "url": url, "items": [], "error": ""}
        await self.start()
        page = await self.page(shop)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if shop in PREPARE:
                await PREPARE[shop](page)
            if pattern and pattern.startswith("css:"):
                try:
                    # Cards that exist but are still empty (filled in by the page's scripts) do not count.
                    await page.wait_for_function(
                        "sel => [...document.querySelectorAll(sel)].some(e => (e.innerText || '').trim().length > 10)",
                        arg=pattern[4:], timeout=wait_s * 1000)
                except PlaywrightError:
                    await save_debug(page, shop)
                    if await is_challenge(page):
                        result["error"] = "challenge"
                    return result
                try:  # prices that come after the cards (ic24.lt)
                    await page.wait_for_function(
                        "sel => [...document.querySelectorAll(sel)].some(e => /\\d\\s*(€|EUR)/.test(e.innerText || ''))",
                        arg=pattern[4:], timeout=8000)
                except PlaywrightError:
                    pass
                await page.wait_for_timeout(1000)
                cards = await page.evaluate(SELECTOR_CARDS_JS, [pattern[4:], limit * 2])
            elif pattern is None:
                await page.wait_for_load_state("load", timeout=20000)
                cards = await page.evaluate(KAINOS_JS) or []
                if not cards and await is_challenge(page):
                    await save_debug(page, shop)
                    result["error"] = "challenge"
            else:
                try:
                    await page.wait_for_function(HAS_LINK_JS, arg=pattern, timeout=wait_s * 1000)
                except PlaywrightError:
                    await save_debug(page, shop)
                    if await is_challenge(page):
                        result["error"] = "challenge"
                    return result  # else no results, or a page that did not load: debug-<shop>.png tells which
                await page.wait_for_timeout(1500)  # the rest of the first screen of results
                cards = await page.evaluate(CARDS_JS, [pattern, limit * 2])
        except PlaywrightError as e:
            await save_debug(page, shop)
            result["error"] = str(e).splitlines()[0][:200]
            return result
        seen = set()
        for card in cards:
            try:
                it = parse(card)
            except (KeyError, TypeError, ValueError):
                it = None
            if not it or not it["title"] or not it["url"] or it["url"] in seen:
                continue
            if it["price"] is not None and ((lo and it["price"] < lo) or (hi and it["price"] > hi)):
                continue  # a site that ignores its own price filter (or a promoted listing)
            seen.add(it["url"])
            result["items"].append(it)
            if len(result["items"]) >= limit:
                break
        return result

    async def search_all(self, shops, queries, lo=None, hi=None, settings=None, limit=15):
        """Results of every shop, in the order given; all shops are searched at the same time.
        queries: one search string, a list of (kind, string) ways to write it, or {shop: that list}.
        Each shop is searched for each of its strings (one after another, in its own tab), and the
        results are merged, a few from each in turn. Items get the kind that found them; the result
        lists the kinds tried."""
        await self.start()
        settings = settings or {}
        if isinstance(queries, str):
            queries = [("model", queries)]
        per_shop = queries if isinstance(queries, dict) else {s: list(queries) for s in shops}

        async def one_query(shop, q, wait_s=20):
            try:
                return await asyncio.wait_for(self.search(shop, q, lo, hi, settings, limit, wait_s), timeout=90)
            except asyncio.TimeoutError:
                return {"shop": shop, "name": SHOPS[shop][0], "url": SHOPS[shop][1](q, lo, hi, settings),
                        "items": [], "error": "per ilgai"}

        async def one(shop):
            queries = per_shop[shop]
            results = []
            for i, (kind, q) in enumerate(queries):
                # The site is warm after the first search: an empty result shows sooner.
                r = await one_query(shop, q, 20 if i == 0 else 8)
                r["query"], r["kind"] = q, kind
                for it in r["items"]:
                    it["kind"] = kind
                results.append(r)
                if r["error"] == "challenge":
                    break  # the other spellings would meet the same check
            found = [r for r in results if r["items"]]
            if not found and not any(r["error"] for r in results) and len(queries[0][1].split()) > 1:
                # Nothing for "Raspberry Pi 3B+" however written: try "Raspberry Pi" (the model then picks what fits).
                shorter = " ".join(queries[0][1].split()[:-1])
                r = await one_query(shop, shorter)
                r["query"] = r["broader"] = shorter
                r["kind"] = "shorter"
                for it in r["items"]:
                    it["kind"] = "shorter"
                results.append(r)
                found = [r] if r["items"] else []
            merged = dict(found[0] if found else results[0])
            merged["error"] = "" if found else next((r["error"] for r in results if r["error"]), "")
            merged["found_by"] = [r["query"] for r in found]
            merged["tried"] = [r["kind"] for r in results]
            # In turns, so that the first spelling's results do not crowd out what only another one found.
            items, seen = [], set()
            for i in range(limit):
                for r in found:
                    if i < len(r["items"]) and r["items"][i]["url"] not in seen:
                        seen.add(r["items"][i]["url"])
                        items.append(r["items"][i])
            merged["items"] = items[:limit]
            return merged

        return await asyncio.gather(*(one(s) for s in shops))


async def save_debug(page, shop):
    try:
        await page.screenshot(path=os.path.join(DEBUG_DIR, f"debug-{shop}.png"))
        with open(os.path.join(DEBUG_DIR, f"debug-{shop}.html"), "w", encoding="utf-8") as f:
            f.write(await page.content())
    except (PlaywrightError, OSError):
        pass


if __name__ == "__main__":
    # python shops.py "žieminė striukė" [max price]  -- try the searches without Telegram or the model
    # SHOPS=anodas,rcl python shops.py "raspberry pi"  -- only some shops
    import sys

    async def main():
        b = Browser(headless=os.environ.get("HEADLESS") == "1")
        hi = float(sys.argv[2]) if len(sys.argv) > 2 else None
        which = os.environ.get("SHOPS", "").split(",") if os.environ.get("SHOPS") else list(SHOPS)
        # (a plain string is searched as it is)
        for r in await b.search_all(which, sys.argv[1], hi=hi, limit=5):
            print(f"== {r['name']} ({len(r['items'])}) {r['error']}  {r['url']}")
            for it in r["items"]:
                print(" ", json.dumps(it, ensure_ascii=False))
        await b.close()

    asyncio.run(main())
