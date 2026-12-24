"""Search Facebook Marketplace, skelbiu.lt, vinted.lt, kaina24.lt and kainos.lt for things asked about in
one topic of a Telegram group, and answer there.

A message in the topic, e.g. "зимняя куртка мужская L до 60", is read by the model (Gemini, else the local
Ollama one) into a Lithuanian search and a price range (query.py); every shop is searched at once in one
Chromium, a tab per shop (shops.py); the model drops results that are not what was asked; the rest are sent back as a reply.

Usage:
  python shmotki.py                              # the Telegram bot
  python shmotki.py --ask "зимняя куртка до 60"  # one search, printed here instead of sent
  python shmotki.py --ask "..." --no-model       # without a model: the text is the search as it is
"""

import argparse
import asyncio
import html
import os
import statistics
import sys
import time
import traceback

import requests
import yaml

import lidl
import query
import shops
import stats
import summary

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.yaml")

HELP = ("Напиши, что ищешь, обычным сообщением в этой теме, например:\n"
        "• <i>зимняя куртка мужская L до 60</i>\n"
        "• <i>iPhone 13 128 от 250 до 400</i>\n"
        "• <i>детская коляска только vinted и skelbiu</i>\n\n"
        "Ищу на Facebook Marketplace, Skelbiu, Vinted, Kaina24 и Kainos и присылаю лучшее, что нашлось.\n\n"
        "Электроника и детали — только в Anodas, RCL, Lemona и Evita:\n"
        "• <i>/elektronika raspberry pi 3b+</i>\n\n"
        "Автозапчасти и масла — Visitepalai, Alyva, Trodo, IC24, Pigiausios dalys, Autoaibe, Daliubaze:\n"
        "• <i>/auto масло 5w30</i>")


def only_name(settings, only):
    """The /command whose shops are `only`."""
    return next((k for k, v in (settings.get("commands") or {}).items() if v == only), "")


def command_shops(settings, command):
    """The shops of a /command from settings.yaml (commands:), or None for an unknown command."""
    group = (settings.get("commands") or {}).get(command.lstrip("/").split("@")[0].lower())
    return [s for s in group if s in shops.SHOPS] if group else None


def load_settings(path=SETTINGS_FILE):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# --- Telegram ---------------------------------------------------------------------------------

def telegram(method, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        r = requests.post(url, json=params, timeout=params.get("timeout", 0) + 60)
        if r.status_code == 400 and "message is not modified" in r.text:
            return None
        r.raise_for_status()
    except requests.RequestException as e:
        # The error text holds the URL, and so the bot token: keep it out of the logs.
        raise requests.RequestException(str(e).replace(token, "<token>")) from None
    return r.json()["result"]


def thread_id():
    t = os.environ.get("TELEGRAM_THREAD_ID")
    return int(t) if t else None


def in_our_topic(message):
    """A message in the configured chat and forum topic (the General topic when none is configured)."""
    if str(message.get("chat", {}).get("id")) != str(os.environ["TELEGRAM_CHAT_ID"]):
        return False
    topic = message.get("message_thread_id") if message.get("is_topic_message") else None
    return topic == thread_id()


def send(text, reply_to=None):
    params = {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text, "parse_mode": "HTML",
              "link_preview_options": {"is_disabled": True}}
    if thread_id():
        params["message_thread_id"] = thread_id()
    if reply_to:
        params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    return telegram("sendMessage", **params)


def lidl_target():
    """(chat, topic) for Lidl leaflets: LIDL_THREAD_ID in LIDL_CHAT_ID (default TELEGRAM_CHAT_ID), or None."""
    topic = os.environ.get("LIDL_THREAD_ID")
    if not topic:
        return None
    return os.environ.get("LIDL_CHAT_ID") or os.environ["TELEGRAM_CHAT_ID"], int(topic)


def send_lidl_message(text):
    chat, topic = lidl_target()
    telegram("sendMessage", chat_id=chat, message_thread_id=topic, text=text, parse_mode="HTML",
             link_preview_options={"is_disabled": True})


def send_lidl_document(filename, body, caption):
    """A file with an HTML caption to the Lidl topic (multipart: the file is uploaded, up to 50 MB)."""
    chat, topic = lidl_target()
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendDocument",
                          data={"chat_id": chat, "message_thread_id": topic, "caption": caption, "parse_mode": "HTML"},
                          files={"document": (filename, body, "application/pdf")}, timeout=300)
        r.raise_for_status()
    except requests.RequestException as e:
        raise requests.RequestException(str(e).replace(token, "<token>")) from None


def edit(message_id, text):
    telegram("editMessageText", chat_id=os.environ["TELEGRAM_CHAT_ID"], message_id=message_id, text=text,
             parse_mode="HTML", link_preview_options={"is_disabled": True})


def split(text, size=4000):
    """Pieces of at most size characters, cut at line ends (Telegram takes 4096 per message)."""
    parts = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > 0 else size
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text]


# --- Answer -----------------------------------------------------------------------------------

def money(x):
    return f"{x:,.2f}".rstrip("0").rstrip(".").replace(",", " ") + " €"


def price_range(lo, hi):
    if lo and hi:
        return f"{money(lo)}–{money(hi)}"
    if hi:
        return f"до {money(hi)}"
    if lo:
        return f"от {money(lo)}"
    return ""


def describe(search):
    names = ", ".join(shops.SHOPS[s][0] for s in search["shops"])
    rng = price_range(search["min_price"], search["max_price"])
    text = f"🔎 <b>{html.escape(search['query'])}</b>" + (f" · {rng}" if rng else "") + f"\n<i>{names}</i>"
    others = [v for _, v in search.get("variants_shown") or [] if v != search["query"]]
    if others:
        text += "\n<i>ещё ищу как: " + " · ".join(html.escape(v) for v in others) + "</i>"
    if search.get("careful"):
        text += ("\n<i>бережно, лучшими вариантами: " + ", ".join(shops.SHOPS[s][0] for s in search["careful"])
                 + "</i>")
    return text


def format_answer(search, results, per_shop, novnc):
    out = [describe(search)]
    for r in results:
        link = f'<a href="{html.escape(r["url"])}">все</a>'
        head = f"\n<b>{r['name']}</b>"
        if r.get("broader") and r["items"]:
            head += f" <i>(по запросу «{html.escape(r['broader'])}»)</i>"
        if r["error"] == "challenge":
            out.append(f"{head}: сайт просит доказать, что ты человек. Пройди проверку в браузере: {novnc} ({link})")
            continue
        if r["error"]:
            out.append(f"{head}: не открылось ({html.escape(r['error'])}) · {link}")
            continue
        if not r["items"]:
            out.append(f"{head}: ничего не нашлось · {link}")
            continue
        prices = [it["price"] for it in r["items"] if it["price"]]
        stats = f" · медиана {money(statistics.median(prices))}" if len(prices) >= 3 else ""
        out.append(f"{head} ({len(r['items'])}{stats}) · {link}")
        # Cheapest first; items without a price last.
        for it in sorted(r["items"], key=lambda it: (it["price"] is None, it["price"] or 0))[:per_shop]:
            price = money(it["price"]) if it["price"] is not None else "?"
            if it.get("out_of_stock"):
                price = "нет в наличии" if it["price"] is None else price + ", нет в наличии"
            extra = f" · {html.escape(it['extra'])}" if it["extra"] else ""
            out.append(f'• <a href="{html.escape(it["url"])}">{html.escape(it["title"][:90])}</a> — <b>{price}</b>{extra}')
    conclusion = summary.conclude(results, {k: v[0] for k, v in shops.SHOPS.items()})
    if conclusion:
        out.append(conclusion)
    if any(r["shop"] == "fb" and r.get("logged_out") for r in results):
        out.append(f"\n⚠️ Facebook: не выполнен вход, результатов меньше. Войди через {novnc}")
    return "\n".join(out)


async def answer(browser, text, settings, use_model=True, progress=None, only=None):
    """The reply to one question, as Telegram HTML. only: search just these shops (a /command)."""
    if use_model:
        context = (settings.get("command_context") or {}).get(only_name(settings, only), "") if only else ""
        search = await asyncio.to_thread(query.parse, text, context)
    else:
        search = {"query": text.strip()[:80], "variants": query.variants(text, text), "min_price": None,
                  "max_price": None, "shops": [], "wish": text}
    search["variants"] = search.get("variants") or [("model", search["query"])]
    search["variants_shown"] = search["variants"][:settings.get("query_variants", 5)]
    enabled = [s for s in settings.get("shops") or shops.SHOPS if s in shops.SHOPS]
    search["shops"] = only or [s for s in search["shops"] if s in enabled] or enabled
    print(f"search: {search}", flush=True)
    if progress:
        await progress(describe(search) + "\n\nИщу…")

    started = time.time()
    plan = stats.plan(search["shops"], search["variants"], settings)
    search["careful"] = [s for s in search["shops"] if stats.careful(s, settings)]
    results = await browser.search_all(search["shops"], plan, search["min_price"], search["max_price"],
                                       settings, limit=settings.get("per_shop_checked", 12))
    print(f"searched in {time.time() - started:.0f} s: " + ", ".join(f"{r['shop']} {len(r['items'])}{' ' + r['error'] if r['error'] else ''}" for r in results), flush=True)
    if "fb" in search["shops"]:
        results[search["shops"].index("fb")]["logged_out"] = not await browser.fb_logged_in()

    codes = query.model_codes(text)
    if codes:
        for r in results:
            r["items"] = [it for it in r["items"] if query.has_codes(it["title"], codes)]
    for r in results:
        r["items"] = [it for it in r["items"] if not query.accessory(it["title"], text)]
    stems = query.must_stems(text)
    if stems and any(query.has_words(it["title"], stems) for r in results for it in r["items"]):
        # Only when something has every word: Lithuanian written without its letters may not match.
        for r in results:
            r["items"] = [it for it in r["items"] if query.has_words(it["title"], stems)]
    if use_model and settings.get("filter_with_model", True):
        everything = [it for r in results for it in r["items"]]
        if everything:
            if progress:
                await progress(describe(search) + f"\n\nНашёл {len(everything)}, отбираю подходящее…")
            try:
                keep = await asyncio.to_thread(query.relevant, text, search["wish"], everything)
                kept = {id(it) for it in keep}
                for r in results:
                    r["items"] = [it for it in r["items"] if id(it) in kept]
            except (requests.RequestException, ValueError) as e:
                print(f"warning: filtering failed ({e}), showing everything", flush=True)
    await asyncio.to_thread(stats.record, results)
    return format_answer(search, results, settings.get("per_shop", 5), novnc_address())


def novnc_address():
    host = os.environ.get("NOVNC_HOST") or "&lt;optiplex&gt;"
    return f"http://{host}:{os.environ.get('NOVNC_PORT') or 6081}/vnc.html"


# --- Bot --------------------------------------------------------------------------------------

async def handle(browser, message, settings, text, only=None):
    status = await asyncio.to_thread(send, "🔎 Читаю…", message["message_id"])

    async def progress(t):
        try:
            await asyncio.to_thread(edit, status["message_id"], t)
        except requests.RequestException as e:
            print(f"warning: could not update the status message ({e})", flush=True)

    try:
        reply = await answer(browser, text, settings, progress=progress, only=only)
    except requests.RequestException as e:
        reply = f"⚠️ Модель недоступна ({html.escape(str(e)[:200])})."
    except Exception as e:
        traceback.print_exc()
        reply = f"⚠️ Что-то сломалось: {html.escape(str(e)[:300])}"
        await browser.close()  # a fresh browser for the next question
    first, *rest = split(reply)
    await progress(first)
    for part in rest:
        await asyncio.to_thread(send, part)


async def bot(settings, headless):
    browser = shops.Browser(headless=headless)
    await browser.start()
    try:
        commands = [{"command": "help", "description": "Как искать"}]
        for name, group in (settings.get("commands") or {}).items():
            commands.append({"command": name, "description": "Искать только в " + ", ".join(shops.SHOPS[s][0] for s in group if s in shops.SHOPS)})
        await asyncio.to_thread(telegram, "setMyCommands", commands=commands)
    except requests.RequestException as e:
        print(f"warning: setMyCommands failed ({e})", flush=True)
    if lidl_target():
        asyncio.create_task(lidl.watch(browser, settings, send_lidl_document, send_lidl_message))
        print(f"lidl: sending new leaflets to topic {lidl_target()[1]}", flush=True)
    me = await asyncio.to_thread(telegram, "getMe")
    print(f"@{me['username']} listening in chat {os.environ['TELEGRAM_CHAT_ID']}, topic {thread_id() or 'General'}", flush=True)
    offset = None
    while True:
        try:
            updates = await asyncio.to_thread(telegram, "getUpdates", offset=offset, timeout=50, allowed_updates=["message"])
        except requests.RequestException as e:
            print(f"warning: Telegram request failed ({e}), retrying", flush=True)
            await asyncio.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            text = (message.get("text") or "").strip()
            if not text or message.get("from", {}).get("is_bot"):
                continue
            if not in_our_topic(message):
                # Helps fill TELEGRAM_CHAT_ID and TELEGRAM_THREAD_ID: write in the topic and look at the log.
                chat = message.get("chat", {})
                print(f"ignored a message in chat {chat.get('id')} ({chat.get('title') or chat.get('type')}), "
                      f"topic {message.get('message_thread_id') if message.get('is_topic_message') else 'General'}", flush=True)
                continue
            try:
                only = None
                if text.startswith("/"):
                    command, _, text = text.partition(" ")
                    text = text.strip()
                    only = command_shops(settings, command)
                    if command.split("@")[0].lower() in ("/help", "/start") or (only and not text):
                        await asyncio.to_thread(send, HELP, message["message_id"])
                    if not only or not text:
                        continue
                print(f"question from {message.get('from', {}).get('id')}: {text!r} {only or ''}", flush=True)
                await handle(browser, message, settings, text, only)
            except requests.RequestException as e:
                print(f"warning: could not answer ({e})", flush=True)
            except Exception:
                traceback.print_exc()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--settings", default=SETTINGS_FILE)
    p.add_argument("--ask", metavar="TEXT")
    p.add_argument("--no-model", action="store_true")
    p.add_argument("--command", metavar="NAME", help="search like /NAME does, e.g. elektronika")
    p.add_argument("--headless", action="store_true", help="no browser window (on a machine without the virtual screen)")
    args = p.parse_args()
    settings = load_settings(args.settings)
    if not args.no_model:
        try:
            query.ensure_model()
        except requests.RequestException as e:
            if not query.GEMINI_API_KEY:
                raise
            print(f"warning: Ollama is not available ({e}), only Gemini answers", flush=True)

    if args.ask:
        async def one():
            browser = shops.Browser(headless=args.headless)
            try:
                only = command_shops(settings, args.command) if args.command else None
                print(await answer(browser, args.ask, settings, use_model=not args.no_model, only=only))
            finally:
                await browser.close()
        asyncio.run(one())
        return
    try:
        asyncio.run(bot(settings, args.headless))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
