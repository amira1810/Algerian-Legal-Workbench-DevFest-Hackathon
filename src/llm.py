"""
src/llm.py : un seul appel HTTP vers l'API Gemini.

La clé est lue dans le fichier .env (à la racine legal-workbench/) :
    GEMINI_API_KEY=ta-cle
    GEMINI_MODEL=gemini-3.8-flash
"""
import json, os, urllib.request

from dotenv import load_dotenv

load_dotenv()  # lit .env dans le dossier courant (ou un dossier parent)

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def chat(system, user, temperature=0):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY manquante : copie .env.example en .env et mets ta clé.")
    model = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": temperature,
                             "responseMimeType": "application/json"},  # JSON pur, sans ```
    }
    req = urllib.request.Request(
        URL.format(model=model), data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])