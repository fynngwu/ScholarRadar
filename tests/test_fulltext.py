from unittest import TestCase
from unittest.mock import patch
from scholarradar.fulltext import clean_pages, select_pages
from scholarradar.knowledge import _valid_quotes
from test_knowledge import analysis, QUOTE


class FullTextTests(TestCase):
    def test_table_and_late_experiments(self):
        with patch("scholarradar.fulltext._extract", return_value="\f".join(
                "header\n" + text + "\n1" for text in ("X"*300, "Y"*300, "Ablation\nRow  24   28"))):
            pages = list(clean_pages(b"pdf"))
        self.assertEqual(pages[-1]["text"], "Ablation\nRow 24 28")
        self.assertEqual([x["page"] for x in select_pages(pages, 510)], [1, 3])
        self.assertEqual(select_pages(pages, 1200), pages)

    def test_two_columns_keep_prose_together(self):
        rows = [f"{'left side with more than six words ' + str(i):65}right side with more than six words {i}"
                for i in range(14)]
        with patch("scholarradar.fulltext._extract", return_value="\n".join(rows)):
            page, = clean_pages(b"pdf")
        self.assertLess(page["text"].index("words 13"), page["text"].index("right side"))

    def test_unverified_analysis_rejected(self):
        source = {1: {"page": 3, "quote": QUOTE}}
        result = {"analysis": analysis(), "ideas": []}
        paper = {"title": "Title", "abstract": "Abstract"}
        self.assertTrue(_valid_quotes(result, paper, source))
        result["analysis"]["background"]["evidence"][0] = 999
        self.assertFalse(_valid_quotes(result, paper, source))
