# Algerian Legal Workbench

Legal Q&A over the Algerian Journal Officiel (SQLite + FTS5 BM25), with exact
citations (text + article) and page-level proof. French and Arabic.

> Step-by-step setup (Python, `.env`, database, API, tests, troubleshooting):
> **[BACKEND_SETUP.md](BACKEND_SETUP.md)**.

## Run command

```bash
python run.py tasks.json answers.json
```

Runs from the repository root on the team's laptop, reads the task file and
writes `answers.json`. The output is rewritten after **each** task (atomic
`os.replace`), so a crash never leaves a truncated file and a re-run resumes
where it stopped (ids already present are skipped). One bad task never kills
the run: it is written as `refused: true`.

### Task file (input)

A JSON list. Each task is a question, a document, or a brief:

```json
[
  {"id": "q01", "question": "Quel est le délai de recours ?"},
  {"id": "d01", "document": "files/d01.pdf",       "instruction": "Vérifie ce contrat."},
  {"id": "b01", "brief": "Contrat de bail commercial", "instruction": "Location d'un local."}
]
```

Documents sit in a `files/` folder **next to the task file** (path resolved
relative to the task file, absolute paths accepted too). Supported formats:
`.pdf` (PyMuPDF), `.docx`/`.doc` (python-docx), `.txt`/`.md`/`.json`.
The field may also hold the document text directly (fallback).

### Answer file (output)

```json
[
  {
    "id": "q01",
    "answer": "…",
    "refused": false,
    "citations": [{"text": "…", "article": "Loi n° … , Article 7"}],
    "passages": ["A2026002-T01-A007-1"]
  }
]
```

- `answer` holds the answer, the findings on the document (Markdown: `Manquant`
  / `Contraire`, or `ناقص` / `مخالف` for Arabic), or the draft.
- `refused` is `true` when the workbench declines; `citations` is then empty.
- `citations` gives the text (its type and number) and the article each claim
  relies on; `passages` lists the IDs of the pieces of our own collection used.
- Every task id appears exactly once, in the language of the task.

## Collection (Journal Officiel only)

Only `www.joradp.dz` feeds the workbench. Current database (`data/jo.db`):

| | |
|---|---|
| issues | **1,236** (618 FR + 618 AR) |
| period | **2020-01-05 → 2026-11-29** |
| legal texts | **29,458** |
| articles | **84,818** |
| passages | **122,669** |
| FTS index | 122,669 rows (FTS5, BM25) |

Every passage stores its issue, article, PDF page and the official URL with
`#page=N`, so the interface can open the exact Gazette page in one click.
The inventory is committed as `docs/collection_manifest.csv` and
`docs/collection_report.json`; regenerate both with:

```bash
python scripts/collection_report.py
```

### Rebuild the collection from scratch

Downloaded PDFs are **not** committed. The scripts are:

```bash
python create_db.py --force                 # create data/jo.db from jo_schema.sql
python scraping/scrape_joradp.py --out data/pdf --years 2020 2021 2022 2023 2024 2025 2026
python scraping/parse.py --pdf data/pdf --db data/jo.db
python scripts/collection_report.py         # manifest + coverage evidence
```

## Demo document (fictional)

`samples/contrat_fictif.pdf` (also `.docx` and `.txt`) is a fictional CDI with
four deliberate violations (9-month probation, 45 h/week, waiver of paid leave,
waiver of severance). Upload it in **Vérifier** to see the live CHECK workflow;
see `samples/README.md`.

## Install

```bash
pip install -r requirements.txt
# build the database (schema, then parse PDFs into it):
python create_db.py
```

## Models and paid APIs

The pipeline goes through one `chat()` (`src/llm.py`), so a single setting
chooses the provider **and** the model. Both are exercised:

| Setting | Provider | Model | Cost |
|---|---|---|---|
| `LLM=openai:google/gemma-4-31B` | ai-grid (OpenAI-compatible, hosted) | `google/gemma-4-31B` | ~free tier; a full `answers.json` run (a few dozen tasks) stays under a few cents |
| `LLM=ollama:qwen3:4b` | Ollama (local) | `qwen3:4b` | free (local compute) |

Set `OPENAI_API_KEY` + `OPENAI_BASE_URL` for the hosted provider, or
`OLLAMA_URL` (default `http://localhost:11434/api/chat`) for local. No other
model or paid API is called. Retrieval is local SQLite FTS5 (no embedding API).

## AI gateway — switch provider + model with ONE setting

```bash
# .env — hosted (OpenAI-compatible — ai-grid)
OPENAI_API_KEY=your-ai-grid-key
OPENAI_BASE_URL=https://app.ai-grid.io/v1
LLM=openai:google/gemma-4-31B
```

```bash
# .env — local (Ollama)
ollama pull qwen3:4b
LLM=ollama:qwen3:4b
OLLAMA_URL=http://localhost:11434/api/chat
```

The jury can point `LLM` at any model the chosen provider exposes, e.g.
`LLM=openai:some-other-model` or `LLM=ollama:llama3.2:3b` — no code change.
Retries: 3 attempts, 30 s each, backoff 2 s/6 s on 429/5xx/timeout.

The frontend's **Cloud rapide / Local · Ollama** selector sends
`model_mode=cloud|local` on every request. The API then reads `LLM_CLOUD` or
`LLM_LOCAL` for that request only (fallbacks: `LLM`, then
`openai:google/gemma-4-31B` / `ollama:qwen3:4b`), so switching provider needs no
server restart:

## Other commands

```bash
python -m src.validate answers.json               # citation validator (drops invented quotes)
python eval.py eval/questions.json answers.json   # recall@k + answer quality (no LLM)
python diag.py q02                                # why a question was refused
python -m unittest discover -s tests -v           # unit tests (no LLM)
python -m uvicorn api.main:app --port 8000        # HTTP surface (see api/README.md)
```

## Design notes

- **Grounding**: `src/answer.py` only accepts a citation that appears
  verbatim (after normalization) in one of the retrieved passages; the
  article label is taken from the database, never from the model.
- **Check mode** (`src/check.py`): per-clause retrieval for contradictions
  (`contraire`) + a single document-level pass for omissions (`manquant`),
  with refutability and dedupe. Only `kind = 'article'` is citable. The HTTP
  API also returns the audited clauses, the clauses with no contradiction and
  real counters (see `api/README.md`).
- **Draft mode** (`src/draft.py`): retrieves passages for the brief, plans and
  writes the document, then applies the same verbatim-citation guard. A point
  the collection cannot support is written as `[À VÉRIFIER]`; if no citation
  survives, the draft is refused.
- **Prove**: every citation carries `passage_id`, `page` and the official
  `url#page=N`; `GET /api/passage/{id}` returns the full passage metadata so
  the jury can inspect any passage ID.
- **Normalization** (`scraping/parse.py:norm`): NFKC, lowercase, accents and
  harakat removed, alef/ya/ta-marbuta unified. Arabic-Indic digits → ASCII.

## Approach note (one page)

**What we tried.** A SQLite FTS5/BM25 retrieval over the parsed Gazette first
(no embeddings), then a grounded LLM answer constrained to the retrieved
passages. For documents we split the text into clauses and retrieve per clause
(contradictions), plus one document-level pass for omissions. For briefs we
retrieve from the brief, plan the document, write it and re-check every quote.

**How we measured it.** `eval/questions.json` holds French and Arabic questions
with their expected article; `eval.py` reports retrieval recall@k, answer
correctness and citation match separately (`python eval.py eval/questions.json
answers.json`). `src/validate.py` independently drops any quotation that is not
found in a passage, so answer quality cannot be inflated by plausible wording.

**What did not work.** Without the verbatim guard, the model produced article
numbers and quotes that looked right but were absent from the Gazette. Pure
document-level retrieval for check missed clause-level contradictions, hence
per-clause retrieval. Embeddings were left out: BM25 + rare-token queries were
more predictable within the 45-minute budget and need no external API.

**Readings that shaped the design.** Liu et al. (2023) on verifiability,
Gao et al. (2023) on citation support, FActScore (Min et al., 2023) for
claim-level checks, ContractNLI (Koreeda & Manning, 2021) for clause-level
inference, and ALARB (Abu Shairah et al., 2025) on applying an article rather
than only finding it.

**Limitations.** Findings and drafts are LLM-assisted; the citation guard proves
the quote exists, not that the legal reasoning is complete. The interface shows
which claims are unsupported (`[À VÉRIFIER]`, evidence coverage) instead of
hiding them.

## License

MIT — see [LICENSE](LICENSE).
