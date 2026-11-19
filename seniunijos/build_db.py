"""Build seniunijos.db: Vilnius seniūnijos and the streets in each, from vilnius21.lt.

Usage:
  python build_db.py            # writes seniunijos.db next to this script

Tables:
  seniunijos(id, name, genitive, municipality, url)   e.g. 7, "Naujininkai", "Naujininkų", "Vilniaus m. sav."
  streets(id, name, settlement, url)                  id is vilnius21.lt's street id for city streets
  seniunija_streets(seniunija_id, street_id, houses, total_houses)
      houses        houses of the street in this seniūnija (NULL if the site shows none)
      total_houses  houses in the whole street; differs only when the street spans several seniūnijos
  view street_list(seniunija, settlement, street)

Seniūnijos of Vilniaus r. sav. (e.g. Avižieniai) are added by add_district.py.
"""

import html
import os
import re
import sqlite3
import time
import urllib.request

SITE = "http://vilnius21.lt/"
HEADERS = {"User-Agent": "Mozilla/5.0 (seniunijos street list)"}
CITY = "Vilniaus m. sav."
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seniunijos.db")


def get(path):
    req = urllib.request.Request(SITE + path.lstrip("/"), headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def seniunija_links(page):
    """[(id, page path, genitive name)] from the "Seniūnijos" menu."""
    return [
        (int(sid), path, html.unescape(name).strip())
        for path, sid, name in re.findall(r"href='/?([a-z]+-s(\d+)\.html)'>([^<]+)</a>", page)
    ]


def parse_seniunija(page):
    """Return (nominative name, [(street id, name, path, houses, total_houses)])."""
    name = re.search(r"<div class='box-contents'>([^<]+?) \(Vilnius\)</div>", page).group(1)
    streets = []
    for path, gid, street, counts in re.findall(
        r"<li><a href='([^']+-g(\d+)\.html)'>([^<]+)</a>\s*(?:\(([^)]*)\))?</li>", page
    ):
        houses = total = None
        if counts:
            m = re.fullmatch(r"(\d+)(?: iš (\d+)\*)?", counts.strip())
            if m:
                houses = int(m.group(1))
                total = int(m.group(2)) if m.group(2) else houses
        streets.append((int(gid), html.unescape(street).strip(), path, houses, total))
    return html.unescape(name).strip(), streets


def main():
    links = sorted(set(seniunija_links(get("raides.php?q=A"))))
    if not links:
        raise SystemExit("no seniūnijos found on vilnius21.lt")

    if os.path.exists(DB):
        os.remove(DB)
    db = sqlite3.connect(DB)
    db.executescript("""
        CREATE TABLE seniunijos (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, genitive TEXT, municipality TEXT NOT NULL, url TEXT,
            UNIQUE (name, municipality)
        );
        CREATE TABLE streets (id INTEGER PRIMARY KEY, name TEXT NOT NULL, settlement TEXT NOT NULL, url TEXT UNIQUE);
        CREATE TABLE seniunija_streets (
            seniunija_id INTEGER NOT NULL REFERENCES seniunijos(id),
            street_id INTEGER NOT NULL REFERENCES streets(id),
            houses INTEGER,
            total_houses INTEGER,
            PRIMARY KEY (seniunija_id, street_id)
        );
        CREATE INDEX streets_name ON streets(name);
        CREATE VIEW street_list AS
            SELECT s.name AS seniunija, st.settlement, st.name AS street
            FROM seniunija_streets ss
            JOIN seniunijos s ON s.id = ss.seniunija_id
            JOIN streets st ON st.id = ss.street_id
            ORDER BY s.name, st.settlement, st.name;
    """)

    for sid, path, genitive in links:
        name, streets = parse_seniunija(get(path))
        db.execute("INSERT INTO seniunijos VALUES (?, ?, ?, ?, ?)", (sid, name, genitive, CITY, SITE + path))
        for gid, street, spath, houses, total in streets:
            db.execute("INSERT OR IGNORE INTO streets VALUES (?, ?, ?, ?)", (gid, street, "Vilnius", SITE + spath))
            db.execute("INSERT INTO seniunija_streets VALUES (?, ?, ?, ?)", (sid, gid, houses, total))
        print(f"{name}: {len(streets)} streets")
        time.sleep(1)  # be gentle with the site

    db.commit()
    db.close()
    print(f"wrote {DB}")


if __name__ == "__main__":
    main()
