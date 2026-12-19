import sqlite3
from unittest import TestCase
from scholarradar import publication


def sample(key="A", decision="Accept (Poster)", group="Conference"):
    item = dict(id=1, name="Distributed LLM inference with GPUs", authors=[{"fullname": "Sample"}],
                sourceurl="https://openreview.net/group?id=ICLR.cc/2026/" + group,
                paper_url="https://openreview.net/forum?id=" + key, decision=decision,
                virtualsite_url="/virtual/2026/poster/1", starttime="2026-04-24T11:00:00",
                abstract="An inference system.")
    return list(publication.submissions("ICLR", 2026, [item], {}, {}, "2026-06-01"))


class PublicationTests(TestCase):
    def test_format_not_track(self):
        for form in ("Poster", "Spotlight", "Oral"):
            row, = sample(decision=f"Accept ({form})")
            self.assertEqual(row["events"][0]["presentation"], form)
            self.assertEqual(row["events"][0]["status"], "accepted")
        self.assertFalse(sample(group="Workshop"))
        self.assertFalse(sample(decision="pending"))

    def test_repeated_submissions_do_not_overwrite_decisions(self):
        with sqlite3.connect(":memory:") as store:
            publication.initialize(store)
            for key, decision in (("x", "Reject"), ("y", "Withdrawn"), ("z", "Accept (Poster)")):
                paper, = sample(key, decision)
                publication.record(store, paper, work_id="work")
            self.assertEqual(store.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 3)
            self.assertEqual({s for s, in store.execute("SELECT status FROM publication_events")},
                             {"rejected", "withdrawn", "accepted"})

    def test_unavailable_schedule_not_cached(self):
        with sqlite3.connect(":memory:") as store:
            publication.initialize(store)
            self.assertTrue(publication.refresh(store, {"ICLR": [2026]}, get=lambda url: "invalid"))
            self.assertFalse(store.execute("SELECT * FROM sync").fetchall())
