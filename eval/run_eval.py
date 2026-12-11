#!/usr/bin/env python3
"""run_eval.py — recall@k for the BM25 search (src/search.py).

    python eval/run_eval.py
    python eval/run_eval.py --top 5
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from search import search  # noqa: E402


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="recall@k for the JO search.")
    ap.add_argument("--questions", default=os.path.join(_ROOT, "eval", "questions.json"))
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--db", default=os.path.join(_ROOT, "data", "jo.db"))
    a = ap.parse_args()

    questions = json.load(open(a.questions, encoding="utf-8"))
    per_lang: dict[str, list[int]] = {}
    misses = []

    for q in questions:
        lang = q["lang"]
        expected = q["expected_article_id"]
        res = search(q["question"], top_k=a.top, lang=lang, db=a.db)
        got_ids = [r["article_id"] for r in res]
        hit = expected in got_ids

        stat = per_lang.setdefault(lang, [0, 0])
        stat[1] += 1
        if hit:
            stat[0] += 1
        else:
            misses.append({
                "id": q["id"],
                "lang": lang,
                "question": q["question"],
                "expected": expected,
                "returned_ids": got_ids,
                "returned_labels": [r["article_label"] for r in res],
            })

    total_hit = sum(v[0] for v in per_lang.values())
    total = sum(v[1] for v in per_lang.values())

    print(f"=== recall@{a.top} ===")
    for lang in ("FR", "AR"):
        if lang in per_lang:
            h, n = per_lang[lang]
            print(f"  {lang}: {h}/{n} = {h / n:.3f}")
    print(f"  global: {total_hit}/{total} = {total_hit / total:.3f}")

    print(f"\n=== misses ({len(misses)}) ===")
    if not misses:
        print("  (none)")
    for m in misses:
        print(f"\n  [{m['id']} {m['lang']}] {m['question']}")
        print(f"    expected : {m['expected']}")
        print(f"    returned : {list(zip(m['returned_ids'], m['returned_labels']))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
