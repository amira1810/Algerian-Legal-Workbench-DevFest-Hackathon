"""
src/llm.py — AI gateway: ONE setting (`LLM`) chooses the provider AND the model.

.env:
    LLM=openai:google/gemma-4-31B    hosted, OpenAI-compatible (ai-grid)
    LLM=ollama:qwen3:4b              local, Ollama  (http://localhost:11434)

Providers
    openai   any OpenAI-compatible API   -> OPENAI_API_KEY + OPENAI_BASE_URL
    ollama   a local Ollama server       -> OLLAMA_URL (default .../api/chat)

If LLM is unset, it defaults to  openai:google/gemma-4-31B.
The jury can point LLM at any model the chosen provider exposes, e.g.
    LLM=openai:<other-hosted-model>   or   LLM=ollama:<other-local-model>
"""
import contextvars, json, os, random, socket, sys, time, urllib.error, urllib.request

from dotenv import load_dotenv

load_dotenv()

# Per-request gateway mode (the UI selector), without changing the global .env.
#   "cloud" -> LLM_CLOUD (fallback: LLM)
#   "local" -> LLM_LOCAL (fallback: ollama:qwen3:4b)
MODE = contextvars.ContextVar("llm_mode", default=None)


def set_mode(mode):
    """Set the provider mode for the current request (None = use LLM as-is)."""
    MODE.set(mode if mode in ("cloud", "local") else None)

DEFAULT_PROVIDER = "openai"
DEFAULT_MODEL = "google/gemma-4-31B"
DEFAULT = f"{DEFAULT_PROVIDER}:{DEFAULT_MODEL}"

OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL") or "https://app.ai-grid.io/v1"
OLLAMA_URL = os.environ.get("OLLAMA_URL") or "http://localhost:11434/api/chat"

TIMEOUT = 30                    # seconds per attempt (hosted)
OLLAMA_TIMEOUT = 600            # local models can be slow / large
MAX_ATTEMPTS = 3
RETRYABLE_HTTP = {429, 500, 502, 503, 504}
RETRIES = 0                     # total retries performed (run.py reads deltas)


def reset_retries():
    global RETRIES
    RETRIES = 0


def _backoff(attempt):
    base = 2.0 if attempt == 1 else 6.0
    return base + random.uniform(0.0, 1.0)          # exp backoff + jitter


def _retry(attempt, label):
    global RETRIES
    RETRIES += 1
    wait = _backoff(attempt)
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


def _post(url, body, headers=None, timeout=TIMEOUT):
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


def _error_message(data):
    err = data.get("error") if isinstance(data, dict) else None
    if not err:
        return None
    return err.get("message", json.dumps(err)) if isinstance(err, dict) else str(err)


def _openai(model, system, user, temperature):
    """Hosted OpenAI-compatible API (ai-grid, OpenAI, ...)."""
    data = _post(OPENAI_BASE_URL.rstrip("/") + "/chat/completions", {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }, {"Authorization": f"Bearer {need('OPENAI_API_KEY')}"}, timeout=TIMEOUT)
    err = _error_message(data)
    if err:
        raise RuntimeError(err)
    choices = data.get("choices") if isinstance(data, dict) else None
    msg = choices[0].get("message") if choices and isinstance(choices[0], dict) else None
    if not isinstance(msg, dict) or msg.get("content") is None:
        raise RuntimeError(f"unexpected response: {json.dumps(data)[:500]}")
    return msg["content"]


def _ollama(model, system, user, temperature):
    """Local Ollama server (native /api/chat, no key)."""
    data = _post(OLLAMA_URL, {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "stream": False,
        "format": "json",
        "options": {"temperature": temperature, "num_ctx": 8192},
    }, timeout=OLLAMA_TIMEOUT)
    err = _error_message(data)
    if err:
        raise RuntimeError(err)
    msg = data.get("message") if isinstance(data, dict) else None
    if not isinstance(msg, dict) or msg.get("content") is None:
        raise RuntimeError(f"unexpected response: {json.dumps(data)[:500]}")
    return msg["content"]


PROVIDERS = {"openai": _openai, "ollama": _ollama}


def chat(system, user, temperature=0):
    mode = MODE.get()
    if mode == "local":
        setting = os.environ.get("LLM_LOCAL") or "ollama:qwen3:4b"
    elif mode == "cloud":
        setting = os.environ.get("LLM_CLOUD") or os.environ.get("LLM") or DEFAULT
    else:
        setting = os.environ.get("LLM") or DEFAULT
    provider, _, model = setting.partition(":")
    provider, model = provider.strip(), model.strip() or DEFAULT_MODEL
    if provider not in PROVIDERS:
        raise RuntimeError(
            f"Fournisseur LLM inconnu : {provider!r} "
            f"(attendu : {', '.join(PROVIDERS)} ; ex. LLM=openai:google/gemma-4-31B)")
    return PROVIDERS[provider](model, system, user, temperature)
