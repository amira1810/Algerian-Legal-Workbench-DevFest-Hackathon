# Algerian Legal Workbench — API handoff

Base URL:      http://localhost:8000
CORS:          `http://localhost:3000` only (change in `api/main.py` if your dev origin differs)
Content-Type:  `application/json; charset=utf-8`  (UTF-8 required)
Server:        `python -m uvicorn api.main:app --reload --port 8000`  (from the repo root)

## Route status (verified)

| route | result |
|---|---|
| `GET  /api/health` | **200** — `{issues, passages, fts}` |
| `POST /api/ask`    | **200** — validated entry (question → answer + citations) |
| `POST /api/check`  | **200** — `{findings}` (document → findings) |
| `POST /api/draft`  | **501** — `src/draft.py` not present on this branch yet |

> `/api/draft` is wired but currently returns **501** because the `src.draft` module
> does not exist on this branch. Handle 501 gracefully (disable the action / "bientôt disponible").

## Types (TypeScript)

```ts
type Citation = { text: string; article: string };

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
type CheckResponse = { findings: Finding[] };
```

## 1. Health

`GET /api/health` → `200 { "issues": 1236, "passages": 122669, "fts": 122669 }`

## 2. Ask — question → answer + citations

`POST /api/ask` body: `{ "question": "…", "lang": "FR" }`
- `lang` optional: `"FR"` | `"AR"`; auto-detected from the question if omitted.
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
- Several LLM calls → **set a 120–180 s timeout**.

```js
const r = await fetch(`${BASE}/api/check`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ document }),
});
const { findings } = await r.json();
```

## 4. Draft — generated document

`POST /api/draft` body: `{ "type": "…", "objet": "…" }` → `200 { "markdown": "…" }`
- ⚠ Currently **501**: `{ "detail": "src.draft.draft indisponible sur cette branche" }`.

## Error codes

| code | meaning |
|---|---|
| `400` | malformed JSON body |
| `422` | missing / invalid field (Pydantic) |
| `500` | internal error |
| `501` | draft unavailable (`src.draft` missing) |

## Notes

- Send a real UTF-8 body. Accented text is fine — a proper `Content-Type: application/json; charset=utf-8` + UTF-8 bytes returns 200.
- Connections are read-only and created per request server-side; you don't manage any DB access.
