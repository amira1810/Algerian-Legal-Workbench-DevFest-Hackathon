# Projet — Algerian Legal Workbench (DevFest Algiers 2026)

## But
Workbench juridique : répondre aux questions, vérifier des documents, rédiger,
avec citation exacte (texte + article) et preuve (page du Journal Officiel).

## Échéance
Coding stop : samedi 12 décembre 2026, 12h00.
Rendu `answers.json` en 45 minutes après réception du task file.

## Stack
Python 3.11+ · SQLite (FTS5) · `pdftotext` / `pdfplumber` · pas d'embedding au départ.

## Base de données
- Fichier : `data/jo.db`
- Schéma : `jo_schema.sql` (source de vérité, ne pas modifier sans accord)
- Hiérarchie : `issue` → `texte` → `article` → `passage`
- IDs : `A2026002` / `A2026002-T01` / `A2026002-T01-A007` / `A2026002-T01-A007-1`
- `article` = unité de citation ; `passage` = morceau indexé (texte exact, jamais un résumé)
- `passage.norm` = NFKC + minuscules + sans accents + alef/ya/ta marbuta unifiés

## Règles non négociables
- 1 PDF = 1 `issue` = 1 langue (FR ou AR). Ne jamais mélanger les paginations
  (l'arabe et le français n'ont pas le même nombre de pages).
- `page` = page du PDF (1-based). Vérifié : page imprimée = page PDF.
- Arabe : `unicodedata.normalize("NFKC", texte)` obligatoire, sinon 0 correspondance.
- Ne jamais citer un visa ou un préambule (`kind = 'article'` uniquement).
- Réponse dans la langue de la question ; refus = `refused: true`, citations vides.
- `answers.json` : `id`, `answer`, `refused`, `citations[{text, article}]`, `passages[]`.

## État d'avancement
- [x] Schéma SQL validé et testé
- [ ] Splitter testé sur 3 PDF
- [ ] Chargement SQLite
- [ ] recall@5 sur 10 questions (FR + AR)
- [ ] Fonction `search()` livrée à l'équipe

## Commandes
```bash
sqlite3 data/jo.db < jo_schema.sql
python split.py --pdf samples/A2026002.pdf --out out.jsonl
python load.py --jsonl out.jsonl --db data/jo.db
python eval.py --db data/jo.db --questions questions.json
```

## Priorités (dans l'ordre)
1. Splitter propre (par article, avec page).
2. Recherche BM25 qui retourne le bon article dans le top 5.
3. `search()` utilisable par l'agent.
4. Le reste (embeddings, interface) seulement si le temps le permet.