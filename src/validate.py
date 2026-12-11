#!/usr/bin/env python3
"""src/validate.py — citation validator.

    python -m src.validate answers.json [--tasks eval/questions.json] [--db data/jo.db]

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
import re
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scraping.parse import norm  # noqa: E402

DEFAULT_DB = os.path.join(_ROOT, "data", "jo.db")


# Variantes d'apostrophe / guillemet à unifier avant toute comparaison.
_QUOTE_MAP = str.maketrans({
    "’": "'", "‘": "'", "ʼ": "'", "´": "'", "`": "'",
    "“": '"', "”": '"',
})


def norm_quotes(text) -> str:
    """Unifie les variantes d'apostrophe/guillemet (’ ‘ ʼ ´ ` -> ', “ ” -> ")."""
    return str(text).translate(_QUOTE_MAP)


def norm_nows(text, lang="AR") -> str:
    """Guillemets unifiés, norm(), puis suppression de TOUS les blancs."""
    return re.sub(r"\s+", "", norm(norm_quotes(text), lang))


def citation_matches(text, passage_norm, lang="AR") -> bool:
    """True si la citation (blancs + guillemets unifiés) est une sous-chaîne de passage.norm."""
    n = norm_nows(text, lang)
    return bool(n) and n in norm_nows(passage_norm, lang)


# Même traitement côté SQL sur passage.norm : suppression des blancs (espace, \t,
# \n, \r, \f, \v, NBSP char(160)) ET unification des apostrophes/guillemets.
def _build_norm_nows_sql():
    expr = "norm"
    for a, b in (("char(32)", "''"), ("char(9)", "''"), ("char(10)", "''"),
                 ("char(13)", "''"), ("char(12)", "''"), ("char(11)", "''"),
                 ("char(160)", "''"),
                 ("char(8217)", "char(39)"), ("char(8216)", "char(39)"),
                 ("char(700)", "char(39)"), ("char(180)", "char(39)"),
                 ("char(96)", "char(39)"),
                 ("char(8220)", "char(34)"), ("char(8221)", "char(34)")):
        expr = f"replace({expr}, {a}, {b})"
    return expr


_NORM_NOWS_SQL = _build_norm_nows_sql()


def lang_of(text: str) -> str:
    """Arabic script anywhere -> 'AR', else 'FR'."""
    return "AR" if any("\u0600" <= ch <= "\u06ff" for ch in (text or "")) else "FR"


def entry_lang(entry: dict) -> str:
    lang = entry.get("lang")
    if lang in ("FR", "AR"):
        return lang
    return lang_of(entry.get("question") or entry.get("answer") or "")


def connect_ro(db: str = DEFAULT_DB) -> sqlite3.Connection:
    """Read-only SQLite connection."""
    if not os.path.isfile(db):
        sys.exit(f"Base introuvable : {os.path.abspath(db)}\n"
                 "Vérifie que data/jo.db existe, ou donne le chemin avec --db.")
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
        ok = False
        if n:
            # chemin rapide : comparaison exacte (inchangé)
            ok = con.execute(
                "SELECT 1 FROM passage WHERE instr(norm, ?) > 0 LIMIT 1", (n,)
            ).fetchone() is not None
            # repli (seulement si l'exact échoue) : ignorer les blancs des deux côtés
            if not ok:
                nws = norm_nows(txt, lang)
                ok = bool(nws) and con.execute(
                    f"SELECT 1 FROM passage WHERE instr({_NORM_NOWS_SQL}, ?) > 0 LIMIT 1",
                    (nws,),
                ).fetchone() is not None
        if ok:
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


def task_ids(path: str) -> list:
    """Ids attendus, comme run.py : item["id"] ou l'index pour une chaîne seule."""
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("tasks") or data.get("questions") or [data]
    return [it.get("id", i) if isinstance(it, dict) else i for i, it in enumerate(data)]


def main() -> int:
    import argparse
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Vérifie et nettoie answers.json")
    ap.add_argument("answers")
    ap.add_argument("db_pos", nargs="?", help=argparse.SUPPRESS)   # ancien usage : answers.json db
    ap.add_argument("--db", default=None)
    ap.add_argument("--tasks", default=None,
                    help="fichier de tâches : vérifie qu'aucune question ne manque")
    args = ap.parse_args()
    path = args.answers
    db_path = args.db or args.db_pos or DEFAULT_DB
    if not os.path.isfile(path):
        sys.exit(f"Fichier de réponses introuvable : {path}")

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

    missing_tasks = []
    if a_tasks := args.tasks:
        if not os.path.isfile(a_tasks):
            sys.exit(f"Fichier de tâches introuvable : {a_tasks}")
        have = {str(x) for x in ids}
        missing_tasks = [t for t in task_ids(a_tasks) if str(t) not in have]
        if missing_tasks:
            print(f"ERROR: {len(missing_tasks)} tâche(s) sans réponse : {missing_tasks}",
                  file=sys.stderr)

    valid = sum(1 for a in answers if not a.get("refused"))
    print(f"total={len(answers)} valid={valid} dropped={dropped_total} "
          f"forced_refusals={forced_total}")

    if missing or dups or missing_tasks:
        if missing:
            print(f"ERROR: missing id at indices {missing}", file=sys.stderr)
        if dups:
            print(f"ERROR: duplicate id(s) {dups}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())