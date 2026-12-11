#!/usr/bin/env python3
"""src/validate.py — citation validator.

    python -m src.validate answers.json [db]

For every citation, normalise its text with scraping.parse.norm and check that it
is a substring of some passage.norm (full scan, ~50 ms — acceptable). Citations
that are not found are dropped and logged.

Rules:
  - every task id present exactly once (exit 1 on missing / duplicate id)
  - refused=true  => citations == []
  - refused=false => at least one valid citation, else force refused=true
  - answer language must match question language (FR/AR) — warn only, never fail
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scraping.parse import norm  # noqa: E402

DEFAULT_DB = os.path.join(_ROOT, "data", "jo.db")


def lang_of(text: str) -> str:
    """Arabic script anywhere -> 'AR', else 'FR'."""
    return "AR" if any("؀" <= ch <= "ۿ" for ch in (text or "")) else "FR"


def entry_lang(entry: dict) -> str:
    lang = entry.get("lang")
    if lang in ("FR", "AR"):
        return lang
    return lang_of(entry.get("question") or entry.get("answer") or "")


def connect_ro(db: str = DEFAULT_DB) -> sqlite3.Connection:
    """Read-only SQLite connection."""
    uri = "file:" + os.path.abspath(db).replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA mmap_size=268435456")
    return con


def validate_entry(entry: dict, con: sqlite3.Connection) -> tuple[list[str], bool]:
    """Validate one answer entry in place. Returns (dropped_texts, forced_refusal)."""
    lang = entry_lang(entry)

    valid, dropped = [], []
    for c in entry.get("citations") or []:
        txt = c.get("text") if isinstance(c, dict) else None
        n = norm(txt, lang) if txt else ""
        if n and con.execute(
            "SELECT 1 FROM passage WHERE instr(norm, ?) > 0 LIMIT 1", (n,)
        ).fetchone():
            valid.append(c)
        else:
            dropped.append(txt or "")
    entry["citations"] = valid

    forced = False
    if entry.get("refused"):
        entry["citations"] = []                 # refused => no citations
    elif not entry["citations"]:                # cannot cite => must refuse
        entry["refused"] = True
        entry["citations"] = []
        forced = True

    # language check (warn only)
    if entry.get("answer") and lang_of(entry["answer"]) != lang:
        print(f"  WARN id={entry.get('id')} answer lang {lang_of(entry['answer'])} "
              f"!= question lang {lang}", file=sys.stderr)
    return dropped, forced


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) < 2:
        sys.exit("usage: python -m src.validate answers.json [db]")
    path = sys.argv[1]
    db_path = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_DB

    answers = json.load(open(path, encoding="utf-8"))
    if isinstance(answers, dict):
        answers = [answers]

    ids = [a.get("id") for a in answers]
    missing = [i for i, x in enumerate(ids) if x in (None, "")]
    dups = sorted({x for x in ids if x not in (None, "") and ids.count(x) > 1})

    con = connect_ro(db_path)
    dropped_total, forced_total = 0, 0
    try:
        for a in answers:
            dropped, forced = validate_entry(a, con)
            dropped_total += len(dropped)
            forced_total += 1 if forced else 0
            for txt in dropped:
                print(f"  DROP id={a.get('id')} citation not in corpus: {txt[:90]!r}",
                      file=sys.stderr)
    finally:
        con.close()

    # persist cleaned answers (idempotent)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(answers, f, ensure_ascii=False, indent=2)

    valid = sum(1 for a in answers if not a.get("refused"))
    print(f"total={len(answers)} valid={valid} dropped={dropped_total} "
          f"forced_refusals={forced_total}")

    if missing or dups:
        if missing:
            print(f"ERROR: missing id at indices {missing}", file=sys.stderr)
        if dups:
            print(f"ERROR: duplicate id(s) {dups}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
