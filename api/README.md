# Algerian Legal Workbench — API handoff

Base URL:      http://localhost:8000
CORS:          `http://localhost:3000` only (change in `api/main.py` if your dev origin differs)
Content-Type:  `application/json; charset=utf-8`  (UTF-8 required)
Server:        `python -m uvicorn api.main:app --reload --port 8000`  (from the repo root)

## Route status (verified)

| route | result |
|---|---|
| `GET  /api/health` | **200** — `{issues, passages, fts}` |
| `GET  /api/stats`  | **200** — collection evidence (totals, FR/AR split, dates, years) |
| `GET  /api/passage/{passage_id}` | **200** — passage text + article + issue + PDF page |
| `POST /api/ask`    | **200** — validated entry (question → answer + citations) |
| `POST /api/check`  | **200** — `{findings, conform_clauses, stats}` |
| `POST /api/check-file` | **200** — `{file_name, findings, conform_clauses, stats}` |
| `POST /api/draft`  | **200** — `{markdown, refused, citations, passages, stats}` |

## Types (TypeScript)

```ts
type Citation = {
  text: string;               // exact excerpt, copied from the passage
  article: string;            // article label, e.g. "Loi n° 22-20, Art. 218"
  passage_id: string;         // id of the source passage
  page: number | null;        // page inside the official JORADP PDF
  url: string;                // JORADP PDF URL (+ "#page=N"), "" if unknown
};

type AskResponse = {
  id: string;                 // always "api"
  question: string;
  lang: "FR" | "AR";
  answer: string;             // "" when refused
  refused: boolean;           // true => no answer, citations empty
  citations: Citation[];      // exact article excerpts
  passages: string[];         // passage ids
};

type Finding = {
  type: "manquant" | "contraire";
  clause: string;             // the document clause (doc title for manquant)
  article: string;            // e.g. "Décret exécutif n° 20-60, Art. 27"
  citation: string;           // exact article text
  passage_id: string;
  page: number;
  url: string;                // joradp PDF #page=N
  explanation: string;
  fix: string;
  requirement?: string;       // only for "manquant"
};
type CheckStats = {
  chars: number;              // characters read from the document
  clauses: number;            // clauses actually audited
  conform: number;            // audited clauses with no contradiction detected
  findings: number;           // total findings
  illegal: number;            // type "contraire"
  missing: number;            // type "manquant"
  articles: number;           // distinct articles cited
  passages: number;           // distinct source passages
  fixes: number;              // findings with a proposed correction
};
type CheckResponse = {
  findings: Finding[];
  conform_clauses: string[];  // audited clauses with no contradiction detected
  stats: CheckStats;
};

type DraftResponse = {
  markdown: string;           // the drafted document (Markdown); "" when refused
  refused: boolean;           // true => could not draft from the given passages
  citations: Citation[];      // sources used in the document
  passages: string[];         // passage ids the draft relies on
  stats: { passages: number; citations: number };
};

type CollectionStats = {
  issues: number; textes: number; articles: number; passages: number; fts: number;
  by_lang: { FR: number; AR: number };
  date_min: string | null; date_max: string | null;
  years: { year: number; issues: number; fr: number; ar: number }[];
  source: string;             // "https://www.joradp.dz"
};
```

## 1. Health and collection evidence

`GET /api/health` → `200 { "issues": 1236, "passages": 122669, "fts": 122669 }`

`GET /api/stats` → `200 CollectionStats` (1,236 issues, 618 FR / 618 AR,
2020-01-05 → 2026-11-29, 29,458 texts, 84,818 articles, 122,669 passages).
Use it for the interface badge and the collection evidence panel.

`GET /api/passage/{passage_id}` → `200 { passage_id, text, article_label,
citation_text, issue_id, issue_date, lang, page, url }`. This is the PROVE
endpoint: any passage ID shown by the interface can be resolved to its exact
Gazette page. Unknown ids return **404**.

## 2. Ask — question → answer + citations

`POST /api/ask` body: `{ "question": "…", "lang": "FR" }`
- `lang` optional: `"FR"` | `"AR"` (case-sensitive); auto-detected from the question if omitted.
  Any other value is rejected with **422** (not a silent refusal). `question` is 1–4000 chars.
- → `200 AskResponse`. If `refused:true`, show "pas de réponse dans le corpus".
- Calls the LLM → **set a 60–90 s timeout**.

```js
const r = await fetch(`${BASE}/api/ask`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ question, lang }),          // UTF-8
});
const data = await r.json();                          // AskResponse
```

## 3. Check — document → findings

`POST /api/check` body: `{ "document": "<full text>" }` → `200 CheckResponse`
- Render two sections: **Manquant** and **Contraire**. Each item shows `article`,
  `citation` (blockquote), `page`, `fix`, and `[source](url)`; for `manquant`, also `requirement`.
- `conform_clauses` lists the audited clauses where no contradiction was found —
  display it as “no discrepancy detected”, not as a legal validation.
- `stats` gives the real counters for the agent trace and the evidence-coverage
  report (nothing is estimated client-side).
- Several LLM calls. The server enforces a **180 s budget** (partial findings are
  returned when it is reached), so **set a 120–180 s timeout** client-side. The
  document is capped at 200 000 chars.

```js
const r = await fetch(`${BASE}/api/check`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ document }),
});
const { findings } = await r.json();
```

## 3 bis. Check-file — upload a document

`POST /api/check-file` (multipart) → `200 { file_name, findings }`
- Fields: `file` (required), `lang` (`"FR"` | `"AR"`, optional — auto-detected), `model_mode` (ignored).
- Accepted: `.pdf` (PyMuPDF), `.docx` (python-docx), `.txt`, `.md`, `.json`.
- Limits: 10 MB per file, 200 000 chars of extracted text (truncated), same 180 s budget as `/api/check`.
- Errors: `413` too large, `415` unsupported format / missing reader, `422` empty or unreadable text.
- Requires `python-multipart` (`pip install -r requirements.txt`).

```bash
curl -X POST http://localhost:8000/api/check-file \
  -F "file=@Contrat.pdf" -F "lang=FR"
```

```js
const form = new FormData();
form.append("file", file, file.name);
form.append("lang", "FR");
const { findings } = await (await fetch(`${BASE}/api/check-file`, { method: "POST", body: form })).json();
```

## 4. Draft — generated document

`POST /api/draft` body: `{ "type": "…", "objet": "…" }` → `200 DraftResponse`
- Drafts a document from a short brief; each obligation clause carries its source, and
  unsourced obligations are flagged in the text with `[À VÉRIFIER …]`.
- `objet` is the subject/focus; `type` is the document type (passed as the brief).
- `passages` lists the passage IDs the draft relies on; `stats` gives the
  retrieval/citation counts (planning and retrieval evidence).
- Obligations the collection cannot support are written `[À VÉRIFIER]` in the
  Markdown instead of inventing a source.
- If the corpus can't support the document: `refused:true`, `markdown:""`.
- Calls the LLM (plan + write) → **set a 120–180 s timeout**.

```js
const r = await fetch(`${BASE}/api/draft`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ type, objet }),
});
const data = await r.json();   // { markdown, refused, citations }
```

## Error codes

| code | meaning |
|---|---|
| `400` | malformed JSON body |
| `422` | missing / invalid field (Pydantic) |
| `500` | internal error |
| `501` | draft unavailable — only if `src.draft` is not deployed (normally not the case) |

## Notes

- Send a real UTF-8 body. Accented text is fine — a proper `Content-Type: application/json; charset=utf-8` + UTF-8 bytes returns 200.
- Connections are read-only and created per request server-side; you don't manage any DB access.
