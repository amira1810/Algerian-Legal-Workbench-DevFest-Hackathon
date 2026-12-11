#!/usr/bin/env python3
"""run.py — execute tasks through search + answer.

    python run.py tasks.json answers.json

tasks.json: a list of strings, OR a list of {id, question | brief | document}.
  id = the list index (for strings) or item["id"].

Per question: passages = find(q); res = answer(q, passages). Per brief: draft().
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


def load_tasks(path: str) -> list[tuple[object, dict]]:
    """Questions, documents et briefs. Une chaîne seule = une question."""
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    tasks = []
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            item = {"question": str(item)}
        tasks.append((item.get("id", i), item))
    return tasks


def find(con, query: str, lang: str | None = None, top_k: int = 8) -> list[dict]:
    """search() + le texte et la référence complète (loi + article) de chaque passage."""
    passages = search(query, top_k=top_k, lang=lang)
    ids = [p["passage_id"] for p in passages]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = con.execute(
        "SELECT passage_id, text, citation_text, article_label FROM v_passage "
        f"WHERE passage_id IN ({marks})", ids).fetchall()
    info = {r[0]: r[1:] for r in rows}
    for p in passages:
        text, law, article = info[p["passage_id"]]
        p["text"] = _cap(text)
        p["article_label"] = f"{law}, {article}"
    return passages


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
        for idx, (tid, task) in enumerate(tasks):
            if tid in done:
                continue
            r0 = llm.RETRIES
            ts = time.time()
            question = (task.get("question")
                        or f"{task.get('brief', '')} {task.get('instruction', '')}".strip())
            refused = {"answer": "", "refused": True, "citations": [], "passages": []}
            try:
                if "question" in task:
                    res = answer(question, find(con, question, lang_of(question), top_k=6))
                elif "brief" in task:
                    from src.draft import draft
                    res = draft(task["brief"], task.get("instruction", ""),
                                search=lambda q, lang, top_k=3: find(con, q, lang, top_k))
                else:
                    print(f"[{idx}] id={tid} DOCUMENT : pas encore géré", file=sys.stderr)
                    res = refused
                entry = {"id": tid, "question": question, "lang": lang_of(question), **res}
                dropped, _ = validate_entry(entry, con)
                for txt in dropped:
                    print(f"[{idx}] id={tid} DROP {txt[:70]!r}", file=sys.stderr)
            except Exception as e:                      # one bad question never kills the run
                entry = {"id": tid, **refused}
                print(f"[{idx}] id={tid} ERROR {type(e).__name__}: {e}", file=sys.stderr)
            entry.pop("question", None)                 # hors du format demandé
            entry.pop("lang", None)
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