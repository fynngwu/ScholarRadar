from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.arxiv_window import recent_entries
from scholarradar.batch import completed_paper_ids
from scholarradar.embeddings import DIMENSIONS, index_papers
from scholarradar.inbox_recommender import agreement, profile_papers
from scholarradar.preferences import import_preferences, read_feedback, score_papers, set_feedback, train_preferences
from scholarradar.scholar_inbox import fetch_votes


class InboxMigrationTests(TestCase):
    def test_vote_pagination_rejects_incomplete_account_history(self):
        paper = {"paper_id": 100, "title": "A paper", "arxiv_id": "1234.00123",
                 "rating": 1, "abstract": "An abstract"}
        responses = [
            {"success": True, "liked_count": 2, "disliked_count": 0},
            {"success": True, "has_next": False, "digest_df": [paper]},
        ]
        with patch("scholarradar.scholar_inbox.read_api", side_effect=responses):
            with patch("scholarradar.scholar_inbox.time.sleep"):
                with self.assertRaisesRegex(ValueError, "count changed"):
                    fetch_votes(object())

    def test_canonical_ids_and_non_arxiv_explicit_labels(self):
        raw = {"schema_version": 1, "votes": [
            {"inbox_paper_id": "15", "arxiv_id": "1234.00001", "arxiv_version": "2",
             "title": "One", "abstract": "Study one.", "vote": 1},
            {"inbox_paper_id": "17", "arxiv_id": None,
             "title": "Two", "abstract": "Study two.", "vote": -1},
        ]}
        papers, votes, missing = profile_papers(raw)
        self.assertEqual(votes, {"1234.00001": 1, "inbox:17": -1})
        self.assertEqual([row["version"] for row in papers], ["2", "scholar-inbox"])
        self.assertEqual(missing, 0)

    def test_pca_migration_preserves_local_edits_and_exact_version_scores(self):
        papers = [{"paper_id": f"1234.{n:05d}", "version": "1",
                   "title": str(n), "abstract": "An abstract"} for n in range(264)]
        keys = [row["paper_id"] for row in papers]

        def encode(texts):
            for text in texts:
                vector = [0.0] * DIMENSIONS
                vector[int(text.partition(" ")[0])] = 1.0
                yield vector

        with TemporaryDirectory() as directory:
            db = Path(directory) / "preferences.sqlite"
            index_papers(db, papers, encoder=encode, batch_size=32)
            votes = {keys[0]: 1, keys[1]: 1, keys[2]: -1}
            self.assertTrue(import_preferences(db, votes, keys[3:]))
            self.assertEqual(completed_paper_ids(db), set())
            self.assertTrue(set_feedback(db, "local", keys[0], 0)["changed"])
            self.assertFalse(import_preferences(db, votes, keys[3:]))
            self.assertEqual(read_feedback(db), {**votes, keys[0]: 0})
            result = train_preferences(db, holdout_ids=(keys[-1],))
            self.assertEqual(result["status"], "trained")
            self.assertEqual(result["dimensions"], 256)
            self.assertEqual(result["random_negative"], len(keys) - 4)
            matches = score_papers(db, [papers[-1], {**papers[-2], "version": "2"}])
            self.assertEqual(list(matches), [keys[-1]])

    def test_recent_page_requires_complete_date_and_omits_cross_listings(self):
        day = date(2026, 12, 8)
        entry = lambda paper_id, marker: (
            f'<dt><a href ="/abs/{paper_id}">id</a>{marker}</dt>'
            '<dd><span class="primary-subject">Robotics (cs.RO)</span></dd>'
        )
        first = "<h3>Tue, 8 Dec 2026 (showing first 1 of 2 entries )</h3>"
        second = "<h3>Tue, 8 Dec 2026 (continued, showing last 1 of 2 entries )</h3>"
        pages = [first + entry("2612.12345", "") + "</dl>",
                 second + entry("2612.12346", " (cross-list from math.OC)") + "</dl>"]
        self.assertEqual(recent_entries(pages, day), (2, {"2612.12345": "cs.RO"}))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            recent_entries(pages[:1], day)

    def test_overlap_accounts_for_candidate_coverage(self):
        digest = {"recommended_count": 4, "papers": [
            {"source": "conference_scraper", "arxiv_id": "X"},
            *({"source": "arxiv", "arxiv_id": key} for key in "ABC"),
        ]}
        stats = agreement(digest, {"A", "B", "D"}, ["D", "B", "A"], {"D", "B"})
        self.assertEqual(stats["coverage"]["fraction"], 2 / 3)
        self.assertEqual(stats["rank_agreement"]["spearman"], -1)
        self.assertEqual(stats["selected_recall"]["fraction"], 1 / 3)
        self.assertEqual(stats["full_top_k"]["5"]["given_collected"]["fraction"], 1)
