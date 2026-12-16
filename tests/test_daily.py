import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.daily import add_atom, collect, main, read_rss
from scholarradar.prefilter import CONFIG, T05_WEIGHTS, rank


DAY = "Wed, 09 Dec 2026 00:00:00 -0500"


def feed(category, day=DAY):
    return f'''<rss xmlns:arxiv="http://arxiv.org/schemas/atom"
               xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
      <title>{category} updates on arXiv.org</title>
      <lastBuildDate>Thu, 10 Dec 2026 05:21:54 +0000</lastBuildDate><pubDate>{day}</pubDate>
      <item><guid>oai:arXiv.org:2612.00123v1</guid><title>New paper</title>
        <pubDate>{day}</pubDate><category>{category}</category><category>cs.LG</category>
        <arxiv:announce_type>new</arxiv:announce_type><dc:creator>A. Doe, J. Chen</dc:creator>
        <description>arXiv:2612.00123v1 Announce Type: new\n Abstract: New study.</description>
      </item>
      <item><guid>oai:arXiv.org:2501.00123v1</guid><pubDate>{day}</pubDate>
        <arxiv:announce_type>cross</arxiv:announce_type></item>
    </channel></rss>'''


def candidate(num, abstract, *, category="cs.DS", institutions=None):
    return {"paper_id": f"2612.{num:05}", "version": "1", "title": f"Paper {num}",
            "abstract": abstract, "primary_category": category,
            "verified_institutions": institutions or []}


class DailyTests(TestCase):
    def setUp(self):
        self.config = json.loads(CONFIG.with_name("aad.json").read_text())

    def test_first_release_and_submission_are_separate(self):
        day, _, counts, papers = read_rss(feed("cs.DS"), "cs.DS")
        self.assertEqual((day, counts["new"], counts["cross"]), ("2026-12-09", 1, 1))
        paper, = papers
        self.assertIsNone(paper["submitted_at"])
        self.assertEqual(paper["primary_category"], "cs.DS")
        self.assertEqual(paper["authors"], [{"name": "A. Doe"}, {"name": "J. Chen"}])
        atom = '''<feed xmlns="http://www.w3.org/2005/Atom"
                        xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry><id>https://arxiv.org/abs/2612.00123v2</id>
            <published>2026-11-30T12:28:00Z</published><author><name>Wrong version</name></author>
          </entry>
          <entry><id>https://arxiv.org/abs/2612.00123v1</id>
            <published>2026-12-08T15:28:00Z</published><arxiv:primary_category term="cs.DS"/>
            <author><name>J. Chen</name><arxiv:affiliation>Inria</arxiv:affiliation></author>
          </entry></feed>'''
        add_atom(papers, [atom])
        self.assertEqual(paper["submitted_at"], "2026-12-08T15:28:00Z")
        self.assertEqual(paper["authors"], [{"name": "J. Chen", "affiliations": ["Inria"]}])
        self.assertEqual(paper["abstract"], "New study.")

    def test_mixed_feed_dates_fail(self):
        with TemporaryDirectory() as directory:
            saved = Path(directory)
            (saved / "cs.DS.xml").write_text(feed("cs.DS"))
            (saved / "cs.LG.xml").write_text(feed("cs.LG", "Tue, 08 Dec 2026 00:00:00 -0500"))
            with self.assertRaisesRegex(ValueError, "cs.LG returned 2026-12-08"):
                collect(["cs.DS", "cs.LG"], rss_dir=saved)

    def test_cli_fails_when_requested_atom_metadata_is_missing(self):
        day = {"papers": [{"paper_id": "2612.00123", "submitted_at": None}]}
        with patch("scholarradar.daily.collect", return_value=day), \
                patch("scholarradar.daily.fetch_atom", return_value=[]), \
                patch("sys.argv", ["daily", "--atom"]):
            with self.assertRaises(SystemExit) as error:
                main()
        self.assertEqual(error.exception.code, 2)

    def test_weights_raise_institution_priority_without_bypassing_gate(self):
        papers = [candidate(1, "Vehicle routing by local search."),
                  candidate(2, "Vehicle routing.", institutions=[{"name": "Inria"}]),
                  candidate(3, "Opinion survey.", institutions=[{"name": "Inria"}])]
        old = rank(papers, {**self.config, "weights": T05_WEIGHTS})["papers"]
        new = rank(papers, self.config)["papers"]
        self.assertEqual([row["paper_id"] for row in old], [p["paper_id"] for p in papers])
        self.assertEqual(new[0]["paper_id"], papers[1]["paper_id"])
        self.assertIsNone(new[2]["selection"])
        with self.assertRaisesRegex(ValueError, "sum to 1"):
            rank(papers, {**self.config, "weights": {**T05_WEIGHTS, "institution": 0.3}})

    def test_exploration_keeps_transfer_signal_without_keyword_and_leaves_space(self):
        papers = [candidate(i, "Vehicle routing.") for i in range(1, 9)]
        papers += [candidate(9, "We use deconvolution to correct the detector response.",
                             category="astro-ph.IM")]
        papers += [candidate(i, "We collect observations.", category="astro-ph.IM") for i in range(10, 24)]
        ranked = rank(papers, self.config)
        explore, = [row for row in ranked["papers"] if row["selection"] == "exploration"]
        self.assertEqual(explore["paper_id"], papers[8]["paper_id"])
        self.assertEqual(explore["matched_topics"], [])
        self.assertEqual(ranked["selected"], 9)

    def test_new_policy_retains_batch_limit_with_underfilled_exploration(self):
        papers = [candidate(i, "Vehicle routing.") for i in range(1, 102)]
        ranked = rank(papers, self.config, budget=50)
        self.assertEqual(ranked["exploration"], 0)
        self.assertEqual([len(batch) for batch in ranked["batches"]], [50])

    def test_audit_reuses_one_seat_for_a_paper_outside_both_vocabularies(self):
        papers = [candidate(i, "Vehicle routing.") for i in range(1, 9)]
        papers += [candidate(9, "A deconvolution method."),
                   candidate(10, "A symmetry reduction."),
                   candidate(11, "No matching phrases.", category="astro-ph.IM")]
        audit = rank(papers, self.config)
        normal = rank(papers, {**self.config, "exploration_audit": False})
        audited, = [row for row in audit["papers"] if row.get("exploration_audit")]
        self.assertEqual(audited["paper_id"], papers[-1]["paper_id"])
        self.assertEqual((audit["exploration"], audit["selected"]),
                         (normal["exploration"], normal["selected"]))
