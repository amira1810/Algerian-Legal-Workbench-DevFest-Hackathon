#!/usr/bin/env python3
"""src/draft.py — rédaction d'un brouillon ancré dans le corpus (fiche 3).

    from src.draft import draft
    res = draft("Contrat de travail à durée indéterminée (CDI)",
                "Poste : Développeur web. Lieu : Oran. Essai : 6 mois.")
    # res = {"answer", "refused", "citations", "passages", "points", "stats"}

Même contrat de sortie que `src.answer` :
    {"answer": "<Markdown>", "refused": false,
     "citations": [{"text": ..., "article": ..., "passage_id": ..., "page": ..., "url": ...}],
     "passages": ["passage_id", ...]}

Aucune règle de droit n'est inventée : chaque citation doit exister mot pour mot
dans un passage récupéré, sinon le brouillon est refusé.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys

from scraping.parse import norm
from src.llm import chat
from src.search import search as default_search
from src.validate import DEFAULT_DB, norm_nows, norm_quotes, snap_quote

SYSTEM = """Tu es un juriste algérien. Tu rédiges un brouillon de document juridique
à partir des PASSAGES fournis.

Règles :
1. Structure le document en articles numérotés, en Markdown simple (## Article 1 ...).
2. Chaque règle de droit doit être appuyée par une citation copiée MOT POUR MOT
   depuis un passage fourni.
3. N'invente jamais un numéro d'article, une date ou un chiffre.
4. Si un point du brief n'est pas appuyé par les PASSAGES, ne l'invente pas :
   écris la mention "[À VÉRIFIER]" à la place de la règle de droit.
5. Si les passages ne permettent pas de rédiger le document demandé :
   "refused": true et "citations": [].
6. Rédige dans la langue demandée (français ou arabe), sans mélanger les langues.
7. Sortie : un seul objet JSON, sans texte autour, sans balises Markdown, de la forme :
{"answer": "## Article 1 ...\\n...", "refused": false,
 "citations": [{"text": "copie exacte", "article": "libellé de l article"}],
 "passages": ["passage_id"]}"""

SYSTEM_PLAN = """Tu es un juriste algérien. À partir du TYPE DE DOCUMENT et du BRIEF,
liste les points/obligations que le document doit traiter (3 à 6 points courts).
Chaque point doit être une règle ou une clause à vérifier, pas une phrase de style.
N'invente aucune règle de droit : les points servent seulement à guider la recherche.
Sortie : un seul objet JSON {"points": ["...", "..."]}, sans texte autour,
sans balises Markdown. Écris les points dans la langue demandée."""

ARABIC = re.compile(r"[؀-ۿ]")


def _vide():
    return {"answer": "", "refused": True, "citations": [], "passages": [],
            "points": [], "stats": {"passages": 0, "citations": 0, "points": 0}}


def _parse(raw: str) -> dict:
    raw = re.sub(r"```(?:json)?", "", raw).strip()
    return json.loads(raw[raw.find("{"): raw.rfind("}") + 1])


def _load_passages(query: str, lang: str = "FR", top_k: int = 8,
                   search_fn=None) -> list[dict]:
    """search() + texte et libellé complet, comme run.find (lecture seule)."""
    passages = (search_fn or default_search)(query, top_k=top_k, lang=lang)
    if not passages:
        return []
    ids = [p["passage_id"] for p in passages]
    marks = ",".join("?" * len(ids))
    uri = "file:" + DEFAULT_DB.replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        rows = con.execute(
            "SELECT passage_id, text, citation_text, article_label FROM v_passage "
            f"WHERE passage_id IN ({marks})", ids).fetchall()
    finally:
        con.close()
    info = {r[0]: r[1:] for r in rows}
    for p in passages:
        text, law, article = info.get(p["passage_id"], ("", "", p.get("article_label", "")))
        p["text"] = (text or "")[:4000]
        p["article_label"] = f"{law}, {article}" if law else p.get("article_label", "")
    return passages


def _plan(doc_type: str, objet: str, lang: str) -> list[str]:
    """Planner step: the points/obligations the document must cover (best effort)."""
    user = (f"TYPE DE DOCUMENT : {doc_type}\n"
            f"BRIEF : {objet}\n\n"
            f"Langue des points : {'arabe' if lang == 'AR' else 'français'}.")
    try:
        data = _parse(chat(SYSTEM_PLAN, user, temperature=0))
    except Exception as e:
        print(f"(draft: plan indisponible : {e})", file=sys.stderr)
        return []
    points = []
    for p in (data.get("points") or []):
        s = str(p).strip()
        if 3 <= len(s) <= 300 and s not in points:
            points.append(s)
    return points[:6]


def _retrieve(points: list[str], doc_type: str, objet: str, lang: str,
              search_fn=None) -> list[dict]:
    """One retrieval per planned point; deduped by passage_id (max 10 passages)."""
    queries = [f"{doc_type} {p}".strip() for p in points[:6]]
    if not queries:
        queries = [f"{doc_type} {objet}".strip()]
    found: dict[str, dict] = {}
    for q in queries:
        for p in _load_passages(q, lang=lang, top_k=4, search_fn=search_fn):
            found.setdefault(p["passage_id"], p)
    if not found:                       # fallback: document-level query
        for p in _load_passages(f"{doc_type} {objet}".strip(), lang=lang,
                                top_k=8, search_fn=search_fn):
            found.setdefault(p["passage_id"], p)
    return list(found.values())[:10]


def draft(doc_type: str, objet: str = "", search=None) -> dict:
    """Rédige un brouillon ancré dans le corpus. Ne lève jamais d'exception.

    `search` permet d'injecter le retrieval de run.py (find + connexion partagée) ;
    sans lui, `src.search.search` interroge la base en lecture seule.
    """
    lang = "AR" if ARABIC.search(objet or "") else "FR"
    query = f"{doc_type} {objet}".strip()
    if not query:
        return _vide()

    # 1) planner -> points; 2) one retrieval per point; 3) writer.
    points = _plan(doc_type, objet, lang)
    passages = _retrieve(points, doc_type, objet, lang, search_fn=search)
    if not passages:
        return _vide()

    bloc = "\n\n".join(
        f"[{i}] {p['article_label']} (page {p['page']})\n{p['text']}"
        for i, p in enumerate(passages, 1))
    plan_bloc = "\n".join(f"- {p}" for p in points) or "(aucun plan)"
    user = (f"TYPE DE DOCUMENT : {doc_type}\n"
            f"BRIEF : {objet}\n\n"
            f"POINTS À TRAITER :\n{plan_bloc}\n\n"
            f"PASSAGES :\n{bloc}\n\n"
            f"Langue de rédaction : {'arabe' if lang == 'AR' else 'français'}.")

    try:
        data = _parse(chat(SYSTEM, user, temperature=0))
    except Exception as e:                      # LLM/JSON : refus explicite
        print(f"(draft: erreur LLM/JSON : {e})", file=sys.stderr)
        return _vide()
    if not isinstance(data, dict) or data.get("refused") is True:
        return _vide()

    # Même garde-fou que src.answer : citation présente mot pour mot dans un passage.
    citations, ids = [], []
    for c in data.get("citations") or []:
        txt = (c.get("text") or "").strip().strip('"«»“”') if isinstance(c, dict) else ""
        if len(txt) < 5:
            continue
        ntxt = norm(norm_quotes(txt), lang)
        p = next((p for p in passages
                  if ntxt and ntxt in norm(norm_quotes(p["text"]), lang)), None)
        if p is None:
            nws = norm_nows(txt, lang)
            p = next((p for p in passages if nws and nws in norm_nows(p["text"], lang)), None)
        if p is None:                            # petite faute de copie : on réaligne
            for cand in passages:
                snapped = snap_quote(txt, cand["text"], lang)
                if snapped:
                    p, txt = cand, snapped
                    break
        if p is None:
            continue
        if any(c2["passage_id"] == p["passage_id"] and c2["text"] == txt
               for c2 in citations):
            continue
        citations.append({
            "text": txt,
            "article": p["article_label"],
            "passage_id": p["passage_id"],
            "page": p.get("page"),
            "url": p.get("url", ""),
        })
        if p["passage_id"] not in ids:
            ids.append(p["passage_id"])

    answer = str(data.get("answer") or "").strip()
    if not citations or not answer:
        return _vide()
    return {"answer": answer, "refused": False, "citations": citations,
            "passages": ids, "points": points,
            "stats": {"passages": len(passages), "citations": len(citations),
                      "points": len(points)}}
