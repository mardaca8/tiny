"""Draw the reports on an OpenStreetMap picture: numbered circles, colour by kind, faded with age;
reports with a line (an unmarked car seen on a street) also get that street drawn."""

import io
import math
import os
import time

import requests
from PIL import Image, ImageDraw, ImageFont

TILE_URL = os.environ.get("TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
TILE_DIR = os.environ.get("REIDAI_TILES") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "tiles")
TILE_MAX_AGE = 14 * 86400  # OSM's tile policy asks clients to cache tiles
UA = {"User-Agent": "reidai-map/1.0 (personal Telegram bot)"}
SIZE = 1280
TILE = 256
COLORS = {"trikojis": (230, 120, 0), "reidas": (25, 80, 220), "nezymetas": (150, 40, 200)}
GREY = (120, 120, 120)
FONT_FILES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]


def font(size):
    for path in FONT_FILES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def world_px(lat, lon, zoom):
    """Web Mercator pixel position at `zoom`."""
    n = TILE * 2**zoom
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def fit_zoom(points, size, pad, max_zoom=15, min_zoom=10):
    for z in range(max_zoom, min_zoom - 1, -1):
        xs, ys = zip(*(world_px(lat, lon, z) for lat, lon in points))
        if max(xs) - min(xs) <= size - 2 * pad and max(ys) - min(ys) <= size - 2 * pad:
            return z
    return min_zoom


def tile(z, x, y):
    path = os.path.join(TILE_DIR, str(z), str(x), f"{y}.png")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < TILE_MAX_AGE:
        return Image.open(path).convert("RGB")
    try:
        r = requests.get(TILE_URL.format(z=z, x=x, y=y), headers=UA, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        if os.path.exists(path):  # an old tile beats a hole in the map
            return Image.open(path).convert("RGB")
        print(f"warning: tile {z}/{x}/{y} failed ({e})", flush=True)
        return Image.new("RGB", (TILE, TILE), (230, 230, 230))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(r.content)
    return Image.open(io.BytesIO(r.content)).convert("RGB")


def render(markers, center=None, size=SIZE):
    """markers: [{lat, lon, kind, label, age_h, exact, line}]; line: polylines [[(lat, lon), ...]] or None.
    Returns PNG bytes. With no markers, shows `center` (lat, lon) at city zoom."""
    points = [(m["lat"], m["lon"]) for m in markers] or [center]
    points += [tuple(p) for m in markers for run in (m.get("line") or []) for p in run]
    zoom = fit_zoom(points, size, pad=90) if len(points) > 1 else 14 if markers else 12
    xs, ys = zip(*(world_px(lat, lon, zoom) for lat, lon in points))
    left = (max(xs) + min(xs)) / 2 - size / 2
    top = (max(ys) + min(ys)) / 2 - size / 2

    img = Image.new("RGB", (size, size))
    for tx in range(int(left // TILE), int((left + size) // TILE) + 1):
        for ty in range(int(top // TILE), int((top + size) // TILE) + 1):
            if 0 <= ty < 2**zoom:
                img.paste(tile(zoom, tx % 2**zoom, ty), (int(tx * TILE - left), int(ty * TILE - top)))

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    label_font = font(22)
    order = sorted(markers, key=lambda m: -m["age_h"])  # oldest first, so the newest are drawn on top

    def px(lat, lon):
        x, y = world_px(lat, lon, zoom)
        return x - left, y - top

    def alpha_of(m):
        return int(255 - min(m["age_h"], 12) / 12 * 140)  # fades to ~45% over 12 hours

    # Lines under all the circles, so no number is hidden by a street.
    # White edges first, then the colour, so the pieces of one street join without gaps.
    for width, white in ((14, True), (8, False)):
        for m in order:
            color = (255, 255, 255) if white else COLORS.get(m["kind"], GREY)
            for run in m.get("line") or []:
                draw.line([px(lat, lon) for lat, lon in run], fill=(*color, alpha_of(m)), width=width, joint="curve")
    for m in order:
        x, y = px(m["lat"], m["lon"])
        alpha = alpha_of(m)
        color = (*COLORS.get(m["kind"], GREY), alpha)
        if not m.get("exact") and not m.get("line"):
            # Only the street is known: a wide pale ring says "somewhere around here".
            draw.ellipse((x - 60, y - 60, x + 60, y + 60), fill=(*color[:3], 40), outline=(*color[:3], 120), width=3)
        r = 20
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color, outline=(255, 255, 255, alpha), width=3)
        draw.text((x, y), str(m["label"]), font=label_font, fill=(255, 255, 255, alpha), anchor="mm")

    # OSM attribution, as its licence requires.
    note = "© OpenStreetMap contributors"
    small = font(16)
    w = draw.textlength(note, font=small)
    draw.rectangle((size - w - 12, size - 26, size, size), fill=(255, 255, 255, 200))
    draw.text((size - w - 6, size - 23), note, font=small, fill=(60, 60, 60, 255))

    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
