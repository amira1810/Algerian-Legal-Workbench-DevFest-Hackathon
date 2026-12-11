# Algerian Legal Workbench

Legal Q&A over the Algerian Journal Officiel (SQLite + FTS5 BM25), with exact
citations (text + article) and page-level proof.

## Install

```bash
pip install -r requirements.txt
# build the database (schema, then parse PDFs into it):
sqlite3 data/jo.db < jo_schema.sql
```

## AI gateway — switch provider + model with ONE setting

Set `LLM=<provider>:<model>` in `.env`. The whole pipeline (`run.py`,
`answer.py`, `diag.py`) goes through one `chat()`, so changing that single line
switches **both** the provider and the model.

### Hosted (OpenAI-compatible — ai-grid)

```bash
# .env
OPENAI_API_KEY=your-ai-grid-key
OPENAI_BASE_URL=https://app.ai-grid.io/v1
LLM=openai:google/gemma-4-31B
```

### Local (Ollama)

```bash
# 1) install Ollama from https://ollama.com , then pull a model once:
ollama pull qwen3:4b
# 2) .env
LLM=ollama:qwen3:4b
OLLAMA_URL=http://localhost:11434/api/chat
```

The jury can point `LLM` at any model the chosen provider exposes, e.g.
`LLM=openai:some-other-model` or `LLM=ollama:llama3.2:3b` — no code change.

Supported providers: `openai` (any OpenAI-compatible base URL) and `ollama`
(local). Retries: 3 attempts, 30 s each, backoff 2 s/6 s on 429/5xx/timeout.

## Run

```bash
python run.py tasks.json answers.json             # search -> answer -> validate
python -m src.validate answers.json               # citation validator
python eval.py eval/questions.json answers.json   # recall@k + answer quality (no LLM)
python diag.py q02                                # why a question was refused
```
