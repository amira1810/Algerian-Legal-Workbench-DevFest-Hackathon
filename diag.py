#!/usr/bin/env python3
"""diag.py — pourquoi une question est refusée ? (ne modifie rien)

    python diag.py q02                      # une question de eval/questions.json
    python diag.py "Ta question libre ?"

Affiche : le modèle utilisé, les passages envoyés au modèle, la réponse BRUTE du
modèle, puis ce que answer() en fait.
"""
import json, os, sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import src.llm as llm                       # charge aussi le .env
from src.answer import SYSTEM, build_user, answer
from src.validate import connect_ro, lang_of
from run import find

arg = sys.argv[1] if len(sys.argv) > 1 else "q02"
question = arg
if os.path.isfile("eval/questions.json"):
    for q in json.load(open("eval/questions.json", encoding="utf-8")):
        if q["id"] == arg:
            question = q["question"]

print("LLM            =", os.environ.get("LLM") or f"(vide -> défaut {llm.DEFAULT})")
print("OPENAI_BASE_URL=", os.environ.get("OPENAI_BASE_URL"))
print("QUESTION       =", question)

con = connect_ro()
passages = find(con, question, lang_of(question), top_k=6)
print(f"\n--- {len(passages)} passages envoyés au modèle ---")
for p in passages:
    print(f"{p['passage_id']}  {p['article_label'][:60]}  ({len(p['text'])} car.)")
    print("    ", p["text"][:160].replace("\n", " "))

raw = llm.chat(SYSTEM, build_user(question, passages), temperature=0)
print("\n--- réponse BRUTE du modèle ---")
print(raw)
print("\n--- résultat de answer() ---")
print(json.dumps(answer(question, passages), ensure_ascii=False, indent=2))