#!/usr/bin/env python3
"""
src/answer.py : FICHE 2, le générateur.
Question + passages (déjà triés)  ->  un objet JSON avec réponse + citations.
Ne touche jamais la base de données.

    from src.answer import answer
    data = answer("Quel est le délai de recours ?", passages)

Démo (depuis la racine legal-workbench/) :
    python -m src.answer --demo
    -> lit fixtures/passages.json, écrit answers_demo.json
"""
import argparse, json, os, re, sqlite3, sys

from scraping.parse import norm
from src.llm import chat
from src.validate import norm_nows, norm_quotes, snap_quote

SYSTEM = """Tu es un assistant juridique. Tu reponds UNIQUEMENT a partir des PASSAGES fournis.
1. Si la reponse n est pas dans les passages : "refused": true et "citations": [].
2. Reponds dans la langue de la question (arabe ou francais).
3. Chaque phrase doit etre appuyee par une citation copiee MOT POUR MOT depuis un passage.
4. N invente jamais un numero d article, une date ou un chiffre.
5. Une a trois phrases maximum.
6. Si les passages ne repondent pas a la question, ne dis pas "les textes ne precisent pas" : mets "refused": true.
7. Pas de renvois du type [1] ou [3] dans "answer". Pour une question en arabe, aucune phrase en francais dans "answer".
8. Une citation est UN SEUL extrait CONTIGU : ne fusionne pas des elements non adjacents (elements numerotes, paragraphes intercalaires) ; si l extrait est long, cite une seule phrase exacte.
Sortie : un seul objet JSON, sans texte autour, sans balises Markdown, de la forme :
{"answer": "...", "refused": false, "citations": [{"text": "copie exacte", "article": "libelle de l article"}], "passages": ["passage_id"]}"""

ARABIC = re.compile(r"[\u0600-\u06FF]")
REFS = re.compile(r"\s*\[\d+(?:\s*[,-]\s*\d+)*\]")   # « [4] », « [1, 3] »
# réponse qui dit « ce n'est pas dans les textes » : c'est un refus, même avec une citation
NO_INFO = re.compile(
    r"ne (?:pr[ée]cisent|mentionnent|contiennent|comportent|indiquent|permettent) pas"
    r"|ne (?:pr[ée]cise|mentionne|contient|comporte|indique) pas"
    r"|n['’]est pas (?:mentionn|pr[ée]cis|indiqu)|ne figure pas|aucune information"
    r"|لم (?:تذكر|يذكر|تحدد|يحدد|تتضمن|يتضمن|تنص|ينص|يرد|ترد)"
    r"|لا (?:تتضمن|يتضمن|تذكر|يذكر|تحدد|تنص|توجد|يوجد)|غير (?:مذكور|محدد)", re.I)


def says_no_info(ans):
    """True si la réponse commence par dire que l'info n'est pas dans les passages."""
    return bool(NO_INFO.search(ans.split(".")[0][:160]))


def vide():
    return {"answer": "", "refused": True, "citations": [], "passages": []}


def build_user(question, passages):
    bloc = "\n\n".join(
        f"[{i}] {p['article_label']} (page {p['page']})\n{p['text']}"
        for i, p in enumerate(passages, 1))
    msg = f"QUESTION:\n{question}\n\nPASSAGES:\n{bloc}"
    if ARABIC.search(question):                      # piège 4 : mélange des langues
        msg += "\n\nLa réponse doit être en arabe."
    return msg


def parse(raw):
    raw = re.sub(r"```(?:json)?", "", raw).strip()  # piège 3 : balises Markdown
    return json.loads(raw[raw.find("{"): raw.rfind("}") + 1])


def answer(question, passages):
    passages = (passages or [])[:8]
    if not question or not passages:
        return vide()
    try:
        data = parse(chat(SYSTEM, build_user(question, passages), temperature=0))
    except Exception as e:                           # test 4 : zéro exception
        print(f"(erreur LLM/JSON : {e})", file=sys.stderr)
        return vide()
    if not isinstance(data, dict) or data.get("refused") is True:
        return vide()

    # garde-fou : une citation doit exister mot pour mot dans un passage
    lang = "AR" if ARABIC.search(question) else "FR"
    citations, ids = [], []
    for c in data.get("citations") or []:
        txt = (c.get("text") or "").strip().strip('"«»“”') if isinstance(c, dict) else ""
        if len(txt) < 5:
            continue
        ntxt = norm(norm_quotes(txt), lang)          # guillemets unifiés + normalisation
        p = next((p for p in passages
                  if ntxt and ntxt in norm(norm_quotes(p["text"]), lang)), None)
        if p is None:                                # repli : blancs + guillemets unifiés
            nws = norm_nows(txt, lang)
            p = next((p for p in passages if nws and nws in norm_nows(p["text"], lang)), None)
        if p is None:                                # petite faute de copie : on réaligne
            for cand in passages:
                snapped = snap_quote(txt, cand["text"], lang)
                if snapped:
                    p, txt = cand, snapped
                    break
        if p is None:
            continue                                 # piège 1 : le modèle a résumé
        if any(c["passage_id"] == p["passage_id"] and c["text"] == txt
               for c in citations):
            continue                                 # même extrait cité deux fois
        citations.append({                            # libellé et source réels, pas inventés
            "text": txt,
            "article": p["article_label"],
            "passage_id": p["passage_id"],
            "page": p.get("page"),
            "url": p.get("url", ""),
        })
        if p["passage_id"] not in ids:
            ids.append(p["passage_id"])

    ans = REFS.sub("", str(data.get("answer") or "")).strip()
    if not citations or not ans or says_no_info(ans):
        return vide()
    return {"answer": ans, "refused": False, "citations": citations, "passages": ids}


# ---------------------------------------------------------------- démo
DEMO_QUESTIONS = [
    "Quel est l'objet de ce texte ?",
    "Quel est le délai prévu ?",
    "Qui est chargé de l'exécution de ce texte ?",
    "Quelles sont les conditions à remplir ?",
    "Quelle est la date d'entrée en vigueur ?",
    "Quelles sanctions sont prévues ?",
    "quelle heure est-il ?",                         # test 2 : doit refuser
    "Qui a gagné la coupe du monde 2022 ?",          # hors sujet : doit refuser
    "ما هو موضوع هذا النص ؟",                         # test 3 : arabe
    "من المكلف بتنفيذ هذا النص ؟",
]


def fixtures_from_db(db_path, out_path, n=8):
    """Si tu bloques : copie huit lignes depuis jo.db dans fixtures/passages.json."""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    rows = db.execute("SELECT passage_id, article_label, citation_text, page, text "
                      "FROM v_passage WHERE lang = 'FR' ORDER BY passage_id LIMIT ?", (n,)).fetchall()
    ps = [{"passage_id": r["passage_id"],
           "article_label": f"{r['citation_text']}, {r['article_label']}",
           "page": r["page"], "text": r["text"]} for r in rows]
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(ps, f, ensure_ascii=False, indent=2)
    return ps


def check(res, passages):
    """Vérifie le contrat : clés présentes + citations présentes dans un passage, après normalisation (test 5)."""
    assert set(res) == {"answer", "refused", "citations", "passages"}
    if res["refused"]:
        assert res["citations"] == []
    for c in res["citations"]:
        lang = "AR" if ARABIC.search(c["text"]) else "FR"
        assert any(norm(c["text"], lang) in norm(p["text"], lang) for p in passages), "citation inventée"


def demo(fixtures, db_path, out_path):
    if os.path.exists(fixtures):
        with open(fixtures, encoding="utf-8") as f:
            passages = json.load(f)
    elif os.path.exists(db_path):
        print(f"{fixtures} absent -> je le crée depuis {db_path}")
        passages = fixtures_from_db(db_path, fixtures)
    else:
        sys.exit(f"Ni {fixtures} ni {db_path} : ajoute des passages d'abord.")
    if not passages:
        sys.exit("Aucun passage trouvé.")

    results = []
    for q in DEMO_QUESTIONS:
        res = answer(q, passages)
        check(res, passages)
        results.append({"question": q, **res})
        etat = "REFUS" if res["refused"] else f"{len(res['citations'])} citation(s)"
        print(f"[{etat:>14}] {q}\n                 {res['answer'][:100]}")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    ok = sum(not r["refused"] for r in results)
    print(f"\n{len(results)} JSON valides, {ok} réponses, {len(results) - ok} refus -> {out_path}")


def main():
    ap = argparse.ArgumentParser(description="Fiche 2 : générateur de réponse")
    ap.add_argument("question", nargs="?", help="question (avec --passages)")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--passages", default=os.path.join("fixtures", "passages.json"))
    ap.add_argument("--db", default=os.path.join("data", "jo.db"))
    ap.add_argument("--out", default="answers_demo.json")
    a = ap.parse_args()
    if a.demo:
        demo(a.passages, a.db, a.out)
    elif a.question:
        with open(a.passages, encoding="utf-8") as f:
            print(json.dumps(answer(a.question, json.load(f)), ensure_ascii=False, indent=2))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()