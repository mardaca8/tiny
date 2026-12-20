"""New Lidl leaflets (by default "NE MAISTO PREKIŲ PASIŪLYMAI") sent to a Telegram topic as a PDF and a link.

The leaflets page (LIST_URL) is opened in the bot's own browser, so through the same proxy; its cards link to
/l/lt/leidinys/<identifier>/ar/<region>. The leaflet service's API (FLYER_API) gives each one's PDF and dates.
Sent identifiers are kept in /data/lidl.json, so each leaflet is sent once.

  python lidl.py --dry   # what would be sent now (own headless browser, nothing sent or stored)
"""

import argparse
import asyncio
import html
import json
import os
import re
import time
import unicodedata
from datetime import date

LIST_URL = "https://www.lidl.lt/c/kainu-leidiniai/s10020254"
FLYER_API = "https://endpoints.leaflets.schwarz/v4/flyer?flyer_identifier={id}&region_id={region}&region_code={region}"
STATE_FILE = os.path.join(os.environ.get("SHMOTKI_DEBUG_DIR") or os.path.dirname(
    os.environ.get("SHMOTKI_PROFILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "profile")),
    "lidl.json")
MAX_PDF = 49 * 1024 * 1024  # Telegram bots upload at most 50 MB

# Runs in the page: [{url, text}] of the leaflet cards.
CARDS_JS = r"""() => [...document.querySelectorAll('a[href*="/leidinys/"]')]
  .map(a => ({url: a.href, text: a.innerText.replace(/\s+/g, ' ').trim()}))"""

LEAFLET_RE = re.compile(r"/leidinys/([^/?#]+)/ar/(\d+)")


def plain(s):
    """Upper case without Lithuanian letters: "NE MAISTO PREKIŲ" -> "NE MAISTO PREKIU"."""
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().upper().strip()


async def leaflets(context, names):
    """[{id, region, url, text}] on the leaflets page whose card text starts with one of names."""
    page = await context.new_page()
    try:
        await page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60000)
        try:
            await page.wait_for_selector('a[href*="/leidinys/"]', timeout=30000)
        except Exception:
            pass
        cards = await page.evaluate(CARDS_JS)
    finally:
        await page.close()
    wanted = [plain(n) for n in names]
    found = {}
    for c in cards:
        m = LEAFLET_RE.search(c["url"])
        if m and any(plain(c["text"]).startswith(w) for w in wanted) and m.group(1) not in found:
            found[m.group(1)] = {"id": m.group(1), "region": m.group(2), "url": c["url"], "text": c["text"]}
    return list(found.values())


async def details(context, leaflet):
    """The API's flyer: name, title, pdfUrl, fileSize, offerStartDate, offerEndDate, flyerUrlAbsolute..."""
    r = await context.request.get(FLYER_API.format(id=leaflet["id"], region=leaflet["region"]), timeout=60000)
    if not r.ok:
        raise RuntimeError(f"leaflet API {r.status} for {leaflet['id']}")
    return (await r.json())["flyer"]


async def pdf(context, flyer):
    """The PDF's bytes, or None when there is none or it is too big for Telegram."""
    url = flyer.get("pdfUrl") or flyer.get("hiResPdfUrl")
    if not url or (flyer.get("fileSize") or 0) > MAX_PDF:
        return None
    r = await context.request.get(url, timeout=180000)
    body = await r.body() if r.ok else b""
    return body if body.startswith(b"%PDF") and len(body) <= MAX_PDF else None


def days(flyer):
    """"21.12–27.12" from the offer dates."""
    try:
        a, b = (date.fromisoformat(flyer[k]) for k in ("offerStartDate", "offerEndDate"))
    except (KeyError, TypeError, ValueError):
        return ""
    return f"{a:%d.%m}–{b:%d.%m}"


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"sent": []}


def save_state(state):
    state["sent"] = state["sent"][-100:]
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


async def new(context, names, sent):
    """[(leaflet, flyer, pdf bytes or None)] for the leaflets on the page not in sent, oldest first."""
    out = []
    for leaflet in await leaflets(context, names):
        if leaflet["id"] in sent:
            continue
        flyer = await details(context, leaflet)
        if (flyer.get("offerEndDate") or "9999") < date.today().isoformat():
            continue  # already over
        out.append((leaflet, flyer, await pdf(context, flyer)))
    return sorted(out, key=lambda x: x[1].get("offerStartDate") or "")


def caption(leaflet, flyer, has_pdf):
    name = html.escape(flyer.get("name") or leaflet["text"])
    when = days(flyer)
    url = html.escape(flyer.get("flyerUrlAbsolute") or leaflet["url"])
    text = f"🛒 <b>Lidl: {name}</b>" + (f"\n{when}" if when else "") + f'\n<a href="{url}">Открыть листовку</a>'
    if not has_pdf and flyer.get("pdfUrl"):
        text += f' · <a href="{html.escape(flyer["pdfUrl"])}">PDF</a>'
    return text


async def watch(browser, settings, send_document, send_message):
    """Forever: every lidl_every_hours look for new leaflets and send them. browser is shops.Browser."""
    names = settings.get("lidl_leaflets") or ["NE MAISTO PREKIŲ PASIŪLYMAI"]
    every = float(settings.get("lidl_every_hours", 3)) * 3600
    while True:
        try:
            await browser.start()
            state = load_state()
            for leaflet, flyer, body in await new(browser.context, names, set(state["sent"])):
                text = caption(leaflet, flyer, body is not None)
                if body:
                    filename = (flyer.get("pdfUrl") or "lidl.pdf").rsplit("/", 1)[-1]
                    await asyncio.to_thread(send_document, filename, body, text)
                else:
                    await asyncio.to_thread(send_message, text)
                state["sent"].append(leaflet["id"])
                save_state(state)
                print(f"lidl: sent {leaflet['id']} ({len(body or b'')} bytes of PDF)", flush=True)
        except Exception as e:  # a failed check waits for the next one
            print(f"warning: lidl check failed ({type(e).__name__}: {str(e)[:300]})", flush=True)
        await asyncio.sleep(every)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true", help="only print what would be sent")
    args = p.parse_args()
    import shops
    import shmotki
    settings = shmotki.load_settings()
    names = settings.get("lidl_leaflets") or ["NE MAISTO PREKIŲ PASIŪLYMAI"]

    async def run():
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            b = await pw.chromium.launch(headless=True, proxy=shops.proxy())
            context = await b.new_context(locale="lt-LT")
            started = time.time()
            sent = set() if args.dry else set(load_state()["sent"])
            for leaflet, flyer, body in await new(context, names, sent):
                print(leaflet["id"], f"pdf {len(body or b'')} bytes")
                print(caption(leaflet, flyer, body is not None), "\n")
            print(f"done in {time.time() - started:.0f} s")
            await b.close()
    asyncio.run(run())


if __name__ == "__main__":
    main()
