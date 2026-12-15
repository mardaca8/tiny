"""Read a group post with the local Ollama model and pull out the places it reports."""

import json
import os

import requests

OLLAMA_URL = (os.environ.get("OLLAMA_URL") or "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL") or "qwen3.5:4b"
KINDS = ("radar", "police", "gone", "other")

PROMPT = """Tu skaitai Facebook grupės „Reidas" įrašą. Grupėje vairuotojai praneša, kur stovi greičio matuokliai (radarai) ir policijos reidai / patruliai.
Ištrauk kiekvieną įraše paminėtą vietą. Grąžink JSON pagal schemą.

kind:
- "gone": įrašas sako, kad toje vietoje jau nieko nebėra („nuvažiavo", „jau nėra", „nebėra", „išvažiavo", „švaru", „nuėmė"). Tai svarbiau už kitas rūšis: jei sakoma, kad radaro ar policijos jau nebėra, kind yra „gone".
- "radar": mobilus greičio matuoklis, trikojis, „fotikas", „mašinėlė", „kamera", nežymėtas automobilis su radaru
- "police": policija, reidas, patrulis, blaivumo tikrinimas, „mentai", „farai", „pareigūnai"
- "other": eismo įvykis, kamštis ar kita, kas paminėta su vieta

street: gatvės pavadinimas oficialia forma, pvz. „Ukmergės g.", „Gedimino pr.", „Geležinio Vilko g.", „Vakarinis aplinkkelis", „A1". Vairuotojai dažnai rašo tik pavadinimą be „g.", pvz. „Savanorių" = „Savanorių pr.", „Ukmergės" = „Ukmergės g.". Tuščia, jei nėra.
cross_street: kita sankryžos gatvė ta pačia forma, jei vieta yra sankryža. Kitaip tuščia.
landmark: orientyras, jei paminėtas (prekybos centras, degalinė, tiltas, žiedas, mikrorajonas), pvz. „Akropolis", „Maxima", „Žirmūnų tiltas". Kitaip tuščia.
city: miestas ar gyvenvietė; jei nepaminėta, „Vilnius".
direction: važiavimo kryptis, jei paminėta (pvz. „į centrą", „link Kauno"). Kitaip tuščia.

Jei įraše nėra pranešimo apie vietą (klausimas, reklama, pokalbis), grąžink tuščią sąrašą reports.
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
        if rep["kind"] not in KINDS:
            rep["kind"] = "other"
        if rep["street"] or rep["landmark"]:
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
