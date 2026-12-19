"""Run from the repo root with python -m experiments.phase1.evaluate in an isolated archive."""
import argparse
import json
import random
import sqlite3
import time
from pathlib import Path
from scholarradar.prefilter import CONFIG, rank
from scholarradar.embeddings import REPRESENTATION
from scholarradar.batch import Paper, run_batch
from scholarradar.fulltext import _extract, pdf_path, load_fulltext
from scholarradar.knowledge import DEEP_TASK, DEEP_SCHEMA, _valid_quotes, deep_input, resolve_quotes

ROOT = Path("data/eval")


def compare():
    for path in sorted(ROOT.glob("*.paper")):
        row = json.loads(path.read_text())
        for mode, limit in (("A", 16000), ("B", 40000), ("C", 180000)):
            source = load_fulltext("data/archive", row, limit=limit)
            if mode == "A":
                pdf = pdf_path("data/archive", row["paper_id"], row["version"])
                source["pages"] = []
                for i, page in enumerate(_extract(pdf.read_bytes(), 32).split("\f"), 1):
                    text = " ".join(page.split())[:min(limit, 3000)]
                    if text:
                        source["pages"].append({"page": i, "text": text})
                        limit -= len(text)
            name = path.stem + mode
            print(name, sum(len(p["text"]) for p in source["pages"]), flush=True)
            item, quotes = deep_input(row, source)
            result = run_batch([item],
                               ROOT / "calls.sqlite3", task=DEEP_TASK, result_schema=DEEP_SCHEMA,
                               batch_size=1, retry_limit=1,
                               accept_result=lambda _, value: _valid_quotes(value, row, quotes))
            for call in result["attempts"]:
                print(call["call_id"], call["status"], call["errors"], call["elapsed_seconds"], flush=True)
            if result["completed_count"]:
                record = result["papers"][0]
                record["result"] = resolve_quotes(record["result"], quotes)
                record["sha256"] = source["sha256"]
            (ROOT / (name + ".json")).write_text(json.dumps(result, ensure_ascii=False))
            if not result["completed_count"] and any(e["code"] != "unverified_evidence"
                                                    for a in result["attempts"] for e in a["errors"]):
                break


def replay(archive):
    """Build a balanced audit sample from frozen versions, never disclosing source or rank."""
    import numpy as np
    rng = random.Random(20261219)
    db = sqlite3.connect(archive.resolve().as_uri() + "/analysis.sqlite3?mode=ro", uri=True)
    vectors = {(pid, version): np.frombuffer(raw, "<f4") for pid, version, raw in db.execute(
        "SELECT paper_id,version,embedding FROM paper_embeddings WHERE representation=? AND paper_id LIKE '2612.%'",
        (REPRESENTATION,))}
    config = json.loads(CONFIG.read_text())
    review = []
    for day in range(15, 19):
        meta = json.loads((archive / f"2026-12-{day}/metadata.json").read_text())
        papers = {p["paper_id"]: p for p in meta["papers"]}
        start = time.monotonic()
        ranking = rank(list(papers.values()), config, meta["openalex"])
        elapsed = time.monotonic() - start
        old = {r["paper_id"] for r in meta["selection"]["papers"] if r["selection"]}
        new = {r["paper_id"] for r in ranking["papers"] if r["selection"]}
        missed = set(papers) - new - old
        available = {k: vectors[k, str(p["version"])] for k, p in papers.items() if (k, str(p["version"])) in vectors}
        center = np.mean([available[k] for k in sorted(new & available.keys())], axis=0)
        near = sorted(missed & available.keys(), key=lambda k: (-float(available[k] @ center), k))[:10]
        sample = set(near) | set(rng.sample(sorted(missed - set(near)), 25 - len(near)))
        for pid in sorted(new | old | sample):
            review.append(dict(day=day, old=pid in old, new=pid in new, near=pid in near,
                               pid=pid, title=papers[pid]["title"], abstract=papers[pid]["abstract"]))
        print(day, len(papers), len(old), len(new), len(old & new), len(available), len(near), round(elapsed, 2))
        (ROOT / f"rank-{day}.json").write_text(json.dumps(ranking, ensure_ascii=False))
    rng.shuffle(review)
    (ROOT / "audit.json").write_text(json.dumps(review, ensure_ascii=False))


def conferences(archive):
    from scholarradar.pipeline import _discover, _save

    config = json.loads(CONFIG.read_text())
    review = {}
    for day in range(15, 19):
        date = f"2026-12-{day}"
        folder = archive / date
        old = json.loads((folder / "historical-selection.json").read_text())["papers"]
        ranks = json.loads((ROOT / f"rank-{day}.json").read_text())["papers"]
        result = _discover(archive, config, budget=5, cutoff=date, frontier=ranks, refresh=False)
        path = folder / config["profile"] / "digest.json"
        if path.exists():
            raise FileExistsError("Use a fresh isolated copy")
        path.parent.mkdir(exist_ok=True)
        _save(path, dict(papers=ranks, historical=result["papers"]))
        for pool, papers in (("old", old), ("new", result["papers"])):
            for paper in papers:
                key = paper["title"].casefold()
                record = review.setdefault(key, dict(title=paper["title"], abstract=paper["abstract"], old=[], new=[]))
                record[pool].append(day)
    sample = list(review.values())
    random.Random(20261219).shuffle(sample)
    (ROOT / "conference.json").write_text(json.dumps(sample, ensure_ascii=False))


def blind(conference=False):
    name = "conference" if conference else "audit"
    output = "conference-blind" if conference else "blind"
    items = json.loads((ROOT / f"{name}.json").read_text())
    inputs = [Paper(str(i), "1", row["title"], row["abstract"]) for i, row in enumerate(items)]
    result = run_batch(inputs, ROOT / f"{output}.sqlite3", batch_size=25, retry_limit=1,
                       task="""你是独立的论文筛选评审。基于标题和摘要，判定是否值得研究 LLM Serving 的算法与系统研究者选读。
优先异构资源、多卡、GPU 共享、放置、调度、MoE 通信及可迁移的决策算法。新系统现象、关键评测方法也有价值。
仅纯 KV 淘汰、单请求解码、Agent 编排、与资源无关的工作不算。跨领域必须能明确指出共享的决策和约束。
0 不值得，1 有具体迁移价值或次相关，2 直接值得。逐项给出不超过20字的理由。""",
                       result_schema={"type": "object", "required": ["grade", "why"], "additionalProperties": False,
                                      "properties": {"grade": {"type": "integer", "enum": [0, 1, 2]},
                                                     "why": {"type": "string"}}})
    (ROOT / f"{output}.json").write_text(json.dumps(result, ensure_ascii=False))
    print("rated", result["completed_count"], "/", len(items))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--blind", action="store_true")
    parser.add_argument("--conferences", type=Path)
    parser.add_argument("--conference-blind", action="store_true")
    args = parser.parse_args()
    if args.replay:
        replay(args.replay)
    elif args.conferences:
        conferences(args.conferences)
    elif args.conference_blind:
        blind(True)
    elif args.blind:
        blind()
    else:
        compare()
