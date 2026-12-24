"""Read a group post with Gemini, or with the local Ollama model when Gemini is not available,
and pull out the places it reports."""

import functools
import json
import os
import re
import unicodedata

import requests

import geo

OLLAMA_URL = (os.environ.get("OLLAMA_URL") or "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL") or "qwen3.5:4b"
# Without a key every post is read by the Ollama model.
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
# Asked in this order until one answers. Each has a daily limit of its own (free tier: 20 requests, the
# Lite ones 500), and they are not all overloaded at once.
GEMINI_MODELS = [m.strip() for m in (os.environ.get("GEMINI_MODELS") or
                 "gemini-helium,gemini-4-hydrogen,gemini-3.8-flash,gemini-3.6-flash,"
                 "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip()]
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
KINDS = ("trikojis", "reidas", "nezymetas", "gone")

PROMPT = """Tu skaitai Facebook grupės „Reidas" įrašą. Grupėje vairuotojai praneša, kur stovi greičio matuokliai, policijos reidai ir kur važinėja nežymėti policijos automobiliai.
Ištrauk kiekvieną įraše paminėtą vietą. Grąžink JSON pagal schemą.

kind:
- "gone": įrašas sako, kad toje vietoje jau nieko nebėra („nuvažiavo", „jau nėra", „nebėra", „išvažiavo", „švaru", „nuėmė"). Tik aiškūs žodžiai, kad nebėra, reiškia „gone". Tai svarbiau už kitas rūšis: jei sakoma, kad trikojo, reido ar nežymėto jau nebėra, kind yra „gone". Pvz. „Laisvės pr. jau nebėra nežymėto" → gone; „Ozo trikojo nebėra" → gone; „reidas nuvažiavo" → gone.
- "trikojis": mobilus greičio matuoklis, stovintis prie kelio: „trikojis", „radaras", „fotikas", „mašinėlė", „kamera", „greičio matuoklis", „matuoja greitį", „greitis 60", „šypsokitės", „nepamirškit šypsotis" (šypsotis kamerai). Pvz. „Rakonys nepamiršam šipsuotys" → trikojis, street „Rakonys".
- "reidas": policija stovi ir stabdo automobilius, tikrina dokumentus ar blaivumą: „reidas", „patikra", „pučiam", „blaivumas", „tikrina dokumentus", „stabdo visus", „policija stovi", „mentai", „farai", „pareigūnai". Pvz. „Arimu gatve puciam" → reidas, street „Arimų g.".
- "nezymetas": nežymėtas (civilinis) policijos automobilis, kuris važinėja gatve: „nežymėtas", „nežymėta", „civilinis", „bevardis", dažnai su automobilio marke ir spalva, pvz. „juodas Passat", „pilka Škoda". Nežymėtas automobilis su radaru taip pat yra „nezymetas".
Jei įrašas nėra apie vieną iš šių, grąžink tuščią sąrašą reports. Tušti yra: kamščiai („pusė Lietuvos suvažiuoja į Akropolį"), avarijos ir apgadinti automobiliai, net jei minima policija („užkabino BMW ir pasišalino, policijoje įvykis užregistruotas"), kliūtys kelyje („vilkikas įkalnėje"), juokai ir senos nuotraukos („95m gariunai"), klausimai ir straipsniai apie KET ar baudas, reklama, rasti daiktai.
{hint}

street: gatvės pavadinimas oficialia forma, pvz. „Ukmergės g.", „Gedimino pr.", „Geležinio Vilko g.", „Vakarinis aplinkkelis", „A1". Vairuotojai dažnai rašo tik pavadinimą be „g.", pvz. „Savanorių" = „Savanorių pr.", „Ukmergės" = „Ukmergės g.". Vairuotojai dažnai rašo be lietuviškų raidžių: atstatyk jas, pvz. „Eisiskiu pl" = „Eišiškių pl.", „Zirmunu" = „Žirmūnų g.". Gatvė gali būti vietininku: „Narbute" = „T. Narbuto g.", „Savanoriuose" = „Savanorių pr.", „Ozo gatvėj" = „Ozo g.". Tuščia, jei nėra.
cross_street: kita sankryžos gatvė ta pačia forma, jei vieta yra sankryža, pvz. „prie Ozo ir Ukmergės" → street „Ozo g.", cross_street „Ukmergės g.". Kitaip tuščia.
landmark: orientyras, jei paminėtas (prekybos centras, degalinė, tiltas, žiedas, mikrorajonas), pvz. „Akropolis", „Maxima", „Žirmūnų tiltas". Kitaip tuščia.
city: miestas ar gyvenvietė, tik jei įraše aiškiai pasakyta, kad tai kitas miestas (pvz. „Trakuose", „Kaune"); kitaip „Vilnius". „Ukmergės", „Kalvarijų", „Savanorių", „Ozo" ir panašūs yra Vilniaus gatvės, ne miestai.
direction: važiavimo kryptis, jei paminėta (pvz. „į centrą", „link Kauno"). Vieta po „link" yra kryptis, ne vieta: „Minsko link Nemėžio" → street „Minsko pl." (pirmas žodis yra kelias), direction „link Nemėžio"; „nemencine puse uz maximos" → street „Nemenčinės pl.", landmark „Maxima". Kitaip tuščia.

Nesugalvok vietų, kurių įraše nėra.

Įrašas:
\"\"\"
{text}
\"\"\""""

SCHEMA = {
    "type": "object",
    "properties": {
        "reports": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "street": {"type": "string"},
                    "cross_street": {"type": "string"},
                    "landmark": {"type": "string"},
                    "city": {"type": "string"},
                    "direction": {"type": "string"},
                },
                "required": ["kind", "street", "cross_street", "landmark", "city", "direction"],
            },
        }
    },
    "required": ["reports"],
}


# Words a real report uses, matched on the post in lower case without Lithuanian letters
# ("pučiam" -> "puciam"). A post with none of them is not read by the model at all: the model
# alone puts traffic jams, jokes and questions on the map as cameras.
KEYWORDS = {
    "trikojis": r"trikoj|radar|fotik|fotkin|\bkamer|matuo\w* greit|greitis \d|\bmasinel|\bs[iy]ps|fotografuo",
    "reidas": r"\breid|\bpuc|blaiv|patikr|tikrin|stabdo vis|\bpolicij|\bpareig|\bment(ai|u|us)\b|\bfar(ai|u|us)\b|ekipaz",
    "nezymetas": r"nezymet|civilin|bevard",
    "gone": r"nebera|\bnera\b|nuvaziav|isvaziav|svaru|nueme|isvyk|dingo",
}
NAMES = {"trikojis": "trikojis (greičio matuoklis)", "reidas": "reidas (policija tikrina)", "nezymetas": "nežymėtas policijos automobilis",
         "gone": "jau nebėra"}
# Reports are a line or two; ads, articles and stories are longer.
MAX_LEN = 300
# Questions ("kas žino kur yra kameros?", "ar kas matė...?") are not reports.
QUESTION = re.compile(r"\b(kas zino|ar kas|gal kas|ar zinot|kas zinot|ar galima|kodel)\b[^?]*\?")
# A short post with a time of day ("Eisiskiu pl link oro uosto 10:33") is a report even with no keyword.
STAMPED = re.compile(r"\b\d{1,2}[:.]\d{2}\b")


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def is_question(text):
    """"Kas žino, kur yra kameros...?": asks where cameras are, reports none."""
    low = fold(text)
    return low.rstrip(" !.)😊🙂").endswith("?") or bool(QUESTION.search(low))


def keyword_kinds(text):
    """The kinds whose words appear in the post."""
    low = fold(text)
    return {kind for kind, pattern in KEYWORDS.items() if re.search(pattern, low)}


def parse(answer):
    """The reports in Gemini's JSON answer; ValueError if it does not follow SCHEMA."""
    data = json.loads(answer)
    reports = data.get("reports") if isinstance(data, dict) else None
    if not isinstance(reports, list) or not all(isinstance(r, dict) for r in reports):
        raise ValueError("the answer does not follow the schema")
    return reports


# Remembers answers: a post is read again when a later step fails (e.g. saving the reports),
# and the free tier allows few requests a day.
@functools.lru_cache(maxsize=64)
def ask_gemini(model, prompt):
    r = requests.post(
        f"{GEMINI_URL}/{model}:generateContent",
        headers={"x-goog-api-key": GEMINI_API_KEY},
        json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": SCHEMA,
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        },
        timeout=(10, 60),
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
    parse(answer)  # a broken answer is an error here, so it is not remembered
    return answer


def ask_ollama(prompt):
    r = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "format": SCHEMA,
            "stream": False,
            "think": False,
            "options": {"temperature": 0},
            "keep_alive": "30m",
        },
        timeout=600,  # CPU-only machines are slow, especially on the first call that loads the model
    )
    r.raise_for_status()
    return r.json()["message"]["content"]


def read(prompt):
    """The reports the model finds: the first Gemini model's that answers, or the local model's if none does."""
    for model in GEMINI_MODELS if GEMINI_API_KEY else ():
        try:
            reports = parse(ask_gemini(model, prompt))
            print(f"  read by {model}", flush=True)
            return reports
        except (requests.RequestException, ValueError) as e:
            print(f"warning: {model} failed ({e})", flush=True)
    reports = json.loads(ask_ollama(prompt)).get("reports") or []
    print(f"  read by {OLLAMA_MODEL}", flush=True)
    return reports


def extract(text):
    """[{kind, street, cross_street, landmark, city, direction}] mentioned in the post."""
    if len(text) > MAX_LEN or is_question(text):
        return []
    found = keyword_kinds(text)
    stamped = len(text) <= 80 and STAMPED.search(text)
    if not found and not stamped:
        return []
    marks = found - {"gone"}
    hint = f"Įraše rasti žodžiai, rodantys: {', '.join(NAMES[k] for k in sorted(found))}.\n" if found else ""
    reports = read(PROMPT.format(text=text[:3000], hint=hint))
    clean = []
    for rep in reports:
        rep = {k: str(rep.get(k) or "").strip() for k in SCHEMA["properties"]["reports"]["items"]["properties"]}
        if rep["kind"] in KINDS and not (rep["street"] or rep["landmark"]):
            # A report whose place the model missed, e.g. "Narbute nežymėta" (on Narbuto street).
            rep["street"] = geo.guess_street(text)
        if rep["kind"] not in KINDS or not (rep["street"] or rep["landmark"]):
            continue
        # The words in the post overrule the model's choice of kind when they point one way.
        if rep["kind"] == "gone" and "gone" not in found:
            continue  # nothing in the post says it is gone: the model is unsure, so leave it out
        elif rep["kind"] != "gone":
            if "gone" in found and marks <= {rep["kind"]}:
                rep["kind"] = "gone"  # "trikojo jau nėra": the mark is named only to say it left
            elif len(marks) == 1 and rep["kind"] not in marks:
                rep["kind"] = next(iter(marks))
        clean.append(rep)
    return clean


def ensure_model():
    """Pull the model into Ollama if it is not there yet (first start of the container)."""
    tags = requests.get(f"{OLLAMA_URL}/api/tags", timeout=30).json().get("models") or []
    names = {m.get("name") for m in tags} | {m.get("model") for m in tags}
    if OLLAMA_MODEL in names or f"{OLLAMA_MODEL}:latest" in names:
        return
    print(f"Pulling {OLLAMA_MODEL} into Ollama, this can take a while...", flush=True)
    r = requests.post(f"{OLLAMA_URL}/api/pull", json={"model": OLLAMA_MODEL, "stream": False}, timeout=3600)
    r.raise_for_status()
