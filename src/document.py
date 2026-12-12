"""src/document.py — charger un document fourni par l'utilisateur (PDF, Word, texte).

Le fichier de tâches du jury décrit un document par un CHEMIN
(`{"document": "files/d01.pdf", "instruction": "..."}`), et le document peut
être un PDF ou un fichier Word. Cette fonction rend le texte brut du document ;
c'est ce texte que `src.check` confronte ensuite au droit.

Formats :
  .pdf            -> PyMuPDF (`fitz`)
  .docx / .doc    -> python-docx (paragraphes + tableaux)
  .txt .md .json  -> lecture UTF-8
"""
from __future__ import annotations

import os

_SUPPORTED = (".pdf", ".docx", ".doc", ".txt", ".md", ".json")


def load_document(path: str) -> str:
    """Texte du document `path`. Lève une exception claire si le format échoue."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"document introuvable : {path}")
    ext = os.path.splitext(path)[1].lower()

    if ext == ".pdf":
        try:
            import fitz  # PyMuPDF
        except ImportError as e:  # pragma: no cover - dépend de l'install
            raise RuntimeError("PyMuPDF (pymupdf) est requis pour lire les PDF") from e
        parts = []
        with fitz.open(path) as doc:
            for page in doc:
                parts.append(page.get_text())
        return "\n".join(parts).strip()

    if ext in (".docx", ".doc"):
        try:
            import docx  # python-docx
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("python-docx est requis pour lire les fichiers Word") from e
        try:
            d = docx.Document(path)
        except Exception as e:
            # .doc (ancien format binaire) n'est pas un zip OOXML : message clair.
            raise RuntimeError(f"fichier Word illisible ({ext}) : {e}") from e
        parts = [p.text for p in d.paragraphs]
        for table in d.tables:                       # les tableaux portent souvent le texte
            for row in table.rows:
                parts.append("\t".join(cell.text for cell in row.cells))
        return "\n".join(parts).strip()

    if ext in (".txt", ".md", ".json"):
        with open(path, encoding="utf-8-sig") as f:
            return f.read().strip()

    raise ValueError(f"format de document non géré : {ext or path!r} "
                     f"(attendu : {', '.join(_SUPPORTED)})")
