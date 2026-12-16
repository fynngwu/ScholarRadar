import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.batch import completed_paper_ids
from scholarradar.historical import select_historical
from scholarradar.pipeline import read_history, run_day
from scholarradar.prefilter import CONFIG
from test_batch import completed


def work(work_id, title, text, *, doi=None, refs=(), locations=(), field=None):
    inverted = {}
    for position, word in enumerate(text.split()):
        inverted.setdefault(word, []).append(position)
    return {"id": f"https://openalex.org/{work_id}", "display_name": title,
            "doi": f"https://doi.org/{doi}" if doi else None, "locations": list(locations),
            "primary_topic": {"field": {"display_name": field}},
            "publication_date": "1964-06-01", "publication_year": 1964, "cited_by_count": 100,
            "citation_normalized_percentile": {"value": 0.97}, "referenced_works": [
                f"https://openalex.org/{ref}" for ref in refs], "abstract_inverted_index": inverted}


class HistoricalTests(TestCase):
    def test_backfill_preserves_transfer_quota_and_excludes_books(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        config = json.loads(CONFIG.with_name("priority.json").read_text())
        config["historical"] = {"quotas": {"classic": 1, "impact": 1, "citation": 0, "transfer": 1},
                                "classic_dois": {}, "impact_searches": ["inference"],
                                "transfer_searches": {"queues": {"terms": ["queueing"], "fields": ["Mathematics"]}}}

        def fetch(entity, params):
            if params.get("search") == "queues":
                rows = [work(key, "Queueing", "We propose a queueing model", field="Mathematics")
                        for key in ("W1", "W2", "W3")]
                rows[0]["type"] = "book"
                return {"results": rows}
            if params.get("search") == "inference":
                return {"results": [work(key, "A model", "LLM serving") for key in ("W4", "W5")]}
            return {"results": []}

        with patch("scholarradar.historical.openalex_request", side_effect=fetch):
            result = select_historical(root / "history.sqlite3", config, budget=3, fill_quota=True)
        self.assertEqual(result["counts"]["transfer"], 1)
        self.assertEqual(result["counts"]["impact"], 2)
        self.assertNotIn("W1", [item["work_id"] for item in result["papers"]])

    def test_backfill_resumes_an_underfilled_archive_without_rereading_papers(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        config = json.loads(CONFIG.with_name("aad.json").read_text())
        config["historical"] = {"quotas": {"classic": 1, "impact": 2, "citation": 0, "transfer": 0},
                                "impact_searches": ["routing"]}
        config_path = root / "config.json"
        config_path.write_text(json.dumps(config))
        day = "2026-12-10"
        snapshot = root / "release.json"
        snapshot.write_text(json.dumps({"publication_date": day, "feeds": {}, "papers": []}))
        enrichment = root / "openalex.json"
        enrichment.write_text('{"papers": {}}')
        works = [work(key, "Vehicle routing heuristics", "We introduce a local search.")
                 for key in ("W1", "W2", "W3")]

        def openalex(entity, params):
            return {"results": works if params.get("search") == "routing" else [], "meta": {}}

        with (patch("scholarradar.historical.openalex_request", side_effect=openalex),
              patch.dict("os.environ", {"WB2API_KEY": "test-key"}),
              patch("scholarradar.batch.subprocess.run", return_value=completed(["W1", "W2"]))):
            first = run_day(root, publication_date=day, daily_file=snapshot, openalex_path=enrichment,
                            config_path=config_path)
        self.assertEqual(first["statistics"]["historical_shortfall"], 1)
        options = {"publication_date": day, "history_cache_only": True, "backfill_history": True}
        plan = run_day(root, **options, plan_only=True)
        self.assertEqual(plan["historical_selected"], 3)
        with (patch.dict("os.environ", {"WB2API_KEY": "test-key"}),
              patch("scholarradar.batch.subprocess.run", return_value=completed(["W3"])) as codex):
            resumed = run_day(root, **options)
        self.assertEqual(resumed["statistics"]["historical_shortfall"], 0)
        self.assertEqual(resumed["statistics"]["historical_completed"], 3)
        self.assertEqual(resumed["statistics"]["historical_counts"]["impact"], 3)
        codex.assert_called_once()
        self.assertEqual([p["paper_id"] for p in json.loads(codex.call_args.kwargs["input"])["papers"]], ["W3"])

    def test_openalex_routes_feed_day_plan_and_completed_readings_leave_pool(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        config = json.loads(CONFIG.with_name("aad.json").read_text())
        config["historical"] = {"quotas": {"classic": 1, "impact": 1, "citation": 2, "transfer": 1},
                                "classic_dois": {"10.1010/classic": "Foundational routing algorithm"},
                                "impact_searches": ["routing"],
                                "transfer_searches": {"imaging": {"terms": ["adaptive mesh refinement"],
                                                                  "fields": ["Medicine"]}}}
        config_path = root / "config.json"
        config_path.write_text(json.dumps(config))
        frontier = {"paper_id": "2612.00123", "version": "1", "title": "Vehicle routing",
                    "abstract": "We use local search.", "submitted_at": "2026-12-08T16:00:00Z"}
        classic = work("W1", "A classic algorithm for vehicle routing", "We optimize vehicle routing.",
                       doi="10.1010/classic", refs=["W3"])
        impact = work("W2", "Related advances in combinatorial optimization", "We propose a new local search.")
        reference = work("W3", "Vehicle routing via branch and bound", "A reference for routing.")
        citing = work("W4", "Efficient local search for vehicle routing", "We introduce a local search for routing.",
                      refs=["W1"])
        transfer = work("W5", "Adaptive mesh refinement for imaging", "We propose adaptive mesh refinement.",
                        field="Medicine")
        alias = work("W6", "Vehicle routing with a different title", "We propose combinatorial optimization.",
                     doi="10.1010/duplicate", locations=[{"landing_page_url": "https://arxiv.org/abs/2612.00123v1"}])

        def openalex(entity, params):
            self.assertEqual(entity, "works")
            query = params["filter"].split(",")[0]
            rows = {"doi:10.1010/classic": [classic], "openalex:W3": [reference], "cites:W1": [citing]}
            return {"results": rows.get(query, {"routing": [alias, impact], "imaging": [transfer]}.get(
                params.get("search"), [])), "meta": {"next_cursor": "next"}}

        day = "2026-12-09"
        snapshot = root / "daily.json"
        snapshot.write_text(json.dumps({"publication_date": day, "feeds": {}, "papers": [frontier]}))
        enrichment = root / "openalex.json"
        enrichment.write_text('{"papers": {}}')
        database = root / "analysis.sqlite3"
        with patch("scholarradar.historical.openalex_request", side_effect=OSError("temporary outage")):
            with self.assertRaisesRegex(OSError, "OpenAlex refresh incomplete"):
                run_day(root, publication_date=day, daily_file=snapshot, openalex_path=enrichment,
                        config_path=config_path, plan_only=True)
        self.assertFalse((root / day / "historical-selection.json").exists())
        with patch("scholarradar.historical.openalex_request", side_effect=openalex), \
                patch("scholarradar.batch.subprocess.run") as codex:
            plan = run_day(root, publication_date=day, daily_file=snapshot, openalex_path=enrichment,
                           config_path=config_path, plan_only=True)
            codex.assert_not_called()
        self.assertFalse(database.exists())
        historical = plan["historical"]
        self.assertEqual(plan["frontier_selected"], 1)
        self.assertEqual(historical["counts"], {"classic": 1, "impact": 1, "citation": 2, "transfer": 1})
        self.assertEqual(historical["pool_size"], 6)
        papers = historical["papers"]
        self.assertNotIn("W6", [paper["work_id"] for paper in papers])
        trace = {paper["work_id"]: paper["origins"][-1] for paper in papers if paper["selection"] == "citation"}
        self.assertEqual(trace["W3"], {"lane": "citation", "anchor": "W1", "direction": "reference"})
        self.assertEqual(trace["W4"], {"lane": "citation", "anchor": "W1", "direction": "citing"})
        later = "2026-12-10"
        snapshot.write_text(json.dumps({"publication_date": later, "feeds": {}, "papers": []}))
        later_plan = run_day(root, publication_date=later, daily_file=snapshot, openalex_path=enrichment,
                             config_path=config_path, plan_only=True, history_cache_only=True)
        self.assertEqual(later_plan["historical_selected"], 5)
        identities = [frontier["paper_id"], *(paper["paper_id"] for paper in papers)]
        with patch.dict("os.environ", {"WB2API_KEY": "test-key"}), \
                patch("scholarradar.historical.openalex_request", side_effect=AssertionError("frozen selection")), \
                patch("scholarradar.batch.subprocess.run", return_value=completed(identities)) as codex:
            archived = run_day(root, publication_date=day)
        self.assertEqual(archived["statistics"]["historical_completed"], 5)
        self.assertEqual(archived["statistics"]["frontier_completed"], 1)
        self.assertEqual(len(json.loads(codex.call_args.kwargs["input"])["papers"]), 6)
        self.assertEqual(completed_paper_ids(database), set(identities))
        with patch("scholarradar.batch.subprocess.run") as codex:
            later_day = run_day(root, publication_date=later)
            self.assertEqual(later_day["statistics"]["historical_selected"], 0)
            codex.assert_not_called()
        found, = read_history(root, "https://doi.org/10.1010/classic")
        self.assertEqual(found["reading_status"], "completed")
        unread = select_historical(root / "historical.sqlite3", config, budget=20, refresh=False,
                                   completed=completed_paper_ids(database))
        self.assertEqual(unread["papers"], [])
