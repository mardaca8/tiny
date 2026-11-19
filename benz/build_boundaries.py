"""Download Vilnius seniūnija boundaries from vilnius21.lt into seniunijos.json.

benz.py places each station in a seniūnija by checking which boundary contains its
coordinates. Boundaries rarely change; rerun this only if vilnius21.lt updates them.

Usage:
  python build_boundaries.py
"""

import html
import json
import os
import re
import time

import requests

SITE = "http://vilnius21.lt/"
HEADERS = {"User-Agent": "Mozilla/5.0 (benz fuel digest)"}
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seniunijos.json")


def get(path):
    r = requests.get(SITE + path, headers=HEADERS, timeout=60)
    r.raise_for_status()
    time.sleep(1)  # be gentle with the site
    return r.text


def main():
    menu = get("raides.php?q=A")
    pages = sorted(set(re.findall(r"href='/?([a-z]+-s\d+\.html)'", menu)))
    boundaries = {}
    for page_path in pages:
        page = get(page_path)
        name = html.unescape(re.search(r"<div class='box-contents'>([^<]+?) \(Vilnius\)</div>", page).group(1))
        map_path = html.unescape(re.search(r"href='(map\.php\?id=\d+&amp;c=[0-9a-f]+&amp;w=4)'", page).group(1))
        points = re.search(r"var latlngs = (\[\[.*?\]\]);", get(map_path), re.S).group(1)
        boundaries[name.strip()] = json.loads(points)
        print(f"{name}: {len(boundaries[name.strip()])} points")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(boundaries, f, ensure_ascii=False)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
