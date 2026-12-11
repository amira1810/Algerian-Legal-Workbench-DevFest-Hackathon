"""
src/llm.py : passerelle vers le modèle.

Un seul réglage dans .env, au format  LLM=fournisseur:modele

    gemini  API Google, clé GEMINI_API_KEY            (utilisé actuellement)
    ollama  modèle local, Ollama doit tourner         (pas encore testé)
    openai  toute API au format OpenAI, avec
            OPENAI_API_KEY et OPENAI_BASE_URL         (pas encore testé)

Sans réglage LLM, on utilise gemini:gemini-3.8-flash.
"""
import json, os, random, socket, sys, time, urllib.error, urllib.request

from dotenv import load_dotenv

load_dotenv()

DEFAULT = "gemini:gemini-3.8-flash"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OLLAMA_URL = "http://localhost:11434/api/chat"

TIMEOUT = 30                    # seconds per attempt (not 60)
MAX_ATTEMPTS = 3
RETRYABLE_HTTP = {429, 500, 502, 503, 504}
RETRY_429_WAIT = 15.0           # free-tier quota window ~60s: back off 15s, not 2/6s
RETRIES = 0                     # total retries performed (run.py reads deltas)


def reset_retries():
    global RETRIES
    RETRIES = 0


def _backoff(attempt, label):
    if label == "429":
        return RETRY_429_WAIT + random.uniform(0.0, 1.0)   # quota window
    base = 2.0 if attempt == 1 else 6.0
    return base + random.uniform(0.0, 1.0)          # exp backoff + jitter


def _retry(attempt, label):
    global RETRIES
    RETRIES += 1
    wait = _backoff(attempt, label)
    print(f"retry {attempt}/{MAX_ATTEMPTS} after {label}, waiting {wait:.1f}s",
          file=sys.stderr, flush=True)
    time.sleep(wait)


def _url_error(e):
    """(retryable, label) for a urllib.error.URLError."""
    reason = getattr(e, "reason", e)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return True, "timeout"
    if isinstance(reason, ConnectionResetError):
        return True, "connection reset"
    return False, str(reason)


def need(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} manquante : ajoute-la dans le fichier .env")
    return value


def post(url, body, headers=None, timeout=TIMEOUT):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "User-Agent": "legal-workbench", **(headers or {})})
    attempt = 0
    while True:
        attempt += 1
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            if e.code in RETRYABLE_HTTP and attempt < MAX_ATTEMPTS:
                _retry(attempt, str(e.code))
                continue
            # 400 / exhausted retries: surface the body, never retry a 400
            try:
                return json.loads(raw)
            except Exception:
                return {"error": {"message": f"HTTP {e.code}: {raw[:500]}"}}
        except (TimeoutError, socket.timeout):
            if attempt < MAX_ATTEMPTS:
                _retry(attempt, "timeout")
                continue
            raise
        except urllib.error.URLError as e:
            retryable, label = _url_error(e)
            if retryable and attempt < MAX_ATTEMPTS:
                _retry(attempt, label)
                continue
            raise
        except ConnectionResetError:
            if attempt < MAX_ATTEMPTS:
                _retry(attempt, "connection reset")
                continue
            raise


def gemini(model, system, user, temperature):
    data = post(GEMINI_URL.format(model=model), {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": temperature,
                             "responseMimeType": "application/json"},
    }, {"x-goog-api-key": need("GEMINI_API_KEY")})
    if isinstance(data, dict) and "error" in data:
        err = data["error"]
        raise RuntimeError(err.get("message", json.dumps(err))
                           if isinstance(err, dict) else str(err))
    cands = data.get("candidates") if isinstance(data, dict) else None
    if not cands:
        raise RuntimeError(f"unexpected response: {json.dumps(data)[:500]}")
    parts = (cands[0].get("content") or {}).get("parts", []) if isinstance(cands[0], dict) else []
    if not parts or not any(isinstance(p, dict) and "text" in p for p in parts):
        raise RuntimeError(f"unexpected response: {json.dumps(data)[:500]}")
    return "".join(p.get("text", "") for p in parts)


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