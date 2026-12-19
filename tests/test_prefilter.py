import json
from unittest import TestCase
from unittest.mock import patch

from scholarradar.metadata import fetch_openalex, read_atom
from scholarradar.prefilter import CONFIG, rank


def candidate(number, title="Vehicle routing", category="cs.DS", *, authors=None):
    return {
        "paper_id": f"2611.{number:05}", "version": "1", "title": title,
        "abstract": "We describe a method and compare results.",
        "primary_category": category, "authors": authors or [],
    }


class PrefilterTests(TestCase):
    def setUp(self):
        self.config = json.loads(CONFIG.read_text())

    def test_atom_retains_versions_categories_and_author_affiliations(self):
        source = """<feed xmlns="http://www.w3.org/2005/Atom"
             xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry><id>http://arxiv.org/abs/cs/9901001v2</id>
            <title>Vehicle routing</title><summary>A route optimizer.</summary>
            <category term="cs.DS"/><category term="math.OC"/>
            <arxiv:primary_category term="math.OC"/>
            <author><name>A. Smith</name><arxiv:affiliation>Inria</arxiv:affiliation></author>
            <author><name>B. Wang</name></author>
          </entry></feed>"""
        paper, = read_atom(source)
        self.assertEqual((paper["paper_id"], paper["version"]), ("cs/9901001", "2"))
        row, = rank([paper], self.config, budget=1)["papers"]
        self.assertEqual(row["primary_category"], "math.OC")
        self.assertEqual(len(row["authors"]), 2)
        self.assertEqual(row["institutions"][0]["name"], "Inria")

    def test_version_specific_affiliation_takes_priority_over_openalex(self):
        paper = candidate(1, authors=[{
            "name": "J. Doe", "affiliations": ["Computer Science, University of California, Berkeley, USA"]
        }])
        metadata = {"papers": {paper["paper_id"]: {"authors": [{
            "name": "Doe, J.", "prior_works": 5, "affiliations": ["Stanford University"],
            "institutions": [{"name": "Stanford University", "ror": None}],
        }]}}}
        row, = rank([paper], self.config, metadata)["papers"]
        self.assertEqual([item["name"] for item in row["institutions"]],
                         paper["authors"][0]["affiliations"])
        self.assertNotIn("history_bonus", row)

    def test_identity_is_display_only(self):
        item = candidate(1, "Distributed LLM inference with tensor parallelism")
        a = rank([item], self.config)
        b = rank([{**item, "authors": [{"name": "X", "affiliations": ["MIT"]}]}], self.config)
        self.assertEqual(a["papers"][0]["score"], b["papers"][0]["score"])
        self.assertEqual(a["selected"], 1)

    def test_transfer_requires_common_structure(self):
        papers = [candidate(i, title) for i, title in enumerate([
            "Online scheduling on unrelated machines", "Online scheduling for road repairs",
            "Low rank optimization and control", "GPU sharing for multi tenant task scheduling",
            "LLM inference with heterogeneous GPUs", "Online allocation with switching costs"])]
        rows = rank(papers, self.config)
        self.assertEqual(rows["selected"], 4)
        self.assertEqual([x["match"] for x in sorted(rows["papers"], key=lambda x:x["paper_id"])],
                         ["transfer", None, None, "problem", "direct", "transfer"])
        self.assertEqual(rows["exploration"], 2)

    def test_no_fill_and_latest(self):
        papers = [candidate(i, "Distributed LLM inference") for i in range(35)]
        result = rank([*papers, {**papers[0], "version": "2"}], self.config)
        self.assertEqual(result["candidates"], 35)
        self.assertEqual(result["selected"], 30)
        self.assertEqual(result["papers"][0]["version"], "2")
        self.assertEqual(rank([candidate(1)], self.config)["selected"], 0)

    def test_ambiguous_doi_not_joined(self):
        paper = candidate(1)
        raw = {"doi": "https://doi.org/10.48550/arXiv." + paper["paper_id"]}
        with patch("scholarradar.metadata._query", return_value=[raw, raw]):
            self.assertFalse(fetch_openalex([paper])["papers"])
