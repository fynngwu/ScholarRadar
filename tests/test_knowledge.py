import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

from scholarradar.fulltext import FullTextUnavailable
from scholarradar.knowledge import (
    DEEP_SCHEMA, fulltext_results, get_idea, list_ideas, list_inspirations, read_deep, run_knowledge, synthesize_day,
)


QUOTE = "We retain a monotone bound over the active search neighborhood."


def paper(key, title):
    return {"paper_id": key, "version": "1", "title": title, "abstract": "An introduction to neighborhood search.",
            "reading": {"result": {"mechanism": "Monotone bound", "evidence": ["search"]}}}


def idea(title):
    return {"title": title, "summary": "保留已知的界。", "principle": "单调界限制候选扩展。", "category": "组合优化 / 局部搜索",
            "aliases": ["monotone bound"], "conditions": ["界单调"], "complexity": "", "limitations": [],
            "importance": 3}


def fulltext(root, row):
    return {"url": f"https://arxiv.org/pdf/{row['paper_id']}v1", "sha256": "resolved-pdf-hash",
            "pages": [{"page": 3, "text": QUOTE}]}


class KnowledgeTests(unittest.TestCase):
    def test_skip_defers_checkpointed_deep_work_and_synthesis_until_restore(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        first, second = paper("2612.11111", "已精读"), paper("2612.11112", "待精读")
        day = {"publication_date": "2026-12-10", "papers": [first, second]}

        def load(root, row):
            if row is second:
                raise URLError("temporary failure")
            return fulltext(root, row)

        def batch(inputs, database, *, result_schema, **options):
            if result_schema == DEEP_SCHEMA:
                value = {"ideas": [{**idea("保留界"), "evidence": [{"page": 3, "quote": QUOTE}]}]}
            else:
                payload = json.loads(inputs[0].abstract)
                self.assertEqual(len(payload["candidates"]), 2)
                value = {"edits": [], "inspirations": [], "discarded": []}
            return {"papers": [{"paper_id": row.paper_id, "call_id": 1, "result": value} for row in inputs],
                    "attempts": [], "pending_paper_ids": []}

        with patch("scholarradar.knowledge.run_batch", side_effect=batch) as calls:
            with patch("scholarradar.knowledge.load_fulltext", side_effect=load):
                initial = read_deep(root, day)
            self.assertEqual(initial["deep_completed"], 1)
            skipped = {(row["paper_id"], row["version"]) for row in day["papers"]}
            with patch("scholarradar.knowledge.load_fulltext", side_effect=fulltext) as pdf:
                self.assertEqual(run_knowledge(root, day, skipped=skipped)["pending_paper_ids"], [])
                pdf.assert_not_called()
                self.assertEqual(calls.call_count, 1)
                self.assertEqual(fulltext_results(root, day["publication_date"])[first["paper_id"]]["status"], "read")
                resumed = read_deep(root, day)
                self.assertEqual(resumed["deep_completed"], 2)
                self.assertEqual([call.args[1] for call in pdf.call_args_list], [second])
            self.assertEqual(synthesize_day(root, day)["status"], "completed")
            self.assertEqual(calls.call_count, 3)

    def test_partial_day_retries_remaining_pdf_without_duplicate_ideas_and_merges_prior_evidence(self):
        left, right = paper("2612.11111", "左界"), paper("2612.11112", "右界")
        day = {"publication_date": "2026-12-09", "papers": [left, right]}
        calls = []

        def batch(inputs, database, *, result_schema, accept_result, **options):
            calls.append([row.paper_id for row in inputs])
            outputs = []
            for item in inputs:
                if result_schema == DEEP_SCHEMA:
                    row = idea(item.title)
                    bad = {"ideas": [{**row, "evidence": [{"page": 2, "quote": QUOTE}]}]}
                    self.assertFalse(accept_result(item, bad))
                    value = {"ideas": [{**row, "evidence": [{"page": 3, "quote": QUOTE}]}]}
                else:
                    payload = json.loads(item.abstract)
                    candidate_id, candidate = next(iter(payload["candidates"].items()))
                    existing = payload["prior_ideas"]
                    edit = {**idea(candidate["title"]), "key": "new-1", "prior_ids": [],
                            "candidate_ids": [candidate_id], "related_keys": list(existing)}
                    inspirations = []
                    if payload["publication_date"] == "2026-12-10":
                        kept = next(iter(existing))
                        edit.update(key=kept, prior_ids=list(existing), related_keys=[])
                    elif existing:
                        inspirations = [{"title": "比较搜索界", "hypothesis": "组合界使扩展数下降 10%。",
                                         "idea_keys": ["new-1", next(iter(existing))], "design": "固定随机种子。",
                                         "baseline": "逐个使用两个界。", "metric": "扩展数。",
                                         "falsification": "扩展数下降小于 10%。"}]
                    value = {"edits": [edit], "discarded": [], "inspirations": inspirations}
                self.assertTrue(accept_result(item, value))
                outputs.append({"paper_id": item.paper_id, "call_id": len(calls), "result": value})
            return {"papers": outputs, "attempts": [{"call_id": len(calls), "errors": []}], "pending_paper_ids": []}

        def temporary_outage(root, row):
            if row == right:
                raise URLError("temporary DNS failure")
            return fulltext(root, row)

        with TemporaryDirectory() as directory, patch("scholarradar.knowledge.run_batch", side_effect=batch):
            root = Path(directory)
            with patch("scholarradar.knowledge.load_fulltext", side_effect=temporary_outage):
                first = run_knowledge(root, day)
            self.assertEqual(first["status"], "partial")
            self.assertEqual(first["pending_paper_ids"], [right["paper_id"]])
            self.assertEqual(len(list_ideas(root)), 1)

            with patch("scholarradar.knowledge.load_fulltext", side_effect=fulltext):
                second = run_knowledge(root, day)
                self.assertEqual(second["status"], "completed")
                self.assertEqual(second["ideas_added"], 2)
                self.assertEqual(second["deep_completed"], 2)
                self.assertEqual(run_knowledge(root, day), second)
                self.assertEqual(len(calls), 4)
                self.assertEqual(calls[2], [right["paper_id"]])
                self.assertEqual(len(list_ideas(root, "单调")), 2)
                self.assertEqual(len(list_ideas(root, "monotone bound")), 2)
                self.assertEqual(list_inspirations(root)[0]["metric"], "扩展数。")

                third = run_knowledge(root, {"publication_date": "2026-12-10", "papers": [
                    paper("2612.11113", "双界"),
                ]})
            self.assertEqual(third["ideas_superseded"], 1)
            self.assertEqual(third["ideas_updated"], 1)
            surviving, = list_ideas(root)
            evidence = get_idea(root, surviving["id"])["evidence"]
            self.assertEqual({row["paper_id"] for row in evidence}, {"2612.11111", "2612.11112", "2612.11113"})
            self.assertTrue(all(row["page"] == 3 and row["quote"] == QUOTE for row in evidence))
            self.assertEqual(list_inspirations(root)[0]["idea_ids"], [surviving["id"]])

    def test_archive_without_knowledge_is_empty(self):
        with TemporaryDirectory() as directory:
            self.assertEqual(list_ideas(directory), [])
            self.assertEqual(list_inspirations(directory), [])
            self.assertIsNone(get_idea(directory, "missing"))

    def test_terminal_pdf_replaced_without_spending_an_extra_model_seat(self):
        first = paper("2612.11120", "第一篇")
        second = paper("2612.11121", "候补篇")
        last = paper("2612.11122", "未使用候补篇")
        classic = paper("doi:10.1000/classic", "不可用的经典论文")
        day = {"publication_date": "2026-12-09", "papers": [first, second, last],
               "historical_papers": [classic], "featured_paper_ids": [first["paper_id"], second["paper_id"]]}

        def batch(inputs, database, **options):
            return {"papers": [{"paper_id": item.paper_id, "call_id": 1, "result": {"ideas": []}}
                               for item in inputs], "attempts": [], "pending_paper_ids": []}

        def pdf(root, row):
            if row == classic:
                raise FullTextUnavailable("No PDF")
            return fulltext(root, row)

        with (TemporaryDirectory() as root,
              patch("scholarradar.knowledge.load_fulltext", side_effect=pdf) as load,
              patch("scholarradar.knowledge.run_batch", side_effect=batch) as call):
            report = run_knowledge(root, day, deep_limit=2)
            self.assertEqual(report["status"], "completed")
            self.assertEqual(report["selected"], 2)
            self.assertEqual(report["deep_completed"], 2)
            self.assertEqual(report["unavailable_paper_ids"], [classic["paper_id"]])
            self.assertEqual(call.call_count, 1)
            self.assertEqual([item.paper_id for item in call.call_args.args[0]], [first["paper_id"], second["paper_id"]])
            self.assertEqual([item.args[1] for item in load.call_args_list], [first, classic, second])

    def test_repeated_unverified_evidence_advances_to_the_next_pdf(self):
        first = paper("2612.11120", "引句校验失败")
        reserve = paper("2612.11121", "候补篇")
        day = {"publication_date": "2026-12-09", "papers": [first, reserve]}

        def batch(inputs, database, **options):
            picked, = inputs
            key = picked.paper_id
            if key == first["paper_id"]:
                errors = [{"code": "unverified_evidence", "paper_id": key}]
                attempts = [{"call_id": 1, "errors": errors}, {"call_id": 2, "errors": errors}]
                return {"papers": [{"paper_id": key, "result": None}], "attempts": attempts,
                        "pending_paper_ids": [key]}
            return {"papers": [{"paper_id": key, "call_id": 3, "result": {"ideas": []}}],
                    "attempts": [{"call_id": 3, "errors": []}], "pending_paper_ids": []}

        with (TemporaryDirectory() as root,
              patch("scholarradar.knowledge.load_fulltext", side_effect=fulltext),
              patch("scholarradar.knowledge.run_batch", side_effect=batch) as call):
            report = run_knowledge(root, day, deep_limit=1)
            self.assertEqual(report["status"], "completed")
            self.assertEqual(report["deep_completed"], 1)
            self.assertEqual(report["unavailable_paper_ids"], [first["paper_id"]])
            self.assertEqual(report["call_ids"], [1, 2, 3])
            self.assertEqual([args.args[0][0].paper_id for args in call.call_args_list],
                             [first["paper_id"], reserve["paper_id"]])
