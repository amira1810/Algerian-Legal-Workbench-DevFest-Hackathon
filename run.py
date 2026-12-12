#!/usr/bin/env python3
"""run.py — execute tasks through search + answer.

    python run.py tasks.json answers.json

tasks.json: a list of strings, OR a list of {id, question | brief | document}.
  id = the list index (for strings) or item["id"].

Per question: passages = find(q); res = answer(q, passages).
Per document: load the file (PDF/Word/text, path relative to the task file),
  then check() -> findings. Per brief: draft(). Each result is validated and
appended. The output file is rewritten after EACH answer, and ids already
present in it are skipped (resume). One bad task never kills the run.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

from src.search import search
from src.answer import answer
from src.validate import validate_entry, connect_ro, lang_of
import src.llm as llm

MAX_PASSAGE_CHARS = 1200
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME", 40 * 60))   # budget global d'une exécution (s)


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
    """
    if not raw:
        return ""
    candidate = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
    if os.path.isfile(candidate):
        from src.document import load_document
        return load_document(candidate)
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


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) < 3:
        sys.exit("usage: python run.py tasks.json answers.json")
    tasks_path, out_path = sys.argv[1], sys.argv[2]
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
                if task.get("type") == "check" or "document" in task:
                    # document fourni : un chemin (files/d01.pdf) ou, en repli, du texte
                    from src.check import check as run_check
                    document = _task_document(
                        task.get("document") or task.get("text") or "", tasks_dir)
                    ent_lang = lang_of(document)
                    findings = run_check(document, ent_lang, con=con,
                                         deadline=t0 + MAX_RUNTIME)
                    res = {"answer": _render_check(findings, ent_lang),
                           "refused": len(findings) == 0,
                           "citations": [{"text": f["citation"], "article": f["article"]}
                                         for f in findings],
                           "passages": [f["passage_id"] for f in findings]}
                elif "question" in task:
                    ent_lang = lang_of(question)
                    res = answer(question, find(con, question, ent_lang, top_k=6))
                elif "brief" in task:
                    ent_lang = lang_of(question)
                    from src.draft import draft
                    res = draft(task["brief"], task.get("instruction", ""),
                                search=lambda q, lang, top_k=3: find(con, q, lang, top_k))
                else:
                    ent_lang = lang_of(question)
                    print(f"[{idx}] id={tid} tâche sans question/document/brief : refus",
                          file=sys.stderr)
                    res = refused
                entry = {"id": tid, "question": question, "lang": ent_lang, **res}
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
            if not save_json(out_path, results):          # write after each answer
                print(f"[{idx}] id={tid} pas écrit maintenant, réessai à la question "
                      "suivante (ferme answers.json dans l'éditeur)", file=sys.stderr)
            print(f"[{idx}] id={tid} refused={entry['refused']} retries={retries} "
                  f"{time.time() - ts:.2f}s", file=sys.stderr)
    finally:
        con.close()
        if not save_json(out_path, results, attempts=10):   # écriture finale
            backup = out_path + ".backup.json"
            save_json(backup, results)
            print(f"ÉCHEC d'écriture de {out_path} : copie dans {backup}", file=sys.stderr)

    print(f"total {time.time() - t0:.2f}s ({len(results)} answers) -> {out_path}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())