#!/usr/bin/env python3
"""create_db.py — create an empty data/jo.db from jo_schema.sql.

    python create_db.py                 # refuse to overwrite an existing DB
    python create_db.py --force         # recreate from scratch (destructive)

Then fill it with the downloaded Journal Officiel issues:

    python scraping/scrape_joradp.py --out data/pdf --years 2020 2021 ... 2026
    python scraping/parse.py --pdf data/pdf --db data/jo.db
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description="Create data/jo.db from jo_schema.sql")
    ap.add_argument("--db", default=os.path.join("data", "jo.db"))
    ap.add_argument("--schema", default="jo_schema.sql")
    ap.add_argument("--force", action="store_true",
                    help="overwrite the database if it already exists")
    args = ap.parse_args()

    if not os.path.isfile(args.schema):
        sys.exit(f"schéma introuvable : {args.schema}")
    if os.path.exists(args.db) and not args.force:
        sys.exit(f"{args.db} existe déjà (utilisez --force pour le recréer)")

    os.makedirs(os.path.dirname(os.path.abspath(args.db)) or ".", exist_ok=True)
    if args.force and os.path.exists(args.db):
        os.remove(args.db)
    for suffix in ("-wal", "-shm"):
        side = args.db + suffix
        if os.path.exists(side):
            os.remove(side)

    with open(args.schema, encoding="utf-8") as fh:
        schema = fh.read()

    con = sqlite3.connect(args.db)
    try:
        con.executescript(schema)
        con.commit()
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            " ORDER BY name")]
    finally:
        con.close()

    print(f"{args.db} créé ({len(tables)} tables/vues) : {', '.join(tables)}")
    print("Étape suivante : python scraping/scrape_joradp.py --out data/pdf")
    print("Puis          : python scraping/parse.py --pdf data/pdf --db data/jo.db")
    return 0


if __name__ == "__main__":
    sys.exit(main())
