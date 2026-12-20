"""The conclusion under an answer: the lowest price, the best price per litre / kilogram / piece, and
for each pack size sold by several shops, where it is cheapest. Worked out here from the titles and
prices, not by the model (a small model gets sums wrong)."""

import html
import re

# "1L", "4 l", "500ml", "5L+1L", "4x1L", "2 x 500 ml", "1,5 kg", "250g", "4 vnt", "2vnt."
NUM = r"(\d+(?:[.,]\d+)?)"
# Grams only written lowercase ("250g", "500 gr"): "5G" is a network and "128 Gt"/"GB" is memory.
UNITS = r"(?:(?i:ml|l|ltr|litr\w*|kg)|g|gr)"
UNIT_RE = re.compile(NUM + r"\s*(" + UNITS + r")\b")
MULTI_RE = re.compile(r"(\d+)\s*[xX×]\s*" + NUM + r"\s*(" + UNITS + r")\b")
PIECES_RE = re.compile(r"(\d+)\s*(vnt|pcs|pc|шт|komplekt\w*)\b", re.I)
UNIT_NAME = {"l": "л", "kg": "кг", "vnt": "шт"}
PER_NAME = {"l": "литр", "kg": "килограмм", "vnt": "штуку"}


def number(s):
    return float(s.replace(",", "."))


def amount(title):
    """(how much, unit) the item holds: (6.0, "l") for "5L+1L", (2.0, "l") for "4x500ml",
    (16.0, "l") for "4L x 4vnt", (4.0, "vnt") for "4 vnt"; None when the title does not say."""
    t = title or ""
    a = size(t)
    pieces = PIECES_RE.search(t)
    if a and a[1] != "vnt" and pieces and int(pieces.group(1)) > 1:
        return a[0] * int(pieces.group(1)), a[1]  # several packs of that size
    return a


def size(t):
    m = MULTI_RE.search(t)
    if m:
        n, unit = int(m.group(1)), m.group(3).lower()
        size = number(m.group(2))
        return normalize(n * size, unit)
    parts = UNIT_RE.findall(t)
    if parts:
        # "5L+1L" holds both; otherwise the first size named is the pack's
        joined = re.search(NUM + r"\s*(" + UNITS + r")\s*\+\s*" + NUM + r"\s*(" + UNITS + r")\b", t)
        if joined:
            a = normalize(number(joined.group(1)), joined.group(2).lower())
            b = normalize(number(joined.group(3)), joined.group(4).lower())
            if a and b and a[1] == b[1]:
                return a[0] + b[0], a[1]
        return normalize(number(parts[0][0]), parts[0][1].lower())
    m = PIECES_RE.search(t)
    if m and int(m.group(1)) > 0:
        return float(m.group(1)), "vnt"
    return None


def normalize(value, unit):
    if value <= 0:
        return None
    if unit == "ml":
        return value / 1000, "l"
    if unit in ("g", "gr"):
        return value / 1000, "kg"
    if unit.startswith("l"):
        return value, "l"
    if unit == "kg":
        return value, "kg"
    return None


def money(x):
    return f"{x:,.2f}".rstrip("0").rstrip(".").replace(",", " ") + " €"


def size_name(value, unit):
    v = f"{value:g}".replace(".", ",")
    return f"{v} {UNIT_NAME[unit]}"


def link(it, names):
    return f'<a href="{html.escape(it["url"])}">{html.escape(it["title"][:60])}</a> ({names[it["shop"]]})'


def conclude(results, names):
    """A few lines of HTML, or "" when there is nothing to compare. names: shop key -> shop name."""
    items = [it for r in results for it in r["items"] if it["price"] and not it.get("out_of_stock")]
    if len(items) < 2:
        return ""
    lines = []

    cheapest = min(items, key=lambda it: it["price"])
    lines.append(f"• Дешевле всего: {link(cheapest, names)} — <b>{money(cheapest['price'])}</b>.")

    sized = []
    for it in items:
        a = amount(it["title"])
        if a:
            sized.append((it, a[0], a[1]))
    by_unit = {}
    for it, value, unit in sized:
        by_unit.setdefault(unit, []).append((it, value))
    for unit, group in sorted(by_unit.items(), key=lambda kv: -len(kv[1])):
        if len(group) < 2:
            continue
        it, value = min(group, key=lambda g: g[0]["price"] / g[1])
        per = it["price"] / value
        worst_it, worst_value = max(group, key=lambda g: g[0]["price"] / g[1])
        worst = worst_it["price"] / worst_value
        more = f"; самое дорогое — {money(worst)}/{UNIT_NAME[unit]}" if worst > per * 1.05 else ""
        lines.append(f"• Выгоднее всего за {PER_NAME[unit]}: {link(it, names)} — <b>{money(per)}/{UNIT_NAME[unit]}</b> "
                     f"({money(it['price'])} за {size_name(value, unit)}){more}.")
        small = [g for g in group if g[1] <= 5]
        if unit != "vnt" and value > 5 and len(small) >= 2:
            # A 208 l barrel is cheapest per litre but no answer for a car: the best of the usual packs too.
            it2, value2 = min(small, key=lambda g: g[0]["price"] / g[1])
            lines.append(f"• Среди упаковок до 5 {UNIT_NAME[unit]}: {link(it2, names)} — "
                         f"<b>{money(it2['price'] / value2)}/{UNIT_NAME[unit]}</b> "
                         f"({money(it2['price'])} за {size_name(value2, unit)}).")

    # The same pack size in several shops: where it is cheapest, and by how much.
    packs = {}
    for it, value, unit in sized:
        packs.setdefault((round(value, 3), unit), []).append(it)
    common = sorted(((k, v) for k, v in packs.items() if len({it["shop"] for it in v}) >= 2),
                    key=lambda kv: (-len({it["shop"] for it in kv[1]}), kv[0][0]))[:3]
    for (value, unit), group in sorted(common, key=lambda kv: kv[0][0]):
        lo = min(group, key=lambda it: it["price"])
        hi = max(group, key=lambda it: it["price"])
        diff = hi["price"] - lo["price"]
        tail = f", в {names[hi['shop']]} на {money(diff)} дороже ({money(hi['price'])})" if diff >= 0.01 else ""
        lines.append(f"• {size_name(value, unit)}: дешевле всего в {names[lo['shop']]} — "
                     f"<b>{money(lo['price'])}</b>{tail}.")

    if len(lines) == 1 and not sized:
        prices = sorted(it["price"] for it in items)
        lines.append(f"• Цены от {money(prices[0])} до {money(prices[-1])}, "
                     f"середина — {money(prices[len(prices) // 2])}.")
    return "\n<b>Вывод</b>\n" + "\n".join(lines)
