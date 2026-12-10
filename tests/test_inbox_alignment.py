from datetime import date
import unittest
from unittest.mock import patch

from scholarradar.inbox_alignment import rank_agreement
from scholarradar.scholar_inbox import arxiv_identity, fetch_digest, scholar_state


class ScholarInboxTests(unittest.TestCase):
    def test_arxiv_identity_keeps_version_and_requires_a_recognized_host(self):
        self.assertEqual(arxiv_identity("https://arxiv.org/pdf/hep-th/9901001v2.pdf"),
                         ("hep-th/9901001", "2"))
        self.assertEqual(arxiv_identity("https://doi.org/10.48550/arXiv.2504.08385"),
                         ("2504.08385", None))
        self.assertEqual(arxiv_identity("https://example.com/abs/2504.08385"), (None, None))

    def test_session_export_drops_unrelated_credentials(self):
        scholar_cookie = {"domain": ".scholar-inbox.com"}
        scholar_origin = {"origin": "https://www.scholar-inbox.com"}
        state = {"cookies": [scholar_cookie, {"domain": "scholar-inbox.com.example.org"}],
                 "origins": [scholar_origin, {"origin": "https://accounts.google.com"}]}
        self.assertEqual(scholar_state(state), {"cookies": [scholar_cookie], "origins": [scholar_origin]})

    def test_digest_rejects_pagination_that_repeats_or_switches_releases(self):
        page = {"success": True, "from_date": "Wed, 09 Dec 2026 00:00:00 GMT",
                "to_date": "Wed, 09 Dec 2026 00:00:00 GMT",
                "digest_df": [{"paper_id": 1, "title": "Paper"}], "has_more_papers_in_digest": True}
        repeated = {**page, "has_more_papers_in_digest": False}
        switched = {**repeated, "from_date": "2026-12-08", "to_date": "2026-12-08"}
        for second, message in ((repeated, "duplicate"), (switched, "switched digest dates")):
            with self.subTest(message=message):
                with (
                    patch("scholarradar.scholar_inbox.read_api", side_effect=[page, second]),
                    patch("scholarradar.scholar_inbox.time.sleep"),
                ):
                    with self.assertRaisesRegex(ValueError, message):
                        fetch_digest(None, date(2026, 12, 9))

    def test_rank_agreement_uses_shared_order_even_with_large_rank_gaps(self):
        result = rank_agreement(["a", "b", "c"], {"c": 7, "b": 50, "a": 600})
        self.assertEqual(result, {"shared": 3, "spearman": -1.0, "kendall_tau": -1.0})


if __name__ == "__main__":
    unittest.main()
