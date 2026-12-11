"""api/main.py — FastAPI surface. AUCUNE logique métier : chaque route délègue à src/.

Connexion SQLite par requête via Depends (aucune connexion partagée entre threads),
en lecture seule.
"""
from __future__ import annotations

import os
import pathlib
import sqlite3

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from run import find                       # find() est dans run.py (pas src/search.py)
from src.answer import answer
from src.check import check
from src.validate import lang_of, validate_entry

try:                                       # src/draft.py est absent sur cette branche
    from src.draft import draft
except Exception:
    draft = None

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(_ROOT, "data", "jo.db")

app = FastAPI(title="Algerian Legal Workbench API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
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
    question: str
    lang: str | None = None


class CheckBody(BaseModel):
    document: str


class DraftBody(BaseModel):
    type: str
    objet: str


@app.get("/api/health")
def health(con: sqlite3.Connection = Depends(get_db)):
    issues = con.execute("SELECT COUNT(*) FROM issue").fetchone()[0]
    passages = con.execute("SELECT COUNT(*) FROM passage").fetchone()[0]
    fts = con.execute("SELECT COUNT(*) FROM passage_fts").fetchone()[0]
    return {"issues": issues, "passages": passages, "fts": fts}


@app.post("/api/ask")
def ask(body: AskBody, con: sqlite3.Connection = Depends(get_db)):
    lang = body.lang or lang_of(body.question)
    passages = find(con, body.question, lang, top_k=6)
    res = answer(body.question, passages)
    entry = {"id": "api", "question": body.question, "lang": lang, **res}
    validate_entry(entry, con)
    return entry


@app.post("/api/check")
def check_route(body: CheckBody, con: sqlite3.Connection = Depends(get_db)):
    findings = check(body.document, lang_of(body.document), con=con)
    return {"findings": findings}


@app.post("/api/draft")
def draft_route(body: DraftBody):
    if draft is None:
        raise HTTPException(status_code=501,
                            detail="src.draft.draft indisponible sur cette branche")
    res = draft(body.type, body.objet)          # {answer, refused, citations, passages}
    return {"markdown": res.get("answer", ""),
            "refused": bool(res.get("refused", True)),
            "citations": res.get("citations", [])}
