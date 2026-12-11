#!/usr/bin/env python3
"""run.py — execute tasks through search + answer.

    python run.py tasks.json answers.json

tasks.json: a list of strings, OR a list of {id, question}.
  id = the list index (for strings) or item["id"].

Per question: passages = search(q, top_k=8); res = answer(q, passages);
validate; append. The output file is rewritten after EACH answer, and ids
already present in it are skipped (resume). One bad question never kills the run.
"""
from __future__ import annotations

import json
import sys
import time

from src.search import search
from src.answer import answer
from src.validate import validate_entry, connect_ro, lang_of
import src.llm as llm

MAX_PASSAGE_CHARS = 1200


def _cap(text: str, n: int = MAX_PASSAGE_CHARS) -> str:
    """Truncate on a word boundary, keeping the start."""
    if len(text) <= n:
        return text
    cut = text.rfind(" ", 0, n)
    return text[:cut] if cut > 0 else text[:n]


def load_tasks(path: str) -> list[tuple[object, str]]:
    data = json.load(open(path, encoding="utf-8"))
    tasks = []
    for i, item in enumerate(data):
        if isinstance(item, str):
            tasks.append((i, item))
        elif isinstance(item, dict):
            tasks.append((item.get("id", i), item["question"]))
        else:
            tasks.append((i, str(item)))
    return tasks


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) < 3:
        sys.exit("usage: python run.py tasks.json answers.json")
    tasks_path, out_path = sys.argv[1], sys.argv[2]

    tasks = load_tasks(tasks_path)

    # resume: keep answers already written
    results, done = [], set()
    try:
        for e in json.load(open(out_path, encoding="utf-8")):
            results.append(e)
            done.add(e.get("id"))
    except FileNotFoundError:
        pass

    con = connect_ro()
    t0 = time.time()
    try:
        for idx, (tid, question) in enumerate(tasks):
            if tid in done:
                continue
            r0 = llm.RETRIES
            ts = time.time()
            try:
                passages = search(question, top_k=6)
                # answer.build_user needs each passage's text, but search()
                # returns metadata only — join the text back (glue, not search()).
                ids = [p["passage_id"] for p in passages]
                if ids:
                    ph = ",".join("?" * len(ids))
                    text_of = dict(con.execute(
                        f"SELECT id, text FROM passage WHERE id IN ({ph})", ids).fetchall())
                    for p in passages:
                        p["text"] = _cap(text_of.get(p["passage_id"], ""))
                res = answer(question, passages)
                entry = {"id": tid, "question": question,
                         "lang": lang_of(question), **res}
                dropped, _ = validate_entry(entry, con)
                for txt in dropped:
                    print(f"[{idx}] id={tid} DROP {txt[:70]!r}", file=sys.stderr)
            except Exception as e:                      # one bad question never kills the run
                entry = {"id": tid, "question": question, "lang": lang_of(question),
                         "answer": "", "refused": True,
                         "citations": [], "passages": []}
                print(f"[{idx}] id={tid} ERROR {type(e).__name__}: {e}", file=sys.stderr)
            retries = llm.RETRIES - r0
            results.append(entry)
            done.add(tid)
            with open(out_path, "w", encoding="utf-8") as f:   # write after each answer
                json.dump(results, f, ensure_ascii=False, indent=2)
            print(f"[{idx}] id={tid} refused={entry['refused']} retries={retries} "
                  f"{time.time() - ts:.2f}s", file=sys.stderr)
    finally:
        con.close()

    print(f"total {time.time() - t0:.2f}s ({len(results)} answers) -> {out_path}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
