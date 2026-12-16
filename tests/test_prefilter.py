import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.batch import Paper
from scholarradar.metadata import _profile_evidence, enrich_affiliations, fetch_openalex, first_page_affiliations, read_atom
from scholarradar.prefilter import CONFIG, rank


def candidate(number, title="Vehicle routing", category="cs.DS", *, authors=None):
    return {
        "paper_id": f"2611.{number:05}", "version": "1", "title": title,
        "abstract": "We describe a method and compare results.",
        "primary_category": category, "authors": authors or [],
    }


class PrefilterTests(TestCase):
    def setUp(self):
        self.config = json.loads(CONFIG.with_name("aad.json").read_text())
        self.config.pop("weights")
        self.config.pop("exploration_mechanisms")

    def test_topic_and_author_weights_compose_with_semantic_relevance(self):
        paper = candidate(1, authors=[{"name": "Jane Doe"}])
        metadata = {"papers": {paper["paper_id"]: {"authors": [
            {"name": "Jane Doe", "openalex_id": "https://openalex.org/A1"},
        ]}}}
        self.config.update(author_weights={"Jane Doe": -0.2, "https://openalex.org/A1": 0.1},
                           topic_weights={"routing": 0.4}, minimum_relevance=0.5, exploration_fraction=0)
        with patch("scholarradar.prefilter.score_papers", return_value={paper["paper_id"]: 0.03}):
            row, = rank([paper], self.config, metadata, budget=1, preference_database="test")["papers"]
        self.assertEqual(row["selection"], "relevance")
        self.assertEqual(row["author_bonus"], 0.1)
        self.assertGreater(row["topic_bonus"], 0)
        self.assertLess(row["preference_relevance"], 0.5)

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

    def test_exact_doi_and_author_ids_exclude_current_and_future_years(self):
        def api(entity, filter_key, values, fields):
            if entity == "works":
                self.assertEqual(values, ["10.48550/arxiv.2611.00001"])
                return [
                    {"doi": "https://doi.org/10.48550/arXiv.2611.99999", "id": "unrelated"},
                    {"doi": "https://doi.org/10.48550/arXiv.2611.00001", "id": "work",
                     "authorships": [{"author": {"id": "https://openalex.org/A1",
                                                   "display_name": "Jane Doe"}}]},
                ]
            self.assertEqual((filter_key, values), ("openalex", ["A1"]))
            counts = [{"year": year, "works_count": count} for year, count
                      in [(2020, 40), (2021, 2), (2025, 3), (2026, 200), (2027, 400)]]
            return [{"id": "https://openalex.org/A1", "counts_by_year": counts}]

        with patch("scholarradar.metadata._query", side_effect=api):
            metadata = fetch_openalex([candidate(1, authors=[{"name": "Doe, Jane"}])])
        authors, = metadata["papers"]["2611.00001"]["authors"]
        self.assertEqual(authors["prior_works"], 5)
        rows = rank([candidate(1, authors=[{"name": "Doe, Jane"}])], self.config, metadata)["papers"]
        self.assertGreater(rows[0]["history_bonus"], 0)
        ambiguous = candidate(1, authors=[{"name": "Jane Doe"}, {"name": "Doe, Jane"}])
        row, = rank([ambiguous], self.config, metadata)["papers"]
        self.assertEqual(row["history_bonus"], 0)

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
                         ["University of California, Berkeley"])
        self.assertGreater(row["history_bonus"], 0)

    def test_institution_confidence_discounts_compare_with_verified(self):
        paper = candidate(1)
        priority = self.config["institutions"][0]
        institution = {"name": priority["name"]}
        for confidence, factor in (("contemporaneous", 0.8), ("recent", 0.5), ("ambiguous", 0)):
            paper["inferred_institutions"] = [{**institution, "confidence": confidence}]
            row, = rank([paper], self.config, budget=1)["papers"]
            self.assertAlmostEqual(row["institution_bonus"], 0.05 * priority["priority"] * factor, places=4)
        paper["verified_institutions"] = [institution]
        paper["inferred_institutions"] = [{**institution, "confidence": "recent"}]
        row, = rank([paper], self.config, budget=1)["papers"]
        self.assertEqual([item["confidence"] for item in row["institutions"]], ["verified"])
        self.assertAlmostEqual(row["institution_bonus"], 0.05 * priority["priority"], places=4)
        paper["verified_institutions"] = [{"name": "University of North Carolina at Chapel Hill", "ror": "https://ror.org/0130frc33"},
                                          {"name": "The University of North Carolina at Chapel Hill"}]
        paper["inferred_institutions"] = []
        row, = rank([paper], self.config, budget=1)["papers"]
        self.assertEqual(len(row["institutions"]), 1)
        paper["authors"] = [{"name": "Jane Doe", "affiliations": ["The Stanford University"]}]
        paper["verified_institutions"] = [{"name": "Stanford University"}]
        row, = rank([paper], self.config, budget=1)["papers"]
        self.assertEqual([item["name"] for item in row["institutions"]], ["Stanford University"])
        self.assertGreater(row["institution_bonus"], 0)

    def test_pdf_byline_uses_markers_and_ignores_body_organizations(self):
        paper = candidate(1, authors=[{"name": "Jane Doe"}, {"name": "Nan Li"}])
        text = ("Vehicle routing\nJane Doe1, Nan Li2\n1 Stanford University    2 AMD Research Inc.\n"
                "Abstract. We compare to a University of Oxford benchmark.\n"
                "References\nCambridge University Press.\n")
        institutions, _, _ = first_page_affiliations(paper, text, "https://arxiv.org/pdf/2611.00001v1#page=1")
        self.assertEqual([item["name"] for item in institutions], ["Stanford University", "AMD Research Inc"])

    def test_inference_requires_identity_and_prior_affiliation_evidence(self):
        author = {"name": "Jane Doe"}
        paper = {**candidate(1, "Vehicle routing with robust policies",
                             authors=[author, {"name": "Rui Zhang"}]), "submitted_at": "2026-11-10"}
        aid = "https://openalex.org/A123"
        work = {"title": "Robust vehicle routing", "topic": "Operations Research",
                "author": {**author, "institutions": [{"name": "Stanford University"}]},
                "coauthors": ["Rui Zhang"], "date": "2026-10-03"}
        source = "https://openalex.org/W123"
        evidence, = _profile_evidence(paper, author, aid, {}, {source: work})
        self.assertEqual((evidence["identity"], evidence["confidence"]), ("coauthor_and_topic", "contemporaneous"))
        self.assertEqual(_profile_evidence(paper, author, aid, {}, {source: {**work, "coauthors": []}}), [])
        self.assertEqual(_profile_evidence(paper, author, aid, {}, {source: {**work, "date": "2027-01-01"}}), [])

        author = {**author, "orcid": "0000-0002-1825-0097"}
        institution = {"id": "I1", "display_name": "Stanford University"}
        profile = {"orcid": "https://orcid.org/0000-0002-1825-0097", "last_known_institutions": [institution],
                   "affiliations": [{"institution": institution, "years": [2024, 2025]}]}
        evidence, = _profile_evidence(paper, author, aid, profile, {})
        self.assertEqual((evidence["identity"], evidence["confidence"]), ("orcid", "recent"))
        self.assertFalse(_profile_evidence(paper, {**author, "orcid": "0000-0001-1111-1111"}, aid, profile, {}))

    def test_author_cache_reuses_dated_works_across_releases(self):
        aid = "https://openalex.org/A123"
        author = {"name": "Jane Doe", "openalex_id": aid}
        first, second = ({**candidate(number, authors=[author]), "submitted_at": "2026-11-10"}
                         for number in (1, 2))
        original = {"papers": {paper["paper_id"]: {"work_id": f"W{i}", "authors": [author]}
                               for i, paper in enumerate((first, second), 1)}}
        work = {"id": "W123", "display_name": "Vehicle routing", "publication_date": "2026-09-01",
                "authorships": [{"author": {"id": aid, "display_name": author["name"]},
                                 "institutions": [{"display_name": "Stanford University"}]}]}
        with TemporaryDirectory() as directory, patch("scholarradar.metadata.openalex_request",
                                                        side_effect=[{"id": aid}, {"results": [work]}]) as api:
            root = Path(directory)
            stats = dict.fromkeys(("pdf_cache_hits", "pdf_requests", "api_requests", "author_cache_hits"), 0)
            enrich_affiliations(root, [first], original, stats, pdf_budget=0, api_budget=5)
            enrich_affiliations(root, [second], original, stats, pdf_budget=0, api_budget=5)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(stats["author_cache_hits"], 1)
        self.assertEqual(first["inferred_institutions"], second["inferred_institutions"])
        self.assertEqual(second["inferred_institutions"][0]["source"], "W123")

    def test_soft_priority_and_exploration_with_underfilled_budget(self):
        related = candidate(1)
        high_profile = candidate(2, "Mirror grinding", "astro-ph.IM", authors=[
            {"name": "A. Smith", "affiliations": ["Department, Stanford University, California"]}])
        niche = candidate(3, "Vehicle routing", "math.OC", authors=[
            {"name": "B. Li", "affiliations": ["Optimization, Zuse Institute Berlin, Berlin"]}])
        outliers = [candidate(i, "Astronomical observation", "astro-ph.IM") for i in range(4, 14)]
        rows = [related, high_profile, niche, *outliers]
        result = rank(rows, self.config, seed="test")
        self.assertEqual(result, rank(list(reversed(rows)), self.config, seed="test"))
        indexed = {row["paper_id"]: row for row in result["papers"]}
        self.assertEqual(indexed[related["paper_id"]]["selection"], "relevance")
        self.assertEqual(indexed[related["paper_id"]]["institution_bonus"], 0)
        self.assertNotEqual(indexed[high_profile["paper_id"]]["selection"], "relevance")
        self.assertEqual(indexed[niche["paper_id"]]["institution_bonus"], 0.05)
        self.assertEqual(result["exploration"], 3)
        self.assertEqual(result["selected"], 5)
        explore = [row for row in result["papers"] if row["selection"] == "exploration"]
        self.assertTrue(all(not row["institutions"] for row in explore))

    def test_default_frontier_allocation_is_flexible_and_keeps_latest_version(self):
        papers = [candidate(i) for i in range(1, 202)]
        source = [*papers, {**papers[0], "version": "2"}]
        report = rank(source, self.config)
        self.assertEqual(report["candidates"], 201)
        self.assertEqual(report["daily_budget"], 30)
        self.assertEqual(report["reading_budget"], {"total": 50, "frontier": 30, "historical": 20})
        self.assertEqual(report["exploration"], 6)
        self.assertEqual([len(batch) for batch in report["batches"]], [30])
        self.assertEqual(report["batches"][0][0]["version"], "2")
        reasons = {row["paper_id"]: row["selection"] for row in report["papers"]}
        for batch in report["batches"]:
            self.assertEqual(sum(reasons[p["paper_id"]] == "exploration" for p in batch), 6)
            self.assertTrue(all(Paper(**paper).abstract for paper in batch))
        full = rank(source, self.config, budget=50)
        self.assertEqual(full["reading_budget"], {"total": 50, "frontier": 50, "historical": 0})
        self.assertEqual([len(batch) for batch in full["batches"]], [50])
        self.assertEqual(rank(source, self.config, budget=0)["batches"], [])
        with self.assertRaisesRegex(ValueError, "between 0 and 50"):
            rank(source, self.config, budget=51)
        self.assertEqual(rank([], self.config)["batches"], [])

    def test_default_profile_favors_mature_solver_speedups_over_tuning(self):
        config = json.loads(CONFIG.with_name("aad.json").read_text())
        tuning = candidate(1, "Hyperparameter tuning for automated algorithm design", "cs.AI")
        solver = candidate(2, "CPU–GPU candidate pruning for LKH", "cs.AI")
        best, other = rank([tuning, solver], config)["papers"]
        self.assertEqual(best["paper_id"], solver["paper_id"])
        self.assertIn("solver acceleration", best["matched_topics"])
        self.assertGreater(best["relevance"], other["relevance"])
