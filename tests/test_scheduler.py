import sqlite3
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.automation import claim_job
from scholarradar.knowledge import prepare_store
from scholarradar.knowledge_graph import add_concepts, database
from test_knowledge import concept
from scholarradar.scheduler import due_slot, schedule_status, tick, update_schedule


class SchedulerTests(TestCase):
    def test_weekday_cutoff_and_weekend_compensation(self):
        before = datetime.fromisoformat("2026-12-14T02:19:59+00:00")
        after = datetime.fromisoformat("2026-12-14T02:20:00+00:00")
        self.assertEqual(due_slot(before, "10:20").isoformat(), "2026-12-11T10:20:00+08:00")
        self.assertEqual(due_slot(after, "10:20").isoformat(), "2026-12-14T10:20:00+08:00")

    def test_manual_schedule_waits_for_archive_lock_and_dispatches_only_once(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            now = datetime.fromisoformat("2026-12-14T10:23:00+08:00")
            self.assertIsNone(tick(root, now))
            update_schedule(root, {"enabled": True, "mode": "manual", "time": "10:20"})
            lock, _ = claim_job(root, None)
            with lock:
                self.assertIsNone(tick(root, now))
                self.assertIsNone(schedule_status(root))
            result = {"status": "completed", "finished_at": now.isoformat()}
            with patch("scholarradar.scheduler.execute_job", return_value=result) as run:
                self.assertEqual(tick(root, now), result)
                self.assertIsNone(tick(root, now))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[2]["request"]["stage"], "recommend")
            self.assertEqual(schedule_status(root)["slot"], "2026-12-14T10:20+08:00")

    def test_weekly_and_monthly_share_daily_lane_and_catch_up_once(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            update_schedule(root, {"enabled": True, "mode": "auto", "time": "10:20"})
            with sqlite3.connect(database(root)) as store:
                prepare_store(store)
                add_concepts(store, [concept("new-1")])
            now = datetime.fromisoformat("2027-02-01T10:20:00+08:00")
            result = {"status": "completed", "finished_at": now.isoformat()}
            with patch("scholarradar.scheduler.execute_job", return_value=result) as run:
                for _ in range(3):
                    self.assertEqual(tick(root, now), result)
                self.assertIsNone(tick(root, now))
            requests = [call.args[2]["request"] for call in run.call_args_list]
            self.assertEqual([item["stage"] for item in requests], ["auto", "knowledge_weekly", "knowledge_monthly"])
            self.assertEqual(requests[1]["period"], "2027-01-31")
            self.assertEqual(requests[2]["period"], "2027-01-31")
