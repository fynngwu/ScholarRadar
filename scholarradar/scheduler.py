"""Poll the latest due weekday slot while the web server is alive."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
import logging
import re

from scholarradar.automation import STATE, claim_job, execute_job, timestamp
from scholarradar.locks import try_lock
from scholarradar.pipeline import _read, _save


SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
POLL_SECONDS = 30
DEFAULT = {"enabled": False, "time": "10:20", "mode": "auto"}
LOGGER = logging.getLogger(__name__)


def read_schedule(root):
    path = root / "schedule.json"
    return _read(path) if path.is_file() else DEFAULT.copy()


def update_schedule(root, settings):
    if (type(settings.get("enabled")) is not bool or settings.get("mode") not in {"auto", "manual"}
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", settings.get("time", ""))):
        raise ValueError("请输入有效的北京时间及运行模式")
    root.mkdir(parents=True, exist_ok=True)
    _save(root / "schedule.json", settings)
    return settings


def schedule_status(root):
    path = root / "schedule-status.json"
    return _read(path) if path.is_file() else None


def due_slot(now, clock):
    local = now.astimezone(SHANGHAI)
    scheduled_time = time.fromisoformat(clock)
    date = local.date() - timedelta(days=local.time() < scheduled_time)
    while date.weekday() >= 5:
        date -= timedelta(days=1)
    return datetime.combine(date, scheduled_time, SHANGHAI)


def tick(root, now=None):
    settings = read_schedule(root)
    if not settings["enabled"]:
        return None
    slot = due_slot(now or datetime.now(SHANGHAI), settings["time"]).isoformat(timespec="minutes")
    path = root / "schedule-status.json"
    lease = try_lock(root / ".schedule.lock")
    if lease is None:
        return None
    with lease:
        marker = schedule_status(root) or {}
        worker = _read(root / STATE) if (root / STATE).is_file() else {}
        if marker.get("status") == "running":
            # Finish an interrupted run before considering a newer slot. The job
            # record is written before the scheduler marker on normal completion.
            slot = marker["slot"]
            if worker.get("request", {}).get("scheduled_for") == slot:
                if not worker.get("running") and not worker.get("interrupted"):
                    _save(path, {"slot": slot, "status": worker["status"], "finished_at": worker["finished_at"]})
                    return worker
                release = worker.get("publication_date")
                request = worker["request"]
            else:
                release = None
                request = marker["request"]
        elif marker.get("slot", "")[:10] >= slot[:10]:
            return None
        else:
            release = None
            request = {"stage": "auto" if settings["mode"] == "auto" else "recommend", "scheduled_for": slot}
        lock, state = claim_job(root, release, request=request)
        if lock is None:
            return None
        try:
            _save(path, {"slot": slot, "status": "running", "request": request, "started_at": timestamp()})
            result = execute_job(root, lock, state)
        finally:
            lock.close()
        _save(path, {"slot": slot, "status": result["status"], "finished_at": result["finished_at"]})
        return result


@asynccontextmanager
async def polling(root):
    stop = asyncio.Event()

    async def loop():
        while not stop.is_set():
            try:
                await asyncio.to_thread(tick, root)
            except Exception:
                LOGGER.exception("Scheduled task check failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass

    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        stop.set()
        await task
