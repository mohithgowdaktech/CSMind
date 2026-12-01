import unittest
from unittest.mock import patch
from urllib.error import URLError

from app.services import fulltext

URL = "https://arxiv.org/html/2401.00001v2"
HTML = """<article><section id="exp"><h2>Results</h2><figure id="T1"><figcaption>
Table 1. Batch size 8 on A100.</figcaption><table><tr><th>Method</th><th>Peak GB</th></tr>
<tr><td>Baseline</td><td>32</td></tr></table></figure></section></article>"""


class FullText(unittest.TestCase):
    def test_table_and_verified_quote(self):
        row, = fulltext.parse(HTML, URL)
        self.assertEqual(row["url"], URL + "#T1")
        self.assertIn("Batch size 8", row["text"])
        self.assertIn("Method: Baseline | Peak GB: 32", row["text"])
        answer = "Baseline used 32 GB " + row["url"]
        check = {"claim": answer, "supported": True, "url": row["url"], "quote": row["text"]}
        self.assertTrue(fulltext.numerical_support(answer, [row], [check]))
        bad = answer.replace("32 GB", "99 GB")
        self.assertFalse(fulltext.numerical_support(bad, [row], [{**check, "claim": bad}]))
        self.assertFalse(fulltext.numerical_support(answer, [], [check]))

    def test_ambiguous_header_skipped(self):
        self.assertFalse(fulltext.parse(HTML.replace("<th>Method", '<th colspan="2">Method'), URL))

    def test_missing_paper_is_explicit(self):
        event = {"topic": "compare memory", "papers": [{"id": URL.replace("/html/", "/abs/")}], "warnings": []}
        with patch.object(fulltext, "load_paper", side_effect=URLError("missing")), patch.object(fulltext, "pdf_passages", side_effect=URLError("missing")):
            result = fulltext.retrieve(event, None)
        self.assertFalse(result["passages"])
        self.assertTrue(result["warnings"])

    def test_simple_question_skips_full_text(self):
        with patch.object(fulltext, "load_paper") as load:
            self.assertEqual(fulltext.retrieve({"topic": "define attention"}, None)["passages"], [])
            load.assert_not_called()
