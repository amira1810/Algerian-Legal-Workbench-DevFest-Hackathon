# Fictional documents for the live demo

`contrat_fictif.txt`, `contrat_fictif.pdf` and `contrat_fictif.docx` are the
**same fictional employment contract**, generated only for the Vérifier/CHECK
demo. No real person or company appears in them.

It deliberately contains four violations so the audit has something to find:

| Clause | Problem | Expected basis |
|---|---|---|
| Article 3 | 9-month probation | legal maximum is 6 months for a CDI |
| Article 4 | 45 hours/week | legal weekly duration is 40 hours |
| Article 6 | waiver of paid annual leave | a waiver of a legal right is void |
| Article 7 | waiver of any severance | a waiver of a legal right is void |

## Try it

1. Start the backend and the frontend (see the root README).
2. Open <http://localhost:3000> → **Vérifier / تحقّق**.
3. Click **Déposer un document** and choose one of the three files.
4. The findings come from `POST /api/check-file`; each one shows the article,
   the exact article excerpt, its PDF page and a link to the official
   Journal Officiel page.

The `.docx` reader requires `python-docx` (already in `requirements.txt`):

```bash
pip install -r requirements.txt
```
