"""Turn a place from a post into coordinates.

Intersections and "landmark on a street" are found in streets.json, a local copy of the area's
OpenStreetMap roads and places (see build_streets.py). Places that are not there go to Nominatim,
with the results cached in the database, so each one is looked up once."""

import json
import math
import os
import re
import threading
import unicodedata
import time

import requests

import store

NOMINATIM = "https://nominatim.openstreetmap.org/search"
# Nominatim asks for an identifying User-Agent and at most one request a second.
UA = {"User-Agent": "reidai-map/1.0 (personal Telegram bot)"}
STREETS_FILE = os.environ.get("REIDAI_STREETS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "streets.json")
CROSS_M = 60     # the two streets come this close: a crossing, or an interchange where one passes over the other
LANDMARK_M = 250  # a landmark this close to the named street counts as being on it
# The group also reports villages and roads around the city (Rakonys, Rudamina, Turgeliai...):
# what is not found in the city's box is looked for in this wider one (s, w, n, e).
REGION = (54.25, 24.55, 55.15, 25.85)

# Street type words in Lithuanian names ("Ukmergės g.", "Gedimino pr.") and their long forms.
STREET_TYPES = {
    "g": "g.", "g.": "g.", "gatvė": "g.", "gatve": "g.", "gatvės": "g.",
    "pr": "pr.", "pr.": "pr.", "prospektas": "pr.", "prosp.": "pr.",
    "al": "al.", "al.": "al.", "alėja": "al.",
    "pl": "pl.", "pl.": "pl.", "plentas": "pl.",
    "kel": "kel.", "kel.": "kel.", "kelias": "kel.",
    "skg": "skg.", "skg.": "skg.", "skersgatvis": "skg.",
    "tak": "tak.", "tak.": "tak.", "takas": "tak.",
}

_lock, _last = threading.Lock(), [0.0]
_index = {}


def distance_m(lat1, lon1, lat2, lon2):
    k = math.pi / 180
    x = (lon2 - lon1) * k * math.cos((lat1 + lat2) / 2 * k)
    y = (lat2 - lat1) * k
    return 6371000 * math.hypot(x, y)


def normalize(name):
    """"ukmergės gatvė" -> ("ukmergės", "g."); "A1" -> ("a1", "")."""
    words = re.sub(r"\s+", " ", name).strip().lower().split(" ")
    kind = ""
    if len(words) > 1 and words[-1] in STREET_TYPES:
        kind = STREET_TYPES[words.pop()]
    return " ".join(words), kind


def load_index():
    """Streets by (stem, type) and by stem alone, and named places; read from STREETS_FILE once."""
    if not _index:
        with open(STREETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        streets, by_stem = {}, {}
        for name, ways in data["streets"].items():
            key = normalize(name)
            streets.setdefault(key, []).extend(ways)
            by_stem.setdefault(key[0], []).extend(ways)
        places = [(name, name.lower(), lat, lon) for name, lat, lon in data["places"]]
        _index.update(streets=streets, by_stem=by_stem, places=places, bbox=tuple(data["bbox"]),
                      names=sorted(data["streets"]))
    return _index


def bbox():
    return load_index()["bbox"]


def street_ways(name):
    """The ways of a street: exact name with its type first ("Laisvės pr."), else any type ("Laisvės ...")."""
    idx = load_index()
    key = normalize(name)
    ways = idx["streets"].get(key) or idx["by_stem"].get(key[0])
    if ways or not key[0]:
        return ways or []
    # "Narbuto g." for "T. Narbuto g.": the name without its initials, if only one street has it.
    hits = {stem for stem in idx["by_stem"] if stem.endswith(" " + key[0]) and re.fullmatch(r"(\w\. )+", stem[: -len(key[0])])}
    return idx["by_stem"][hits.pop()] if len(hits) == 1 else []


def fold(text):
    """Lower case without Lithuanian letters: "Narbutė" -> "narbute"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


# After these words a noun is a landmark, not a street: "prie tilto" is "by the bridge".
PREPOSITIONS = {"prie", "uz", "ties", "link", "nuo", "iki", "pries", "po", "pro", "is", "i", "ant", "per"}
# Type words in some case form: "prospekte" says the street is a "pr.".
TYPE_WORDS = {"gatv": "g.", "prospekt": "pr.", "plent": "pl.", "alej": "al.", "kel": "kel."}


def guess_street(text):
    """The street a post names in some case form ("Narbute" -> "T. Narbuto g.", "Savanoriuose" ->
    "Savanorių pr.", "Geležinio Vilko" -> "Geležinio Vilko g."), or "" if nothing matches one street.
    For posts where the model saw a report but did not name the place."""
    idx = load_index()
    words = re.findall(r"[^\W\d_]+", fold(text))
    streets = {}  # folded stem -> names
    for name in idx["names"]:
        stem = normalize(name)[0]
        if stem:
            streets.setdefault(fold(stem), set()).add(name)

    def pick(names, after):
        """Of one street's names, the one whose type the next word gives, else a "g.", else any."""
        want = next((t for w, t in TYPE_WORDS.items() if after.startswith(w)), None)
        return min(names, key=lambda n: (normalize(n)[1] != want, normalize(n)[1] != "g.", n))

    # Names of two or more words, written out ("geležinio vilko").
    joined = " ".join(words)
    for stem in sorted((s for s in streets if " " in s and "." not in s), key=len, reverse=True):
        m = re.search(r"\b" + re.escape(stem[:-1]), joined)
        if m:
            rest = joined[m.end():].split(" ")
            return pick(streets[stem], rest[1] if len(rest) > 1 else "")
    # One word in some case form: compare its start with the last word of each street.
    by_last = {}
    for stem, names in streets.items():
        by_last.setdefault(stem.split(" ")[-1], set()).add(stem)
    for i, word in enumerate(words):
        if len(word) < 5 or (i and words[i - 1] in PREPOSITIONS):
            continue
        after = words[i + 1] if i + 1 < len(words) else ""
        for cut in range(0, 4):  # Lithuanian case endings are up to 3 letters
            part = word[: len(word) - cut]
            if len(part) < 5:
                break
            stems = {st for last, sts in by_last.items() if last.startswith(part) and len(last) - len(part) <= 3 for st in sts}
            if not stems:
                continue
            plain = {st for st in stems if " " not in st}  # "ukmerges" over "senoji ukmerges"
            initials = {st for st in stems if re.fullmatch(r"(\w\. )+\w+", st)}  # "t. narbuto"
            for group in (stems, plain, initials):
                if len(group) == 1:
                    return pick(streets[group.pop()], after)
            break
    return ""

def _seg_point(p, a, b):
    """The point of segment a-b nearest to p, in a local flat projection (fine over a few km)."""
    kx = math.cos(math.radians(p[0]))
    ax, ay, bx, by = (a[1] - p[1]) * kx, a[0] - p[0], (b[1] - p[1]) * kx, b[0] - p[0]
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


def _box(points, pad_m):
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    dlat = pad_m / 111000
    dlon = dlat / math.cos(math.radians(lats[0]))
    return min(lats) - dlat, min(lons) - dlon, max(lats) + dlat, max(lons) + dlon


def _overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def nearest_on_ways(point, ways, max_m):
    """(distance, nearest point) on any of the ways within max_m of point, or None."""
    best, around = None, _box([point], max_m)
    for way in ways:
        if not _overlap(around, _box(way, 0)):
            continue
        segments = zip(way, way[1:]) if len(way) > 1 else [(way[0], way[0])]
        for a, b in segments:
            q = _seg_point(point, a, b)
            d = distance_m(point[0], point[1], q[0], q[1])
            if d <= max_m and (best is None or d < best[0]):
                best = (d, q)
    return best


def intersection(street, cross):
    """Point where the two streets meet (or pass within CROSS_M of each other), or None."""
    b_ways = street_ways(cross)
    best = None
    for a in street_ways(street):
        box = _box(a, CROSS_M)
        near = [b for b in b_ways if _overlap(box, _box(b, 0))]
        for p in a if near else []:
            hit = nearest_on_ways(p, near, CROSS_M)
            if hit and (best is None or hit[0] < best[0]):
                # The middle of the gap between the two roads.
                best = (hit[0], ((p[0] + hit[1][0]) / 2, (p[1] + hit[1][1]) / 2))
    return best[1] if best else None


def landmark_on_street(landmark, street):
    """A place named like the landmark within LANDMARK_M of the street, or None."""
    ways, needle = street_ways(street), landmark.lower()
    best = None
    for _, lname, lat, lon in load_index()["places"]:
        if needle in lname:
            hit = nearest_on_ways((lat, lon), ways, LANDMARK_M)
            if hit and (best is None or hit[0] < best[0]):
                best = (hit[0], (lat, lon))
    return best[1] if best else None


def street_middle(street):
    """The point of the street nearest to the middle of all its points: "somewhere on it"."""
    points = [p for way in street_ways(street) for p in way]
    if not points:
        return None
    lat, lon = sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)
    return tuple(min(points, key=lambda p: distance_m(lat, lon, p[0], p[1])))


def street_line(street, near, radius_m):
    """The parts of the street within radius_m of `near` (lat, lon), as polylines [[(lat, lon), ...]].
    Empty if the street is not in the index."""
    lines = []
    for way in street_ways(street):
        run = []
        for p in way:
            if distance_m(near[0], near[1], p[0], p[1]) <= radius_m:
                run.append((round(p[0], 5), round(p[1], 5)))
            else:
                if len(run) > 1:
                    lines.append(run)
                run = []
        if len(run) > 1:
            lines.append(run)
    return lines


def unique_place(landmark):
    """The landmark's location if every place of exactly that name is within 400 m of the first, else None."""
    needle = landmark.lower()
    hits = [(lat, lon) for _, lname, lat, lon in load_index()["places"] if lname == needle]
    if hits and all(distance_m(*hits[0], *h) <= 400 for h in hits):
        return hits[0]
    return None


def nominatim(query, box=None):
    s, w, n, e = box or bbox()
    with _lock:
        wait = _last[0] + 1.1 - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    r = requests.get(
        NOMINATIM,
        params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "lt",
                "viewbox": f"{w},{n},{e},{s}", "bounded": 1, "accept-language": "lt"},
        headers=UA,
        timeout=30,
    )
    r.raise_for_status()
    hits = r.json()
    return (float(hits[0]["lat"]), float(hits[0]["lon"])) if hits else None


def _nominatim_cached(query, wide=False):
    key = ("w|" if wide else "n|") + query.lower()
    hit = store.cache_get(key)
    if hit:
        return hit[:2] if hit[0] is not None else None
    try:
        point = nominatim(query, REGION if wide else None)
    except (requests.RequestException, ValueError) as e:
        print(f"warning: Nominatim {query!r} failed ({e})", flush=True)
        return None  # not cached, so it is tried again next time
    store.cache_put(key, *(point or (None, None)), 0)
    return point


def place_name(rep):
    name = rep["street"]
    if rep["cross_street"]:
        name += f" / {rep['cross_street']}"
    parts = [name, rep["landmark"]]
    if rep["city"] and rep["city"].lower() not in ("vilnius", "vilniaus"):
        parts.append(rep["city"])
    text = ", ".join(p for p in parts if p)
    return text + (f" ({rep['direction']})" if rep["direction"] else "")


def geocode(rep):
    """(lat, lon, exact) for an extracted report, or None. exact = 0 means "somewhere on that street"."""
    street, cross, landmark = rep["street"], rep["cross_street"], rep["landmark"]
    city = rep["city"] or "Vilnius"
    in_city = city.lower() in ("vilnius", "vilniaus")
    if in_city and street and cross:
        point = intersection(street, cross)
        if point:
            return (*point, 1)
    if in_city and street and landmark:
        point = landmark_on_street(landmark, street)
        if point:
            return (*point, 1)
    if landmark and not street:
        point = (unique_place(landmark) if in_city else None) or _nominatim_cached(f"{landmark}, {city}")
        if point:
            return (*point, 1)
    if street:
        point = (street_middle(street) if in_city else None) or _nominatim_cached(f"{street}, {city}")
        if point:
            return (*point, 0)
    # Not in the city: a village or a road nearby ("Rakonys" read as "Rakonys g.").
    for name in (landmark, normalize(street)[0] if street else "", city if not in_city else ""):
        point = _nominatim_cached(name, wide=True) if name else None
        if point:
            return (*point, 0)
    # Two landmarks in one ("Pilaitės Outlet ir Pupa", "Pavilnys, Baltic Petroleum"): the place is near
    # either. One of a unique name goes first: a chain's name alone finds just any of its shops.
    parts = [p.strip() for p in re.split(r"[,;/]|\s(?:ir|bei)\s", landmark) if p.strip()]
    if len(parts) > 1:
        for part in sorted(parts, key=lambda p: not (in_city and unique_place(p))):
            point = geocode({**rep, "street": "", "cross_street": "", "landmark": part})
            if point:
                return (*point[:2], 0)
    return None
