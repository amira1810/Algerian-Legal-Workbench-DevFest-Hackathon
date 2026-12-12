#!/usr/bin/env python3
"""search.py — BM25 retrieval over data/jo.db (read-only).

Usage:
    python src/search.py --lang FR --top 5 "delai de recours"
    python src/search.py --lang AR --top 5 "قرار"
    python src/search.py --include-preambles "قرار"   # keep kind='preambule'
    python src/search.py --min-score -20 "..."         # relevance gate (off by default)

`min_score` is a caller-supplied relevance floor; it defaults to None (gate off).
A fixed floor is not safe by default (garbage like "the of and" scores more
negative than answerable questions), so the refuse/accept decision is left to the
answer layer / validator, which can see the passage text.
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
  AND (:include_annexes = 1 OR a.kind <> 'annexe')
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
    return "AR" if any("\u0600" <= ch <= "\u06ff" for ch in text) else "FR"


def build_match(query: str, lang: str | None) -> str | None:
    """Turn raw user input into a safe FTS5 MATCH expression, or None."""
    query = query.translate(_ARABIC_DIGITS)
    nlang = lang if lang in ("FR", "AR") else _detect_lang(query)
    query = norm(query, nlang)
    # Keep only tokens with at least one letter/digit: a quoted "?"/"؟" is an
    # empty FTS5 phrase that silently matches nothing.
    tokens = [t for t in query.split() if any(ch.isalnum() for ch in t)]
    if not tokens:
        return None
    # OR-ed (standard BM25 retrieval): AND would require every question word to
    # appear in the passage, giving 0 recall on natural questions. Function
    # words carry near-zero IDF under BM25, so they are left in place.
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)


def search(query: str, top_k: int = 10, lang: str | None = None,
           include_preambles: bool = False, include_annexes: bool = False,
           min_score: float | None = None, db: str = DEFAULT_DB) -> list[dict]:
    """Return up to `top_k` passages, best BM25 first. Never raises.

    Only `kind = 'article'` passages are citable by default (CLAUDE.md rule):
    preambules and annexes are excluded unless their flag is set. Annexes are
    tariff tables and lists, not legal articles.

    `min_score` is an optional relevance gate: if the best bm25 score is worse
    (greater) than the floor, return [] — FTS5 bm25 is negative, more-negative
    = better. Default None (gate off).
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
                 "include_preambles": 1 if include_preambles else 0,
                 "include_annexes": 1 if include_annexes else 0},
            ).fetchall()
        finally:
            con.close()
        if not rows:
            return []
        if min_score is not None and rows[0][7] > min_score:
            return []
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
    except Exception as e:                      # jamais d'exception, mais on trace l'erreur
        print(f"search: {type(e).__name__}: {e}", file=sys.stderr)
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
    ap.add_argument("--include-annexes", action="store_true",
                    help="include kind='annexe' passages (tables/listes, never citable)")
    ap.add_argument("--min-score", type=float, default=None,
                    help="optional relevance gate: refuse if best bm25 > this floor")
    ap.add_argument("--db", default=DEFAULT_DB)
    a = ap.parse_args()
    results = search(a.query, top_k=a.top, lang=a.lang,
                     include_preambles=a.include_preambles,
                     include_annexes=a.include_annexes,
                     min_score=a.min_score, db=a.db)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())