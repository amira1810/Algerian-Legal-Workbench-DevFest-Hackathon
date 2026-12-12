#!/usr/bin/env python3
"""src/check.py — confronter un document fourni au droit algérien.

Deux stratégies DISTINCTES :
  - "contraire" : recherche PAR CLAUSE (requête = tokens rares de la clause), top_k=4,
                  1 appel llm.chat par clause.
  - "manquant"  : recherche DOCUMENT (titre + 500 premiers caractères), top_k=8,
                  1 SEUL appel llm.chat demandant, pour chaque article, oui/non/partiel.

Un finding :
  {"type": "manquant"|"contraire", "clause", "article", "citation",
   "passage_id", "page", "url", "explanation", "fix"}   (+ "requirement" si manquant)
"""
from __future__ import annotations

import json
import re
import sys
import time

import src.llm as llm
from scraping.parse import norm
from src.validate import connect_ro, citation_matches, lang_of, snap_quote

MAX_CLAUSES = 12
MAX_CHARS = 8000
MAX_CALLS = 15               # plafond d'appels LLM pour une tâche check
CONTRAIRE_TOP_K = 4
MANQUANT_TOP_K = 8
RAREST = 12
DOC_EXCERPT = 500            # titre + 500 premiers caractères pour la requête document

_STOP = set("""
le la les l de du des d un une et ou où que qui quoi comment pour dans sur a au aux par ce cet cette ces
il elle on nous vous ils elles est sont était être avoir ont plus moins très tout tous toute toutes
se sa son ses leur leurs mon ma mes ton ta tes notre nos votre vos même aussi ainsi lors donc
en cas sans avec ne pas y dont si comme quand
""".split())
_STOP_AR = set("""
ما ماذا هل من في على إلى عن أن إن الذي التي هو هي هم مع هذا هذه ذلك تلك ثم قد كان كانت يكون
""".split())

SYSTEM_CONTRAIRE = """Tu es un juriste. On te donne UNE clause d'un document, puis des ARTICLES du droit algérien [1], [2]...
Tu ne cites QUE les articles fournis ci-dessous. Jamais ta mémoire.
Si aucun article ne s'applique, renvoie {"findings": []}. Ne devine pas.
Cherche UNIQUEMENT les CONTRADICTIONS : la clause dit l'INVERSE de l'article (pas les omissions).
Recopie la citation caractère pour caractère, sans libellé ni numéro devant.
Chaque finding : {"type": "contraire", "citation": "<texte exact de l'article>", "article": "<libellé>", "explanation": "<en quoi c'est le contraire>", "fix": "<correction concrète>"}.
Sortie : un seul objet JSON {"findings": [...]}, sans texte autour, sans balises Markdown."""

SYSTEM_MANQUANT = """Tu es un juriste. On te donne UN DOCUMENT (extrait) et des ARTICLES du droit algérien [1], [2]...
Pour CHAQUE article fourni, dis si le document CONTIENT cette exigence : "oui", "non" ou "partiel".
Tu ne te bases QUE sur le document et les articles fournis. Jamais ta mémoire.
- "non" : le document n'impose pas du tout cette exigence -> finding manquant.
- "partiel" : le document l'impose en partie -> finding manquant (explique ce qui manque).
- "oui" : pas de finding.
Recopie la citation caractère pour caractère, sans libellé ni numéro devant.
Chaque finding manquant : {"type": "manquant", "requirement": "<l'exigence dont l'absence est reprochée, ex. 'préavis d'un (1) mois'>", "citation": "<texte exact de l'article>", "article": "<libellé>", "explanation": "<ce qui manque>", "fix": "<correction concrète>"}.
Le champ "requirement" est OBLIGATOIRE.
Sortie : un seul objet JSON {"findings": [...]}, sans texte autour, sans balises Markdown."""

_DF_CACHE = {}

# Marqueur d'article en début de ligne : « Article 1er », « Art. 7 », « ARTICLE 12 »,
# « المادة 5 », « المادة الأولى ». Le numéro ordinaire est gardé entier : sans le
# suffixe (er/ère/e/ème/re), « Article 1er » n'était pas reconnu et tout ce qui le
# précède était pris pour un préambule puis jeté.
_ART_MARKER = re.compile(
    r"(?m)^\s*(?:"
    r"Art(?:icle)?\.?\s*(?:\d+(?:er|ère|e|ème|re)?|premier|première|unique)"
    r"|المادة\s*(?:\d+|الأولى|الاولى|الأولي|الاولي)"
    r")\b",
    re.IGNORECASE,
)


def _df(con, tok):
    """Document frequency d'un token dans l'index FTS (proxy de rareté)."""
    if tok in _DF_CACHE:
        return _DF_CACHE[tok]
    q = '"' + tok.replace('"', '""') + '"'
    try:
        n = con.execute("SELECT count(*) FROM passage_fts WHERE passage_fts MATCH ?", (q,)).fetchone()[0]
    except Exception:
        n = 0
    _DF_CACHE[tok] = n
    return n


def _split_clauses(document):
    """Découpe sur lignes vides et marqueurs « Article N » / « المادة ». Cap 12 / 8000 chars."""
    text = (document or "")[:MAX_CHARS]
    # On ignore le titre / préambule : tout ce qui précède le premier marqueur d'article.
    m = _ART_MARKER.search(text)
    if m:
        text = text[m.start():]
    clauses = []
    for block in re.split(r"\n\s*\n", text):
        for part in _ART_MARKER.split(block):
            s = part.strip(" \t\r\n.-—–:;,»«\"'")
            if len(s) >= 3:
                clauses.append(s)
    return clauses[:MAX_CLAUSES]


def split_clauses(document):
    """Public wrapper: the clauses actually audited (used by the API for coverage)."""
    return _split_clauses(document)


def _rarest_tokens(con, clause, lang, k=RAREST):
    """Les k tokens les plus rares de la clause (hors mots vides, df == 0 ignoré)."""
    uniq = []
    for t in re.findall(r"[a-z0-9؀-ۿ]+", norm(clause, lang)):
        if t in _STOP or t in _STOP_AR:
            continue
        if t not in uniq:
            uniq.append(t)
    if not uniq:
        return []
    cand = uniq if len(uniq) <= 60 else sorted(uniq, key=len, reverse=True)[:60]
    scored = [(t, _df(con, t)) for t in cand]
    scored = [(t, d) for t, d in scored if d > 0]        # ignore df == 0
    if not scored:
        return []
    if len(scored) <= k:
        return [t for t, _ in scored]
    return [t for t, _ in sorted(scored, key=lambda td: (td[1], -len(td[0])))[:k]]


def _parse(raw):
    raw = re.sub(r"```(?:json)?", "", raw or "").strip()
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b <= a:
        return {}
    try:
        return json.loads(raw[a:b + 1])
    except Exception:
        return {}


def _norms(con, passages):
    ids = [p["passage_id"] for p in passages]
    marks = ",".join("?" * len(ids))
    return dict(con.execute(
        f"SELECT id, norm FROM passage WHERE id IN ({marks})", ids).fetchall())


def _user_prompt_contraire(clause, passages):
    bloc = "\n\n".join(
        f"[{i}] {p['article_label']} (page {p['page']})\n{p['text']}"
        for i, p in enumerate(passages, 1))
    return f"CLAUSE DU DOCUMENT :\n{clause}\n\nARTICLES FOURNIS :\n{bloc}"


def _user_prompt_manquant(document, passages):
    bloc = "\n\n".join(
        f"[{i}] {p['article_label']} (page {p['page']})\n{p['text']}"
        for i, p in enumerate(passages, 1))
    return f"DOCUMENT (extrait) :\n{(document or '')[:2000]}\n\nARTICLES FOURNIS :\n{bloc}"


def _validate_finding(f, clause, passages, norms, lang, kind):
    """Garde-fou : type attendu, 'fix' requis, citation présente dans le passage visé."""
    if not isinstance(f, dict):
        return None
    if str(f.get("type") or kind).strip().lower() != kind:
        return None
    cit = str(f.get("citation") or "").strip().strip('"«»“”').strip()
    if len(cit) < 5:
        return None
    fix = str(f.get("fix") or "").strip()
    requirement = str(f.get("requirement") or "").strip()
    for p in passages:
        cand = cit
        exact = citation_matches(cand, norms.get(p["passage_id"], ""), lang)
        if not exact:                       # petite faute de copie : on réaligne
            cand = snap_quote(cand, p["text"], lang) or cand
            exact = citation_matches(cand, norms.get(p["passage_id"], ""), lang)
        if exact:
            cit = cand
            if not fix:
                print(f"  DROP check : finding {kind} sans 'fix' : {cit[:60]!r}", file=sys.stderr)
                return None
            if kind == "manquant" and not requirement:
                print(f"  DROP check : manquant sans 'requirement' : {cit[:50]!r}", file=sys.stderr)
                return None
            out = {
                "type": kind,
                "clause": clause,
                "article": p.get("article_label") or (f.get("article") or ""),
                "citation": cit,
                "passage_id": p["passage_id"],
                "page": p.get("page"),
                "url": p.get("url", ""),
                "explanation": str(f.get("explanation") or "").strip(),
                "fix": fix,
            }
            if kind == "manquant":
                out["requirement"] = requirement
            return out
    print(f"  DROP check : citation absente du passage visé : {cit[:70]!r}", file=sys.stderr)
    return None


def _refute(manquant, document, lang):
    """Jette tout manquant dont l'exigence est déjà présente dans le document (REFUTED).

    Une exigence courte (« agrément », « délai ») apparaît presque toujours
    quelque part dans le document ; on n'exige donc une correspondance que pour
    une formulation assez spécifique (≥ 12 caractères, blancs et « (1) » ignorés).
    """
    doc_nows = re.sub(r"\s+", "", norm(document or "", lang))
    kept = []
    for f in manquant:
        req = norm(f.get("requirement", ""), lang)
        req = re.sub(r"\(\s*\d+\s*\)", "", req)          # « préavis d'un (1) mois »
        req_nows = re.sub(r"\s+", "", req)
        if len(req_nows) >= 12 and req_nows in doc_nows:
            print(f"  REFUTED check : exigence déjà présente dans le document : "
                  f"{f.get('requirement', '')[:60]!r}", file=sys.stderr)
            continue
        kept.append(f)
    return kept


def _dedupe(findings):
    """Une entrée par (clause, article, exigence), « contraire » prioritaire.

    Inclure l'exigence évite de fusionner deux manquants distincts portant sur
    le même article.
    """
    best, order = {}, []
    for f in findings:
        req = f.get("requirement", "") if f.get("type") == "manquant" else ""
        key = (f.get("clause", ""), f.get("article", ""), req)
        if key not in best:
            best[key] = f
            order.append(key)
        elif f.get("type") == "contraire" and best[key].get("type") != "contraire":
            best[key] = f
    return [best[k] for k in order]


def check(document, lang=None, con=None, deadline=None, max_calls=MAX_CALLS):
    """Confronte un document (texte) au droit algérien. Retourne les findings validés."""
    from run import find          # import tardif : évite le cycle run -> check -> run

    lang = lang or lang_of(document)
    own = con is None
    con = con or connect_ro()
    contraire, manquant = [], []
    calls = 0
    try:
        # ---- 1) CONTAIRE : par clause (recherche issue de la clause)
        for clause in _split_clauses(document):
            if deadline is not None and time.time() >= deadline:
                print("  check : délai global atteint — arrêt après la clause en cours", file=sys.stderr)
                break
            if calls >= max_calls:
                print(f"  check : plafond de {max_calls} appels atteint", file=sys.stderr)
                break
            query = " ".join(_rarest_tokens(con, clause, lang))
            if not query:
                continue
            passages = find(con, query, lang, top_k=CONTRAIRE_TOP_K)
            if not passages:
                continue
            norms = _norms(con, passages)
            calls += 1
            try:
                raw = llm.chat(SYSTEM_CONTRAIRE, _user_prompt_contraire(clause, passages), temperature=0)
            except Exception as e:
                print(f"  check : LLM KO ({type(e).__name__}: {e}) — clause ignorée", file=sys.stderr)
                continue
            for f in (_parse(raw).get("findings") or []):
                v = _validate_finding(f, clause, passages, norms, lang, "contraire")
                if v:
                    contraire.append(v)

        # ---- 2) MANQUANT : document (UN SEUL appel)
        if calls < max_calls and (deadline is None or time.time() < deadline):
            text = (document or "").strip()
            title = text.split("\n", 1)[0] if text else ""
            dquery = " ".join(_rarest_tokens(con, title + " " + text[:DOC_EXCERPT], lang))
            passages = find(con, dquery, lang, top_k=MANQUANT_TOP_K) if dquery else []
            if passages:
                norms = _norms(con, passages)
                calls += 1
                raw = None
                try:
                    raw = llm.chat(SYSTEM_MANQUANT, _user_prompt_manquant(document, passages), temperature=0)
                except Exception as e:
                    print(f"  check : LLM KO manquant ({type(e).__name__}: {e})", file=sys.stderr)
                if raw:
                    clause_ref = (title or "(document)")[:200]
                    for f in (_parse(raw).get("findings") or []):
                        v = _validate_finding(f, clause_ref, passages, norms, lang, "manquant")
                        if v:
                            manquant.append(v)
    finally:
        if own:
            con.close()

    manquant = _refute(manquant, document, lang)     # 3) réfutabilité
    return _dedupe(contraire + manquant)             # 4) dédup (clause, article), contraire prioritaire
