"""Poll the latest due weekday slot while the web server is alive."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
import logging
import re

from scholarradar.automation import STATE, claim_job, execute_job, timestamp
from scholarradar.knowledge_graph import graph_reader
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


def _period_slots(now, clock):
    local = now.astimezone(SHANGHAI)
    clock = time.fromisoformat(clock)
    day = local.date() - timedelta(days=local.time() < clock)
    for stage, first in (("knowledge_weekly", day - timedelta(days=day.weekday())),
                         ("knowledge_monthly", day.replace(day=1))):
        slot = datetime.combine(first, clock, SHANGHAI).isoformat(timespec="minutes")
        yield stage, slot, (first - timedelta(days=1)).isoformat()


def _dispatch(root, path, slot, request):
    marker = _read(path) if path.is_file() else {}
    release = None
    if marker.get("status") == "running":
        slot, request = marker["slot"], marker["request"]
        worker = _read(root / STATE) if (root / STATE).is_file() else {}
        previous = worker.get("request", {})
        if (previous.get("scheduled_for"), previous.get("stage")) == (slot, request["stage"]):
            if not worker.get("running") and not worker.get("interrupted"):
                _save(path, {"slot": slot, "status": worker["status"], "finished_at": worker["finished_at"]})
                return worker
            release = worker.get("publication_date")
    elif marker.get("slot", "")[:10] >= slot[:10]:
        return None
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


def tick(root, now=None):
    settings = read_schedule(root)
    if not settings["enabled"]:
        return None
    now = now or datetime.now(SHANGHAI)
    clock = settings["time"]
    slot = due_slot(now, clock).isoformat(timespec="minutes")
    lease = try_lock(root / ".schedule.lock")
    if lease is None:
        return None
    with lease:
        daily = "auto" if settings["mode"] == "auto" else "recommend"
        result = _dispatch(root, root / "schedule-status.json", slot, {"stage": daily, "scheduled_for": slot})
        if result is not None:
            return result
        with graph_reader(root) as store:
            if store is None or not store.execute("SELECT 1 FROM concepts LIMIT 1").fetchone():
                return None
        for stage, slot, period in _period_slots(now, clock):
            result = _dispatch(root, root / f"{stage}-schedule.json", slot,
                               {"stage": stage, "scheduled_for": slot, "period": period})
            if result is not None:
                return result
    return None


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
