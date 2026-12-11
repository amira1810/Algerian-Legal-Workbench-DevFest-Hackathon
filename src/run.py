
import json
import sys
import time

from src.search import search
from src.answer import answer
from src.validate import validate


def run(tasks_path: str, answers_path: str):
    with open(tasks_path, encoding="utf-8") as f:
        tasks = json.load(f)

    start = time.time()
    results = []

    # on ouvre le fichier de sortie UNE fois, en écriture
    with open(answers_path, "w", encoding="utf-8") as out:
        out.write("[\n")  # on écrit un JSON array à la main, élément par élément

        for i, task in enumerate(tasks):
            qid = task["id"]
            question = task["question"]
            lang = task.get("lang")  # si le fichier le précise

            try:
                passages = search(question, lang=lang, top_k=8)
                raw_answer = answer(question, passages)
                raw_answer["id"] = qid  # on force l'id, au cas où answer() l'oublie
                final = validate(raw_answer, passages)

            except Exception as e:
                # une erreur ne doit JAMAIS arrêter le run
                final = {
                    "id": qid,
                    "answer": "",
                    "refused": True,
                    "citations": [],
                    "passages": [],
                }
                print(f"[ERREUR] question {qid}: {e}", file=sys.stderr)

            results.append(final)

            # on écrit CETTE réponse tout de suite, pas à la fin
            out.write(json.dumps(final, ensure_ascii=False, indent=2))
            if i < len(tasks) - 1:
                out.write(",\n")
            else:
                out.write("\n")
            out.flush()  # force l'écriture disque immédiate

            elapsed = time.time() - start
            print(f"[{i+1}/{len(tasks)}] {qid} fait ({elapsed:.1f}s écoulées)")

        out.write("]\n")

    total = time.time() - start
    n_refused = sum(1 for r in results if r["refused"])
    print(f"\nTerminé : {len(results)} questions, {n_refused} refus, {total:.1f}s au total")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python run.py tasks.json answers.json")
        sys.exit(1)
    run(sys.argv[1], sys.argv[2])