"""Run ScholarRadar and query reports by arXiv publication date."""

import argparse
from contextlib import contextmanager
from datetime import date
from html import escape
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from xml.etree.ElementTree import ParseError

from scholarradar.batch import (
    DEFAULT_BATCH_SIZE, DEFAULT_TIMEOUT, MODEL, REASONING_EFFORT, STOP_ERRORS, Paper, completed_paper_ids, run_batch,
)
from scholarradar.daily import add_atom, collect, fetch_atom, require_submission_dates
from scholarradar.embeddings import index_for_preferences
from scholarradar.historical import identity, select_historical, title_key
from scholarradar.knowledge import knowledge_status, read_deep, synthesize_day
from scholarradar.locks import try_lock
from scholarradar.metadata import ID, fetch_openalex
from scholarradar.prefilter import CONFIG, rank
from scholarradar.preferences import load_model


ARCHIVE_ROOT = Path("data/archive")


def latest_checkpoint(root, name):
    return max((path.parent.name for path in root.glob(f"????-??-??/{name}")), default=None)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, content):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _save(path, value):
    _write(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def _checkpoint(path, compute):
    if path.exists():
        return _read(path)
    value = compute()
    _save(path, value)
    return value


@contextmanager
def _locked_archive(root):
    root.mkdir(parents=True, exist_ok=True)
    lock = try_lock(root / ".lock")
    if lock is None:
        raise ValueError("This archive already has an active daily run")
    with lock:
        yield


def collect_day(root, day, config_path, rss_dir, daily_file):
    day = date.fromisoformat(day).isoformat() if day else None
    if day and (checkpoint := root / day / "source.json").exists():
        return checkpoint.parent, _read(checkpoint)

    config = _read(config_path)
    if not isinstance(config, dict) or not {"frontier_budget", "historical_budget"} <= config.keys():
        raise ValueError("Daily config requires frontier_budget and historical_budget")
    if daily_file:
        source = _read(daily_file)
        listing_day = date.fromisoformat(source["publication_date"]).isoformat()
        if day and listing_day != day:
            raise ValueError(f"Daily snapshot is for {listing_day}, expected {day}")
        source["publication_date"] = listing_day
        if not isinstance(source["feeds"], dict) or not isinstance(source["papers"], list):
            raise ValueError("Expected an arXiv daily snapshot with feeds and papers")
        rank(source["papers"], config)
    else:
        rank([], config)
        categories = config.get("daily_categories", config["preferred_categories"])
        source = collect(categories, expected_date=day, rss_dir=rss_dir)
    directory = root / source["publication_date"]
    directory.mkdir(exist_ok=True)
    return directory, _checkpoint(directory / "source.json", lambda: {"listing": source, "config": config})


def _enrich_and_rank(source, config, openalex_path, database, prepare_preferences=None):
    papers = [paper.copy() for paper in source["papers"]]
    missing = [paper for paper in papers if not paper.get("submitted_at")]
    add_atom(missing, fetch_atom(missing))
    require_submission_dates(papers)
    openalex = _read(openalex_path) if openalex_path else fetch_openalex(papers)
    if not isinstance(openalex, dict) or not isinstance(openalex.get("papers"), dict):
        raise ValueError("Expected an OpenAlex snapshot with a papers object")
    if prepare_preferences is not None:
        prepare_preferences(papers)
    elif load_model(database) is not None:
        index_for_preferences(database, papers)
    ranked = rank(papers, config, openalex, seed=source["publication_date"], preference_database=database)
    return {"papers": papers, "openalex": openalex, "selection": ranked}


def _snapshot(source, metadata, historical, analysis, skipped=()):
    ranked = metadata["selection"]
    originals = {}
    for paper in metadata["papers"]:
        originals.setdefault((paper["paper_id"], int(paper["version"])), paper)
    results = {paper["paper_id"]: paper for paper in analysis["papers"]}
    papers = []
    picks = []
    for row in ranked["papers"]:
        paper_id, version = row["paper_id"], row["version"]
        original = originals[paper_id, int(version)]
        reading = results.get(paper_id)
        papers.append({**original, **row, "url": f"https://arxiv.org/abs/{paper_id}v{version}",
                       "reading_status": (reading["status"] if reading else
                                          "skipped" if (paper_id, str(version)) in skipped else "not_selected"),
                       "reading": reading})
        result = reading["result"] if reading else None
        if (result and result["mechanism"] and result["evidence"] and len(picks) < 5
                and (row["selection"] == "relevance" or row.get("matched_mechanisms"))):
            picks.append(paper_id)

    historical_papers = []
    for row in historical["papers"]:
        reading = results.get(row["paper_id"])
        historical_papers.append({**row, "reading_status": reading["status"] if reading else "skipped",
                                  "reading": reading})
    return {
        "schema_version": 2,
        "publication_date": source["publication_date"], "feeds": source["feeds"],
        "analysis_configuration": {"model": MODEL, "reasoning_effort": REASONING_EFFORT, "harness": "codex"},
        "statistics": {
            "reading_budget": ranked["reading_budget"], "historical_selected": len(historical_papers),
            "historical_shortfall": _historical_shortfall(historical, ranked["reading_budget"]["historical"]),
            "frontier_completed": sum(paper["reading_status"] == "completed" for paper in papers),
            "historical_completed": sum(row["reading_status"] == "completed" for row in historical_papers),
            "historical_counts": historical["counts"],
            "historical_source_errors": historical["errors"],
            **{key: ranked[key] for key in ("candidates", "eligible", "selected", "exploration")},
            **{key: analysis[key] for key in ("completed_count", "coverage", "pending_paper_ids")},
            "featured_count": len(picks),
        },
        "metadata": {"submission_dates": sum(bool(paper.get("submitted_at")) for paper in papers),
                     "openalex": {key: value for key, value in metadata["openalex"].items() if key != "papers"}},
        "featured_paper_ids": picks,
        "papers": papers,
        "historical_papers": historical_papers,
        "historical_discovery": {key: value for key, value in historical.items() if key != "papers"},
    }


def _inline(value):
    return escape(" ".join(value.split())).translate(str.maketrans({
        "[": "&#91;", "]": "&#93;", "*": "&#42;", "_": "&#95;", "`": "&#96;", "\\": "&#92;",
    }))


def render_report(day):
    stats = day["statistics"]
    budget = stats["reading_budget"]
    lines = [f"# ScholarRadar 科研日报 · {day['publication_date']}", "",
             f"前沿候选 {stats['candidates']} 篇，入选 {stats['selected']}/{budget['frontier']} 篇"
             f"（探索 {stats['exploration']} 篇），完成粗读 {stats['frontier_completed']} 篇。"
             f"历史入选 {stats.get('historical_selected', 0)}/{budget['historical']} 篇。", ""]
    if stats["pending_paper_ids"]:
        lines.extend([f"另有 {len(stats['pending_paper_ids'])} 篇待续跑。", ""])
    lines.extend([f"## 精选论文（{stats['featured_count']} 篇）", ""])
    papers = {paper["paper_id"]: paper for paper in day["papers"]}
    for paper_id in day["featured_paper_ids"]:
        paper = papers[paper_id]
        reading = paper["reading"]["result"]
        related = paper["selection"] == "relevance"
        reason = "研究方向" if related else "跨领域探索"
        signals = paper["matched_topics"] if related else paper["matched_mechanisms"]
        authors = "、".join(author["name"] for author in paper["authors"] if author.get("name"))
        institutions = "、".join(institution["name"] for institution in paper["institutions"])
        lines.extend([f"### [{_inline(paper['title'])}]({paper['url']})", ""])
        if authors:
            lines.extend([f"**作者** {_inline(authors)}", ""])
        if institutions:
            lines.extend([f"**机构** {_inline(institutions)}", ""])
        lines.extend([f"**{reason}** {_inline('、'.join(signals))}", "",
                      f"**贡献** {_inline(reading['summary'])}", "",
                      f"**机制** {_inline(reading['mechanism'])}", ""])
        if reading["limitations"]:
            lines.extend([f"**局限** {_inline(reading['limitations'][0])}", ""])
        lines.extend([f"> {_inline(reading['evidence'][0])}", ""])
    if history := day.get("historical_papers"):
        lanes = {"classic": "经典原始文献", "impact": "领域影响力", "citation": "引用追溯", "transfer": "跨领域迁移"}
        lines.extend([f"## 历史论文（粗读完成 {stats['historical_completed']}/{len(history)} 篇）", ""])
        for paper in history:
            label = lanes[paper["selection"]]
            lines.append(f"- [{_inline(paper['title'])}]({paper['url']}) · {paper['year'] or '年代未知'} · {label}")
        lines.append("")
    if knowledge := day.get("knowledge"):
        lines.extend(["## 精读与知识更新", "",
                      f"完成精读 {knowledge['deep_completed']}/{knowledge['selected']} 篇。"
                      f"新增思想 {knowledge['ideas_added']} 条，更新 {knowledge['ideas_updated']} 条，"
                      f"新增研究假设 {knowledge['inspirations_added']} 条。", ""])
    if selected := day.get("manual_readings"):
        lines.extend(["## 人工选读", ""])
        for paper in selected:
            result = (paper.get("reading") or {}).get("result") or {}
            lines.append(f"- **{_inline(paper['title'])}**" +
                         (f" · {_inline(result['summary'])}" if result.get("summary") else ""))
            for idea in (paper.get("deep_result") or {}).get("ideas", []):
                lines.append(f"  - {_inline(idea['title'])} · {_inline(idea['principle'])}")
        lines.append("")
    return "\n".join(lines)


def rough_checkpoint(directory):
    paths = (directory / name for name in ("rough.json", "day.json"))
    path = max((path for path in paths if path.is_file()), key=lambda path: path.stat().st_mtime_ns, default=None)
    return _read(path) if path else None


def publish_day(root, release, *, skipped=()):
    from scholarradar.reading import selected_readings

    manual = [row for row in selected_readings(root, release)
              if row.get("deep_result") or (row.get("reading") or {}).get("result")]
    if release is None:
        release = max((row["publication_date"] for row in manual), default=None)
        manual = [row for row in manual if row["publication_date"] == release]
    if not release:
        raise ValueError("请先完成推荐筛选或人工阅读")
    directory = root / release
    day = rough_checkpoint(directory)
    if (day is None or day.get("manual_only")) and (directory / "historical-selection.json").is_file():
        source = _read(directory / "source.json")
        metadata = _read(directory / "metadata.json")
        historical = _read(directory / "historical-selection.json")
        day = _rough_snapshot(root, source, metadata, historical, skipped, cached_only=True)
    if day is None:
        if not manual:
            raise ValueError("请先完成推荐筛选或人工阅读")
        day = {"publication_date": release, "papers": [], "historical_papers": [], "featured_paper_ids": [],
               "statistics": dict.fromkeys(("candidates", "selected", "exploration", "frontier_completed",
                                           "historical_completed", "historical_selected", "featured_count",
                                           "completed_count"), 0)}
        day["statistics"].update(reading_budget={"frontier": 0, "historical": 0, "total": 0}, pending_paper_ids=[])
        day["manual_only"] = True
    if knowledge := knowledge_status(root, release):
        day["knowledge"] = knowledge
    day["manual_readings"] = manual
    directory.mkdir(parents=True, exist_ok=True)
    day["report_markdown"] = render_report(day)
    _save(directory / "day.json", day)
    _write(directory / "report.md", day["report_markdown"])
    return day


def _historical_shortfall(historical, budget):
    return max(0, min(budget, sum(historical.get("quotas", {}).values())) - len(historical["papers"]))


def _discover(root, config, *, budget, cutoff, frontier=(), refresh=True, existing=(), fill_quota=False):
    completed = completed_paper_ids(root / "analysis.sqlite3")
    featured = []
    for path in sorted(root.glob("????-??-??/day.json"), reverse=True):
        day = _read(path)
        if len(featured) < 8 and (not cutoff or day["publication_date"] < cutoff):
            featured.extend(paper_id for paper_id in day["featured_paper_ids"] if ID.fullmatch(paper_id))
        for paper in (*day["papers"], *day.get("historical_papers", [])):
            if paper["reading_status"] == "completed":
                completed.update(paper.get("aliases", []))
                completed.update((paper["paper_id"], title_key(paper["title"])))
    excluded = {value for paper in frontier for value in (paper["paper_id"], title_key(paper["title"]))}
    return select_historical(root / "historical.sqlite3", config, budget=budget, cutoff=cutoff,
                             excluded=excluded, completed=completed, featured=list(dict.fromkeys(featured))[:8],
                             refresh=refresh, existing=existing, fill_quota=fill_quota)


def recommend_day(root, directory, source, *, openalex_path=None, history_cache_only=False,
                  prepare_preferences=None, backfill_history=False, allow_history_shortfall=False):
    config, listing = source["config"], source["listing"]
    metadata = _checkpoint(directory / "metadata.json", lambda: _enrich_and_rank(
        listing, config, openalex_path, root / "analysis.sqlite3", prepare_preferences,
    ))
    budget = metadata["selection"]["reading_budget"]["historical"]
    path = directory / "historical-selection.json"
    previous = _read(path) if path.exists() else None
    if previous is not None and not (backfill_history and _historical_shortfall(previous, budget)):
        return metadata, previous

    history = _discover(root, config, budget=budget, cutoff=directory.name, frontier=metadata["papers"],
                        refresh=not history_cache_only, existing=previous["papers"] if previous else (),
                        fill_quota=backfill_history)
    if history["errors"] and _historical_shortfall(history, budget) and not allow_history_shortfall:
        raise OSError(f"OpenAlex refresh incomplete ({history['errors'][0]}); retry or use --history-cache-only")
    if previous is not None:
        history["errors"] = [*previous["errors"], *(error for error in history["errors"] if error not in previous["errors"])]
        history["analysis_started"] = previous.get("analysis_started", False)
    _save(path, history)
    return metadata, history


def recommendation_summary(release, metadata, historical):
    selection = metadata["selection"]
    return {"publication_date": release, "reading_budget": selection["reading_budget"],
            "frontier_selected": sum(map(len, selection["batches"])),
            "historical_selected": len(historical["papers"]), "historical": historical}


def _rough_snapshot(root, source, metadata, historical, skipped, previous=None, **options):
    frontier = [paper for group in metadata["selection"]["batches"] for paper in group]
    historical_inputs = [{key: paper[key] for key in ("paper_id", "version", "title", "abstract")}
                         for paper in historical["papers"]]
    papers = [Paper(**paper) for paper in (*frontier, *historical_inputs)
              if (paper["paper_id"], str(paper["version"])) not in skipped]
    analysis = run_batch(papers, root / "analysis.sqlite3", **options)
    retained = [row["reading"] for row in (*previous["papers"], *previous.get("historical_papers", []))
                if (row["paper_id"], str(row["version"])) in skipped and row["reading_status"] == "completed"
                and row.get("reading")] if previous else []
    if retained:
        analysis["papers"].extend(retained)
        analysis["completed_count"] += len(retained)
        analysis["coverage"] = analysis["completed_count"] / (len(papers) + len(retained))
    return _snapshot(source["listing"], metadata, historical, analysis, skipped)


def rough_day(root, directory, source, metadata, historical, *, backfill_history=False, skipped=(), **options):
    previous = rough_checkpoint(directory)
    if (previous and not previous["statistics"]["pending_paper_ids"] and not previous.get("manual_only")
            and all(row["reading_status"] != "skipped" or (row["paper_id"], str(row["version"])) in skipped
                    for row in (*previous["papers"], *previous.get("historical_papers", [])))):
        if not backfill_history or len(historical["papers"]) <= len(previous.get("historical_papers", [])):
            return previous
    if not historical.get("analysis_started"):
        completed = completed_paper_ids(root / "analysis.sqlite3")
        if any(completed.intersection(row["aliases"]) for row in historical["papers"]):
            historical = _discover(root, source["config"], budget=metadata["selection"]["reading_budget"]["historical"],
                                   cutoff=directory.name, frontier=metadata["papers"], refresh=False,
                                   fill_quota=backfill_history)
        historical["analysis_started"] = True
        _save(directory / "historical-selection.json", historical)
    snapshot = _rough_snapshot(root, source, metadata, historical, skipped, previous, **options)
    _save(directory / "rough.json", snapshot)
    return snapshot


def run_day(root=ARCHIVE_ROOT, *, publication_date=None, config_path=CONFIG, rss_dir=None,
            daily_file=None, openalex_path=None, batch_size=DEFAULT_BATCH_SIZE, timeout=DEFAULT_TIMEOUT,
            plan_only=False, history_cache_only=False, prepare_preferences=None, retry_limit=None,
            on_progress=None, backfill_history=False, allow_history_shortfall=False, skipped=None, deep_limit=0):
    """Run the release stages in order, reusing their checkpoints."""
    from scholarradar.reading import skipped_papers

    root = Path(root)
    progress = on_progress or (lambda *_: None)
    with _locked_archive(root):
        directory, source = collect_day(root, publication_date, config_path, rss_dir, daily_file)
        release = directory.name
        progress("historical", release)
        metadata, historical = recommend_day(root, directory, source, openalex_path=openalex_path,
                                            history_cache_only=history_cache_only, prepare_preferences=prepare_preferences,
                                            backfill_history=backfill_history, allow_history_shortfall=allow_history_shortfall)
        if plan_only:
            return recommendation_summary(release, metadata, historical)
        skipped = skipped_papers(root) if skipped is None else skipped
        progress("rough_reading", release)
        day = rough_day(root, directory, source, metadata, historical, backfill_history=backfill_history,
                        skipped=skipped, batch_size=batch_size, timeout=timeout, retry_limit=retry_limit)
        if deep_limit and not day["statistics"]["pending_paper_ids"]:
            progress("deep", release)
            knowledge = read_deep(root, day, deep_limit=deep_limit, timeout=timeout, skipped=skipped)
            if not any(error["code"] in STOP_ERRORS for error in knowledge["errors"]):
                progress("synthesize", release)
                synthesize_day(root, day, deep_limit=deep_limit, timeout=timeout, skipped=skipped)
        progress("report", release)
        return publish_day(root, release)


def read_day(root, publication_date):
    day = date.fromisoformat(publication_date).isoformat()
    return _read(Path(root) / day / "day.json")


def read_history(root, paper_id=None):
    match = ID.fullmatch(paper_id) if paper_id is not None else None
    query_id = identity(paper_id) if paper_id is not None else None
    if paper_id is not None and not query_id:
        raise ValueError("Expected an arXiv ID, DOI or OpenAlex work ID")
    history = []
    for path in sorted(Path(root).glob("????-??-??/day.json"), reverse=True):
        day = _read(path)
        if query_id is None:
            history.append({"publication_date": day["publication_date"], **day["statistics"]})
            continue
        version = match["version"] if match else None
        history.extend({"publication_date": day["publication_date"], **paper}
                       for paper in (*day["papers"], *day.get("historical_papers", []))
                       if query_id in (paper["paper_id"], *paper.get("aliases", []))
                       and version in (None, paper["version"]))
    return history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ARCHIVE_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run the latest arXiv release or resume a date")
    run.add_argument("--date", help="arXiv publication date (YYYY-MM-DD)")
    run.add_argument("--config", type=Path, default=CONFIG)
    source = run.add_mutually_exclusive_group()
    source.add_argument("--rss-dir", type=Path, help="Replay saved CATEGORY.xml feeds")
    source.add_argument("--daily-file", type=Path, help="Replay a saved scholarradar.daily JSON snapshot")
    run.add_argument("--openalex", type=Path, help="Reuse a saved OpenAlex snapshot")
    run.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    run.add_argument("--plan-only", action="store_true", help="Freeze and print selection without calling Codex")
    run.add_argument("--history-cache-only", action="store_true", help="Select history from stored OpenAlex data")
    show = commands.add_parser("show", help="Read the archive for one release day")
    show.add_argument("date")
    show.add_argument("--markdown", action="store_true", help="Display the Markdown report")
    history = commands.add_parser("history", help="List release dates or look up a paper across dates")
    history.add_argument("--paper-id")
    discover = commands.add_parser("discover-history", help="Refresh and inspect the unread historical pool")
    discover.add_argument("--config", type=Path, default=CONFIG)
    discover.add_argument("--date", type=date.fromisoformat, help="Require publication before this date")
    discover.add_argument("--cache-only", action="store_true", help="Use the stored pool without OpenAlex requests")
    args = parser.parse_args()
    try:
        if args.command == "show":
            day = read_day(args.root, args.date)
            if args.markdown:
                print(day["report_markdown"], end="")
                return 0
            result = day
        elif args.command == "history":
            result = read_history(args.root, args.paper_id)
        elif args.command == "discover-history":
            config = _read(args.config)
            budget = rank([], config)["reading_budget"]["historical"]
            with _locked_archive(args.root):
                result = _discover(args.root, config, budget=budget, cutoff=args.date.isoformat() if args.date else None,
                                   refresh=not args.cache_only)
        else:
            day = run_day(args.root, publication_date=args.date, config_path=args.config, rss_dir=args.rss_dir,
                          daily_file=args.daily_file, openalex_path=args.openalex,
                          batch_size=args.batch_size, timeout=args.timeout, plan_only=args.plan_only,
                          history_cache_only=args.history_cache_only)
            result = day if args.plan_only else {"publication_date": day["publication_date"], **day["statistics"]}
        print(json.dumps(result, ensure_ascii=False))
        return int(args.command == "run" and not args.plan_only and bool(result["pending_paper_ids"]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ParseError, sqlite3.Error) as error:
        parser.exit(2, f"Daily archive error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
