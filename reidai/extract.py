"""Read a group post with the local Ollama model and pull out the places it reports."""

import json
import os

import requests

OLLAMA_URL = (os.environ.get("OLLAMA_URL") or "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL") or "qwen3.5:4b"
KINDS = ("trikojis", "reidas", "nezymetas", "gone")

PROMPT = """Tu skaitai Facebook grupės „Reidas" įrašą. Grupėje vairuotojai praneša, kur stovi greičio matuokliai, policijos reidai ir kur važinėja nežymėti policijos automobiliai.
Ištrauk kiekvieną įraše paminėtą vietą. Grąžink JSON pagal schemą.

kind:
- "gone": įrašas sako, kad toje vietoje jau nieko nebėra („nuvažiavo", „jau nėra", „nebėra", „išvažiavo", „švaru", „nuėmė"). Tik aiškūs žodžiai, kad nebėra, reiškia „gone". Tai svarbiau už kitas rūšis: jei sakoma, kad trikojo, reido ar nežymėto jau nebėra, kind yra „gone". Pvz. „Laisvės pr. jau nebėra nežymėto" → gone; „Ozo trikojo nebėra" → gone; „reidas nuvažiavo" → gone.
- "trikojis": mobilus greičio matuoklis, stovintis prie kelio: „trikojis", „radaras", „fotikas", „mašinėlė", „kamera", „greičio matuoklis", „matuoja greitį", „greitis 60", „šypsokitės", „nepamirškit šypsotis" (šypsotis kamerai). Jei įraše tik vietovės pavadinimas be kitų žodžių arba su linkėjimu (dažnai su nuotrauka), tai „trikojis", pvz. „Rakonys nepamiršam šipsuotys" → trikojis, street „Rakonys".
- "reidas": policija stovi ir stabdo automobilius, tikrina dokumentus ar blaivumą: „reidas", „patikra", „pučiam", „blaivumas", „tikrina dokumentus", „stabdo visus", „policija stovi", „mentai", „farai", „pareigūnai".
- "nezymetas": nežymėtas (civilinis) policijos automobilis, kuris važinėja gatve: „nežymėtas", „nežymėta", „civilinis", „bevardis", dažnai su automobilio marke ir spalva, pvz. „juodas Passat", „pilka Škoda". Nežymėtas automobilis su radaru taip pat yra „nezymetas".
Jei įrašas nėra apie vieną iš šių (klausimas, reklama, eismo įvykis, kamštis, pokalbis), grąžink tuščią sąrašą reports.

street: gatvės pavadinimas oficialia forma, pvz. „Ukmergės g.", „Gedimino pr.", „Geležinio Vilko g.", „Vakarinis aplinkkelis", „A1". Vairuotojai dažnai rašo tik pavadinimą be „g.", pvz. „Savanorių" = „Savanorių pr.", „Ukmergės" = „Ukmergės g.". Vairuotojai dažnai rašo be lietuviškų raidžių: atstatyk jas, pvz. „Eisiskiu pl" = „Eišiškių pl.", „Zirmunu" = „Žirmūnų g.". Tuščia, jei nėra.
cross_street: kita sankryžos gatvė ta pačia forma, jei vieta yra sankryža, pvz. „prie Ozo ir Ukmergės" → street „Ozo g.", cross_street „Ukmergės g.". Kitaip tuščia.
landmark: orientyras, jei paminėtas (prekybos centras, degalinė, tiltas, žiedas, mikrorajonas), pvz. „Akropolis", „Maxima", „Žirmūnų tiltas". Kitaip tuščia.
city: miestas ar gyvenvietė, tik jei įraše aiškiai pasakyta, kad tai kitas miestas (pvz. „Trakuose", „Kaune"); kitaip „Vilnius". „Ukmergės", „Kalvarijų", „Savanorių", „Ozo" ir panašūs yra Vilniaus gatvės, ne miestai.
direction: važiavimo kryptis, jei paminėta (pvz. „į centrą", „link Kauno"). Kitaip tuščia.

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


def extract(text):
    """[{kind, street, cross_street, landmark, city, direction}] mentioned in the post."""
    r = requests.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": OLLAMA_MODEL,
            "messages": [{"role": "user", "content": PROMPT.format(text=text[:3000])}],
            "format": SCHEMA,
            "stream": False,
            "think": False,
            "options": {"temperature": 0},
            "keep_alive": "30m",
        },
        timeout=600,  # CPU-only machines are slow, especially on the first call that loads the model
    )
    r.raise_for_status()
    reports = json.loads(r.json()["message"]["content"]).get("reports") or []
    clean = []
    for rep in reports:
        rep = {k: str(rep.get(k) or "").strip() for k in SCHEMA["properties"]["reports"]["items"]["properties"]}
        if rep["kind"] in KINDS and (rep["street"] or rep["landmark"]):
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
