"""Daily Telegram digest of the cheapest fuel stations in Vilnius.

Prices come from degalukainos.ena.lt (LEA). On Wednesdays, Viada stations use the
"Super trečiadieniai" prices from viada.lt instead of the configured discount.

Usage:
  python benz.py                 # fetch, compute, send to Telegram
  python benz.py --dry-run       # print the message instead of sending
  python benz.py --brands        # list brands seen in the configured municipalities
  python benz.py --prices-file x.json   # use a saved API response instead of the API
  python benz.py --listen        # keep running and answer /topliak in the Telegram chat
  python benz.py --listen --daily 12:00   # same, and also send the digest every day at 12:00 Vilnius time
"""

import argparse
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
import yaml

TZ = ZoneInfo("Europe/Vilnius")

# The endpoint the ENA site itself uses; needs no token.
ENA_API = "https://api-degalukainos.ena.lt/api/v1/public/prices/latest"
VIADA_WEDNESDAY_URL = "https://www.viada.lt/akcija/super-treciadieniai/"

# Surfshark's Vilnius server ("connectionName" in https://api.surfshark.com/v5/server/clusters).
# It is an HTTPS proxy on port 443.
PROXY_HOST = "lt-vno.prod.surfshark.com:443"

FUEL_LABELS = {"benzinas_95": "95", "dyzelinas": "Dyzelinas", "snd": "LPG"}
# Viada page wording -> ENA fuel_type
VIADA_FUELS = {
    "benzinas_95": r"Visas benzinas[^–-]*[–-]\s*([\d,\.]+)",
    "dyzelinas": r"(?<!Žymėtas )Dyzelinas[^–-]*[–-]\s*([\d,\.]+)",
    "snd": r"Dujos[^–-]*[–-]\s*([\d,\.]+)",
}

# Same headers as Chrome on Android sends.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 16; Pixel 10) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/159.0.0.0 Mobile Safari/537.36",
    "sec-ch-ua": '"Google Chrome";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
    "sec-ch-ua-mobile": "?1",
    "sec-ch-ua-platform": '"Android"',
}
ENA_HEADERS = {**HEADERS, "Referer": "https://degalukainos.ena.lt/"}
SUPER_WEDNESDAY = "Super trečiadienis"

# Seniūnija boundaries from vilnius21.lt (see build_boundaries.py); stations are placed by coordinates.
# Cheapest price per fuel per day, to show its change over TREND_DAYS in the message.
HISTORY_FILE = os.environ.get("BENZ_HISTORY_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "price_history.json"
)
TREND_DAYS = (1, 7, 30)
TREND_SLACK_DAYS = 3  # if a day's run is missing, compare with the nearest earlier day within this
HISTORY_DAYS = 40
DAILY_ATTEMPTS = 5  # tries for the --daily message, a minute apart
# Shown when today's cheapest price is the lowest over the period (longest period wins)
LOW_MARKERS = {30: "🏆 žemiausia per 30d", 7: "🔥 žemiausia per 7d"}
BOUNDARIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seniunijos.json")
OTHER_SENIUNIJA = "Kita"


def load_settings(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def proxies():
    """Proxy for the price sites, or None (direct) if SURFSHARK_USER / SURFSHARK_PASS are not set."""
    user, password = os.environ.get("SURFSHARK_USER"), os.environ.get("SURFSHARK_PASS")
    if not user or not password:
        return None
    url = f"https://{quote(user, safe='')}:{quote(password, safe='')}@{PROXY_HOST}"
    return {"http": url, "https": url}


def fetch_ena_prices():
    r = requests.get(ENA_API, headers=ENA_HEADERS, proxies=proxies(), timeout=60)
    r.raise_for_status()
    return price_rows(r.json())


def price_rows(response):
    """Flatten the API's stations (each with a price per fuel) into one row per station and fuel."""
    rows = []
    for station in response.get("data", []):
        info = {k: station.get(k) for k in ("gas_station_name", "municipality", "address", "latitude", "longitude")}
        info["company_name"] = (station.get("company") or {}).get("name")
        for fuel, entry in (station.get("prices") or {}).items():
            entry = entry or {}
            rows.append(
                {**info, "fuel_type": fuel, "price": entry.get("price"), "submitted_at": entry.get("submitted_at")}
            )
    if not rows:
        # Fail loudly rather than send an empty message if the API changes again.
        raise requests.RequestException("ENA returned no prices; its API format may have changed")
    return rows


def fetch_viada_wednesday(today):
    """Return {fuel_type: price} if the Super trečiadieniai offer is valid today, else {}."""
    r = requests.get(VIADA_WEDNESDAY_URL, headers=HEADERS, proxies=proxies(), timeout=30)
    prices = parse_viada_wednesday(r.text, today)
    if not prices:
        title = re.search(r"<title>(.*?)</title>", r.text, re.S)
        print(
            f"warning: no Viada prices for {today} (HTTP {r.status_code}, "
            f"title {title.group(1).strip() if title else None!r})",
            file=sys.stderr,
        )
    return prices


def parse_viada_wednesday(page, today):
    text = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", page)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text)
    valid = re.search(r"galioja:\s*(\d{4}-\d{2}-\d{2})", text)
    if not valid or valid.group(1) != today.isoformat():
        return {}
    prices = {}
    for fuel, pattern in VIADA_FUELS.items():
        m = re.search(pattern, text)
        if m:
            prices[fuel] = float(m.group(1).replace(",", "."))
    return prices


def brand_of(row, discounts):
    """Match a row to a configured brand by case-insensitive substring."""
    haystack = f"{row.get('company_name') or ''} {row.get('gas_station_name') or ''}".lower()
    for brand in discounts:
        if brand.lower() in haystack:
            return brand
    return None


def load_boundaries(path=BOUNDARIES_FILE):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def inside(lat, lon, polygon):
    """Ray casting: does the point fall inside a polygon of [lat, lon] points?"""
    result = False
    for (lat1, lon1), (lat2, lon2) in zip(polygon, polygon[1:] + polygon[:1]):
        if (lat1 > lat) != (lat2 > lat) and lon < lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1):
            result = not result
    return result


def seniunija_of(row, boundaries):
    """Name of the seniūnija containing the station's coordinates, or None."""
    try:
        lat, lon = float(row["latitude"]), float(row["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    return next((name for name, polygon in boundaries.items() if inside(lat, lon, polygon)), None)


def in_municipalities(row, municipalities):
    m = (row.get("municipality") or "").lower()
    return any(x.lower() in m for x in municipalities)


def is_fresh(row, now, max_age_hours):
    try:
        submitted = datetime.fromisoformat(row["submitted_at"].replace("Z", "+00:00"))
    except (KeyError, ValueError, AttributeError):
        return True
    if submitted.tzinfo is None:
        submitted = submitted.replace(tzinfo=TZ)
    return now - submitted <= timedelta(hours=max_age_hours)


def cheapest(rows, settings, fuel, now, viada_prices):
    discounts = settings.get("discounts_cents") or {}
    municipalities = settings.get("municipalities") or ["Vilniaus m"]
    max_age = settings.get("max_age_hours", 36)

    results = []
    for row in rows:
        if row.get("fuel_type") != fuel or not in_municipalities(row, municipalities):
            continue
        if not is_fresh(row, now, max_age):
            continue
        try:
            price = float(row["price"])
        except (KeyError, TypeError, ValueError):
            continue
        brand = brand_of(row, discounts)
        note = ""
        if brand and brand.lower() == "viada" and now.weekday() == 2:
            # Super trečiadieniai prices replace the card discount ("nuolaidos nesumuojamos").
            # If the offer page couldn't be read, show the regular price, still without the discount.
            final = viada_prices.get(fuel, price)
            if fuel in viada_prices:
                note = SUPER_WEDNESDAY
        else:
            cents = (discounts.get(brand) or 0) if brand else 0
            final = price - cents / 100
            if cents:
                note = f"−{cents:g} ct"
        results.append({"row": row, "brand": brand, "base": price, "final": round(final, 3), "note": note})

    results.sort(key=lambda r: r["final"])
    return results[: settings.get("top", 10)]


def maps_link(row):
    lat, lon = row.get("latitude"), row.get("longitude")
    if lat and lon:
        return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    q = requests.utils.quote(f"{row.get('company_name', '')}, {row.get('address', '')}")
    return f"https://www.google.com/maps/search/?api=1&query={q}"


def group_results(results, boundaries):
    """{final price: {seniūnija: [result]}}, cheapest price first, seniūnijos alphabetical."""
    groups = {}
    for r in results:
        seniunija = seniunija_of(r["row"], boundaries) or OTHER_SENIUNIJA
        groups.setdefault(r["final"], {}).setdefault(seniunija, []).append(r)
    return {price: dict(sorted(by_sen.items())) for price, by_sen in sorted(groups.items())}


def format_station(r, notes):
    row = r["row"]
    brand = r["brand"] or row.get("gas_station_name") or row.get("company_name") or "?"
    addr = html.escape(re.sub(r"^Vilnius,\s*|,\s*\d{5}$", "", (row.get("address") or "").strip()))
    line = f"<i>{html.escape(brand)}</i>"
    if r["note"]:
        # A discount shows the regular price it was taken from; the Viada offer price stands alone.
        base = "" if r["note"] == SUPER_WEDNESDAY else f", {r['base']:.3f}"
        line += f" ({html.escape(r['note'])}{base})"
    note = str((notes or {}).get(r["brand"]) or "").strip()
    if note:
        line += f" · {html.escape(note)}"
    return f'    • {line} — <a href="{maps_link(row)}">{addr or "žemėlapis"}</a>'


def load_history(path=HISTORY_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save_history(history, today, prices, path=HISTORY_FILE):
    """Record today's cheapest price per fuel (a later message the same day replaces it)."""
    oldest = (today - timedelta(days=HISTORY_DAYS)).isoformat()
    for fuel, price in prices.items():
        days = history.setdefault(fuel, {})
        days[today.isoformat()] = price
        history[fuel] = {day: p for day, p in sorted(days.items()) if day >= oldest}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=1)


def price_on(history, fuel, day):
    """Cheapest price recorded on `day`, or up to TREND_SLACK_DAYS earlier if that run is missing."""
    days = history.get(fuel) or {}
    for back in range(TREND_SLACK_DAYS + 1):
        price = days.get((day - timedelta(days=back)).isoformat())
        if price is not None:
            return price
    return None


def cents_change(current, previous):
    """"+3.5 ct" / "−1.2 ct" / "±0 ct", or "" if either price is unknown."""
    if current is None or previous is None:
        return ""
    cents = round((current - previous) * 100, 1)
    return f"{cents:+g} ct".replace("-", "−") if cents else "±0 ct"


def low_marker(history, fuel, today, current):
    """" · 🏆 žemiausia per 30d" if no recorded day in the period was cheaper, else "".
    Only claimed once the history reaches back over the whole period."""
    days = history.get(fuel) or {}
    for period, marker in sorted(LOW_MARKERS.items(), reverse=True):
        start = today - timedelta(days=period)
        if price_on(history, fuel, start) is None:
            continue  # not enough history to know
        window = [p for day, p in days.items() if start.isoformat() <= day < today.isoformat()]
        if window and current <= min(window):
            return f" · {marker}"
    return ""


def trends(history, fuel, today, current):
    """" · 1d +0.5 ct · 7d −2.1 ct · 30d +4 ct", leaving out periods with no recorded price yet."""
    parts = []
    for days in TREND_DAYS:
        change = cents_change(current, price_on(history, fuel, today - timedelta(days=days)))
        if change:
            parts.append(f"{days}d {change}")
    return "".join(f" · {p}" for p in parts)


def format_message(by_fuel, today, is_wednesday, viada_found, boundaries, notes=None, history=None):
    lines = [f"⛽ <b>Pigiausi degalai Vilniuje</b> — {today:%Y-%m-%d}"]
    if is_wednesday:
        lines.append("Viada Super trečiadieniai: " + ("įskaičiuota" if viada_found else "nerasta"))
    for fuel, results in by_fuel.items():
        change = ""
        if results:
            cheapest_now = results[0]["final"]
            change = trends(history or {}, fuel, today, cheapest_now) + low_marker(history or {}, fuel, today, cheapest_now)
        lines.append(f"\n<b>{FUEL_LABELS.get(fuel, fuel)}</b>{change}")
        if not results:
            lines.append("Nėra duomenų")
        groups = group_results(results, boundaries)
        lowest = next(iter(groups), None)
        for price, by_seniunija in groups.items():
            # Groups above the cheapest show how much more they cost, e.g. "(+0.5 ct) 💶 1.650 €".
            extra = f"({cents_change(price, lowest)}) " if price != lowest else ""
            lines.append(f"\n{extra}💶 <b>{price:.3f} €</b>")
            for seniunija, stations in by_seniunija.items():
                lines.append(f"  📍 <b>{html.escape(seniunija)}</b>")
                lines += [format_station(r, notes) for r in stations]
    return "\n".join(lines)


def telegram(method, **params):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    r = requests.post(
        f"https://api.telegram.org/bot{token}/{method}",
        json=params,
        timeout=params.get("timeout", 0) + 30,
    )
    r.raise_for_status()
    return r.json()["result"]


def send_telegram(text):
    params = {}
    # Optional: post into one forum topic of the group instead of its General topic.
    if os.environ.get("TELEGRAM_THREAD_ID"):
        params["message_thread_id"] = int(os.environ["TELEGRAM_THREAD_ID"])
    telegram(
        "sendMessage",
        chat_id=os.environ["TELEGRAM_CHAT_ID"],
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        **params,
    )


def is_command(message, command):
    """True for "/topliak" or "/topliak@SomeBot" sent in the configured chat."""
    if str(message.get("chat", {}).get("id")) != str(os.environ["TELEGRAM_CHAT_ID"]):
        return False
    words = (message.get("text") or "").split()
    return bool(words) and words[0].split("@")[0].lower() == command


def send_digest(settings, prices_file=None):
    """Build the message, send it and remember today's prices."""
    now, history = datetime.now(TZ), load_history()
    message, prices = build_message(settings, now, prices_file, history)
    send_telegram(message)
    save_history(history, now.date(), prices)


def next_daily(now, at):
    """The next moment after `now` when the clock shows `at`."""
    due = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    return due if due > now else due + timedelta(days=1)


def listen(settings, prices_file=None, daily=None):
    """Long-poll Telegram: send the digest whenever /topliak arrives, and every day at `daily` if given."""
    telegram("setMyCommands", commands=[{"command": "topliak", "description": "Pigiausi degalai dabar"}])
    print("Listening for /topliak (Ctrl+C to stop)...")
    due, attempts = None, 0
    if daily:
        due = next_daily(datetime.now(TZ), daily)
        print(f"Next daily message: {due:%Y-%m-%d %H:%M}")
    offset = None
    while True:
        if due and datetime.now(TZ) >= due:
            attempts += 1
            try:
                send_digest(settings, prices_file)
                done = True
            except requests.RequestException as e:
                done = attempts >= DAILY_ATTEMPTS
                print(f"warning: daily message failed, attempt {attempts}/{DAILY_ATTEMPTS} ({e})", file=sys.stderr)
            if done:
                due, attempts = next_daily(datetime.now(TZ), daily), 0
                print(f"Next daily message: {due:%Y-%m-%d %H:%M}")
            else:
                due = datetime.now(TZ) + timedelta(minutes=1)
        try:
            # Wait for messages, but no longer than until the daily one is due.
            wait = 50
            if due:
                wait = max(0, min(wait, int((due - datetime.now(TZ)).total_seconds()) + 1))
            updates = telegram("getUpdates", offset=offset, timeout=wait, allowed_updates=["message"])
            for update in updates:
                offset = update["update_id"] + 1
                if is_command(update.get("message") or {}, "/topliak"):
                    send_digest(settings, prices_file)
        except requests.RequestException as e:
            print(f"warning: request failed ({e}), retrying", file=sys.stderr)
            time.sleep(5)


def load_rows(prices_file):
    if prices_file:
        with open(prices_file, encoding="utf-8") as f:
            return price_rows(json.load(f))
    return fetch_ena_prices()


def build_message(settings, now, prices_file=None, history=None):
    """Return the message and {fuel: cheapest final price} to remember for next time."""
    rows = load_rows(prices_file)
    today = now.date()
    is_wednesday = today.weekday() == 2
    viada_prices = {}
    if is_wednesday:
        try:
            viada_prices = fetch_viada_wednesday(today)
        except requests.RequestException as e:
            print(f"warning: Viada page failed ({e})", file=sys.stderr)

    fuels = settings.get("fuels") or ["benzinas_95"]
    by_fuel = {fuel: cheapest(rows, settings, fuel, now, viada_prices) for fuel in fuels}
    message = format_message(
        by_fuel, today, is_wednesday, bool(viada_prices), load_boundaries(), settings.get("notes"), history
    )
    return message, {fuel: results[0]["final"] for fuel, results in by_fuel.items() if results}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--settings", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.yaml"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--brands", action="store_true")
    p.add_argument("--prices-file")
    p.add_argument("--listen", action="store_true")
    p.add_argument("--daily", metavar="HH:MM", type=lambda v: datetime.strptime(v, "%H:%M").time())
    args = p.parse_args()
    if args.daily and not args.listen:
        p.error("--daily needs --listen")

    settings = load_settings(args.settings)
    if args.listen:
        try:
            listen(settings, args.prices_file, args.daily)
        except KeyboardInterrupt:
            pass
        return

    now = datetime.now(TZ)

    if args.brands:
        municipalities = settings.get("municipalities") or ["Vilniaus m"]
        rows = load_rows(args.prices_file)
        names = sorted({r.get("company_name") or "?" for r in rows if in_municipalities(r, municipalities)})
        print("\n".join(names))
        return

    if args.dry_run:
        print(build_message(settings, now, args.prices_file, load_history())[0])
    else:
        send_digest(settings, args.prices_file)


if __name__ == "__main__":
    main()
