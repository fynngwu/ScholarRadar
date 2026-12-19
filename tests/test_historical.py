from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from scholarradar.publication import initialize, record
from scholarradar.historical import select_historical, identity
from test_publication import sample


class HistoricalTests(TestCase):
    def test_frozen_identity_cutoff_and_decisions(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "conferences.sqlite3"
        with sqlite3.connect(database) as store:
            initialize(store)
            for key in ("x", "y"):
                row, = sample(key)
                record(store, row)
            record(store, sample("x", "Withdrawn")[0])
        def pick(cutoff, excluded=()):
            return select_historical(database, {}, budget=5, cutoff=cutoff, excluded=set(excluded),
                                     refresh=False)["papers"]
        self.assertFalse(pick("2026-03-01"))
        winner, = pick("2026-12-01")
        self.assertEqual(winner["paper_id"], "openreview:y")
        self.assertFalse(pick("2026-12-01", winner["aliases"]))

    def test_later_rejection_does_not_replace_published_material(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "conferences.sqlite3"
        accepted, = sample("a")
        published = dict(accepted, version="2026:published", url="https://proceedings.iclr.cc/a")
        event, = accepted["events"]
        published["events"] = [event, dict(event, status="published", evidence_url=published["url"])]
        rejected, = sample("b", "Reject")
        with sqlite3.connect(path) as store:
            initialize(store)
            for paper in (accepted, published, rejected):
                record(store, paper, work_id="work")
            self.assertEqual(store.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 3)
        chosen, = select_historical(path, {}, budget=5, cutoff="2026-12-01",
                                    excluded=set(), refresh=False)["papers"]
        self.assertEqual((chosen["url"], chosen["version"]), (published["url"], published["version"]))
        self.assertEqual(len(chosen["events"]), 3)

    def test_aliases(self):
        self.assertEqual(identity("https://doi.org/10.48550/arXiv.2612.11111"), "2612.11111")
        self.assertEqual(identity("https://doi.org/10.1234/abcd"), "doi:10.1234/abcd")
