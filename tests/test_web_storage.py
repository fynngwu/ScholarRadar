"""Regression coverage for archive migration, FTS queries and worker coordination."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scholarradar.automation import claim_job, execute_job, pipeline_status
from scholarradar.catalog import list_days, search_papers, sync_catalog
from scholarradar.daily import EmptyRelease, PendingRelease


def archive_day(root, date, papers):
    directory = root / date
    directory.mkdir(exist_ok=True)
    (directory / "day.json").write_text(json.dumps({"publication_date": date, "papers": papers,
                                                   "statistics": {"completed_count": 3}}), encoding="utf-8")
    return directory / "day.json"


class CatalogTests(unittest.TestCase):
    def test_legacy_archive_index_updates_and_deduplicates(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paper = {"title": "Vehicle Routing with Ant Colonies", "abstract": "Discrete optimization",
                     "paper_id": "2612.12345", "version": 1, "authors": [{"name": "Frédéric Halpern"}]}
            first = archive_day(root, "2026-12-08", [paper])
            second = archive_day(root, "2026-12-09", [paper])
            database = sync_catalog(root)
            days = list_days(database)
            self.assertEqual([row["publication_date"] for row in days], ["2026-12-09", "2026-12-08"])
            self.assertEqual(days[0]["historical_selected"], 0)
            papers, total = search_papers(database, query='"Vehic" Halpern', source="frontier")
            self.assertEqual(total, 1)
            self.assertEqual(papers[0]["publication_date"], "2026-12-09")
            self.assertEqual(search_papers(database, query='*"!'), ([], 0))
            self.assertEqual(search_papers(database, query="2612.12345", offset=1), ([], 1))
            self.assertEqual(search_papers(database, exclude=[paper["paper_id"]]), ([], 0))
            second.unlink()
            database = sync_catalog(root)
            self.assertEqual(search_papers(database, query="Frederic")[0][0]["publication_date"], "2026-12-08")
            first.unlink()
            database = sync_catalog(root)
            self.assertEqual(search_papers(database, query="Vehicle"), ([], 0))


class WorkerTests(unittest.TestCase):
    def test_digest_update_distinguishes_empty_incomplete_and_failed_checks(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for response, expected in [(EmptyRelease("2026-12-20"), "unchanged"),
                                   (PendingRelease("feeds disagree"), "pending"),
                                   (TimeoutError("timeout"), "failed")]:
            with self.subTest(expected=expected), patch("scholarradar.pipeline.collect", side_effect=response), \
                    patch("scholarradar.automation.LOGGER.exception"):
                lock, state = claim_job(root, None, request={"stage": "update"})
                self.assertIsNone(claim_job(root, None, request={"stage": "update"})[0])
                execute_job(root, lock, state)
                update = pipeline_status(root)["last_update"]
                self.assertEqual(update["status"], expected)
                self.assertEqual(update["detail"], str(response))
                self.assertTrue(update["finished_at"])
                lock, state = claim_job(root, None, request={"stage": "report"})
                with lock:
                    self.assertEqual(pipeline_status(root)["last_update"], update)
                    self.assertFalse(state["updating"])

    def test_empty_release_does_not_publish_and_releases_lock(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lock, state = claim_job(root, None)
            other, current = claim_job(root, None)
            self.assertIsNone(other)
            self.assertTrue(current["running"])
            with patch("scholarradar.automation.run_day", side_effect=EmptyRelease("2026-12-10")):
                result = execute_job(root, lock, state)
            self.assertEqual(result["stage"], "no_release")
            self.assertEqual(result["publication_date"], "2026-12-10")
            self.assertEqual(list(root.glob("*/day.json")), [])
            with patch("scholarradar.automation._job_lock", side_effect=AssertionError("status grabbed job lock")):
                self.assertEqual(pipeline_status(root)["status"], "completed")

    def test_interrupted_worker_is_recoverable(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lock, _ = claim_job(root, "2026-12-09")
            lock.close()
            self.assertEqual(pipeline_status(root)["status"], "failed")
            resumed, result = claim_job(root, "2026-12-09")
            with resumed:
                self.assertEqual(result["publication_date"], "2026-12-09")
                self.assertTrue(pipeline_status(root)["running"])

    def test_daily_worker_excludes_preference_training(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lock, state = claim_job(root, "2026-12-10")
            day = {"publication_date": "2026-12-10", "papers": [], "statistics": {"pending_paper_ids": []}}
            with (patch("scholarradar.automation.run_day", return_value=day),
                  patch("scholarradar.preferences.train_preferences") as train):
                result = execute_job(root, lock, state)
            train.assert_not_called()
            self.assertEqual(result["status"], "completed")
            self.assertNotIn("preferences", result["summary"])


class GraphProjectionTests(unittest.TestCase):
    def test_tree_keeps_multiple_parents_and_application_shares_concept_id(self):
        import sqlite3
        from scholarradar import knowledge_graph as graph
        from scholarradar.knowledge import prepare_store
        from test_knowledge import application, concept

        with TemporaryDirectory() as directory:
            root = Path(directory)
            proof = {"paper_id": "2612.11111", "version": "1", "pdf_sha256": "hash", "page": 3,
                     "quote": "A source passage applies both abstract ideas.", "title": "Paper", "url": "",
                     "publication_date": "2026-12-09"}
            with sqlite3.connect(graph.database(root)) as store:
                prepare_store(store)
                graph.absorb(store, {"concepts": [concept("new-1"), concept("new-2", "剪枝", "Pruning"),
                                                 concept("new-3", "上界", "Upper Bound")],
                                     "applications": [application(["new-1", "new-2"], ["E"])],
                                     "relations": [
                                         {"source": "new-1", "target": "new-2", "relation": "is_a"},
                                         {"source": "new-1", "target": "new-3", "relation": "is_a"},
                                     ]}, {"E": proof})
            node, = graph.catalog(root, "单调界")["ideas"]
            source = node["id"]
            tree = graph.tree(root, "组合优化")
            self.assertEqual(len([edge for edge in tree["relations"] if edge[0] == source]), 2)
            details = graph.detail(root, source)
            app, = details["applications"]
            self.assertIn(source, graph.application(root, app["id"])["idea_ids"])
            self.assertIn((source, app["id"], "applied_in"), graph.neighborhood(root, source)["relations"])
