"""Add a Vilniaus r. sav. seniūnija and its streets to seniunijos.db, from adresai.vilnius21.lt.

The district is listed by settlement, not by seniūnija, so this reads every settlement's page
to learn its seniūnija, then walks the address pages of the matching settlements for street names.
Pages are cached in .cache/, so later runs (other seniūnijos) are fast.

Usage:
  python add_district.py Avižieniai      # nominative or genitive, diacritics optional
"""

import html
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.request

from build_db import DB, HEADERS

SITE = "http://adresai.vilnius21.lt/"
DISTRICT_PAGE = "vilniausrsav-s18"
MUNICIPALITY = "Vilniaus r. sav."
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")


def get(path):
    cached = os.path.join(CACHE, path)
    if os.path.exists(cached):
        with open(cached, encoding="utf-8") as f:
            return f.read()
    req = urllib.request.Request(SITE + path, headers=HEADERS)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                page = r.read().decode("utf-8")
            break
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or attempt == 4:
                raise
            # The site is asking us to slow down: wait as long as it says, or a minute.
            wait = int(e.headers.get("Retry-After") or 60)
            print(f"  site busy (HTTP {e.code}), waiting {wait}s", file=sys.stderr)
            time.sleep(wait)
    os.makedirs(CACHE, exist_ok=True)
    with open(cached, "w", encoding="utf-8") as f:
        f.write(page)
    time.sleep(2)  # be gentle with the site
    return page


def plain(text):
    """Lowercase without diacritics, so "Avizieniai" matches "Avižieniai"."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().strip()


def page_count(page):
    m = re.search(r"puslapis iš <b>(\d+)</b>", page)
    return int(m.group(1)) if m else 1


def pages(path):
    """Yield every page of a paginated listing (foo-g1.html, foo-g1-p2.html, ...)."""
    first = get(path + ".html")
    yield first
    for n in range(2, page_count(first) + 1):
        yield get(f"{path}-p{n}.html")


def settlements():
    """[(path without .html, label)] for every settlement in the district."""
    found = []
    for page in pages(DISTRICT_PAGE):
        found += re.findall(r"<li><a href='([a-z0-9]+-g\d+)\.html'>([^<]+)</a></li>", page)
    return [(path, html.unescape(label)) for path, label in dict(found).items()]


def settlement_info(path):
    page = get(path + ".html")
    nominative = re.search(r"<h1>([^<]+)</h1>", page)
    seniunija = re.search(r"Seniūnija: <b>([^<]+)</b>", page)
    return (
        html.unescape(nominative.group(1)).strip() if nominative else None,
        html.unescape(seniunija.group(1)).strip() if seniunija else None,
    )


def streets_of(path):
    """{street url: (name, number of addresses)} across all address pages of a settlement."""
    streets = {}
    for page in pages(path):
        for url, name in re.findall(r"<td><a href='(gatve-[^']+\.html)'>([^<]+)</a></td>", page):
            name, count = streets.get(url, (html.unescape(name).strip(), 0))
            streets[url] = (name, count + 1)
    return streets


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    wanted = plain(sys.argv[1])

    all_settlements = settlements()
    print(f"{len(all_settlements)} settlements in {MUNICIPALITY}, reading their seniūnija...")
    info = {}
    for i, (path, label) in enumerate(all_settlements, 1):
        info[path] = (label, *settlement_info(path))
        if i % 100 == 0:
            print(f"  {i}/{len(all_settlements)}")

    # The seniūnija is named after its centre: genitive "Avižienių" <- settlement "Avižienių k." / "Avižieniai".
    genitive = next(
        (sen for label, nom, sen in info.values() if sen and wanted in (plain(sen), plain(nom or ""))),
        None,
    )
    if not genitive:
        known = sorted({sen for _, _, sen in info.values() if sen})
        raise SystemExit(f"no seniūnija {sys.argv[1]!r}; known: {', '.join(known)}")
    members = [(path, label, nom) for path, (label, nom, sen) in info.items() if sen == genitive]
    centre = next((nom for _, label, nom in members if label.startswith(genitive + " ") and nom), genitive)
    print(f"{centre} seniūnija ({genitive}): {len(members)} settlements")

    db = sqlite3.connect(DB)
    old = db.execute(
        "SELECT id FROM seniunijos WHERE genitive = ? AND municipality = ?", (genitive, MUNICIPALITY)
    ).fetchone()
    if old:
        db.execute("DELETE FROM seniunija_streets WHERE seniunija_id = ?", old)
        db.execute("DELETE FROM seniunijos WHERE id = ?", old)
    sid = db.execute(
        "INSERT INTO seniunijos (name, genitive, municipality, url) VALUES (?, ?, ?, ?)",
        (centre, genitive, MUNICIPALITY, SITE + DISTRICT_PAGE + ".html"),
    ).lastrowid

    total = 0
    for path, label, nom in sorted(members, key=lambda m: m[1]):
        streets = streets_of(path)
        for url, (name, count) in streets.items():
            db.execute(
                "INSERT INTO streets (name, settlement, url) VALUES (?, ?, ?) ON CONFLICT(url) DO NOTHING",
                (name, nom or label, SITE + url),
            )
            street_id = db.execute("SELECT id FROM streets WHERE url = ?", (SITE + url,)).fetchone()[0]
            db.execute(
                "INSERT OR REPLACE INTO seniunija_streets VALUES (?, ?, ?, ?)", (sid, street_id, count, count)
            )
        total += len(streets)
        print(f"  {label}: {len(streets)} streets")

    db.commit()
    db.close()
    print(f"added {centre}: {total} streets in {len(members)} settlements to {DB}")


if __name__ == "__main__":
    main()
