#!/usr/bin/env python3
"""run.py — execute tasks through search + answer.

    python run.py tasks.json answers.json

answers.json suit EXACTEMENT le format du sujet : une liste, un objet par id,
avec uniquement les clés  id / answer / refused / citations / passages,
et chaque citation = {"text": "<type et numéro>", "article": "<article>"}.
Tout le reste (extraits, pages, URL, points, stats) va dans answers_proof.json,
à côté, pour l'interface.

tasks.json: a list of strings, OR a list of {id, question | brief | document}.
  id = the list index (for strings) or item["id"].

Per question: passages = find(q); res = answer(q, passages).
Per document: load the file (PDF/Word/text, path relative to the task file),
  then check() -> findings. Per brief: draft(). Each result is validated and
appended. Both output files are rewritten after EACH answer, and ids already
present in answers.json are skipped (resume). One bad task never kills the run.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from collections import Counter

from src.search import search
from src.answer import answer
from src.validate import validate_entry, connect_ro, lang_of
import src.llm as llm

MAX_PASSAGE_CHARS = 1200
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME", 40 * 60))   # budget global d'une exécution (s)

SPEC_KEYS = ("id", "answer", "refused", "citations", "passages")
_DOC_EXT = (".pdf", ".docx", ".doc", ".txt", ".md", ".rtf")
_PLACEHOLDER_AR = "[يلزم التحقق]"


def _cap(text: str, n: int = MAX_PASSAGE_CHARS) -> str:
    """Truncate on a word boundary, keeping the start."""
    if len(text) <= n:
        return text
    cut = text.rfind(" ", 0, n)
    return text[:cut] if cut > 0 else text[:n]


def save_json(path: str, data, attempts: int = 5) -> bool:
    """Écrit le JSON sans jamais planter le run.

    Sous Windows, réécrire answers.json pendant que VS Code, l'antivirus ou
    OneDrive le lit donne « OSError: [Errno 22] Invalid argument ».
    On écrit d'abord un fichier temporaire, puis on le met à la place
    (os.replace, atomique), avec quelques essais espacés.
    """
    folder = os.path.dirname(os.path.abspath(path))
    for attempt in range(1, attempts + 1):
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".answers-", suffix=".tmp", dir=folder)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            return True
        except OSError as e:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            print(f"  écriture de {path} impossible ({e}), essai {attempt}/{attempts}",
                  file=sys.stderr)
            time.sleep(0.5 * attempt)
    return False


def load_tasks(path: str) -> list[tuple[object, dict]]:
    """Questions, documents et briefs. Une chaîne seule = une question."""
    if not os.path.isfile(path):
        sys.exit(f"Fichier de tâches introuvable : {path}\n"
                 f"Dossier courant : {os.getcwd()}\n"
                 "Exemples : python run.py tasks_demo.json answers.json\n"
                 "           python run.py eval/questions.json answers.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        sys.exit(f"{path} n'est pas un JSON valide : {e}")
    if isinstance(data, dict):                     # {"tasks": [...]} ou une seule tâche
        data = data.get("tasks") or data.get("questions") or [data]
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


def _task_document(raw: str, base_dir: str) -> str:
    """Texte du document d'une tâche.

    Le jury fournit `document` comme un CHEMIN (`files/d01.pdf`) relatif au
    fichier de tâches ; on accepte aussi, en repli, du texte déjà en ligne.
    Un chemin qui n'existe pas est une ERREUR (avant, la chaîne du chemin
    était analysée comme si c'était le document, et la tâche était refusée
    sans aucun message).
    """
    if not raw:
        return ""
    candidate = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
    if os.path.isfile(candidate):
        from src.document import load_document
        return load_document(candidate)
    looks_like_path = (len(raw) < 260 and "\n" not in raw
                       and raw.strip().lower().endswith(_DOC_EXT))
    if looks_like_path:
        raise FileNotFoundError(f"document introuvable : {candidate}")
    return raw


_CHECK_LABELS = {
    "FR": {"manquant": "Manquant", "contraire": "Contraire", "page": "page",
           "requirement": "Exigence", "fix": "Correctif", "source": "source"},
    "AR": {"manquant": "ناقص", "contraire": "مخالف", "page": "صفحة",
           "requirement": "المتطلب", "fix": "التصحيح", "source": "المصدر"},
}


def _render_check(findings, lang: str = "FR") -> str:
    """Rendu Markdown lisible d'une liste de findings (Manquant puis Contraire).

    Les libellés suivent la langue du document : la réponse doit être dans la
    langue de la tâche (règle du challenge).
    """
    if not findings:
        return ""
    labels = _CHECK_LABELS.get(lang, _CHECK_LABELS["FR"])
    lines = []
    for typ in ("manquant", "contraire"):
        group = [f for f in findings if f.get("type") == typ]
        if not group:
            continue
        lines.append(f"## {labels[typ]}")
        for f in group:
            lines.append(f"- **{f.get('article', '')}** ({labels['page']} {f.get('page')})")
            if f.get("requirement"):
                lines.append(f"  **{labels['requirement']} :** {f['requirement']}")
            if f.get("citation"):
                lines.append(f"  > {f['citation']}")
            if f.get("explanation"):
                lines.append(f"  {f['explanation']}")
            if f.get("fix"):
                lines.append(f"  **{labels['fix']} :** {f['fix']}")
            if f.get("url"):
                lines.append(f"  [{labels['source']}]({f['url']})")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Format du sujet : id / answer / refused / citations[{text, article}] / passages
# --------------------------------------------------------------------------

def _localize(text: str, lang: str) -> str:
    """Un brouillon arabe ne doit pas contenir de marqueurs français."""
    if lang == "AR":
        text = text.replace("[À VÉRIFIER]", _PLACEHOLDER_AR).replace("[A VERIFIER]", _PLACEHOLDER_AR)
    return text


def _split_ref(label: str) -> tuple[str, str]:
    """Repli : 'Loi n° 22-20, Art. 220' -> ('Loi n° 22-20', 'Art. 220')."""
    label = (label or "").strip()
    if "," in label:
        head, _, tail = label.rpartition(",")
        return head.strip(), tail.strip()
    return label, ""


def _spec_citation(c: dict, con) -> dict:
    """{"text": type et numéro du texte, "article": article} — rien d'autre.

    On lit les deux valeurs dans la base (v_passage) à partir du passage_id,
    plutôt que de découper une chaîne ; le découpage n'est qu'un repli.
    """
    text = article = ""
    pid = c.get("passage_id")
    if pid:
        try:
            row = con.execute(
                "SELECT citation_text, article_label FROM v_passage WHERE passage_id = ?",
                (pid,)).fetchone()
        except Exception:
            row = None
        if row:
            text, article = (row[0] or "").strip(), (row[1] or "").strip()
    if not (text and article):
        text, article = _split_ref(c.get("article", ""))
    return {"text": text, "article": article}


def to_spec(tid, entry: dict, con) -> dict:
    """Entrée riche -> entrée au format exact du sujet."""
    refused = bool(entry.get("refused"))
    citations, seen = [], set()
    if not refused:
        for c in entry.get("citations") or []:
            sc = _spec_citation(c, con)
            key = (sc["text"], sc["article"])
            if all(key) and key not in seen:
                seen.add(key)
                citations.append(sc)
    passages = [] if refused else list(
        dict.fromkeys(str(p) for p in entry.get("passages") or []))
    return {"id": tid,
            "answer": "" if refused else str(entry.get("answer") or ""),
            "refused": refused,
            "citations": citations,
            "passages": passages}


def self_check(results: list[dict], tasks: list[tuple[object, dict]]) -> list[str]:
    """Liste des écarts au format du sujet (vide = conforme)."""
    problems = []
    ids = [e.get("id") for e in results]
    want = [tid for tid, _ in tasks]
    missing = [t for t in want if t not in ids]
    dup = [i for i, n in Counter(ids).items() if n > 1]
    if missing:
        problems.append(f"ids sans réponse : {missing}")
    if dup:
        problems.append(f"ids en double : {dup}")
    for e in results:
        tid = e.get("id")
        if set(e) != set(SPEC_KEYS):
            problems.append(f"{tid}: clés {sorted(e)} (attendu {sorted(SPEC_KEYS)})")
        if not isinstance(e.get("refused"), bool):
            problems.append(f"{tid}: refused n'est pas un booléen")
        if e.get("refused") and (e.get("citations") or e.get("passages")):
            problems.append(f"{tid}: refusé mais citations/passages non vides")
        for c in e.get("citations") or []:
            if (not isinstance(c, dict) or set(c) != {"text", "article"}
                    or not c.get("text") or not c.get("article")):
                problems.append(f"{tid}: citation mal formée {c!r}")
        if not e.get("refused") and not e.get("citations"):
            problems.append(f"{tid}: réponse non refusée mais sans citation")
    return problems


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) < 3:
        sys.exit("usage: python run.py tasks.json answers.json")
    tasks_path, out_path = sys.argv[1], sys.argv[2]
    proof_path = os.path.splitext(out_path)[0] + "_proof.json"
    tasks_dir = os.path.dirname(os.path.abspath(tasks_path))   # files/ est à côté du task file

    tasks = load_tasks(tasks_path)

    # resume: keep answers already written
    results, done = [], set()
    try:
        with open(out_path, encoding="utf-8") as f:
            for e in json.load(f):
                results.append(e)
                done.add(e.get("id"))
        if done:
            print(f"reprise : {len(done)} réponse(s) déjà dans {out_path}, on les saute",
                  file=sys.stderr)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:              # fichier abîmé : on repart de zéro
        print(f"{out_path} illisible ({e}) : on repart de zéro", file=sys.stderr)
        results, done = [], set()

    proof: dict = {}                                # preuves riches, par id (pour l'interface)
    try:
        with open(proof_path, encoding="utf-8") as f:
            proof = json.load(f)
    except (OSError, ValueError):
        proof = {}

    def flush(attempts: int = 5) -> bool:
        ok = save_json(out_path, results, attempts)
        save_json(proof_path, proof, attempts)
        return ok

    con = connect_ro()
    t0 = time.time()
    try:
        for idx, (tid, task) in enumerate(tasks):
            if tid in done:
                continue
            refused = {"answer": "", "refused": True, "citations": [], "passages": []}

            if time.time() - t0 > MAX_RUNTIME:      # budget épuisé : on répond quand même
                print(f"[{idx}] id={tid} budget de temps épuisé : refus", file=sys.stderr)
                results.append(to_spec(tid, {"id": tid, **refused}, con))
                done.add(tid)
                flush()
                continue

            r0 = llm.RETRIES
            ts = time.time()
            question = (task.get("question")
                        or f"{task.get('brief', '')} {task.get('instruction', '')}".strip())
            ent_lang = lang_of(question)
            try:
                if task.get("type") == "check" or "document" in task:
                    # document fourni : un chemin (files/d01.pdf) ou, en repli, du texte
                    from src.check import check as run_check
                    document = _task_document(
                        task.get("document") or task.get("text") or "", tasks_dir)
                    if not document.strip():
                        raise ValueError("document vide (PDF scanné ? fichier illisible ?)")
                    ent_lang = lang_of(document)
                    findings = run_check(document, ent_lang, con=con,
                                         deadline=t0 + MAX_RUNTIME)
                    res = {"answer": _render_check(findings, ent_lang),
                           "refused": len(findings) == 0,
                           "citations": [{"text": f["citation"], "article": f["article"],
                                          "passage_id": f.get("passage_id"),
                                          "page": f.get("page"), "url": f.get("url")}
                                         for f in findings],
                           "passages": [f["passage_id"] for f in findings]}
                elif "question" in task:
                    res = answer(question, find(con, question, ent_lang, top_k=6))
                elif "brief" in task:
                    from src.draft import draft
                    res = draft(task["brief"], task.get("instruction", ""),
                                search=lambda q, lang, top_k=3: find(con, q, lang, top_k))
                else:
                    print(f"[{idx}] id={tid} tâche sans question/document/brief : refus",
                          file=sys.stderr)
                    res = refused
                res = dict(res)
                res["answer"] = _localize(str(res.get("answer") or ""), ent_lang)
                entry = {"id": tid, "question": question, "lang": ent_lang, **res}
                dropped, _ = validate_entry(entry, con)
                for txt in dropped:
                    print(f"[{idx}] id={tid} DROP {txt[:70]!r}", file=sys.stderr)
            except Exception as e:                      # one bad question never kills the run
                entry = {"id": tid, **refused}
                print(f"[{idx}] id={tid} ERROR {type(e).__name__}: {e}", file=sys.stderr)

            proof[str(tid)] = entry                     # version riche : extraits, pages, URL, points…
            strict = to_spec(tid, entry, con)           # version du sujet : rien d'autre
            if not strict["refused"] and not strict["citations"]:
                print(f"[{idx}] id={tid} ATTENTION : réponse sans aucune citation valide",
                      file=sys.stderr)
            retries = llm.RETRIES - r0
            results.append(strict)
            done.add(tid)
            if not flush():                             # write after each answer
                print(f"[{idx}] id={tid} pas écrit maintenant, réessai à la question "
                      "suivante (ferme answers.json dans l'éditeur)", file=sys.stderr)
            print(f"[{idx}] id={tid} refused={strict['refused']} retries={retries} "
                  f"{time.time() - ts:.2f}s", file=sys.stderr)
    finally:
        con.close()
        if not flush(attempts=10):                      # écriture finale
            backup = out_path + ".backup.json"
            save_json(backup, results)
            print(f"ÉCHEC d'écriture de {out_path} : copie dans {backup}", file=sys.stderr)

    problems = self_check(results, tasks)
    if problems:
        print("FORMAT : problèmes détectés dans la sortie :", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
    else:
        print(f"format OK : {len(results)} réponses, clés et citations conformes au sujet",
              file=sys.stderr)

    print(f"total {time.time() - t0:.2f}s ({len(results)} answers) -> {out_path} "
          f"(preuves : {proof_path})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())