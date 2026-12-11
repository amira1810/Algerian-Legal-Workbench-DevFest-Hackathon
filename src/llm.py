"""
src/llm.py : passerelle vers le modèle.

Un seul réglage dans .env, au format  LLM=fournisseur:modele

    gemini  API Google, clé GEMINI_API_KEY            (utilisé actuellement)
    ollama  modèle local, Ollama doit tourner         (pas encore testé)
    openai  toute API au format OpenAI, avec
            OPENAI_API_KEY et OPENAI_BASE_URL         (pas encore testé)

Sans réglage LLM, on utilise gemini:gemini-3.8-flash.
"""
import json, os, urllib.request

from dotenv import load_dotenv

load_dotenv()

DEFAULT = "gemini:gemini-3.8-flash"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OLLAMA_URL = "http://localhost:11434/api/chat"


def need(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} manquante : ajoute-la dans le fichier .env")
    return value


def post(url, body, headers=None, timeout=60):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "User-Agent": "legal-workbench", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def gemini(model, system, user, temperature):
    data = post(GEMINI_URL.format(model=model), {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": temperature,
                             "responseMimeType": "application/json"},
    }, {"x-goog-api-key": need("GEMINI_API_KEY")})
    return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])


def ollama(model, system, user, temperature):
    data = post(OLLAMA_URL, {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "stream": False,
        "format": "json",
        "options": {"temperature": temperature, "num_ctx": 8192},
    }, timeout=600)
    return data["message"]["content"]


def openai_compatible(model, system, user, temperature):
    key, base = need("OPENAI_API_KEY"), need("OPENAI_BASE_URL")
    data = post(base.rstrip("/") + "/chat/completions", {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }, {"Authorization": f"Bearer {key}"}, timeout=120)
    return data["choices"][0]["message"]["content"]


PROVIDERS = {"gemini": gemini, "ollama": ollama, "openai": openai_compatible}


def chat(system, user, temperature=0):
    setting = os.environ.get("LLM") or DEFAULT
    provider, _, model = setting.partition(":")
    if provider not in PROVIDERS or not model:
        raise RuntimeError(f"Réglage LLM invalide : {setting!r} (attendu fournisseur:modele)")
    return PROVIDERS[provider](model, system, user, temperature)