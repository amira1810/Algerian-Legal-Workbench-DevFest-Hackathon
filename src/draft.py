"""
src/draft.py : génération d'un document à partir d'un « brief ».

    from src.draft import draft
    result = draft(brief, instruction)

Étapes : plan -> recherche par point -> rédaction -> vérification des citations.
Deux appels au modèle par document. La base est lue seulement.

Essai (depuis legal-workbench/) :
    python -m src.draft --brief "..." --instruction "..."
"""
import argparse, json, re, sys

from scraping.parse import norm
from src.llm import chat
from src.search import search as bm25_search
from src.validate import connect_ro, lang_of

MAX_POINTS = 6
MAX_CHARS = 10000          # total des passages envoyés au modèle
MAX_PASSAGE_CHARS = 1200

PLAN_SYSTEM = """Tu prepares la redaction d un document juridique algerien.
A partir du BRIEF et de la CONSIGNE, liste les 3 a 6 points juridiques que le document doit couvrir.
Pour chaque point, donne des mots-cles de recherche dans la langue indiquee.
Sortie : un seul objet JSON :
{"points": [{"point": "...", "query": "mots cles"}]}"""

WRITE_SYSTEM = """Tu rediges un document a partir du BRIEF, de la CONSIGNE et des PASSAGES.
1. Les obligations et droits viennent UNIQUEMENT des PASSAGES.
2. Chaque clause qui impose une obligation ou donne un droit a "obligation": true et au moins une source,
   avec "quote" copiee MOT POUR MOT depuis le passage.
3. N invente jamais un article, une duree, un montant ou une date.
   Pour une information absente du brief, ecris des crochets, par exemple [a completer].
4. N utilise que les passages qui concernent vraiment le sujet du brief.
5. Redige dans la langue indiquee.
6. Si les passages ne permettent pas de rediger ce document : "refused": true.
Sortie : un seul objet JSON :
{"refused": false, "title": "...", "clauses": [{"heading": "...", "text": "...", "obligation": true,
 "sources": [{"passage": "P1", "quote": "..."}]}]}"""

LABELS = {
    "FR": {"source": "Source", "check": "[À VÉRIFIER : aucune source vérifiée]", "language": "français"},
    "AR": {"source": "المصدر", "check": "[يجب التحقق: لا يوجد مصدر مؤكد]", "language": "arabe"},
}


def refusal():
    return {"answer": "", "refused": True, "citations": [], "passages": []}


def find(query, lang, top_k=3):
    """search() de l'équipe + le texte et la référence (loi, article) lus dans jo.db."""
    found = bm25_search(query, top_k=top_k, lang=lang)
    if not found:
        return []
    ids = [p["passage_id"] for p in found]
    con = connect_ro()
    try:
        rows = con.execute(
            "SELECT passage_id, text, citation_text, article_label FROM v_passage "
            f"WHERE passage_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    finally:
        con.close()
    info = {r[0]: r[1:] for r in rows}
    for p in found:
        text, law, article = info[p["passage_id"]]
        p["text"] = text[:MAX_PASSAGE_CHARS]
        p["article_label"] = f"{law}, {article}"
    return found


def ask(system, user):
    raw = chat(system, user, temperature=0)
    data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    if not isinstance(data, dict):
        raise ValueError("réponse du modèle inattendue")
    return data


def collect(points, lang, search):
    """Prend les passages à tour de rôle, pour que chaque point soit servi."""
    found = [search(p.get("query") or p.get("point", ""), lang, top_k=3) for p in points]
    passages, seen, size = [], set(), 0
    for rank in range(3):
        for results in found:
            if rank < len(results):
                p = results[rank]
                if p["passage_id"] not in seen and size + len(p["text"]) <= MAX_CHARS:
                    seen.add(p["passage_id"])
                    passages.append(p)
                    size += len(p["text"])
    return passages


def checked_quote(quote, passage, lang):
    """La citation si elle se trouve dans le passage (même normalisation que validate.py)."""
    quote = str(quote).strip().strip('"«»“”')
    n = norm(quote, lang)
    if len(n) < 10 or n not in norm(passage["text"], lang):
        return None
    return quote


def draft(brief, instruction="", search=None, steps=None):
    """Même format de sortie que answer(). `steps` (liste) reçoit la trace du travail."""
    search = search or find
    steps = [] if steps is None else steps
    lang = lang_of(f"{brief} {instruction}")
    words = LABELS[lang]
    request = f"LANGUE : {words['language']}\nBRIEF :\n{brief}\n\nCONSIGNE :\n{instruction}"
    try:
        points = ask(PLAN_SYSTEM, request).get("points", [])[:MAX_POINTS]
        steps.append({"step": "plan", "points": points})

        passages = collect(points, lang, search)
        steps.append({"step": "search", "passages": [p["passage_id"] for p in passages]})
        if not passages:
            return refusal()

        numbered = {f"P{i}": p for i, p in enumerate(passages, 1)}
        block = "\n\n".join(f"[{k}] {p['article_label']}\n{p['text']}" for k, p in numbered.items())
        data = ask(WRITE_SYSTEM, f"{request}\n\nPASSAGES :\n{block}")
        if data.get("refused") is True:
            return refusal()

        parts, citations, ids, unverified = [str(data.get("title", "")).strip()], [], [], 0
        for number, clause in enumerate(data.get("clauses", []), 1):
            labels = []
            for source in clause.get("sources") or []:
                passage = numbered.get(str(source.get("passage", "")).strip("[] "))
                quote = passage and checked_quote(source.get("quote", ""), passage, lang)
                if not quote:
                    continue
                citation = {"text": quote, "article": passage["article_label"]}
                if citation not in citations:
                    citations.append(citation)
                if passage["passage_id"] not in ids:
                    ids.append(passage["passage_id"])
                if passage["article_label"] not in labels:
                    labels.append(passage["article_label"])
            text = f"{number}. {clause.get('heading', '')}\n{clause.get('text', '')}"
            if labels:
                text += f"\n({words['source']} : {' ; '.join(labels)})"
            elif clause.get("obligation", True):
                text += f"\n{words['check']}"
                unverified += 1
            parts.append(text)
        steps.append({"step": "check", "citations": len(citations), "unverified": unverified})

        if not citations:
            return refusal()
        return {"answer": "\n\n".join(p for p in parts if p), "refused": False,
                "citations": citations, "passages": ids}
    except Exception as e:
        print(f"(erreur pendant la rédaction : {e})", file=sys.stderr)
        steps.append({"step": "error", "message": str(e)})
        return refusal()


def main():
    ap = argparse.ArgumentParser(description="Rédiger un document sourcé")
    ap.add_argument("--brief", required=True)
    ap.add_argument("--instruction", default="")
    ap.add_argument("--out", default="draft_demo.json")
    a = ap.parse_args()
    steps = []
    result = draft(a.brief, a.instruction, steps=steps)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({**result, "steps": steps}, f, ensure_ascii=False, indent=2)
    print(f"refused={result['refused']}, {len(result['citations'])} citation(s) -> {a.out}")


if __name__ == "__main__":
    main()