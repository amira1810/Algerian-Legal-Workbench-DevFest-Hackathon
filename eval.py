#!/usr/bin/env python3
"""eval.py — mesure la qualité, sans appeler le modèle.

    python eval.py eval/questions.json answers.json [--db data/jo.db]

questions.json : [{id, lang, question, expected_article_id}, ...]

Pour chaque question :
  1. recherche : rang du bon article dans search(question, lang) (top 8)
     -> recall@5, recall@6 (= ce que run.py donne au modèle), recall@8
  2. réponse (answers.json) : refusée ? le bon article est-il dans ses passages ?
     une citation vient-elle vraiment du bon article ?
  3. tableau, scores FR / AR / total, puis les échecs classés :
       « recherche ratée » : le bon article n'était pas dans les 6 passages donnés au modèle
       « réponse ratée »   : il y était, mais le modèle a refusé ou cité autre chose
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scraping.parse import norm      # noqa: E402
from src.search import search        # noqa: E402

RUN_TOP_K = 6                         # run.py : find(..., top_k=6)
DEPTH = 8


def article_of(passage_id: str) -> str:
    """A2026002-T01-A007-1 -> A2026002-T01-A007"""
    return str(passage_id).rsplit("-", 1)[0]


def load_json(path: str, what: str):
    if not os.path.isfile(path):
        sys.exit(f"{what} introuvable : {path}")
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def citation_ok(con, expected: str, citations: list, lang: str) -> bool:
    """Une citation au moins désigne le bon article.

    Deux formats sont acceptés :
      - format du sujet : {"text": "Loi n° 23-19", "article": "Art. 45"}
        (type/numéro du texte + article, comparés au libellé de l'article attendu) ;
      - ancien format : {"text": "<citation exacte>", ...} (sous-chaîne du passage).
    """
    row = con.execute(
        "SELECT citation_text, article_label FROM v_passage WHERE article_id = ? LIMIT 1",
        (expected,)).fetchone()
    exp_text = norm(row[0], lang) if row else ""
    exp_art = norm(row[1], lang) if row else ""

    for c in citations or []:
        if not isinstance(c, dict):
            continue
        txt = c.get("text") or ""
        art = c.get("article") or ""
        # format du sujet : le couple (type/numéro, article) doit correspondre
        if exp_text and exp_art and norm(txt, lang) == exp_text and norm(art, lang) == exp_art:
            return True
        # ancien format / preuve : citation exacte dans un passage du bon article
        n = norm(txt, lang) if txt else ""
        if n and con.execute(
                "SELECT 1 FROM passage WHERE article_id = ? AND instr(norm, ?) > 0 LIMIT 1",
                (expected, n)).fetchone():
            return True
    return False


def pct(h: int, n: int) -> str:
    return f"{h}/{n} = {100 * h / n:.0f}%" if n else "-"


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Évalue recherche + réponses (sans LLM)")
    ap.add_argument("questions")
    ap.add_argument("answers", nargs="?", default=None)
    ap.add_argument("--db", default=os.path.join(_ROOT, "data", "jo.db"))
    a = ap.parse_args()

    if not os.path.isfile(a.db):
        sys.exit(f"Base introuvable : {os.path.abspath(a.db)}")
    questions = load_json(a.questions, "Fichier de questions")
    answers = {}
    if a.answers:
        for e in load_json(a.answers, "Fichier de réponses"):
            answers[str(e.get("id"))] = e

    con = sqlite3.connect("file:" + os.path.abspath(a.db).replace("\\", "/") + "?mode=ro",
                          uri=True)
    rows, stats = [], {}
    for q in questions:
        qid, lang, exp = str(q["id"]), q.get("lang", "FR"), q["expected_article_id"]
        try:
            res = search(q["question"], top_k=DEPTH, lang=lang, db=a.db)
        except Exception as e:
            print(f"  {qid}: search a planté ({type(e).__name__}: {e})", file=sys.stderr)
            res = []
        got = [r["article_id"] for r in res]
        rank = got.index(exp) + 1 if exp in got else None

        ans = answers.get(qid)
        if ans is None:
            refused, in_pass, cite = None, False, False
        else:
            refused = bool(ans.get("refused"))
            in_pass = exp in {article_of(p) for p in ans.get("passages") or []}
            cite = citation_ok(con, exp, ans.get("citations"), lang)
        good = cite or in_pass

        if not a.answers:                       # recherche seule
            verdict = "OK" if rank and rank <= RUN_TOP_K else "recherche ratée"
        elif ans is None:
            verdict = "pas de réponse"
        elif good:
            verdict = "OK"
        elif rank is None or rank > RUN_TOP_K:
            verdict = "recherche ratée"
        else:
            verdict = "réponse ratée"

        rows.append(dict(id=qid, lang=lang, rank=rank, refused=refused, in_pass=in_pass,
                         cite=cite, verdict=verdict, question=q["question"], expected=exp,
                         top=list(zip(got, [r.get("article_label", "") for r in res]))))
        for key in (lang, "TOTAL"):
            s = stats.setdefault(key, dict(n=0, r5=0, r6=0, r8=0, ok=0, cite=0, refused=0))
            s["n"] += 1
            s["r5"] += rank is not None and rank <= 5
            s["r6"] += rank is not None and rank <= RUN_TOP_K
            s["r8"] += rank is not None
            s["ok"] += good
            s["cite"] += cite
            s["refused"] += bool(refused)
    con.close()

    yn = lambda b: "-" if b is None else ("oui" if b else "non")      # noqa: E731
    print(f"{'id':<5} {'lang':<4} {'rang':>4}  {'refus':<5} {'passage':<7} {'citation':<8} verdict")
    for r in rows:
        print(f"{r['id']:<5} {r['lang']:<4} {r['rank'] or '-':>4}  {yn(r['refused']):<5} "
              f"{yn(r['in_pass']):<7} {yn(r['cite']):<8} {r['verdict']}")

    print("\n=== scores ===")
    for key in ("FR", "AR", "TOTAL"):
        if key not in stats:
            continue
        s = stats[key]
        print(f"{key:<5} recall@5 {pct(s['r5'], s['n']):<12} recall@6 {pct(s['r6'], s['n']):<12} "
              f"recall@8 {pct(s['r8'], s['n']):<12} | bonne réponse {pct(s['ok'], s['n']):<12} "
              f"citation exacte {pct(s['cite'], s['n']):<12} refus {s['refused']}")

    for kind in ("recherche ratée", "réponse ratée", "pas de réponse"):
        fails = [r for r in rows if r["verdict"] == kind]
        if not fails:
            continue
        print(f"\n=== {kind} ({len(fails)}) ===")
        for r in fails:
            print(f"\n[{r['id']} {r['lang']}] {r['question']}")
            print(f"   attendu : {r['expected']}   rang : {r['rank'] or 'absent du top 8'}")
            if kind == "recherche ratée":
                for i, (aid, label) in enumerate(r["top"][:5], 1):
                    print(f"   {i}. {aid}  {label}")
            elif kind == "réponse ratée":
                print("   le modèle a refusé" if r["refused"] else
                      "   le modèle a répondu en citant un autre article")
    return 0


if __name__ == "__main__":
    sys.exit(main())