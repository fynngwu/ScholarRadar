"""The durable worker shared by the website and the daily systemd timer."""

import argparse
from datetime import UTC, datetime
import fcntl
import json
import logging
import os
from pathlib import Path

from scholarradar.batch import USAGE_FIELDS, last_attempt_id, read_attempts
from scholarradar.catalog import sync_catalog
from scholarradar.daily import EmptyRelease
from scholarradar.embeddings import index_papers
from scholarradar.pipeline import ARCHIVE_ROOT, _read, _save, run_day
from scholarradar.preferences import load_model, train_preferences
from scholarradar.settings import active_config


LOGGER = logging.getLogger(__name__)
STATE = "pipeline-status.json"


def configured_root():
    return Path(os.environ.get("SCHOLARRADAR_ROOT", str(ARCHIVE_ROOT))).expanduser().resolve()


def timestamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _job_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    lock = (root / ".automation.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def pipeline_status(root):
    path = root / STATE
    state = _read(path) if path.is_file() else {"status": "idle"}
    if state["status"] != "running":
        return {**state, "running": False}
    lock = _job_lock(root)
    if lock is None:
        return {**state, "running": True}
    with lock:
        state = _read(path)
        if state["status"] == "running":
            state.update(status="failed", finished_at=timestamp(), error="上次运行中断，可按归档日期续跑")
            _save(path, state)
    return {**state, "running": False}


def claim_job(root, publication_date):
    lock = _job_lock(root)
    if lock is None:
        return None, pipeline_status(root)
    state = {"running": True, "status": "running", "stage": "collecting", "started_at": timestamp(),
             "publication_date": publication_date}
    try:
        _save(root / STATE, state)
    except BaseException:
        lock.close()
        raise
    return lock, state


def index_for_preferences(database, papers):
    return index_papers(database, papers, device=os.environ.get("SCHOLARRADAR_EMBEDDING_DEVICE", "cpu"),
                        offline=os.environ.get("SCHOLARRADAR_EMBEDDINGS_OFFLINE", "0") == "1")


def execute_job(root, lock, initial, *, daily_file=None, rss_dir=None, openalex_path=None,
                history_cache_only=False, deep_limit=None):
    state = initial.copy()
    status_path = root / STATE
    database = root / "analysis.sqlite3"
    warnings = []
    with lock:
        def progress(stage, date=None):
            state.update(stage=stage)
            if date:
                state["publication_date"] = date
            _save(status_path, state)

        def index(papers):
            unique = {(paper["paper_id"], str(paper["version"])): paper for paper in papers
                      if paper.get("abstract", "").strip()}
            if unique:
                try:
                    return index_for_preferences(database, list(unique.values()))
                except Exception as error:
                    LOGGER.exception("Embedding index failed")
                    warnings.append(f"论文向量索引未完成 ({type(error).__name__})")
            return None

        def prepare(papers):
            if load_model(database) is not None:
                progress("embedding_candidates")
                index(papers)

        def finalize(day):
            from scholarradar.knowledge import run_knowledge

            progress("knowledge", day["publication_date"])
            knowledge = run_knowledge(root, day, deep_limit=deep_limit)
            return {**day, "knowledge": knowledge}

        try:
            before = last_attempt_id(database)
            if deep_limit is None:
                deep_limit = int(os.environ.get("SCHOLARRADAR_DEEP_LIMIT", "2"))
            day = run_day(root, publication_date=state["publication_date"], config_path=active_config(root),
                          daily_file=daily_file, rss_dir=rss_dir, openalex_path=openalex_path,
                          history_cache_only=history_cache_only, prepare_preferences=prepare,
                          retry_limit=1, on_progress=progress, finalize=finalize, backfill_history=True,
                          allow_history_shortfall=True)
            progress("indexing", day["publication_date"])
            catalog = sync_catalog(root)
            selected = [paper for paper in (*day["papers"], *day.get("historical_papers", []))
                        if paper.get("reading_status") == "completed"]
            embeddings = index(selected)
            training = train_preferences(database)
            attempts = read_attempts(database, after_id=before)
            stats = day["statistics"]
            knowledge = day.get("knowledge")
            pending = bool(stats["pending_paper_ids"] or (knowledge and knowledge["status"] == "partial") or warnings)
            if stats.get("historical_source_errors"):
                warnings.append("OpenAlex 部分来源不可用，已保留可用的历史选题和源错误记录")
            state.update(status="partial" if pending else "completed", stage="published", summary={
                "statistics": stats, "knowledge": knowledge, "embeddings": embeddings,
                "preferences": training, "catalog": catalog.name, "warnings": warnings,
                "usage": {"sessions": len(attempts), **{
                    field: sum(call["usage"].get(field) or 0 for call in attempts) for field in USAGE_FIELDS
                }},
                "errors": [error for call in attempts for error in call["errors"]][:16],
            })
        except EmptyRelease as release:
            state.update(status="completed", stage="no_release", publication_date=release.publication_date,
                         summary={"warnings": ["arXiv 当前批次没有公告，未创建归档或提交 AI 请求"]})
        except Exception as error:
            LOGGER.exception("Daily run failed")
            state.update(status="failed", error=str(error))
        state.update(running=False, finished_at=timestamp())
        _save(status_path, state)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=configured_root())
    parser.add_argument("--date", type=lambda value: datetime.strptime(value, "%Y-%m-%d").date().isoformat())
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--daily-file", type=Path)
    sources.add_argument("--rss-dir", type=Path)
    parser.add_argument("--openalex", type=Path)
    parser.add_argument("--history-cache-only", action="store_true")
    parser.add_argument("--deep-limit", type=int, choices=range(4))
    args = parser.parse_args()
    lock, state = claim_job(args.root, args.date)
    if lock is not None:
        state = execute_job(args.root, lock, state, daily_file=args.daily_file, rss_dir=args.rss_dir,
                            openalex_path=args.openalex, history_cache_only=args.history_cache_only,
                            deep_limit=args.deep_limit)
    print(json.dumps(state, ensure_ascii=False))
    return {"partial": 1, "failed": 2}.get(state["status"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
