import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.automation import claim_job, execute_job
from scholarradar.preferences import read_feedback
from scholarradar.reading import reading_list, run_selected, update_choices
from test_web_storage import archive_day


class ReadingTests(TestCase):
    def test_selected_reading_omits_skipped_paper_without_creating_feedback(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            release = "2026-12-10"
            keys = [("2612.00123", "1"), ("2612.00124", "1"), ("2612.00125", "1")]
            rows = [{"paper_id": key, "version": version, "title": "Vehicle routing", "abstract": "An abstract."}
                    for key, version in keys]
            archive_day(root, release, rows)
            update_choices(root, keys[1:2], "skip")
            update_choices(root, keys[:2], "save")
            self.assertFalse(read_feedback(root / "analysis.sqlite3"))
            response = {"papers": [{"paper_id": keys[0][0], "version": "1", "status": "completed",
                                    "result": {"summary": "Verified rough reading"}}]}
            with patch("scholarradar.reading.run_batch", return_value=response) as batch:
                summary = run_selected(root, "rough", keys[:2], False, lambda stage: None)
            self.assertEqual(summary, {"chosen": 1, "completed": 1, "partial": False})
            self.assertEqual([item.paper_id for item in batch.call_args.args[0]], [keys[0][0]])
            self.assertEqual({row["paper_id"] for row in reading_list(root)}, {key for key, _ in keys[:2]})

    def test_collect_and_report_stages_issue_no_reading_calls(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            release = "2026-12-10"
            daily = root / "release.json"
            daily.write_text(json.dumps({"publication_date": release, "feeds": {}, "papers": []}))
            enrichment = root / "openalex.json"
            enrichment.write_text('{"papers": {}}')
            with patch("scholarradar.batch._run_codex", side_effect=AssertionError("unexpected reading")):
                for stage in ("collect", "recommend", "report"):
                    lock, state = claim_job(root, release, request={"stage": stage})
                    result = execute_job(root, lock, state, daily_file=daily, openalex_path=enrichment,
                                         history_cache_only=True)
                    self.assertEqual(result["status"], "completed", result)
                    self.assertEqual(result["summary"]["usage"]["sessions"], 0)
                    self.assertEqual((root / release / "report.md").is_file(), stage == "report")

    def test_manual_synthesis_only_uses_opted_in_versions_in_scope(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        rows = [{"paper_id": str(n), "version": "1", "publication_date": f"2026-12-{10 + n % 2}",
                 "deep_run": "selected:group", "include_ideas": n != 3, "skipped": n == 4} for n in range(5)]
        for date, ids, expected in (("2026-12-10", [], {"0", "2"}), (None, ["1", "3", "4"], {"1"}),
                                    (None, [], {"0", "1", "2"})):
            request = {"stage": "synthesize", "manual": True,
                       "papers": [{"paper_id": key, "version": "1"} for key in ids]}
            with (patch("scholarradar.reading.reading_list", return_value=rows),
                  patch("scholarradar.reading.synthesize_day") as synthesize,
                  patch("scholarradar.knowledge.synthesize_day", side_effect=AssertionError("automatic synthesis")),
                  patch("scholarradar.reading.fulltext_results",
                        return_value={key: {"status": "integrated"} for key in expected})):
                lock, state = claim_job(root, date, request=request)
                result = execute_job(root, lock, state)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["summary"]["pending"], 0)
            synthesize.assert_called_once()
            self.assertEqual(synthesize.call_args.kwargs["allowed_ids"], expected)
