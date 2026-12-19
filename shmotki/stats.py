"""What each shop's searches found, kept between runs in /data/stats.json, to search the shops that
often ask "are you human" less: they get only the kinds of search strings that have found something
there before (query.KINDS), and fewer of them.

{"shops": {"trodo": {"kinds": {"nohyphen": [tries, hits], ...}, "challenges": [unix time, ...]}}}
A hit is a search string that found at least one item the model kept as an answer.
"""

import json
import os
import time

import query
import shops

STATS_FILE = os.environ.get("SHMOTKI_STATS") or os.path.join(shops.DEBUG_DIR, "stats.json")
CHALLENGE_MEMORY_S = 14 * 86400


def load():
    try:
        with open(STATS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"shops": {}}


def save(data):
    tmp = STATS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATS_FILE)


def shop_stats(data, shop):
    return data["shops"].setdefault(shop, {"kinds": {}, "challenges": []})


def careful(shop, settings, data=None):
    """A shop to search with few requests: named in settings, or one that asked for a check lately."""
    if shop in (settings.get("careful_shops") or []):
        return True
    data = data or load()
    recent = [t for t in shop_stats(data, shop)["challenges"] if t > time.time() - CHALLENGE_MEMORY_S]
    return bool(recent)


def score(kinds, kind):
    tries, hits = kinds.get(kind, [0, 0])
    return (hits + 1) / (tries + 2)  # 0.5 for a kind never tried; rises with hits, falls with misses


def plan(shop_list, all_variants, settings):
    """{shop: [(kind, search string)]}: every variant for most shops; for careful ones only the
    `careful_variants` kinds that have found the most there (in KINDS order when untried)."""
    data = load()
    n_all = settings.get("query_variants", 5)
    n_careful = settings.get("careful_variants", 2)
    out = {}
    for shop in shop_list:
        if careful(shop, settings, data):
            kinds = shop_stats(data, shop)["kinds"]
            ranked = sorted(all_variants, key=lambda kv: (-score(kinds, kv[0]),
                                                          query.KINDS.index(kv[0]) if kv[0] in query.KINDS else 99))
            out[shop] = ranked[:n_careful]
        else:
            out[shop] = all_variants[:n_all]
    return out


def record(results):
    """After an answer: count, per shop and kind, the searches made and those that found a kept item."""
    data = load()
    for r in results:
        st = shop_stats(data, r["shop"])
        if r.get("error") == "challenge":
            st["challenges"] = (st["challenges"] + [time.time()])[-20:]
        found = {it.get("kind") for it in r["items"]}
        for kind in r.get("tried") or []:
            tries, hits = st["kinds"].get(kind, [0, 0])
            st["kinds"][kind] = [tries + 1, hits + (kind in found)]
    try:
        save(data)
    except OSError as e:
        print(f"warning: could not save {STATS_FILE} ({e})", flush=True)
