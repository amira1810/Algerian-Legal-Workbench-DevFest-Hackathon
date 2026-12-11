#!/usr/bin/env python3
"""search.py — BM25 retrieval over data/jo.db (read-only).

Usage:
    python src/search.py --lang FR --top 5 "delai de recours"
    python src/search.py --lang AR --top 5 "قرار"
    python src/search.py --include-preambles "قرار"   # keep kind='preambule'
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sqlite3
import sys

# Put the repository root on sys.path so `from scraping.parse import norm`
# works when launched as `python src/search.py` from the repo root.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scraping.parse import norm  # noqa: E402  (after sys.path setup)

DEFAULT_DB = os.path.join(_ROOT, "data", "jo.db")

# Arabic-Indic (٠-٩) and Eastern Arabic-Indic (۰-۹) -> ASCII 0-9.
_ARABIC_DIGITS = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)

_SQL = """
SELECT p.id                          AS passage_id,
       a.id                          AS article_id,
       a.label                       AS article_label,
       a.num                         AS article_num,
       a.kind                        AS kind,
       p.page                        AS page,
       i.url || '#page=' || p.page   AS url,
       bm25(passage_fts)             AS score
FROM passage_fts
JOIN passage p ON p.rowid = passage_fts.rowid
JOIN article a ON a.id = p.article_id
JOIN texte   t ON t.id = a.texte_id
JOIN issue   i ON i.id = t.issue_id
WHERE passage_fts MATCH :q
  AND (:lang IS NULL OR i.lang = :lang)
  AND (:include_preambles = 1 OR a.kind <> 'preambule')
ORDER BY bm25(passage_fts) ASC
LIMIT :k
"""


def _connect(db: str = DEFAULT_DB) -> sqlite3.Connection:
    """Read-only connection; mmap set for the ~430 MB database."""
    uri = "file:" + pathlib.Path(db).as_posix() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA mmap_size=268435456")
    return con


def _detect_lang(text: str) -> str:
    """Arabic script anywhere -> 'AR', else 'FR' (only used for normalisation)."""
    return "AR" if any("؀" <= ch <= "ۿ" for ch in text) else "FR"


def build_match(query: str, lang: str | None) -> str | None:
    """Turn raw user input into a safe FTS5 MATCH expression, or None."""
    query = query.translate(_ARABIC_DIGITS)
    query = norm(query, lang if lang in ("FR", "AR") else _detect_lang(query))
    # Keep only tokens with at least one letter/digit: a quoted "?"/"؟" is an
    # empty FTS5 phrase that silently matches nothing.
    tokens = [t for t in query.split() if any(ch.isalnum() for ch in t)]
    if not tokens:
        return None
    # Each token becomes a quoted FTS5 string; internal " is doubled. Tokens are
    # OR-ed (standard BM25 retrieval): AND would require every question word --
    # including "quel"/"est" -- to appear in the passage, giving 0 recall.
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)


def search(query: str, top_k: int = 10, lang: str | None = None,
           include_preambles: bool = False, db: str = DEFAULT_DB) -> list[dict]:
    """Return up to `top_k` passages, best BM25 first. Never raises.

    `kind` is one of 'article', 'preambule', 'annexe'. Preambles (visas) are
    excluded unless `include_preambles=True` — a preamble must never be cited.
    """
    try:
        if query is None or not str(query).strip():
            return []
        if top_k is None or int(top_k) <= 0:
            return []
        match = build_match(str(query), lang)
        if not match:
            return []
        con = _connect(db)
        try:
            rows = con.execute(
                _SQL,
                {"q": match, "lang": lang, "k": int(top_k),
                 "include_preambles": 1 if include_preambles else 0},
            ).fetchall()
        finally:
            con.close()
        return [
            {
                "passage_id": r[0],
                "article_id": r[1],
                "article_label": r[2],
                "article_num": r[3],
                "kind": r[4],
                "page": r[5],
                "url": r[6],
                "score": r[7],
            }
            for r in rows
        ]
    except Exception:
        return []


def main() -> int:
    # Windows consoles default to cp1252; force UTF-8 so Arabic prints cleanly.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="BM25 search over the Journal Officiel.")
    ap.add_argument("query")
    ap.add_argument("--lang", choices=["FR", "AR"], default=None)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--include-preambles", action="store_true",
                    help="include kind='preambule' passages (never citable)")
    ap.add_argument("--db", default=DEFAULT_DB)
    a = ap.parse_args()
    results = search(a.query, top_k=a.top, lang=a.lang,
                     include_preambles=a.include_preambles, db=a.db)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
