#!/usr/bin/env python3
"""collection_report.py — manifest + evidence for the JORADP collection.

    python scripts/collection_report.py
    python scripts/collection_report.py --csv docs/collection_manifest.csv \
                                       --json docs/collection_report.json

Reads data/jo.db in read-only mode and writes:
  - a manifest CSV (one row per issue: id, lang, year, number, date, pages,
    official URL, texts/articles/passages counts);
  - a JSON summary (totals, FR/AR split, year coverage, date range).

The checklist asks for an inventory of collected issues, a date-range audit and
traceability from every passage back to its issue and PDF page. This script is
the reproducible evidence; it never downloads anything.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "jo.db")


def connect_ro(path: str) -> sqlite3.Connection:
    if not os.path.isfile(path):
        sys.exit(f"base introuvable : {path} (lancez create_db.py puis parse.py)")
    uri = "file:" + os.path.abspath(path).replace("\\", "/") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA mmap_size=268435456")
    return con


def build_report(con: sqlite3.Connection) -> dict:
    issues, date_min, date_max = con.execute(
        "SELECT COUNT(*), MIN(date), MAX(date) FROM issue").fetchone()
    textes = con.execute("SELECT COUNT(*) FROM texte").fetchone()[0]
    articles = con.execute("SELECT COUNT(*) FROM article").fetchone()[0]
    passages = con.execute("SELECT COUNT(*) FROM passage").fetchone()[0]
    by_lang = {r[0]: r[1] for r in con.execute(
        "SELECT lang, COUNT(*) FROM issue GROUP BY lang")}
    years = [
        {"year": r[0], "issues": r[1], "fr": r[2], "ar": r[3]}
        for r in con.execute(
            "SELECT year, COUNT(*),"
            " SUM(CASE WHEN lang='FR' THEN 1 ELSE 0 END),"
            " SUM(CASE WHEN lang='AR' THEN 1 ELSE 0 END)"
            " FROM issue GROUP BY year ORDER BY year")
    ]
    meta = {r[0]: r[1] for r in con.execute("SELECT key, value FROM meta")}
    return {
        "source": "https://www.joradp.dz",
        "period": {"date_min": date_min, "date_max": date_max,
                   "expected": "2020-01-01..2026-11-30"},
        "totals": {"issues": issues, "textes": textes, "articles": articles,
                   "passages": passages},
        "by_lang": by_lang,
        "years": years,
        "meta": meta,
    }


def write_manifest(con: sqlite3.Connection, path: str) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    rows = con.execute(
        "SELECT i.id, i.lang, i.year, i.number, i.date, i.pages, i.url, i.sha256,"
        " COALESCE(s.textes,0), COALESCE(s.articles,0), COALESCE(s.passages,0)"
        " FROM issue i LEFT JOIN v_stats s ON s.id = i.id"
        " ORDER BY i.lang, i.year, i.number").fetchall()
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["issue_id", "lang", "year", "number", "date", "pages", "url",
                    "sha256", "textes", "articles", "passages"])
        w.writerows(rows)
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description="JORADP collection manifest/report")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--csv", default=os.path.join(ROOT, "docs", "collection_manifest.csv"))
    ap.add_argument("--json", default=os.path.join(ROOT, "docs", "collection_report.json"))
    args = ap.parse_args()

    con = connect_ro(args.db)
    try:
        report = build_report(con)
        count = write_manifest(con, args.csv)
    finally:
        con.close()

    os.makedirs(os.path.dirname(os.path.abspath(args.json)) or ".", exist_ok=True)
    with open(args.json, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    t = report["totals"]
    print(f"{count} numéros -> {args.csv}")
    print(f"rapport -> {args.json}")
    print(f"totaux : {t['issues']} numéros, {t['textes']} textes, "
          f"{t['articles']} articles, {t['passages']} passages")
    print(f"langues : {report['by_lang']} · période : "
          f"{report['period']['date_min']} -> {report['period']['date_max']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
