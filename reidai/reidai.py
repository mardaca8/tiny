"""Map of speed cameras, police checks and unmarked police cars reported in a Facebook group,
sent to Telegram on request.

Three threads:
  scraper  reloads the group in Chromium every few minutes and stores new posts (fb.py)
  worker   reads each new post with Gemini, or the local Ollama model if Gemini fails, and puts its
           places on the map (extract.py, geo.py)
  bot      answers /reidai in the Telegram chat with a map of the last 12 hours (mapimg.py)

Usage:
  python reidai.py                 # run everything
  python reidai.py --no-browser    # worker and bot only (posts can be added with --post)
  python reidai.py --post "text"   # read one post now, as if it came from the group, and print what was found
  python reidai.py --map out.png   # draw the current map to a file instead of sending it
"""

import argparse
import html
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
import yaml

import extract
import geo
import mapimg
import store

TZ = ZoneInfo("Europe/Vilnius")
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.yaml")
ICONS = {"trikojis": "📷", "reidas": "🚓", "nezymetas": "🕵️"}
LEGEND = "📷 trikojis · 🚓 reidas · 🕵️ nežymėtas (linija)"
# How much of the street a nezymetas report draws: around a known spot, or around the street's middle.
LINE_NEAR_M, LINE_STREET_M = 800, 3000
VILNIUS = (54.6872, 25.2797)
_stop = threading.Event()


def load_settings(path=SETTINGS_FILE):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# --- Telegram ---------------------------------------------------------------------------------

def telegram(method, files=None, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/{method}"
    timeout = params.get("timeout", 0) + 60
    try:
        if files:
            r = requests.post(url, data=params, files=files, timeout=timeout)
        else:
            r = requests.post(url, json=params, timeout=timeout)
        r.raise_for_status()
    except requests.RequestException as e:
        # The error text holds the URL, and so the bot token: keep it out of the logs.
        raise requests.RequestException(str(e).replace(token, "<token>")) from None
    return r.json()["result"]


def thread_params():
    """Post into one forum topic of the group if TELEGRAM_THREAD_ID is set."""
    t = os.environ.get("TELEGRAM_THREAD_ID")
    return {"message_thread_id": int(t)} if t else {}


def send_text(text):
    telegram("sendMessage", chat_id=os.environ["TELEGRAM_CHAT_ID"], text=text, parse_mode="HTML",
             disable_web_page_preview=True, **thread_params())


def send_photo(png, caption):
    telegram("sendPhoto", files={"photo": ("reidai.png", png, "image/png")},
             chat_id=os.environ["TELEGRAM_CHAT_ID"], caption=caption, parse_mode="HTML", **thread_params())


def notify(text):
    """A problem worth telling the chat about; never lets a Telegram failure stop the caller."""
    try:
        send_text("⚠️ " + html.escape(text))
    except (requests.RequestException, KeyError) as e:
        print(f"warning: could not notify Telegram ({e})", flush=True)


def is_command(message, command):
    """True for "/reidai" or "/reidai@SomeBot" sent in the configured chat."""
    if str(message.get("chat", {}).get("id")) != str(os.environ["TELEGRAM_CHAT_ID"]):
        return False
    words = (message.get("text") or "").split()
    return bool(words) and words[0].split("@")[0].lower() == "/" + command


# --- Map --------------------------------------------------------------------------------------

def merge(rows, merge_m):
    """Group reports of one kind closer than merge_m into one point; newest report first in each."""
    points = []
    for r in rows:  # newest first
        for p in points:
            if p["kind"] == r["kind"] and geo.distance_m(p["lat"], p["lon"], r["lat"], r["lon"]) <= merge_m:
                p["rows"].append(r)
                p["exact"] = p["exact"] or r["exact"]
                break
        else:
            points.append({"kind": r["kind"], "lat": r["lat"], "lon": r["lon"], "exact": r["exact"], "rows": [r],
                           "line": json.loads(r["line"]) if r["line"] else None})
    return points


def ago(ts):
    minutes = int((time.time() - ts) // 60)
    if minutes < 60:
        return f"prieš {minutes} min"
    return f"prieš {minutes // 60} val {minutes % 60:02d} min"


def post_link(url):
    return f' · <a href="{html.escape(url)}">įrašas</a>' if url else ""


def build_map(settings):
    """(png, caption, more_text): the map, its numbered legend, and the part of the legend
    that does not fit into Telegram's 1024-character caption."""
    hours = settings.get("window_hours", 12)
    points = merge(store.active_reports(hours), settings.get("merge_m", 150))
    markers, lines = [], []
    for i, p in enumerate(points, 1):
        latest = p["rows"][0]
        markers.append({"lat": p["lat"], "lon": p["lon"], "kind": p["kind"], "label": i, "exact": p["exact"],
                        "age_h": (time.time() - latest["seen_at"]) / 3600, "line": p["line"]})
        approx = "" if p["exact"] or p["line"] else " <i>(apytiksliai)</i>"
        place = html.escape(latest["place"]) + approx
        count = f" ×{len(p['rows'])}" if len(p["rows"]) > 1 else ""
        lines.append(f"<b>{i}.</b> {ICONS[p['kind']]} {place} — {ago(latest['seen_at'])}{count}{post_link(latest['url'])}")
    unplaced = store.unplaced_reports(hours)
    for r in unplaced[:10]:
        lines.append(f"❔ {ICONS[r['kind']]} {html.escape(r['place'])} — {ago(r['seen_at'])} (ne žemėlapyje){post_link(r['url'])}")

    now = datetime.now(TZ)
    head = f"🗺 <b>Reidai</b> per {hours} val. — {now:%H:%M}\n{LEGEND}"
    if not lines:
        head += "\nPranešimų nėra."
    png = mapimg.render(markers, center=VILNIUS)
    caption, more = head, []
    for line in lines:
        if not more and len(caption) + 1 + len(line) <= 1000:
            caption += "\n" + line
        else:
            more.append(line)
    return png, caption, "\n".join(more)


def send_map(settings):
    png, caption, more = build_map(settings)
    send_photo(png, caption)
    while more:  # the rest of a long legend, in messages of at most 4096 characters
        chunk, more = more[:4000], more[4000:]
        if more and "\n" in chunk:
            chunk, rest = chunk.rsplit("\n", 1)
            more = rest + more
        send_text(chunk)


# --- Worker -----------------------------------------------------------------------------------

def process(post, settings):
    """Read one post with the model, geocode what it mentions and store it. Returns the reports."""
    found = extract.extract(post["text"])
    reports = []
    for rep in found:
        point = geo.geocode(rep)
        r = {"kind": rep["kind"], "place": geo.place_name(rep)}
        if point:
            r.update(lat=point[0], lon=point[1], exact=point[2])
            if rep["kind"] == "nezymetas" and rep["street"]:
                r["line"] = geo.street_line(rep["street"], point[:2], LINE_NEAR_M if point[2] else LINE_STREET_M)
            if rep["kind"] == "gone":
                n = store.clear_near(point[0], point[1], settings.get("gone_radius_m", 400), post["seen_at"])
                print(f"  gone at {r['place']}: cleared {n} report(s)", flush=True)
        reports.append(r)
    store.save_reports(post, reports)
    return reports


def worker(settings):
    while not _stop.is_set():
        try:
            for post in store.unprocessed_posts():
                if post["seen_at"] < time.time() - settings.get("window_hours", 12) * 3600:
                    store.skip_post(post["id"])  # older than the map shows: not worth the model's time
                    continue
                reports = process(post, settings)
                print(f"post {post['id']}: {[(r['kind'], r['place'], r.get('lat'), len(r.get('line') or [])) for r in reports]}", flush=True)
            store.prune(48)
        except requests.RequestException as e:
            print(f"warning: worker request failed ({e}), retrying", flush=True)
            _stop.wait(30)
        except Exception:
            traceback.print_exc()
            _stop.wait(30)
        _stop.wait(5)


# --- Bot --------------------------------------------------------------------------------------

def bot(settings):
    command = settings.get("command", "reidai")
    try:
        telegram("setMyCommands", commands=[{"command": command, "description": "Trikojų, reidų ir nežymėtų žemėlapis"}])
    except requests.RequestException as e:
        print(f"warning: setMyCommands failed ({e})", flush=True)
    print(f"Listening for /{command}...", flush=True)
    offset = None
    while not _stop.is_set():
        try:
            updates = telegram("getUpdates", offset=offset, timeout=50, allowed_updates=["message"])
            for update in updates:
                offset = update["update_id"] + 1
                message = update.get("message") or {}
                if is_command(message, command):
                    print(f"/{command} from {message.get('from', {}).get('id')}: sending the map", flush=True)
                    send_map(settings)
                elif (message.get("text") or "").startswith("/"):
                    # Helps find TELEGRAM_CHAT_ID: send any command in the chat and look at the log.
                    chat = message.get("chat", {})
                    print(f"ignored command from chat {chat.get('id')} ({chat.get('title') or chat.get('type')})", flush=True)
        except requests.RequestException as e:
            print(f"warning: Telegram request failed ({e}), retrying", flush=True)
            _stop.wait(5)
        except Exception:
            traceback.print_exc()
            _stop.wait(5)


def scraper(settings):
    import fb  # needs Playwright, which the --post / --map modes do not

    while not _stop.is_set():
        try:
            fb.watch(settings["group_url"], settings.get("poll_minutes", 4) * 60, notify, _stop.is_set)
        except Exception:
            traceback.print_exc()
            notify("Facebook naršyklė nulūžo, paleidžiu iš naujo.")
            _stop.wait(60)


def run(settings, browser=True):
    try:
        extract.ensure_model()
    except requests.RequestException as e:
        if not extract.GEMINI_API_KEY:
            raise
        print(f"warning: Ollama is not available ({e}), posts Gemini cannot read will wait for it", flush=True)
    threads = [threading.Thread(target=worker, args=(settings,), name="worker", daemon=True),
               threading.Thread(target=bot, args=(settings,), name="bot", daemon=True)]
    if browser:
        threads.append(threading.Thread(target=scraper, args=(settings,), name="scraper", daemon=True))
    for t in threads:
        t.start()
    try:
        while all(t.is_alive() for t in threads):
            time.sleep(5)
        print("a thread stopped, exiting", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        _stop.set()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--settings", default=SETTINGS_FILE)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--post", metavar="TEXT")
    p.add_argument("--map", metavar="OUT.png")
    args = p.parse_args()
    settings = load_settings(args.settings)

    if args.post:
        pid = f"manual-{time.time():.0f}"
        store.add_post(pid, "", args.post)
        post = store.db().execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()
        for r in process(post, settings):
            print(r)
        return
    if args.map:
        png, caption, more = build_map(settings)
        with open(args.map, "wb") as f:
            f.write(png)
        print(caption + ("\n" + more if more else ""))
        return
    run(settings, browser=not args.no_browser)


if __name__ == "__main__":
    main()
