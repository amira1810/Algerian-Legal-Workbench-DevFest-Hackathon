import json
import re
import sqlite3
import sys
import unicodedata


# ---------------------------------------------------------------------------
# 1. Normalisation — DOIT être identique à celle utilisée pour remplir
#    la colonne passage.norm (voir CLAUDE.md). Si search.py / l'équipe
#    a déjà une fonction normalize() partagée, remplace celle-ci par un
#    import de la leur, ne garde pas deux versions différentes.
# ---------------------------------------------------------------------------

AR_ALEF = "أإآا"
AR_TA_MARBUTA = "ةه"

def normalize(text: str) -> str:
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text)
    t = t.lower()
    # retire les diacritiques (accents latins + tashkeel arabe)
    t = "".join(c for c in unicodedata.normalize("NFD", t)
                if unicodedata.category(c) != "Mn")
    # unifie les formes du alef arabe
    t = re.sub(f"[{AR_ALEF}]", "ا", t)
    # espaces multiples -> un seul espace
    t = re.sub(r"\s+", " ", t).strip()
    return t


# ---------------------------------------------------------------------------
# 2. La fonction principale, appelée par run.py pour chaque question.
# ---------------------------------------------------------------------------

def validate(answer_obj: dict, passages: list[dict]) -> dict:
    """
    answer_obj : l'objet renvoyé par answer() — contient 'citations'.
    passages   : la liste des passages (ceux envoyés au modèle),
                 chacun avec au moins {'passage_id', 'text'}.
    Retourne un nouvel objet conforme au contrat, avec seulement
    les citations réellement vérifiées.
    """
    passages_norm = [normalize(p["text"]) for p in passages]

    valid_citations = []
    for citation in answer_obj.get("citations", []):
        cit_norm = normalize(citation.get("text", ""))
        if not cit_norm:
            continue
        if any(cit_norm in p_norm for p_norm in passages_norm):
            valid_citations.append(citation)
        # sinon : citation rejetée silencieusement (résumé, invention, etc.)

    if not valid_citations:
        return {
            "id": answer_obj.get("id"),
            "answer": "",
            "refused": True,
            "citations": [],
            "passages": [],
        }

    return {
        "id": answer_obj.get("id"),
        "answer": answer_obj.get("answer", ""),
        "refused": False,
        "citations": valid_citations,
        "passages": answer_obj.get("passages", []),
    }


# ---------------------------------------------------------------------------
# 3. Utilisation en script seul : python -m src.validate answers.json
#    Relit un answers.json déjà produit et revérifie chaque citation
#    contre la vraie base de données (utile pour un contrôle a posteriori).
# ---------------------------------------------------------------------------

def _load_passage_text(db_path: str, passage_id: str) -> str | None:
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT text FROM passage WHERE id = ?", (passage_id,)
    ).fetchone()
    conn.close()
    return row[0] if row else None


def main():
    if len(sys.argv) < 2:
        print("Usage: python -m src.validate answers.json [data/jo.db]")
        sys.exit(1)

    answers_path = sys.argv[1]
    db_path = sys.argv[2] if len(sys.argv) > 2 else "data/jo.db"

    with open(answers_path, encoding="utf-8") as f:
        answers = json.load(f)

    fixed = []
    for ans in answers:
        passage_ids = ans.get("passages", [])
        passages = []
        for pid in passage_ids:
            text = _load_passage_text(db_path, pid)
            if text:
                passages.append({"passage_id": pid, "text": text})
        fixed.append(validate(ans, passages))

    with open(answers_path, "w", encoding="utf-8") as f:
        json.dump(fixed, f, ensure_ascii=False, indent=2)

    n_refused = sum(1 for a in fixed if a["refused"])
    print(f"{len(fixed)} réponses vérifiées, {n_refused} refus.")


if __name__ == "__main__":
    main()