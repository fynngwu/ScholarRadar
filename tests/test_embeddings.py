from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scholarradar.embeddings import DIMENSIONS, index_papers, similar_papers


def paper(paper_id, title, version=1, abstract="Test abstract"):
    return {"paper_id": paper_id, "version": version, "title": title, "abstract": abstract}


def vector(x, y):
    return [x, y] + [0.0] * (DIMENSIONS - 2)


class EmbeddingsTests(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "analysis.sqlite3"

    def test_reuses_existing_database_and_reencodes_only_changed_input(self):
        with closing(sqlite3.connect(self.database)) as store, store:
            store.execute("CREATE TABLE paper_results (result TEXT)")
            store.execute("INSERT INTO paper_results VALUES ('existing analysis')")

        first = paper("one", "A title")
        second = paper("two", "Another title")
        encoder = Mock(return_value=[vector(1, 0), vector(0, 1)])
        self.assertEqual(index_papers(self.database, [first, second], encoder=encoder)["encoded"], 2)
        encoder.assert_called_once_with(["A title [SEP] Test abstract", "Another title [SEP] Test abstract"])

        with patch("scholarradar.embeddings.GTEEncoder", side_effect=AssertionError("unexpected model load")):
            cached = index_papers(self.database, [dict(first, title=" A  title "), second])
        self.assertEqual((cached["cached"], cached["encoded_batches"]), (2, 0))

        encoder = Mock(return_value=[vector(0.6, 0.8)])
        updated = index_papers(self.database, [dict(first, abstract="Revised abstract"), second], encoder=encoder)
        self.assertEqual((updated["encoded"], updated["cached"]), (1, 1))
        encoder.assert_called_once_with(["A title [SEP] Revised abstract"])
        self.assertAlmostEqual(similar_papers(self.database, "one")["neighbors"][0]["cosine"], 0.8)
        with closing(sqlite3.connect(self.database)) as store:
            self.assertEqual(store.execute("SELECT result FROM paper_results").fetchone(), ("existing analysis",))
            self.assertEqual(store.execute("SELECT COUNT(*) FROM paper_embeddings").fetchone(), (2,))

    def test_resumes_after_an_uncommitted_batch(self):
        rows = [paper(str(i), f"Title {i}") for i in range(4)]
        encoder = Mock(side_effect=[[vector(1, 0)] * 2, [vector(1, 0)]])
        with self.assertRaises(ValueError):
            index_papers(self.database, rows, batch_size=2, encoder=encoder)

        encoder = Mock(return_value=[vector(1, 0)] * 2)
        result = index_papers(self.database, rows, batch_size=2, encoder=encoder)
        self.assertEqual((result["encoded"], result["cached"], result["encoded_batches"]), (2, 2, 1))
        encoder.assert_called_once_with(["Title 2 [SEP] Test abstract", "Title 3 [SEP] Test abstract"])

    def test_retrieves_latest_candidates_by_cosine_and_excludes_query_versions(self):
        rows = [paper("query", "Older query"), paper("query", "Query", 2),
                paper("peer", "Older peer", 9), paper("peer", "Peer", 10),
                paper("W3", "Historical work", "openalex")]
        encoder = Mock(return_value=[vector(0, 1), vector(1, 0), vector(1, 0), vector(0.8, 0.6), vector(0, 1)])
        index_papers(self.database, rows, encoder=encoder)

        result = similar_papers(self.database, "query")
        self.assertEqual(result["version"], "2")
        self.assertEqual([(row["paper_id"], row["version"]) for row in result["neighbors"]],
                         [("peer", "10"), ("W3", "openalex")])
        self.assertAlmostEqual(result["neighbors"][0]["cosine"], 0.8)
        result = similar_papers(self.database, "query", version="1", limit=1)
        self.assertEqual([row["paper_id"] for row in result["neighbors"]], ["W3"])
