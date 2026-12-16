import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.batch import DEFAULT_TASK, RUBRIC
from scholarradar.knowledge import DAILY_TASK, DEEP_TASK
from scholarradar.pipeline import _discover, _save, rerank_readings
from scholarradar.preferences import read_feedback, set_feedback
from scholarradar.prefilter import CONFIG, PROFILE_USERS, rank
from scholarradar.reading import ranked_papers


class ProfileTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.serving = json.loads(CONFIG.with_name("priority.json").read_text())
        self.aad = json.loads(CONFIG.with_name("aad.json").read_text())

    def test_foreign_model_cannot_suppress_direction(self):
        papers = [
            dict(paper_id="2612.00001", version=1, title="LLM serving", abstract="Continuous batching"),
            dict(paper_id="2612.00002", version=1, title="Vehicle routing", abstract="Algorithm configuration"),
        ]
        with patch("scholarradar.prefilter.score_papers", return_value={"2612.00001": 0, "2612.00002": 1}) as score:
            result = rank(papers, self.serving, preference_database="test")
            self.assertEqual(score.call_args.args[-1], "llm-serving")
            self.assertEqual(result["papers"][0]["paper_id"], "2612.00001")
            self.assertEqual(result["eligible"], 1)
            rank(papers, self.aad, preference_database="test")
            self.assertEqual(score.call_args.args[-1], "local")

    def test_historical_anchors_do_not_cross_profiles(self):
        release = self.root / "2026-12-13"
        release.mkdir()
        _save(release / "day.json", {"publication_date": release.name, "papers": [],
                "featured_paper_ids": ["2612.00001"]})
        with patch("scholarradar.pipeline.select_historical") as discover:
            _discover(self.root, self.serving, budget=20, cutoff="2026-12-14")
            self.assertEqual(discover.call_args.kwargs["featured"], [])
            serving_db = discover.call_args.args[0]
            _discover(self.root, self.aad, budget=20, cutoff="2026-12-14")
            self.assertEqual(discover.call_args.kwargs["featured"], ["2612.00001"])
            self.assertNotEqual(discover.call_args.args[0], serving_db)

    def test_feedback_is_scoped(self):
        db = self.root / "analysis.sqlite3"
        for profile, vote in (("aad", 1), ("llm-serving", -1)):
            set_feedback(db, PROFILE_USERS[profile], "2612.00001", vote)
        self.assertEqual(read_feedback(db, "local"), {"2612.00001": 1})
        self.assertEqual(read_feedback(db, "llm-serving"), {"2612.00001": -1})

    def test_only_supported_design_changes_order(self):
        for task in (DEFAULT_TASK, DEEP_TASK, DAILY_TASK):
            self.assertIn(RUBRIC, task)
        rows = [dict(selection="relevance", score=score, reading={"result": {
            "design": design, "mechanism": "reuse", "evidence": quotes}})
                for score, design, quotes in [(.64, "costly", ["x"]), (.63, "strong", []), (.6, "strong", ["x"])]]
        rerank_readings(rows)
        self.assertEqual([row["score"] for row in rows], [.6, .63, .64])
        self.assertNotIn("design_bonus", rows[1])

    def test_transfer_scores_cannot_displace_main_picks(self):
        rows = [{"selection": "transfer", "score": .98}, {"selection": "classic", "score": .7}]
        rerank_readings(rows)
        self.assertEqual([x["selection"] for x in rows], ["classic", "transfer"])

    def test_replay_preserves_frozen_profile(self):
        day = self.root / "2026-12-14"
        (day / "llm-serving").mkdir(parents=True)
        _save(day / "metadata.json", {"papers": [], "selection": {"papers": []}})
        _save(day / "rough.json", {"papers": [{"selection": "relevance", "title": "AAD"}]})
        with patch("scholarradar.reading.PROFILE", "llm-serving"):
            self.assertFalse(ranked_papers(self.root))
            _save(day / "llm-serving/rough.json", {"papers": [{"selection": "relevance", "title": "LLM"}]})
            self.assertEqual(ranked_papers(self.root)[0]["title"], "LLM")
        with patch("scholarradar.reading.PROFILE", "aad"):
            self.assertEqual(ranked_papers(self.root)[0]["title"], "AAD")
