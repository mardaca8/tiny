"""Build streets.json: named roads and places inside the map area, from Geofabrik's Lithuania extract.

geo.py finds intersections and "Maxima on Kalvarijų g." in it locally, so it does not depend on the
public Overpass servers, which are often overloaded.

Usage:
  python build_streets.py OUT.json [--pbf lithuania.osm.pbf] [--bbox S,W,N,E]

streets.json:
  {"bbox": [s, w, n, e],
   "streets": {"Ukmergės g.": [[[lat, lon], ...], ...], "A1": [...]},   # each way's points, by name and by ref
   "places": [["Akropolis", lat, lon], ...]}                           # named shops, fuel stations, bridges...
"""

import argparse
import json
import os
import tempfile

import osmium
import requests

PBF_URL = "https://download.geofabrik.de/europe/lithuania-latest.osm.pbf"
DEFAULT_BBOX = (54.55, 24.95, 54.85, 25.50)
ROAD_TYPES = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
    "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link", "service",
}
PLACE_KEYS = ("shop", "amenity", "leisure", "tourism", "place", "bridge:name", "man_made", "railway", "public_transport")


def download(url, path):
    with requests.get(url, stream=True, timeout=60, headers={"User-Agent": "reidai-map/1.0"}) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


class Collector(osmium.SimpleHandler):
    def __init__(self, bbox):
        super().__init__()
        self.s, self.w, self.n, self.e = bbox
        self.streets, self.places = {}, []

    def inside(self, lat, lon):
        return self.s <= lat <= self.n and self.w <= lon <= self.e

    def way(self, w):
        tags = w.tags
        name = tags.get("name") or tags.get("bridge:name")
        if tags.get("highway") in ROAD_TYPES:
            try:
                points = [(round(n.lat, 6), round(n.lon, 6)) for n in w.nodes]
            except osmium.InvalidLocationError:
                return
            points = [p for p in points if self.inside(*p)]
            if not points:
                return
            for key in {tags.get("name"), tags.get("ref"), tags.get("bridge:name")} - {None}:
                for k in key.split(";"):
                    self.streets.setdefault(k.strip(), []).append(points)
        elif name and any(k in tags for k in PLACE_KEYS + ("building",)):
            self._place(name, w)

    def node(self, n):
        if "name" in n.tags and any(k in n.tags for k in PLACE_KEYS):
            self._place(n.tags["name"], n)

    def _place(self, name, obj):
        try:
            if hasattr(obj, "nodes"):
                pts = [(n.lat, n.lon) for n in obj.nodes]
                lat, lon = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
            else:
                lat, lon = obj.location.lat, obj.location.lon
        except (osmium.InvalidLocationError, ZeroDivisionError):
            return
        if self.inside(lat, lon):
            self.places.append([name, round(lat, 6), round(lon, 6)])


def build(out, pbf=None, bbox=DEFAULT_BBOX):
    tmp = None
    if not pbf:
        tmp = tempfile.NamedTemporaryFile(suffix=".osm.pbf", delete=False)
        tmp.close()
        print(f"Downloading {PBF_URL}...", flush=True)
        download(PBF_URL, tmp.name)
        pbf = tmp.name
    try:
        c = Collector(bbox)
        c.apply_file(pbf, locations=True, idx="flex_mem")
    finally:
        if tmp:
            os.unlink(tmp.name)
    with open(out + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"bbox": list(bbox), "streets": c.streets, "places": c.places}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(out + ".tmp", out)
    print(f"{out}: {len(c.streets)} streets, {len(c.places)} places", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--pbf")
    p.add_argument("--bbox", type=lambda v: tuple(float(x) for x in v.split(",")), default=DEFAULT_BBOX)
    a = p.parse_args()
    build(a.out, a.pbf, a.bbox)


if __name__ == "__main__":
    main()
