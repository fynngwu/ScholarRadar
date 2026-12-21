import sqlite3
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scholarradar.automation import claim_job, execute_job, pipeline_status
from scholarradar.pipeline import _save
from scholarradar.daily import EmptyRelease, PendingRelease
from scholarradar.knowledge import prepare_store
from scholarradar.knowledge_graph import add_concepts, database
from test_knowledge import concept
from scholarradar.scheduler import schedule_plan, schedule_status, tick, update_schedule


class SchedulerTests(TestCase):
    def test_weekday_schedule_and_display_agree(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        friday = datetime.fromisoformat("2026-12-18T13:20+08:00")
        monday = friday + timedelta(days=3)
        self.assertIsNone(schedule_plan(root, friday)["next_run_at"])
        update_schedule(root, {"enabled": True, "mode": "manual", "time": "13:20"})
        for now in (friday + timedelta(days=1), friday + timedelta(days=2), monday - timedelta(minutes=1)):
            self.assertEqual(schedule_plan(root, now)["next_run_at"], monday)
            self.assertIsNone(tick(root, now))
        _save(root / "schedule-status.json", {"slot": "2026-12-21T10:20+08:00", "status": "waiting",
                                             "next_retry_at": "2026-12-21T12:12+08:00"})
        self.assertEqual(schedule_plan(root, monday)["next_run_at"], monday)
        with patch("scholarradar.scheduler.execute_job", return_value={"status": "completed",
                   "finished_at": monday.isoformat()}) as run:
            tick(root, monday)
            tick(root, monday)
            run.assert_called_once()
        self.assertEqual(schedule_plan(root, monday)["next_run_at"], monday + timedelta(days=1))

    def test_pending_is_bounded_and_current_empty_feed_retries(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        update_schedule(root, {"enabled": True, "mode": "manual", "time": "13:20"})
        now = datetime.fromisoformat("2026-12-17T13:20+08:00")
        with patch("scholarradar.automation.timestamp", side_effect=lambda: now.isoformat()), \
                patch("scholarradar.pipeline.collect", side_effect=PendingRelease("mixed dates")) as collect:
            for delay in (5, 15, 30, 60, 60):
                tick(root, now)
                now += timedelta(minutes=delay)
                self.assertEqual(schedule_plan(root, now - timedelta(seconds=1))["next_run_at"], now)
            tick(root, now)
            self.assertEqual(schedule_plan(root, now)["next_run_at"].isoformat(), "2026-12-18T13:20:00+08:00")
            now = schedule_plan(root, now)["next_run_at"]
            collect.side_effect = EmptyRelease("2026-12-18")
            tick(root, now)
            self.assertEqual(schedule_plan(root, now)["next_run_at"], now + timedelta(minutes=5))
            self.assertIsNone(tick(root, now + timedelta(minutes=4)))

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

    def test_retry_backoff_survives_restart_and_stops_after_recovery(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        update_schedule(root, {"enabled": True, "mode": "auto", "time": "10:20"})
        now = datetime.fromisoformat("2026-12-18T10:20:00+08:00")
        with patch("scholarradar.automation.timestamp", side_effect=lambda: now.isoformat()), \
                patch("scholarradar.automation.run_day", side_effect=URLError(ConnectionRefusedError("refused"))), \
                patch("scholarradar.automation.LOGGER.exception"):
            for minutes in (5, 15, 30, 60, 60):
                self.assertTrue(tick(root, now)["retryable"])
                now += timedelta(minutes=minutes)
                self.assertIsNone(tick(root, now - timedelta(seconds=1)))
        result = {"status": "completed", "finished_at": now.isoformat()}
        with patch("scholarradar.scheduler.execute_job", return_value=result) as run:
            self.assertEqual(tick(root, now), result)
            self.assertIsNone(tick(root, now + timedelta(hours=1)))
            run.assert_called_once()
        self.assertNotIn("error", schedule_status(root))

    def test_wait_for_new_feeds_without_reading_old_papers_or_retrying_tomorrow(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        update_schedule(root, {"enabled": True, "mode": "manual", "time": "10:20"})
        now = datetime.fromisoformat("2026-12-18T23:35:00+08:00")
        day = "2026-12-17"
        (root / day).mkdir()
        _save(root / day / "historical-selection.json", {})
        with patch("scholarradar.automation.timestamp", side_effect=lambda: now.isoformat()), \
                patch("scholarradar.pipeline.collect", side_effect=[{"publication_date": day}, EmptyRelease(day)]), \
                patch("scholarradar.automation.recommend_day") as recommend:
            self.assertEqual(tick(root, now)["stage"], "no_release")
            self.assertEqual(pipeline_status(root)["last_update"]["status"], "unchanged")
            now += timedelta(minutes=5)
            self.assertEqual(tick(root, now)["stage"], "no_release")
            self.assertEqual(pipeline_status(root)["last_update"]["status"], "unchanged")
            self.assertIsNone(tick(root, now + timedelta(minutes=21)))
            recommend.assert_not_called()

    def test_atom_throttling_reuses_release_and_permanent_errors_stop(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        update_schedule(root, {"enabled": True, "mode": "auto", "time": "10:20"})
        now = datetime.fromisoformat("2026-12-18T10:20:00+08:00")
        errors = [HTTPError("url", code, "error", {}, None) for code in (429, 403)]
        with patch("scholarradar.automation.timestamp", side_effect=lambda: now.isoformat()), \
                patch("scholarradar.automation.LOGGER.exception"), \
                patch("scholarradar.pipeline.collect", return_value={"publication_date": "2026-12-17"}) as collect, \
                patch("scholarradar.pipeline.recommend_day", side_effect=errors):
            self.assertTrue(tick(root, now)["retryable"])
            now += timedelta(minutes=5)
            self.assertFalse(tick(root, now)["retryable"])
            self.assertIsNone(tick(root, now + timedelta(hours=1)))
            collect.assert_called_once()

    def test_manual_digest_skips_training_and_never_runs_period_reviews(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        update_schedule(root, {"enabled": True, "mode": "manual", "time": "10:20"})
        with sqlite3.connect(database(root)) as store:
            prepare_store(store)
            add_concepts(store, [concept("new-1")])
        now = datetime.fromisoformat("2027-04-30T10:21:00+08:00")
        papers = [{"paper_id": "2704.01234", "version": "1", "title": "Inference", "abstract": "Serving",
                   "primary_category": "cs.DC", "authors": [], "submitted_at": "2027-04-29T00:00:00Z"}]
        with (patch("scholarradar.automation.timestamp", side_effect=lambda: now.isoformat()),
              patch("scholarradar.pipeline.collect", return_value={"publication_date": "2027-04-30", "papers": papers}) as collect,
              patch("scholarradar.preferences.train_preferences") as train,
              patch("scholarradar.pipeline._discover", return_value={"papers": [], "errors": []}),
              patch("scholarradar.pipeline._enrich_and_rank", return_value={
                  "selection": {"papers": papers, "batches": [], "reading_budget": {"historical": 0}}, "papers": papers}),
              patch("scholarradar.batch._run_codex") as dsf,
              patch("scholarradar.knowledge.review_period") as review):
            collect.side_effect = PendingRelease("各学科公告均为空，等待发布")
            for delay in (5, 15):
                tick(root, now)
                self.assertEqual(pipeline_status(root)["last_update"]["status"], "pending")
                now += timedelta(minutes=delay)
            collect.side_effect = None
            result = tick(root, now)
            self.assertEqual(schedule_status(root)["status"], "completed")
            self.assertIsNone(tick(root, now + timedelta(minutes=30)))
            self.assertEqual(result["stage"], "recommend", result)
            self.assertEqual(result["summary"]["usage"]["sessions"], 0)
            self.assertTrue((root / "2027-04-30/digest.json").exists())
            self.assertIsNone(tick(root, now))
            self.assertEqual(pipeline_status(root)["last_update"]["status"], "completed")
            lock, state = claim_job(root, None, request={"stage": "update"})
            with patch("scholarradar.automation.recommend_day") as recommend:
                execute_job(root, lock, state)
                self.assertEqual(pipeline_status(root)["last_update"]["status"], "unchanged")
                recommend.assert_not_called()
            train.assert_not_called()
            dsf.assert_not_called()
            review.assert_not_called()

    def test_switch_to_manual_before_resume_does_not_restart_auto(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        _save(root / "pipeline-status.json", {"status": "failed", "request": {"stage": "auto"},
                                             "publication_date": "2026-12-17"})
        lock, state = claim_job(root, None, resume=True, manual=True)
        with lock:
            self.assertEqual(state["request"]["stage"], "recommend")
            self.assertEqual(state["publication_date"], "2026-12-17")
