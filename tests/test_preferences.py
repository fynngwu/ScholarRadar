from contextlib import closing
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scholarradar.embeddings import DIMENSIONS, index_papers
from scholarradar.preferences import load_model, recommend, score_papers, set_feedback, train_preferences
from scholarradar.prefilter import CONFIG, rank


def paper(number, title="World action model", **fields):
    return {"paper_id": f"2612.{number:05d}", "version": 1, "title": title,
            "abstract": "Predicts the robot's next action.", **fields}


def vector(x, y):
    return [x, y] + [0.0] * (DIMENSIONS - 2)


class FeedbackTests(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "analysis.sqlite3"

    def test_upsert_cancel_and_user_isolation(self):
        self.assertTrue(set_feedback(self.database, "alice", "2612.00001v1", 1)["changed"])
        self.assertFalse(set_feedback(self.database, "alice", "2612.00001", 1)["changed"])
        self.assertTrue(set_feedback(self.database, "alice", "2612.00001v2", -1)["changed"])
        self.assertTrue(set_feedback(self.database, "bob", "2612.00001", 1)["changed"])
        self.assertTrue(set_feedback(self.database, "alice", "2612.00001", 0)["changed"])
        self.assertFalse(set_feedback(self.database, "alice", "2612.00001", 0)["changed"])
        self.assertFalse(set_feedback(self.database, "alice", "2612.00002", 0)["changed"])
        with closing(sqlite3.connect(self.database)) as store:
            self.assertEqual(store.execute("SELECT user_id, paper_id, vote FROM paper_feedback ORDER BY user_id").fetchall(),
                             [("alice", "2612.00001", 0), ("bob", "2612.00001", 1)])

    def test_empty_and_insufficient_feedback_preserve_prefilter(self):
        papers = [paper(1, "Constraint programming for scheduling"), paper(2)]
        config = json.loads(CONFIG.with_name("aad.json").read_text())
        baseline = rank(papers, config)
        self.assertEqual(rank(papers, config, preference_database=self.database), baseline)
        self.assertFalse(self.database.exists())
        index_papers(self.database, papers, encoder=lambda _: [vector(1, 0), vector(0, 1)])
        set_feedback(self.database, "local", papers[0]["paper_id"], 1)
        result = train_preferences(self.database)
        self.assertEqual((result["status"], result["positive"]), ("insufficient_feedback", 1))
        self.assertEqual(recommend(self.database)["status"], "fallback")
        self.assertEqual(rank(papers, config, preference_database=self.database), baseline)


@skipUnless(find_spec("sklearn"), "Preference training requires scikit-learn")
class TrainingTests(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "analysis.sqlite3"
        self.papers = [paper(i, f"Robot control paper {i}") for i in range(1, 7)]
        self.ids = [row["paper_id"] for row in self.papers]
        vectors = [vector(1, 0), vector(-1, 0), vector(0, 1), vector(0, -1), vector(1, 0), vector(-1, 0)]
        index_papers(self.database, self.papers, encoder=lambda _: vectors)
        set_feedback(self.database, "local", self.ids[0], 1)
        set_feedback(self.database, "local", self.ids[1], -1)
        set_feedback(self.database, "local", self.ids[2], 1)
        set_feedback(self.database, "local", self.ids[2], 0)

    def test_train_reload_holdout_and_retrain(self):
        held_out = self.ids[-2:]
        result = train_preferences(self.database, holdout_ids=held_out)
        self.assertEqual((result["positive"], result["explicit_negative"], result["random_negative"]), (1, 1, 1))
        weights = result["weights"]
        self.assertAlmostEqual(weights["positive"], 3)
        self.assertAlmostEqual(weights["explicit_negative"] / weights["random_negative"], 4)
        self.assertAlmostEqual(weights["explicit_negative"] + weights["random_negative"], 15)

        before = load_model(self.database)
        self.assertEqual(len(before.coefficients), DIMENSIONS)
        self.assertEqual(recommend(self.database, paper_ids=held_out)["papers"][0]["paper_id"], held_out[0])
        default_ids = {row["paper_id"] for row in recommend(self.database)["papers"]}
        self.assertEqual(default_ids, set(self.ids[2:]))
        self.assertEqual(recommend(self.database, "another-user")["status"], "fallback")

        self.assertFalse(set_feedback(self.database, "local", self.ids[0], 1)["changed"])
        self.assertEqual(load_model(self.database), before)
        set_feedback(self.database, "local", self.ids[0], -1)
        self.assertIsNone(load_model(self.database))
        self.assertEqual(train_preferences(self.database, holdout_ids=held_out)["status"], "insufficient_feedback")
        set_feedback(self.database, "local", self.ids[1], 1)
        self.assertEqual(train_preferences(self.database, holdout_ids=held_out)["status"], "trained")
        self.assertEqual(recommend(self.database, paper_ids=held_out)["papers"][0]["paper_id"], held_out[1])

    def test_prefilter_scores_matching_content_and_keeps_prior_contributions(self):
        train_preferences(self.database, holdout_ids=self.ids[-2:])
        good, revised = self.papers[-2], {**self.papers[-1], "abstract": "A new abstract for this version."}
        self.assertEqual(score_papers(self.database, [good, revised]).keys(), {good["paper_id"]})
        config = json.loads(CONFIG.with_name("aad.json").read_text())
        first_institution = config["institutions"][0]["name"]
        direct = {**good, "verified_institutions": [{"name": first_institution}]}
        metadata = {"papers": {good["paper_id"]: {"authors": [{"name": "A. Example", "prior_works": 50}]}}}
        plain, = rank([direct], config, metadata)["papers"]
        ranked, = rank([direct], config, metadata, preference_database=self.database)["papers"]
        self.assertIn("preference_probability", ranked)
        self.assertEqual(ranked["history_bonus"], plain["history_bonus"])
        self.assertEqual(ranked["institution_bonus"], plain["institution_bonus"])
        self.assertNotEqual(ranked["score"], plain["score"])

    def test_feedback_changed_during_fit_cannot_publish_a_model(self):
        from sklearn.linear_model import LogisticRegression

        fit = LogisticRegression.fit

        def change_feedback(classifier, *args, **kwargs):
            set_feedback(self.database, "local", self.ids[0], 0)
            return fit(classifier, *args, **kwargs)

        with patch.object(LogisticRegression, "fit", change_feedback):
            with self.assertRaisesRegex(ValueError, "Feedback changed during training"):
                train_preferences(self.database)
        self.assertIsNone(load_model(self.database))
