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

import difflib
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


def _strip_map(text, lang="AR"):
    """norm() sans aucun blanc, + position d'origine de chaque caractère gardé."""
    out, idx = [], []
    for i, ch in enumerate(text or ""):
        for c in norm(norm_quotes(ch), lang):
            if c.isspace():
                continue
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def _snap_chars(quote, passage, lang, threshold=0.93):
    """Variante caractère : absorbe ponctuation, retours de ligne et chiffres coupés.

    Le PDF coupe parfois « 31 » en « 3 » / « 1نقطة » ou inverse les parenthèses
    en RTL ; au niveau des mots ces écarts font échouer l'alignement. On aligne
    donc les chaînes normalisées sans blancs, puis on rend le texte source exact.
    """
    q, _ = _strip_map(quote, lang)
    p, idx = _strip_map(passage, lang)
    if len(q) < 15 or len(p) < 15:
        return None

    sm = difflib.SequenceMatcher(None, q, p, autojunk=False)
    match = sm.find_longest_match(0, len(q), 0, len(p))
    if match.size < max(8, int(0.5 * len(q))):
        return None

    approx_start = max(0, match.b - match.a)
    best = (0.0, 0, 0)
    for size in (len(q), len(q) - 1, len(q) + 1, len(q) - 2, len(q) + 2):
        if size <= 0:
            continue
        low = max(0, approx_start - 3)
        high = min(len(p) - size, approx_start + 3)
        for start in range(low, high + 1):
            ratio = difflib.SequenceMatcher(
                None, q, p[start:start + size], autojunk=False).ratio()
            if ratio > best[0]:
                best = (ratio, start, start + size)
    if best[0] < threshold:
        return None
    return passage[idx[best[1]]: idx[best[2] - 1] + 1]


def snap_quote(quote, passage, lang="AR", threshold=0.82):
    """Return the exact passage substring closest to `quote`, or None.

    Models occasionally make a one-character copy error (a missing "d" before
    an apostrophe, a changed dash or parenthesis). The strict guard would then
    reject a correct quotation and force a refusal. Token alignment recovers
    the exact wording from the passage while still refusing real paraphrases:
    the returned text is always a span of the source, never model text.
    """
    q_tokens = [t for t in norm(norm_quotes(quote), lang).split() if t]
    p_original = (passage or "").split()
    p_tokens = [norm(norm_quotes(t), lang) for t in p_original]
    if len(q_tokens) < 4 or len(p_tokens) < 4:
        return _snap_chars(quote, passage, lang)

    sm = difflib.SequenceMatcher(None, q_tokens, p_tokens, autojunk=False)
    match = sm.find_longest_match(0, len(q_tokens), 0, len(p_tokens))
    if match.size < max(3, int(0.4 * len(q_tokens))):
        return _snap_chars(quote, passage, lang)

    # Align the start of the quote with the longest common block, then score a
    # few windows of approximately the same length.
    approx_start = max(0, match.b - match.a)
    best = (0.0, 0, 0)
    n = len(q_tokens)
    for size in (n, max(1, n - 1), n + 1):
        low = max(0, approx_start - 2)
        high = min(len(p_tokens) - size, approx_start + 2)
        for start in range(low, high + 1):
            window = p_tokens[start:start + size]
            ratio = difflib.SequenceMatcher(None, q_tokens, window, autojunk=False).ratio()
            if ratio > best[0]:
                best = (ratio, start, start + size)
    if best[0] < threshold:
        return _snap_chars(quote, passage, lang)
    return " ".join(p_original[best[1]:best[2]])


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