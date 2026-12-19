import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

from scholarradar import knowledge_graph as graph
from scholarradar.fulltext import FullTextUnavailable
from scholarradar.knowledge import (
    DEEP_SCHEMA, fulltext_results, list_inspirations, prepare_store, read_deep, review_period, run_knowledge, synthesize_day,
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


def concept(key, name="单调界", english="Monotone Bound", **fields):
    return {"key": key, "name": name, "english": english, "aliases": [], "group": "搜索", "level": 1,
            "domains": ["组合优化"], "definition": "按单调关系限制搜索的界。", "problem": "限制扩展。",
            "conditions": [], "limitations": [], **fields}


def application(ideas, refs, domains=None):
    return {"ideas": ideas, "evidence": refs, "domains": domains or ["组合优化"],
            "problem": "如何限制搜索？", "method": "构建单调界并检查后续节点。",
            "conditions": ["界单调"], "effect": "", "effect_evidence": ""}


def analysis():
    return {name: {"text": "有据", "evidence": [1]}
            for name in DEEP_SCHEMA["properties"]["analysis"]["properties"]}


def response(inputs, value, call_id):
    return {"papers": [{"paper_id": item.paper_id, "call_id": call_id, "cache_key": "test", "result": value} for item in inputs],
            "attempts": [{"call_id": call_id, "errors": []}], "pending_paper_ids": []}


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
                value = {"analysis": analysis(), "ideas": [{**idea("保留界"), "evidence": [1]}]}
            else:
                payload = json.loads(inputs[0].abstract)
                self.assertEqual(len(payload["readings"]), 2)
                value = {"concepts": [], "applications": [], "relations": []}
            return {"papers": [{"paper_id": row.paper_id, "call_id": 1, "cache_key": "test", "result": value} for row in inputs],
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

    def test_partial_day_resumes_and_two_papers_share_one_short_concept(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        left, right = paper("2612.11111", "左界"), paper("2612.11112", "右界")
        day = {"publication_date": "2026-12-09", "papers": [left, right]}
        calls = []

        def batch(inputs, database, *, result_schema, accept_result, **options):
            calls.append([row.paper_id for row in inputs])
            item, = inputs
            if result_schema == DEEP_SCHEMA:
                # More than two candidate mechanisms survive the deep-reading schema.
                self.assertNotIn("maxItems", DEEP_SCHEMA["properties"]["ideas"])
                candidate = idea(item.title)
                bad = {"analysis": analysis(), "ideas": [{**candidate, "evidence": [2]}]}
                self.assertFalse(accept_result(item, bad))
                value = {"analysis": analysis(), "ideas": [{**candidate, "evidence": [1]} for _ in range(3)]}
            else:
                payload = json.loads(item.abstract)
                self.assertEqual(len(payload["readings"]), 3)
                evidence, = payload["evidence"]
                created = [concept("new-1")] if not payload["existing"] else []
                node_id = "new-1" if created else next(iter(payload["existing"]))
                value = {"concepts": created, "applications": [application(
                    [node_id], [evidence], ["算法"] if created else ["系统"])], "relations": []}
                self.assertFalse(accept_result(item, {**value, "applications": [application([node_id], ["fake"])]}))
                self.assertFalse(accept_result(item, {**value, "applications": [
                    {**application([node_id], [evidence]), "effect": "未经核验的加速"}]}))
            self.assertTrue(accept_result(item, value))
            return response(inputs, value, len(calls))

        def temporary_outage(root, row):
            if row == right:
                raise URLError("temporary DNS failure")
            return fulltext(root, row)

        with patch("scholarradar.knowledge.run_batch", side_effect=batch):
            with patch("scholarradar.knowledge.load_fulltext", side_effect=temporary_outage):
                first = run_knowledge(root, day)
            self.assertEqual(first["status"], "partial")
            self.assertEqual(first["pending_paper_ids"], [right["paper_id"]])
            self.assertEqual(graph.catalog(root)["total"], 1)
            with patch("scholarradar.knowledge.load_fulltext", side_effect=fulltext):
                second = run_knowledge(root, day)
                self.assertEqual(second["status"], "completed")
                self.assertEqual(second["ideas_added"], 1)
                self.assertEqual(second["deep_completed"], 2)
                self.assertEqual(run_knowledge(root, day), second)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[2], [right["paper_id"]])
        shared, = graph.catalog(root, "单调")["ideas"]
        self.assertEqual(shared, graph.catalog(root, "Monotone Bound")["ideas"][0])
        self.assertEqual(set(shared["domains"]), {"系统", "算法", "组合优化"})
        self.assertEqual(shared["paper_count"], 2)
        self.assertFalse(graph.problem_sources(root, "不同品牌 GPU 混合部署的大模型推理吞吐量")["ideas"])
        self.assertEqual(graph.problem_sources(root, "如何利用单调界？")["ideas"][0]["id"], shared["id"])
        details = graph.detail(root, shared["id"])
        self.assertEqual({row["paper_id"] for row in details["applications"]}, {left["paper_id"], right["paper_id"]})
        self.assertTrue(all(row["evidence"][0]["page"] == 3 for row in details["applications"]))

    def test_review_merges_preserving_evidence_relationships_alias_and_old_id(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        proof = {"paper_id": "2612.11111", "version": "1", "pdf_sha256": "test", "page": 3, "quote": QUOTE,
                 "url": "", "title": "Archive paper", "publication_date": "2026-12-09"}
        with sqlite3.connect(graph.database(root)) as store:
            prepare_store(store)
            graph.absorb(store, {"concepts": [concept("new-1"), concept("new-2", "单调上界", "Monotone Upper Bound"),
                                             concept("new-3", "剪枝", "Pruning")],
                                 "applications": [application(["new-2"], ["E"])],
                                 "relations": [{"source": "new-3", "target": "new-2", "relation": "depends_on"}]},
                         {"E": proof})
            # Unlinked concepts must exist before this fixture's review period.
            store.execute("UPDATE concepts SET payload=json_set(payload, '$.created_at', '2026-12-09')")
            nodes = {item["name"]: ref for ref, item in graph.active_concepts(store).items()}
            graph.record_inspirations(store, [{"title": "比较界", "hypothesis": "缩小查询范围", "design": "固定数据",
                                              "baseline": "完整搜索", "metric": "访问数", "falsification": "访问数不降",
                                              "idea_keys": [nodes["单调上界"]]}], {}, "2026-12-09")

        def batch(inputs, database, *, accept_result, **options):
            plan = {"concepts": [], "edits": [], "merges": [{"source": nodes["单调上界"], "target": nodes["单调界"]}],
                    "relations": [], "inspirations": []}
            self.assertTrue(accept_result(inputs[0], plan))
            self.assertFalse(accept_result(inputs[0], {**plan, "relations": [{
                "source": nodes["单调界"], "target": nodes["剪枝"], "relation": "depends_on",
            }]}))
            return response(inputs, plan, 1)

        with patch("scholarradar.knowledge.run_batch", side_effect=batch) as run:
            self.assertTrue(review_period(root, "weekly", "2026-12-06")["noop"])
            run.assert_not_called()
            result = review_period(root, "weekly", "2026-12-13")
            self.assertEqual(result["ideas_superseded"], 1)
            self.assertTrue(review_period(root, "weekly", "2026-12-13")["noop"])
            run.assert_called_once()
        detail = graph.detail(root, nodes["单调界"])
        self.assertEqual(detail["applications"][0]["evidence"][0]["quote"], QUOTE)
        self.assertEqual(detail["links"][0]["idea"]["name"], "剪枝")
        self.assertIn("单调上界", detail["aliases"])
        self.assertEqual(graph.detail(root, nodes["单调上界"])["successors"][0]["id"], nodes["单调界"])
        self.assertEqual(list_inspirations(root)[0]["idea_ids"], [nodes["单调界"]])

    def test_archive_without_knowledge_is_empty(self):
        with TemporaryDirectory() as directory:
            self.assertEqual(graph.catalog(directory)["ideas"], [])
            self.assertEqual(list_inspirations(directory), [])
            self.assertIsNone(graph.detail(directory, "missing"))

    def test_terminal_pdf_replaced_without_spending_an_extra_model_seat(self):
        first = paper("2612.11120", "第一篇")
        second = paper("2612.11121", "候补篇")
        last = paper("2612.11122", "未使用候补篇")
        classic = paper("doi:10.1000/classic", "不可用的经典论文")
        day = {"publication_date": "2026-12-09", "papers": [first, second, last],
               "historical_papers": [classic], "featured_paper_ids": [first["paper_id"], second["paper_id"]]}

        def batch(inputs, database, **options):
            return {"papers": [{"paper_id": item.paper_id, "call_id": 1, "cache_key": "test", "result": {"analysis": analysis(), "ideas": []}}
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
            return {"papers": [{"paper_id": key, "call_id": 3, "cache_key": "test", "result": {"analysis": analysis(), "ideas": []}}],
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
