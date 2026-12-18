import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.automation import claim_job, execute_job
from scholarradar.knowledge import knowledge_status
from scholarradar.prefilter import PROFILE
from scholarradar.preferences import read_feedback
from scholarradar.reading import ranked_papers, reading_list, run_selected, update_choices
from test_knowledge import fulltext
from test_web_storage import archive_day


class ReadingTests(TestCase):
    def test_ranked_papers_returns_only_current_picks_with_historical_versions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        release = "2026-12-10"
        selected = {"paper_id": "2612.00123", "version": 1, "selection": "exploration"}
        unselected = {"paper_id": "2612.00124", "version": 1, "selection": None}
        historical = {"paper_id": "doi:10.1000/classic", "version": "openalex", "work_id": "W123"}
        directory = root / release
        directory.mkdir()
        (directory / "metadata.json").write_text(json.dumps({
            "profile": PROFILE, "papers": [selected, unselected], "selection": {"papers": [unselected, selected]},
        }))
        (directory / "historical-selection.json").write_text(json.dumps({"papers": [historical]}))
        frontier, history = ranked_papers(root)
        self.assertEqual((frontier["paper_id"], frontier["source"], frontier["selection"]),
                         (selected["paper_id"], "frontier", "exploration"))
        self.assertEqual(history, {**historical, "source": "historical", "publication_date": release})
        update_choices(root, [(historical["paper_id"], historical["version"])], "skip")
        self.assertTrue(reading_list(root)[0]["skipped"])

    def test_selected_deep_resumes_the_original_checkpoint_for_only_the_requested_papers(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        keys = [(f"2612.0012{i}", "1") for i in range(3)]
        archive_day(root, "2026-12-10", [
            {"paper_id": key, "version": version, "title": key, "abstract": "An abstract."} for key, version in keys
        ])
        calls = []

        def batch(papers, database, **options):
            ids = [row.paper_id for row in papers]
            calls.append(ids)
            failed = ids[1:] if len(calls) == 1 else []
            errors = [{"code": "unverified_evidence", "paper_id": key} for key in failed]
            return {"papers": [{"paper_id": key, "call_id": len(calls), "result": {"ideas": []}}
                               for key in ids if key not in failed],
                    "attempts": [{"call_id": len(calls), "phase": "retry", "errors": errors,
                                  "pending_paper_ids": failed}],
                    "pending_paper_ids": failed}

        def read(choices):
            return run_selected(root, "deep", choices, True, lambda stage: None)

        with (patch("scholarradar.knowledge.load_fulltext", side_effect=fulltext),
              patch("scholarradar.knowledge.run_batch", side_effect=batch)):
            self.assertEqual(read(keys), {"chosen": 3, "completed": 1, "partial": True})
            key, = {row["deep_run"] for row in reading_list(root)}
            self.assertEqual(read(keys[:2]), {"chosen": 2, "completed": 2, "partial": False})
            report = knowledge_status(root, key)
            self.assertEqual(report["call_ids"], [1, 2])
            self.assertEqual(report["deep_evidence_failures"], {key: 1 for key, _ in keys[1:]})
            self.assertEqual(report["deep_retry_counts"], {key: 1 for key, _ in keys[1:]})
            self.assertIn(keys[2][0], report["pending_paper_ids"])
            self.assertEqual(read(keys[2:]), {"chosen": 1, "completed": 1, "partial": False})
            self.assertEqual(read(keys), {"chosen": 3, "completed": 3, "partial": False})
        self.assertEqual({row["deep_run"] for row in reading_list(root)}, {key})
        self.assertEqual(calls, [[key for key, _ in keys], [keys[1][0]], [keys[2][0]]])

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

    def test_digest_includes_unselected_versions_across_dates_and_persists_queue(self):
        from scholarradar.reading import digest, resolve_papers
        root = Path(self.enterContext(TemporaryDirectory()))
        for day in ("16", "17"):
            directory = root / f"2026-12-{day}"
            directory.mkdir()
            papers = [{"paper_id": f"2612.{day}{n:03}", "version": "1", "title": f"Paper {n}",
                       "abstract": "KV cache", "authors": [{"name": "Li", "affiliations": ["University"]}],
                       "primary_category": "cs.DC", "matched_topics": ["Serving"], "score": n / 100,
                       "selection": "relevance" if n >= 21 else None} for n in range(51)]
            (directory / "metadata.json").write_text(json.dumps({
                "profile": PROFILE, "papers": papers, "selection": {"papers": papers},
            }))
        keys = [("2612.16000", "1"), ("2612.17000", "1")]
        update_choices(root, keys, "queue")
        self.assertTrue(all(row["queued"] for row in resolve_papers(root, keys)))
        page = digest(root, None, "all", 0, 100, "", "", "", "", "", 50, 50)
        self.assertEqual((page["total"], page["counts"]["picks"], page["counts"]["queued"]), (51, 30, 1))
        self.assertEqual(page["papers"][0]["paper_id"], keys[1][0])
        older = digest(root, "2026-12-16", "all", 0, 1, "serving", "univ", "li", "cache", "queued", 0, 50)
        self.assertEqual([p["paper_id"] for p in older["papers"]], [keys[0][0]])
        update_choices(root, keys[:1], "dequeue")
        self.assertEqual([r["queued"] for r in resolve_papers(root, keys)], [False, True])
