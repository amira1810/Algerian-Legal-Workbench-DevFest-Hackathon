"""Tests unitaires du backend (sans LLM).

    python -m unittest discover -s tests -v

Les tests qui lisent data/jo.db sont sautés si la base est absente.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from run import _render_check                                  # noqa: E402
from src.check import _ART_MARKER, _dedupe, _refute, _split_clauses  # noqa: E402
from src.search import build_match, search                     # noqa: E402
from src.validate import DEFAULT_DB                            # noqa: E402


def _db_present() -> bool:
    return os.path.isfile(DEFAULT_DB)


class SplitClausesTest(unittest.TestCase):
    def test_article_1er_is_not_swallowed(self):
        doc = (
            "PRÉAMBULE : Vu la Constitution.\n\n"
            "Article 1er : Le délai de recours est de trente (30) jours.\n\n"
            "Article 2 : Le préavis est de deux (2) mois.\n"
        )
        joined = " ".join(_split_clauses(doc))
        self.assertIn("trente", joined)            # l'article 1er n'est plus avalé
        self.assertIn("préavis", joined)            # l'article 2 est bien séparé
        self.assertNotIn("Constitution", joined)    # le préambule reste ignoré

    def test_marker_forms(self):
        for text in ("Article premier", "Article 1er", "Art. 1er", "ARTICLE 1ER",
                     "Article 1ère", "Article 12"):
            self.assertTrue(_ART_MARKER.search(text + " : texte"), text)

    def test_arabic_markers(self):
        self.assertTrue(_ART_MARKER.search("المادة 5 : نص"))
        self.assertTrue(_ART_MARKER.search("المادة الأولى : نص"))


class RefuteTest(unittest.TestCase):
    def test_short_requirement_not_refuted(self):
        fs = [{"requirement": "agrément", "article": "X", "citation": "abcde"}]
        self.assertEqual(len(_refute(fs, "Le document prévoit un agrément.", "FR")), 1)

    def test_long_requirement_refuted(self):
        fs = [{"requirement": "préavis d'un (1) mois", "article": "X", "citation": "abcde"}]
        self.assertEqual(_refute(fs, "La convention prévoit un préavis d'un mois.", "FR"), [])


class DedupeTest(unittest.TestCase):
    def test_distinct_manquant_requirements_kept(self):
        fs = [
            {"type": "manquant", "clause": "T", "article": "A", "requirement": "un"},
            {"type": "manquant", "clause": "T", "article": "A", "requirement": "deux"},
        ]
        self.assertEqual(len(_dedupe(fs)), 2)

    def test_contraire_priority(self):
        fs = [
            {"type": "manquant", "clause": "T", "article": "A", "requirement": ""},
            {"type": "contraire", "clause": "T", "article": "A"},
        ]
        self.assertEqual([f["type"] for f in _dedupe(fs)], ["contraire"])


class BuildMatchTest(unittest.TestCase):
    def test_never_crashes_on_punctuation(self):
        for q in ["l'article 5", '"quoted"', "a* b", "   ", "؟؟", "a OR b"]:
            self.assertIsInstance(build_match(q, "FR"), (str, type(None)))

    def test_empty_query(self):
        self.assertIsNone(build_match("   ", "FR"))


class RenderCheckTest(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(_render_check([], "FR"), "")

    def test_arabic_labels(self):
        out = _render_check([{"type": "manquant", "article": "A", "page": 3,
                               "requirement": "r", "citation": "c", "fix": "f"}], "AR")
        self.assertIn("ناقص", out)
        self.assertNotIn("Manquant", out)


class LoadDocumentTest(unittest.TestCase):
    def test_txt(self):
        from src.document import load_document
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         encoding="utf-8") as f:
            f.write("  Article 1 : bonjour  ")
            path = f.name
        try:
            self.assertEqual(load_document(path), "Article 1 : bonjour")
        finally:
            os.remove(path)

    def test_pdf(self):
        try:
            import fitz
        except ImportError:
            self.skipTest("pymupdf absent")
        from src.document import load_document
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "doc.pdf")
            doc = fitz.open()
            doc.new_page().insert_text((72, 72), "Article 1: hello")
            doc.save(path)
            doc.close()
            self.assertIn("hello", load_document(path))

    def test_unsupported_format(self):
        from src.document import load_document
        with tempfile.NamedTemporaryFile(suffix=".xyz", delete=False) as f:
            path = f.name
        try:
            with self.assertRaises(ValueError):
                load_document(path)
        finally:
            os.remove(path)


@unittest.skipUnless(_db_present(), "data/jo.db absent")
class SearchAnnexeTest(unittest.TestCase):
    def test_annexe_excluded_by_default(self):
        found = search("laminoirs a chaud", top_k=20, lang="FR")
        self.assertTrue(all(p["kind"] == "article" for p in found))

    def test_annexe_included_on_request(self):
        found = search("laminoirs a chaud", top_k=20, lang="FR", include_annexes=True)
        self.assertTrue(any(p["kind"] == "annexe" for p in found))


@unittest.skipUnless(_db_present(), "data/jo.db absent")
class ApiLangTest(unittest.TestCase):
    def setUp(self):
        try:
            from fastapi.testclient import TestClient
        except Exception as e:                      # pragma: no cover
            self.skipTest(str(e))
        from api.main import app
        self.client = TestClient(app)

    def test_invalid_lang_is_422(self):
        r = self.client.post("/api/ask", json={"question": "test", "lang": "fr"})
        self.assertEqual(r.status_code, 422)

    def test_empty_question_is_422(self):
        r = self.client.post("/api/ask", json={"question": ""})
        self.assertEqual(r.status_code, 422)


if __name__ == "__main__":
    unittest.main()
