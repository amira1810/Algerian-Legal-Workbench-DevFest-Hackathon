"""api/main.py — FastAPI surface. AUCUNE logique métier : chaque route délègue à src/.

Connexion SQLite par requête via Depends (aucune connexion partagée entre threads),
en lecture seule.
"""
from __future__ import annotations

import os
import pathlib
import sqlite3
import tempfile
import time
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import src.llm as llm
from run import find                       # find() est dans run.py (pas src/search.py)
from src.answer import answer
from src.check import MAX_CHARS, MAX_CLAUSES, check, split_clauses
from src.document import load_document     # PyMuPDF / python-docx, même pipeline que l'ingestion
from src.validate import lang_of, validate_entry

try:                                       # src/draft.py peut manquer selon la branche
    from src.draft import draft
except ImportError:                        # module absent : 501 explicite (pas de silence)
    draft = None

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(_ROOT, "data", "jo.db")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024        # 10 Mo : au-delà, 413 explicite
MAX_DOCUMENT_CHARS = 200_000               # même plafond que /api/check

app = FastAPI(title="Algerian Legal Workbench API")

app.add_middleware(
    CORSMiddleware,
    # Next dev may be opened as localhost, 127.0.0.1 or the LAN IP shown by Next.
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_origin_regex=r"^http://[^/]+:3000$",
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_db():
    """Une connexion SQLite lecture seule PAR requête (jamais partagée entre requêtes).

    check_same_thread=False : FastAPI exécute l'endpoint (et la fermeture) dans le
    threadpool, donc la connexion peut changer de thread au sein d'une même requête.
    """
    uri = "file:" + pathlib.Path(DB_PATH).as_posix() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, check_same_thread=False)
    con.execute("PRAGMA mmap_size=268435456")
    try:
        yield con
    finally:
        con.close()


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    # « FR » | « AR » uniquement : une valeur libre (« fr ») ne doit pas produire
    # un refus silencieux côté recherche, mais une 422.
    lang: Literal["FR", "AR"] | None = None
    # AI gateway: the UI selector chooses LLM_CLOUD or LLM_LOCAL for this request.
    model_mode: Literal["cloud", "local"] | None = None


class CheckBody(BaseModel):
    document: str = Field(default="", max_length=200_000)
    model_mode: Literal["cloud", "local"] | None = None


class DraftBody(BaseModel):
    type: str = Field(min_length=1, max_length=200)
    objet: str = Field(default="", max_length=4000)
    model_mode: Literal["cloud", "local"] | None = None


def _collection_stats(con: sqlite3.Connection) -> dict:
    """Volumes et couverture de la collection (preuve « Your collection »)."""
    issues, date_min, date_max = con.execute(
        "SELECT COUNT(*), MIN(date), MAX(date) FROM issue").fetchone()
    textes = con.execute("SELECT COUNT(*) FROM texte").fetchone()[0]
    articles = con.execute("SELECT COUNT(*) FROM article").fetchone()[0]
    passages = con.execute("SELECT COUNT(*) FROM passage").fetchone()[0]
    fts = con.execute("SELECT COUNT(*) FROM passage_fts").fetchone()[0]
    by_lang = {
        row[0]: row[1]
        for row in con.execute("SELECT lang, COUNT(*) FROM issue GROUP BY lang")
    }
    years = [
        {
            "year": row[0],
            "issues": row[1],
            "fr": row[2],
            "ar": row[3],
        }
        for row in con.execute(
            "SELECT year, COUNT(*) AS issues,"
            " SUM(CASE WHEN lang='FR' THEN 1 ELSE 0 END) AS fr,"
            " SUM(CASE WHEN lang='AR' THEN 1 ELSE 0 END) AS ar"
            " FROM issue GROUP BY year ORDER BY year")
    ]
    return {
        "issues": issues,
        "textes": textes,
        "articles": articles,
        "passages": passages,
        "fts": fts,
        "by_lang": by_lang,
        "date_min": date_min,
        "date_max": date_max,
        "years": years,
        "source": "https://www.joradp.dz",
    }


@app.get("/api/health")
def health(con: sqlite3.Connection = Depends(get_db)):
    """Concis (polling) — `/api/stats` donne la couverture complète."""
    issues = con.execute("SELECT COUNT(*) FROM issue").fetchone()[0]
    passages = con.execute("SELECT COUNT(*) FROM passage").fetchone()[0]
    fts = con.execute("SELECT COUNT(*) FROM passage_fts").fetchone()[0]
    return {"issues": issues, "passages": passages, "fts": fts}


@app.get("/api/stats")
def stats(con: sqlite3.Connection = Depends(get_db)):
    """Issues/textes/articles/passages, split FR/AR, plage de dates et années."""
    return _collection_stats(con)


@app.get("/api/passage/{passage_id}")
def passage(passage_id: str, con: sqlite3.Connection = Depends(get_db)):
    """PROVE : inspecter n'importe quel passage_id avec sa page PDF officielle."""
    row = con.execute(
        "SELECT passage_id, text, article_label, article_num, suffix, citation_text,"
        " type, texte_number, title, issue_id, issue_date, lang, page, url"
        " FROM v_passage WHERE passage_id = ?", (passage_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"passage inconnu : {passage_id}")
    keys = ("passage_id", "text", "article_label", "article_num", "suffix",
            "citation_text", "type", "texte_number", "title", "issue_id",
            "issue_date", "lang", "page", "url")
    return dict(zip(keys, row))


@app.post("/api/ask")
def ask(body: AskBody, con: sqlite3.Connection = Depends(get_db)):
    llm.set_mode(body.model_mode)
    lang = body.lang or lang_of(body.question)
    passages = find(con, body.question, lang, top_k=6)
    res = answer(body.question, passages)
    entry = {"id": "api", "question": body.question, "lang": lang, **res}
    validate_entry(entry, con)
    return entry


def _audit(document: str, lang: str, con: sqlite3.Connection) -> dict:
    """CHECK + preuves d'agent : clauses auditées, clauses sans contraire, compteurs.

    Les compteurs sont calculés sur la sortie réelle (jamais sur le document
    complet) : ils alimentent la trace de l'interface.
    """
    clauses = split_clauses(document)
    # Budget borné : au pire 12 clauses + 1 manquant, mais chaque appel LLM peut
    # prendre 30 s x 3 tentatives. On coupe à 3 min pour tenir la promesse du README.
    findings = check(document, lang, con=con, deadline=time.time() + 180)
    flagged = {f.get("clause", "").strip() for f in findings
               if f.get("type") == "contraire"}
    # Seules les clauses réellement auditées peuvent être dites conformes.
    analyzed = clauses[:MAX_CLAUSES]
    conform = [c for c in analyzed if c.strip() not in flagged]
    # split_clauses() s'arrête déjà au budget : 12 clauses ou 8 000 caractères.
    truncated = len(document or "") > MAX_CHARS or len(clauses) >= MAX_CLAUSES
    return {
        "findings": findings,
        "conform_clauses": conform,
        "stats": {
            "chars": len(document or ""),
            "clauses": len(clauses),
            "analyzed_chars": min(len(document or ""), MAX_CHARS),
            "analyzed_clauses": len(analyzed),
            "truncated": truncated,
            "conform": len(conform),
            "findings": len(findings),
            "illegal": sum(1 for f in findings if f.get("type") == "contraire"),
            "missing": sum(1 for f in findings if f.get("type") == "manquant"),
            "articles": len({f.get("article") for f in findings if f.get("article")}),
            "passages": len({f.get("passage_id") for f in findings
                             if f.get("passage_id")}),
            "fixes": sum(1 for f in findings if f.get("fix")),
        },
    }


@app.post("/api/check")
def check_route(body: CheckBody, con: sqlite3.Connection = Depends(get_db)):
    llm.set_mode(body.model_mode)
    return _audit(body.document, lang_of(body.document), con)


@app.post("/api/check-file")
def check_file_route(
    file: UploadFile = File(...),
    lang: str | None = Form(None),
    model_mode: str | None = Form(None),
    con: sqlite3.Connection = Depends(get_db),
):
    """Même audit que /api/check, mais accepte un PDF/DOCX/TXT en upload.

    Les octets sont extraits par src.document.load_document (PyMuPDF /
    python-docx), puis passés au MÊME pipeline check() que la route JSON.
    """
    suffix = pathlib.Path(file.filename or "").suffix.lower()
    payload = file.file.read()
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"fichier trop volumineux (max {MAX_UPLOAD_BYTES // (1024 * 1024)} Mo)",
        )

    fd, tmp_path = tempfile.mkstemp(suffix=suffix or ".txt")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        try:
            document = load_document(tmp_path)
        except (RuntimeError, ValueError) as e:   # format non géré / dépendance absente
            raise HTTPException(status_code=415, detail=str(e)) from e
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if not document:
        raise HTTPException(status_code=422, detail="document vide ou texte non extractible")
    document = document[:MAX_DOCUMENT_CHARS]

    llm.set_mode(model_mode)
    requested = (lang or "").strip().upper()
    doc_lang = requested if requested in ("FR", "AR") else lang_of(document)
    return {"file_name": file.filename, **_audit(document, doc_lang, con)}


@app.post("/api/draft")
def draft_route(body: DraftBody):
    llm.set_mode(body.model_mode)
    if draft is None:
        raise HTTPException(status_code=501,
                            detail="src.draft.draft indisponible sur cette branche")
    res = draft(body.type, body.objet)          # {answer, refused, citations, passages}
    return {"markdown": res.get("answer", ""),
            "refused": bool(res.get("refused", True)),
            "citations": res.get("citations", []),
            "passages": res.get("passages", []),
            "points": res.get("points", []),
            "stats": res.get("stats", {})}
