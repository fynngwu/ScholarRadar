from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.pipeline import main, rough_checkpoint, run_day
from scholarradar.prefilter import CONFIG
from scholarradar.reading import update_choices
from test_batch import completed
from test_daily import feed


class PipelineTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.day = "2026-12-09"

    def invoke(self, *args):
        output = StringIO()
        if args[0] == "run":
            args = (*args, "--history-cache-only")
        with patch("sys.argv", ["pipeline", "--root", str(self.root), *args]), redirect_stdout(output):
            return main(), output.getvalue()

    def test_resumes_from_frozen_rss_and_reuses_completed_readings(self):
        config = json.loads(CONFIG.read_text())
        config["preferred_categories"] = ["cs.DS", "math.OC"]
        config_path = self.root / "config.json"
        config_path.write_text(json.dumps(config))
        first_id, second_id = "2612.00123", "2612.00124"
        submitted_at = "2026-12-08T15:28:00Z"
        entries = []
        for category, paper_id in zip(config["preferred_categories"], (first_id, second_id)):
            xml = feed(category).replace(first_id, paper_id).replace("New study.", "Distributed LLM inference.")
            (self.root / f"{category}.xml").write_text(xml)
            entries.append(f'<entry><id>https://arxiv.org/abs/{paper_id}v1</id>'
                           f'<published>{submitted_at}</published><arxiv:primary_category term="{category}"/></entry>')
        atom = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
                + "".join(entries) + "</feed>").encode()
        with patch("scholarradar.daily.download", side_effect=[b"<feed/>", atom]) as download, \
                patch("scholarradar.pipeline.fetch_openalex", return_value={"papers": {}}) as openalex, \
                patch.dict("os.environ", {"WB2API_KEY": "test-key"}), \
                patch("scholarradar.batch.subprocess.run", side_effect=[
                    completed([first_id]), completed([]), completed([second_id]),
                ]) as codex:
            with self.assertRaises(SystemExit) as error, patch("sys.stderr", new_callable=StringIO) as stderr:
                self.invoke("run", "--date", self.day, "--config", str(config_path), "--rss-dir", str(self.root))
            self.assertEqual(error.exception.code, 2)
            self.assertIn("Atom lacks submission dates", stderr.getvalue())
            status, result = self.invoke("run", "--date", self.day)
            self.assertEqual(status, 1)
            self.assertEqual(json.loads(result)["pending_paper_ids"], [second_id])
            update_choices(self.root, [(first_id, "1"), (second_id, "1")], "skip")
            status, result = self.invoke("run", "--date", self.day)
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(result)["completed_count"], 1)
            states = {row["paper_id"]: row["reading_status"] for row in rough_checkpoint(self.root / self.day)["papers"]}
            self.assertEqual(states, {first_id: "completed", second_id: "skipped"})
            update_choices(self.root, [(first_id, "1"), (second_id, "1")], "restore")
            status, result = self.invoke("run", "--date", self.day)
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(result)["completed_count"], 2)
            self.assertEqual(self.invoke("run", "--date", self.day), (status, result))

        openalex.assert_called_once()
        self.assertEqual(download.call_count, 2)
        self.assertEqual([[paper["paper_id"] for paper in json.loads(call.kwargs["input"])["papers"]]
                          for call in codex.call_args_list], [[first_id, second_id], [second_id], [second_id]])
        _, history = self.invoke("history", "--paper-id", f"{first_id}v1")
        paper, = json.loads(history)
        self.assertEqual((paper["publication_date"], paper["reading_status"]), (self.day, "completed"))
        self.assertEqual(paper["submitted_at"], submitted_at)
        _, history = self.invoke("history")
        day, = json.loads(history)
        self.assertEqual(day["reading_budget"], {"total": 35, "frontier": 30, "historical": 5})
        self.assertEqual(day["historical_selected"], 0)
        self.assertEqual(day["featured_count"], 0)
        _, report = self.invoke("show", self.day, "--markdown")
        self.assertIn("精选论文（0 篇）", report)
        report_path = self.root / self.day / "report.md"
        self.assertEqual(report, report_path.read_text())
        report_path.unlink()
        self.assertEqual(self.invoke("show", self.day, "--markdown"), (0, report))
        self.assertEqual(self.invoke("run", "--date", self.day), (status, result))
        self.assertEqual(report_path.read_text(), report)

    def test_mismatched_snapshot_is_never_archived_under_requested_date(self):
        source = self.root / "daily.json"
        source.write_text(json.dumps({"publication_date": self.day, "feeds": {}, "papers": []}))
        with self.assertRaises(SystemExit) as error, patch("sys.stderr", new_callable=StringIO) as stderr:
            self.invoke("run", "--date", "2026-12-08", "--daily-file", str(source))
        self.assertEqual(error.exception.code, 2)
        self.assertIn("expected 2026-12-08", stderr.getvalue())
        self.assertEqual(json.loads(self.invoke("history")[1]), [])

    def test_invalid_imports_can_be_corrected_and_rerun(self):
        source = self.root / "daily.json"
        openalex = self.root / "openalex.json"
        source.write_text(json.dumps({"publication_date": self.day, "feeds": {}, "papers": [{}]}))
        openalex.write_text("[]")
        for corrected_source in (False, True):
            if corrected_source:
                source.write_text(json.dumps({"publication_date": self.day, "feeds": {}, "papers": []}))
            with self.assertRaises(SystemExit) as error, patch("sys.stderr", new_callable=StringIO):
                self.invoke("run", "--date", self.day, "--daily-file", str(source), "--openalex", str(openalex))
            self.assertEqual(error.exception.code, 2)
        openalex.write_text('{"papers": {}}')
        status, output = self.invoke("run", "--date", self.day, "--openalex", str(openalex))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["selected"], 0)

    def test_atom_timeout_resumes_only_missing_first_versions(self):
        directory = self.root / self.day
        directory.mkdir()
        first, second = "2612.00123", "2612.00124"
        papers = [{"paper_id": key, "version": "1", "primary_category": "cs.DS", "authors": []}
                  for key in (first, second)]
        (directory / "source.json").write_text(json.dumps({
            "listing": {"publication_date": self.day, "papers": papers}, "config": {},
        }))
        atom = f'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
            <entry><id>https://arxiv.org/abs/{first}v1</id><published>2026-12-08T15:28:00Z</published>
            <arxiv:primary_category term="cs.DS"/></entry></feed>'''

        def interrupted(rows):
            yield atom
            raise TimeoutError()

        with patch("scholarradar.pipeline.fetch_atom", side_effect=interrupted), self.assertRaises(TimeoutError):
            run_day(self.root, publication_date=self.day)
        with patch("scholarradar.pipeline.fetch_atom", side_effect=TimeoutError) as retry, self.assertRaises(TimeoutError):
            run_day(self.root, publication_date=self.day)
        retry.assert_called_once_with([papers[1]])
