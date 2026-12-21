"""Poll the latest due slot while the web server is alive."""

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
DEFAULT = {"enabled": False, "time": "13:20", "mode": "auto"}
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


def schedule_status(root, now=None):
    path = root / "schedule-status.json"
    if not path.is_file():
        return None
    status = _read(path)
    if status["slot"][:10] != (now or datetime.now(SHANGHAI)).date().isoformat():
        status.pop("next_retry_at", None)
    return status


def schedule_plan(root, now=None):
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    settings = read_schedule(root)
    last = schedule_status(root, now)
    slot = datetime.combine(now.date(), time.fromisoformat(settings["time"]), SHANGHAI)
    if last:
        if last["slot"] != slot.isoformat(timespec="minutes") or now.weekday() >= 5:
            last.pop("next_retry_at", None)
        if last.get("next_retry_at"):
            slot = datetime.fromisoformat(last["next_retry_at"])
        elif last["slot"][:10] == now.date().isoformat() and (
                last["slot"] == slot.isoformat(timespec="minutes") or last["status"] in {"completed", "running"}):
            slot += timedelta(days=1)
    while slot.weekday() >= 5:
        slot += timedelta(days=1)
    return {**settings, "last": last, "next_run_at": max(now, slot) if settings["enabled"] else None}


def _period_slots(now, clock):
    local = now.astimezone(SHANGHAI)
    clock = time.fromisoformat(clock)
    day = local.date() - timedelta(days=local.time() < clock)
    for stage, first in (("knowledge_weekly", day - timedelta(days=day.weekday())),
                         ("knowledge_monthly", day.replace(day=1))):
        slot = datetime.combine(first, clock, SHANGHAI).isoformat(timespec="minutes")
        yield stage, slot, (first - timedelta(days=1)).isoformat()


def _finish(path, marker, result):
    slot = marker["slot"]
    status = {"slot": slot, "status": result["status"], "finished_at": result["finished_at"]}
    if result.get("error"):
        status["error"] = result["error"]
    if (result.get("stage") == "no_release" and result.get("publication_date") != slot[:10]
            and not (path.parent / slot[:10] / "historical-selection.json").is_file()):
        status.update(status="waiting", error=result["summary"]["warnings"][0])
    count = marker.get("retries", 0)
    if result.get("retryable") or (status["status"] == "waiting" and count < 5):
        delay = (5, 15, 30, 60)[min(count, 3)]
        retry = datetime.fromisoformat(result["finished_at"]).astimezone(SHANGHAI) + timedelta(minutes=delay)
        if retry.date() == datetime.fromisoformat(slot).date():
            status.update(next_retry_at=retry.isoformat(), retries=count + 1)
            if result.get("retryable"):
                status["publication_date"] = result.get("publication_date")
    _save(path, status)
    return result


def _dispatch(root, path, slot, request, now):
    marker = _read(path) if path.is_file() else {}
    release = None
    if request["stage"] in {"auto", "recommend"} and marker.get("slot") != slot and marker.get("status") != "completed":
        marker = {}
    running = marker.get("status") == "running"
    if running:
        slot = marker["slot"]
        request = ({**request, "scheduled_for": slot} if request["stage"] == "recommend" else marker["request"])
    same_day = marker.get("slot", "")[:10] == slot[:10]
    retries = marker.get("retries", 0) if same_day else 0
    if running or (same_day and marker.get("status") in {"failed", "partial"}):
        worker = _read(root / STATE) if (root / STATE).is_file() else {}
        previous = worker.get("request", {})
        if (previous.get("scheduled_for"), previous.get("stage")) == (slot, request["stage"]):
            # Reconcile a finished worker after restart or a manual resume.
            if (not worker.get("running") and not worker.get("interrupted")
                    and worker["finished_at"] > marker.get("finished_at", "")):
                return _finish(path, marker, worker)
            release = worker.get("publication_date")
    if not running and marker.get("slot", "")[:10] >= slot[:10]:
        retry = marker.get("next_retry_at")
        if not retry or not same_day or now.date().isoformat() != slot[:10] or now < datetime.fromisoformat(retry):
            return None
        release = marker.get("publication_date")
    lock, state = claim_job(root, release, request=request)
    if lock is None:
        return None
    try:
        marker = {"slot": slot, "status": "running", "request": request, "started_at": timestamp(), "retries": retries}
        _save(path, marker)
        result = execute_job(root, lock, state)
    finally:
        lock.close()
    return _finish(path, marker, result)


def tick(root, now=None):
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    settings = schedule_plan(root, now)
    if not settings["enabled"]:
        return None
    clock = settings["time"]
    slot = datetime.combine(now.date(), time.fromisoformat(clock), SHANGHAI)
    lease = try_lock(root / ".schedule.lock")
    if lease is None:
        return None
    with lease:
        daily = "auto" if settings["mode"] == "auto" else "recommend"
        result = None
        last = settings["last"] or {}
        # Reconcile a worker interrupted during this slot even if the next run is tomorrow.
        if settings["next_run_at"] <= now or (now.weekday() < 5 and last.get("slot") == slot.isoformat(timespec="minutes")
                                               and last["status"] in {"running", "failed", "partial"}):
            slot = slot.isoformat(timespec="minutes")
            result = _dispatch(root, root / "schedule-status.json", slot, {"stage": daily, "scheduled_for": slot}, now)
        if result is not None or daily == "recommend":
            return result
        with graph_reader(root) as store:
            if store is None or not store.execute("SELECT 1 FROM concepts LIMIT 1").fetchone():
                return None
        for stage, slot, period in _period_slots(now, clock):
            result = _dispatch(root, root / f"{stage}-schedule.json", slot,
                               {"stage": stage, "scheduled_for": slot, "period": period}, now)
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
