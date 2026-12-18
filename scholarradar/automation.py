"""Run or resume the daily ScholarRadar pipeline from any scheduler."""

import argparse
from datetime import UTC, datetime, timedelta, timezone
from http.client import IncompleteRead
import json
import logging
import os
from pathlib import Path
from urllib.error import HTTPError, URLError

from scholarradar.batch import USAGE_FIELDS, last_attempt_id, read_attempts
from scholarradar.catalog import sync_catalog
from scholarradar.daily import PendingRelease
from scholarradar.embeddings import index_for_preferences
from scholarradar.locks import try_lock
from scholarradar.pipeline import (
    ARCHIVE_ROOT, _locked_archive, _read, _save, collect_day, latest_checkpoint, preview_digest, publish_day,
    recommendation_summary, recommend_day, rough_checkpoint, rough_day, run_day,
)
from scholarradar.preferences import load_model, train_preferences
from scholarradar.settings import active_config
from scholarradar.prefilter import PROFILE_USER


LOGGER = logging.getLogger(__name__)
STATE = "pipeline-status.json"
STAGES = ("auto", "collect", "recommend", "rough", "deep", "report", "synthesize", "knowledge_weekly", "knowledge_monthly")


def configured_root():
    return Path(os.environ.get("SCHOLARRADAR_ROOT", str(ARCHIVE_ROOT))).expanduser().resolve()


def timestamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _job_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    return try_lock(root / ".automation.lock")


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
            state.update(status="failed", running=False, interrupted=True, finished_at=timestamp(), error="上次运行中断，可续跑上次任务")
            _save(path, state)
    return {**state, "running": False}


def claim_job(root, publication_date, *, request=None, resume=False, manual=False):
    lock = _job_lock(root)
    if lock is None:
        return None, pipeline_status(root)
    try:
        if resume:
            previous = _read(root / STATE) if (root / STATE).is_file() else {}
            if previous.get("status") not in {"running", "partial", "failed"}:
                raise ValueError("没有需要续跑的上次任务")
            publication_date = previous.get("publication_date")
            request = previous.get("request")
            if manual and request["stage"] == "auto":
                request = {**request, "stage": "recommend", "manual": True}
            if manual and not request.get("papers") and request["stage"] in {
                    "rough", "deep", "synthesize", "knowledge_weekly", "knowledge_monthly"}:
                raise ValueError("请重新选择阅读或归纳任务")
        state = {"running": True, "status": "running", "stage": "collecting", "started_at": timestamp(),
                 "publication_date": publication_date, "request": request or {"stage": "auto"}}
        _save(root / STATE, state)
    except BaseException:
        lock.close()
        raise
    return lock, state


def _run_stage(root, request, progress, options, deep_limit):
    from scholarradar.knowledge import read_deep, review_period, synthesize_day
    from scholarradar.reading import run_selected, synthesize_selected

    stage = request["stage"]
    release = options["publication_date"]
    if stage in {"knowledge_weekly", "knowledge_monthly"}:
        period = request.get("period") or release or datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        request["period"] = period
        progress(stage)
        result = review_period(root, stage.removeprefix("knowledge_"), period)
        return stage, None, {"knowledge_review": result}, result["status"] == "partial"
    keys = [(item["paper_id"], item["version"]) for item in request.get("papers", [])]
    if keys and stage in {"rough", "deep"}:
        result = run_selected(root, stage, keys, request.get("include_ideas"), progress)
        return stage, release, result, result["partial"]
    if stage == "collect" or (stage == "recommend" and request.get("scheduled_for") and not release):
        directory, source = collect_day(root, release, options["config_path"], options["rss_dir"], options["daily_file"],
                                        after=options.get("after"))
        release = directory.name
        progress("collecting", release)
        if stage == "collect":
            return stage, release, {"publication_date": release, "candidates": len(source["listing"]["papers"])}, False
    requested_date = release
    release = release or latest_checkpoint(root, "source.json") or latest_checkpoint(root, "day.json")
    progress(stage, release)
    if stage == "report":
        day = publish_day(root, release, skipped=options["skipped"])
        sync_catalog(root)
        return "published", day["publication_date"], {"statistics": day["statistics"]}, False
    if stage == "synthesize" and (keys or request.get("manual") or not release):
        selected = synthesize_selected(root, requested_date, keys, explicit=request.get("include_ideas"))
        return stage, release, selected, selected["pending"] > 0
    if not release:
        raise ValueError("请先采集论文或指定已有发布批次")
    directory = root / release
    if stage == "recommend":
        source = _read(directory / "source.json")
        if not (directory / "metadata.json").exists():
            papers = source["listing"]["papers"]
            options["prepare_preferences"](papers)
            progress("recommend", release)
            preview_digest(root, directory, source)
        metadata, history = recommend_day(root, directory, source, **{key: options[key] for key in
            ("openalex_path", "history_cache_only", "backfill_history", "allow_history_shortfall")})
        summary = recommendation_summary(release, metadata, history)
        summary.pop("historical")
        return stage, release, summary, False
    if stage == "rough":
        source, metadata, history = (_read(directory / f"{name}.json") for name in
                                     ("source", "metadata", "historical-selection"))
        stats = rough_day(root, directory, source, metadata, history, retry_limit=options["retry_limit"],
                          backfill_history=options["backfill_history"], skipped=options["skipped"])["statistics"]
        return stage, release, {"statistics": stats}, bool(stats["pending_paper_ids"] or stats.get("historical_shortfall"))
    day = rough_checkpoint(directory)
    if day is None:
        raise ValueError("请先完成该批次粗读")
    action = read_deep if stage == "deep" else synthesize_day
    knowledge = action(root, day, deep_limit=deep_limit, skipped=options["skipped"])
    skipped_pending = sum(row["status"] == "skipped" for row in knowledge["readings"])
    pending = (knowledge["deep_completed"] + skipped_pending < knowledge["selected"]
               if stage == "deep" else knowledge["status"] == "partial")
    summary = {"knowledge": knowledge}
    if stage == "synthesize":
        selected = synthesize_selected(root, requested_date)
        summary.update(selected)
        pending = pending or selected["pending"] > 0
    return stage, release, summary, pending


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
            if request["stage"] == "recommend" or load_model(database, PROFILE_USER) is not None:
                progress("embedding_candidates")
                if index(papers) and load_model(database, PROFILE_USER) is None:
                    train_preferences(database, PROFILE_USER)

        try:
            from scholarradar.reading import skipped_papers

            before = last_attempt_id(database)
            if deep_limit is None:
                deep_limit = int(os.environ.get("SCHOLARRADAR_DEEP_LIMIT", "2"))
            options = dict(publication_date=state["publication_date"], config_path=active_config(root),
                           daily_file=daily_file, rss_dir=rss_dir, openalex_path=openalex_path,
                           history_cache_only=history_cache_only, prepare_preferences=prepare,
                           retry_limit=1, on_progress=progress, backfill_history=True, allow_history_shortfall=True,
                           skipped=skipped_papers(root))
            request = state.get("request", {"stage": "auto"})
            if request.get("scheduled_for") and not state["publication_date"]:
                options["after"] = latest_checkpoint(root, "historical-selection.json")
                if request["stage"] == "recommend":
                    # Recover a frozen feed if the process exited before it produced a Digest.
                    for path in sorted(root.glob("????-??-??/source.json")):
                        directory = path.parent
                        if not any((directory / name).exists() for name in ("metadata.json", "digest.json")):
                            preview_digest(root, directory, _read(path))
            if request["stage"] == "auto":
                day = run_day(root, **options, deep_limit=deep_limit)
                release = day["publication_date"]
                progress("indexing", release)
                catalog = sync_catalog(root)
                selected = [paper for paper in (*day["papers"], *day.get("historical_papers", []))
                            if paper.get("reading_status") == "completed"]
                embeddings = index(selected)
                model = load_model(database, PROFILE_USER)
                # Feedback changes invalidate the stored model. A trained model can be reused.
                training = {**model.training, "status": "reused"} if model is not None else train_preferences(database, PROFILE_USER)
                stats = day["statistics"]
                knowledge = day.get("knowledge")
                pending = bool(stats["pending_paper_ids"] or stats.get("historical_shortfall")
                               or (knowledge and knowledge["status"] == "partial") or warnings)
                if stats.get("historical_source_errors"):
                    warnings.append("OpenAlex 部分来源不可用，已保留可用的历史选题和源错误记录")
                stage, summary = "published", {"statistics": stats, "knowledge": knowledge,
                                             "embeddings": embeddings, "preferences": training, "catalog": catalog.name}
            else:
                with _locked_archive(root):
                    stage, release, summary, pending = _run_stage(root, request, progress, options, deep_limit)
            attempts = read_attempts(database, after_id=before)
            state.update(status="partial" if pending else "completed", stage=stage, publication_date=release, summary={
                **summary, "warnings": warnings,
                "usage": {"sessions": len(attempts), **{
                    field: sum(call["usage"].get(field) or 0 for call in attempts) for field in USAGE_FIELDS
                }},
                "errors": [error for call in attempts for error in call["errors"]][:16],
            })
        except PendingRelease as release:
            state.update(status="completed", stage="no_release", publication_date=getattr(release, "publication_date", None),
                         summary={"warnings": [str(release)]})
        except Exception as error:
            LOGGER.exception("Daily run failed")
            message = " ".join([*getattr(error, "__notes__", []), str(error)])
            state.update(status="failed", error=message)
            if state["stage"] in {"collecting", "historical", "recommend"}:
                if isinstance(error, HTTPError):
                    state["retryable"] = error.code in {408, 429} or 500 <= error.code < 600
                elif isinstance(error, (URLError, ConnectionError, TimeoutError, IncompleteRead)):
                    state["retryable"] = True
            if state["stage"] == "recommend" and state["publication_date"] and (
                    root / state["publication_date"] / "digest.json").is_file():
                state.update(status="partial", summary={"warnings": ["全量 Digest 已可浏览，元数据尚未补全"]})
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
    parser.add_argument("--stage", choices=STAGES, default="auto")
    parser.add_argument("--resume", action="store_true", help="Resume the last partial, failed or interrupted job")
    args = parser.parse_args()
    try:
        lock, state = claim_job(args.root, args.date, request={"stage": args.stage}, resume=args.resume)
    except ValueError as error:
        parser.error(str(error))
    if lock is not None:
        state = execute_job(args.root, lock, state, daily_file=args.daily_file, rss_dir=args.rss_dir,
                            openalex_path=args.openalex, history_cache_only=args.history_cache_only,
                            deep_limit=args.deep_limit)
    print(json.dumps(state, ensure_ascii=False))
    return {"partial": 1, "failed": 2}.get(state["status"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
