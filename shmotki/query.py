"""The model (Gemini, or the local Ollama one when Gemini does not answer): turns a question from the chat
into a search, and drops results that do not match what was asked."""

import json
import os
import re

import requests

OLLAMA_URL = (os.environ.get("OLLAMA_URL") or "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL") or "qwen3.5:4b"
# Without a key the Ollama model answers everything.
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
# Asked in this order until one answers. A question takes two requests; the free tier allows 500 a day for
# each of these models (shared with reidai when the key is of the same Google project).
GEMINI_MODELS = [m.strip() for m in (os.environ.get("GEMINI_MODELS") or
                 "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip()]
SHOP_KEYS = ["fb", "skelbiu", "vinted", "kaina24", "kainos"]

PARSE_PROMPT = """Пользователь ищет вещь на литовских сайтах объявлений и сравнения цен (Facebook Marketplace, skelbiu.lt, vinted.lt, kaina24.lt, kainos.lt). Его сообщение ниже. Верни JSON по схеме, поля по порядку.

wish: одна фраза по-русски — что именно человек хочет найти, с размером, полом, состоянием, если они сказаны.
item: только сама вещь по-русски, в начальной форме, без пола, размера, цвета, состояния и цены. «мужская зимняя куртка L до 60» → «зимняя куртка»; «ищу коляску для ребёнка» → «детская коляска».
query: item в переводе НА ЛИТОВСКИЙ, 1–4 слова, как вещь называют в заголовках объявлений, с литовскими буквами. Примеры:
  зимняя куртка → žieminė striukė
  куртка → striukė
  пуховик → pūkinė striukė
  зимние ботинки → žieminiai batai
  кроссовки → sportbačiai
  детская коляска → vaikiškas vežimėlis
  велосипед → dviratis
  зимние шины 16 → žieminės padangos R16
  диван → sofa
  стиральная машина → skalbimo mašina
  моторное масло 5w30 → alyva 5W30
  тормозные колодки → stabdžių kaladėlės
  тормозные диски → stabdžių diskai
  масляный фильтр → tepalo filtras
  воздушный фильтр → oro filtras
  аккумулятор → akumuliatorius
  свечи зажигания → uždegimo žvakės
  антифриз → aušinimo skystis
  дворники → valytuvai
  амортизатор → amortizatorius
  паяльник → lituoklis
Названия брендов и моделей оставь как есть: «iPhone 13 128», «PS5», «Dyson V11».
variants: 2–3 других поисковых строки для той же вещи, как продавцы могут написать её в названии товара: без слова-категории и с ним («Castrol EDGE 5W30» и «alyva Castrol EDGE 5W30»), полное название вместо сокращения и наоборот («LL» ↔ «Longlife», «RPi» ↔ «Raspberry Pi»), синоним по-литовски («striukė» ↔ «švarkas», «kaladėlės» ↔ «trinkelės»), по-английски, если так часто пишут в названиях. Не повторяй query, не добавляй цену, размер и пол.
min_price, max_price: цена в евро, если указана («до 50» → max_price 50, «от 100» → min_price 100, «около 200» → min_price 150, max_price 250). Иначе 0.
shops: если пользователь просит искать только на определённых сайтах, их ключи: fb (Facebook, маркетплейс, фейсбук), skelbiu, vinted (винтед), kaina24, kainos. Иначе пустой список.

{context}Сообщение:
\"\"\"
{text}
\"\"\""""

PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "wish": {"type": "string"},
        "item": {"type": "string"},
        "query": {"type": "string"},
        "variants": {"type": "array", "items": {"type": "string"}},
        "min_price": {"type": "number"},
        "max_price": {"type": "number"},
        "shops": {"type": "array", "items": {"type": "string", "enum": SHOP_KEYS}},
    },
    "required": ["wish", "item", "query", "variants", "min_price", "max_price", "shops"],
}

FILTER_PROMPT = """Человек ищет: {wish}
Его сообщение: «{text}»

Ниже найденные объявления и товары, пронумерованные. Верни номера тех, которые подходят: это та самая вещь (а не аксессуар, запчасть, вещь для другого назначения или объявление «ищу/куплю»), и если в просьбе указаны размер, пол, возраст или состояние, они не противоречат. Если что-то неизвестно из заголовка, считай, что подходит.

{items}"""

FILTER_SCHEMA = {
    "type": "object",
    "properties": {"keep": {"type": "array", "items": {"type": "integer"}}},
    "required": ["keep"],
}


def ask_gemini(model, prompt, schema):
    r = requests.post(
        f"{GEMINI_URL}/{model}:generateContent",
        headers={"x-goog-api-key": GEMINI_API_KEY},
        json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": schema,
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        },
        timeout=(10, 30),  # somebody waits for the answer in the chat
    )
    if not r.ok:
        try:
            message = r.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = r.reason
        raise ValueError(f"HTTP {r.status_code}: {str(message)[:200]}")
    try:
        parts = r.json()["candidates"][0]["content"]["parts"]
        answer = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ValueError("no answer (blocked or cut off)") from None
    out = json.loads(answer)
    if not isinstance(out, dict) or any(k not in out for k in schema["required"]):
        raise ValueError("the answer does not follow the schema")
    return out


def ask_ollama(prompt, schema):
    r = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "format": schema,
            "stream": False,
            "think": False,
            "options": {"temperature": 0},
            "keep_alive": "30m",
        },
        timeout=600,  # CPU-only machines are slow, especially on the first call that loads the model
    )
    r.raise_for_status()
    return json.loads(r.json()["message"]["content"])


def chat(prompt, schema):
    """The answer of the first Gemini model that gives one, or the local model's if none does."""
    for model in GEMINI_MODELS if GEMINI_API_KEY else ():
        try:
            out = ask_gemini(model, prompt, schema)
            print(f"answered by {model}", flush=True)
            return out
        except (requests.RequestException, ValueError) as e:
            print(f"warning: {model} failed ({e})", flush=True)
    out = ask_ollama(prompt, schema)
    print(f"answered by {OLLAMA_MODEL}", flush=True)
    return out


def parse(text, context=""):
    """{query, min_price, max_price, shops, wish} for a question from the chat. context: what the shops
    sell (for a /command), so that "масло" becomes engine oil in car parts shops."""
    context = f"Поиск идёт в магазинах: {context}. Пойми сообщение в этом смысле.\n\n" if context else ""
    out = chat(PARSE_PROMPT.format(text=text[:1000], context=context), PARSE_SCHEMA)
    query = re.sub(r"\s+", " ", str(out.get("query") or "")).strip()[:80]
    lo, hi = (float(out.get(k) or 0) for k in ("min_price", "max_price"))
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    shops = [s for s in SHOP_KEYS if s in (out.get("shops") or [])]
    query = query or text.strip()[:80]
    extra = [str(v) for v in out.get("variants") or [] if isinstance(v, str)]
    stems = must_stems(text)
    if stems and not has_words(query, stems):
        query = re.sub(r"\s+", " ", text).strip()[:80]  # "pixel watch" -> "rožikliai": the question was the search
    return {"query": query, "variants": variants(query, text, extra), "min_price": lo or None,
            "max_price": hi or None, "shops": shops, "wish": str(out.get("wish") or text).strip()}


ACCENTS = str.maketrans("ąčęėįšųūžĄČĘĖĮŠŲŪŽ", "aceeisuuzACEEISUUZ")


# Kinds of search strings, in the order they are tried when nothing is known yet about a shop.
KINDS = ["model", "text", "nohyphen", "nocategory", "synonym", "hyphen", "space", "noaccent"]


def variants(query, text="", extra=(), limit=8):
    """[(kind, search string)] for the same thing, the model's query first: shops match words literally,
    so "Castrol EDGE 5W-30" finds nothing where the titles say "5W30", and the other way round.
    - text: the question itself, when it is already a search (no Cyrillic: "Castrol EDGE 5W-30 LL");
    - nohyphen / hyphen: "5W-30" -> "5W30" and "5W30" -> "5W-30"; space: "5W-30" -> "5W 30";
    - nocategory: without a category word the model put in front ("alyva Castrol…" -> "Castrol…");
    - synonym: the model's own variants (synonyms, Longlife for LL);
    - noaccent: without Lithuanian letters (titles written without them).
    Which kinds work best differs by shop: stats.py learns it."""
    def clean(v):
        return re.sub(r"\s+", " ", str(v)).strip(" ,.;")[:80]

    out, seen = [], set()
    stems = must_stems(text)

    def add(kind, v):
        v = clean(v)
        if stems and not has_words(v, stems):
            return  # lost a word of the question: a translated brand, "rožiklis" for "watch"
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append((kind, v))

    base = [("model", clean(query))]
    if text and not re.search(r"[а-яё]", text, re.I):
        base.append(("text", clean(text)))
    words = base[0][1].split()
    if len(words) >= 3 and words[0].lower().translate(ACCENTS) not in text.lower().translate(ACCENTS):
        base.append(("nocategory", " ".join(words[1:])))  # a category word the question did not have
    for kind, v in base:
        add(kind, v)
    for _, v in base:
        add("nohyphen", re.sub(r"(?<=\w)-(?=\w)", "", v))
        add("hyphen", re.sub(r"\b(\d{1,2})([wW])(\d{2})\b", r"\1\2-\3", v))
    for v in extra:
        add("synonym", v)
    for _, v in base:
        add("space", re.sub(r"(?<=\w)-(?=\w)", " ", v))
    for _, v in list(out):
        add("noaccent", v.translate(ACCENTS))
    return out[:limit]


def relevant(text, wish, items):
    """The items that match the request, in the same order. Everything when the model gives nothing back."""
    if not items:
        return items
    lines = []
    for i, it in enumerate(items, 1):
        price = f" — {it['price']:g} €" if it["price"] is not None else ""
        extra = f" — {it['extra']}" if it["extra"] else ""
        lines.append(f"{i}. {it['title'][:120]}{price}{extra}")
    keep = chat(FILTER_PROMPT.format(wish=wish, text=text[:500], items="\n".join(lines)), FILTER_SCHEMA).get("keep")
    keep = {k for k in keep or [] if isinstance(k, int) and 1 <= k <= len(items)}
    if not keep:
        return items  # a model that drops everything is more likely wrong than every result
    return [it for i, it in enumerate(items, 1) if i in keep]


def ensure_model():
    """Pull the model into Ollama if it is not there yet (first start of the container)."""
    tags = requests.get(f"{OLLAMA_URL}/api/tags", timeout=30).json().get("models") or []
    names = {m.get("name") for m in tags} | {m.get("model") for m in tags}
    if OLLAMA_MODEL in names or f"{OLLAMA_MODEL}:latest" in names:
        return
    print(f"Pulling {OLLAMA_MODEL} into Ollama, this can take a while...", flush=True)
    r = requests.post(f"{OLLAMA_URL}/api/pull", json={"model": OLLAMA_MODEL, "stream": False}, timeout=3600)
    r.raise_for_status()


# Model numbers in the question ("10a", "3b+", "5w30", "rtx4060"): a title naming another model
# ("Pixel 9a" for "Pixel 10a") is dropped before the model filter, which misses such differences.
SIZE_TOKEN_RE = re.compile(r"^\d+([.,]\d+)?(l|ml|kg|g|gr|gb|tb|mb|mah|w|v|cm|mm|m|eur|vnt|ltr)$", re.I)


def squash(s):
    return re.sub(r"[^0-9a-zа-яąčęėįšųūž]", "", (s or "").lower())


def model_codes(text):
    codes = []
    for token in re.split(r"[\s/,;()]+", (text or "").lower()):
        t = token.strip(".!?:\"'€")
        core = squash(t)
        if (len(core) >= 2 and re.search(r"\d", core) and re.search(r"[a-zа-я]", core)
                and not SIZE_TOKEN_RE.match(t.replace("-", "")) and not re.search(r"€|eur", t)):
            codes.append(core)
    return codes


def has_codes(title, codes):
    """Each code stands alone in the title, not inside a longer number: "10a" is in "Pixel 10a" and
    "MOBIL1ESP5W30NEW1L"-like "5w30", not in "27G810A"."""
    t = re.sub(r"[^0-9a-zа-яąčęėįšųūž]+", " ", (title or "").lower())
    def found(c):  # "3b" also in "3 B+", "5w30" in "5W-30"
        return re.search(r"(?<!\d)" + r" ?".join(re.escape(ch) for ch in c) + r"(?!\d)", t)
    return all(found(c) for c in codes)


# Cases, glass, empty boxes for the thing asked about: dropped unless the question asks for one.
# The model filter misses them now and then, and they are always the "cheapest" result.
ACCESSORY_RE = re.compile(
    r"\b(d[eė]kl\w*|dekliuk\w*|etui|kuoret|case|bumper|stikl\w*|apsaugin\w*|pl[eė]vel\w*|"
    r"screen protector|tempered|pude[lł]ko|opakowanie|wyt[lł]oczka|d[eė][zž]ut\w* be|tu[sš]\w* d[eė][zž]ut\w*|"
    r"band|strap|charger|kabel\w*|cable|krovikl\w*|[iį]krovikl\w*|pakrovikl\w*|dir[zž]el\w*|apyrank\w*|"
    r"ranneke|pasek|[lł]adowar\w*|spigen|ремеш\w*|зарядк\w*|"
    r"чехол|стекло|коробка|пленка|плёнка)\b", re.I)


def accessory(title, text):
    """An accessory for the thing, not the thing. What comes with it does not count: "Pixel Watch …
    with Sport Band" is a watch."""
    t = re.split(r"\b(?:with|su|kartu su|w/|\+)\s", title or "", maxsplit=1, flags=re.I)[0]
    return bool(ACCESSORY_RE.search(t)) and not ACCESSORY_RE.search(text or "")


# Words of a question written in Latin letters ("pixel watch", "castrol edge"): brands and names the
# model may translate or drop, so each must start a word in a title (accents ignored, endings cut).
STOP_WORDS = {"iki", "nuo", "eur", "euro", "the", "for", "and", "with", "naujas", "nauja", "nauji", "naudotas",
              "naudota", "pigiai", "pigu", "pigus", "pirkti", "parduodu", "ieskau", "kaina", "auto", "alyva"}


def must_stems(text):
    if not text or re.search(r"[а-яё]", text, re.I):
        return []
    stems = []
    for w in re.findall(r"[a-ząčęėįšųūž]+", text.lower().translate(ACCENTS)):
        if len(w) >= 3 and w not in STOP_WORDS:
            # short words are names, whole ("pixel" is not "pixels"); long ones lose their ending
            stems.append(w + "$" if len(w) <= 5 else w[:len(w) - 3])
    return stems


def has_words(title, stems):
    t = (title or "").lower().translate(ACCENTS)
    return all(re.search(r"(?<![a-z])" + (re.escape(s[:-1]) + r"(?![a-z])" if s.endswith("$") else re.escape(s)), t)
               for s in stems)
