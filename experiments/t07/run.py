"""Replay the frozen T06 prompt and papers through the default DeepSeek backend."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path
from time import monotonic

from scholarradar.batch import Paper, _digest, read_attempts, run_batch


T06 = Path(__file__).resolve().parents[1] / "t06"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_papers(path):
    papers = [Paper(**row) for row in read(path)]
    luna = read(T06 / "luna.json")["papers"]
    if [(p.paper_id, _digest(asdict(p))) for p in papers] != [
        (r["paper_id"], r["input_sha256"]) for r in luna
    ]:
        raise ValueError("Inputs do not match the frozen T06 Luna run")
    return papers


def run(papers, output, *, workers=None, split=False, schema_prompt=False, timeout=300):
    task = (T06 / "task.txt").read_text(encoding="utf-8")
    schema = read(T06 / "schema.json")
    output.mkdir(parents=True, exist_ok=True)
    if split:
        groups = [papers[start:start + 12] for start in range(0, len(papers), 12)]
    elif workers is None:
        groups = [papers]
    else:
        # Fix four slices in arXiv ID order ahead of the timing comparison.
        groups = [papers[start:start + 6] for start in (0, 12, 24, 36)]

    def process(entry):
        index, group = entry
        database = output / f"batch-{index}.sqlite3"
        result = run_batch(group, database, task=task, result_schema=schema, timeout=timeout,
                           batch_size=len(group), workers=1, schema_prompt=schema_prompt)
        return result, read_attempts(database)

    started = monotonic()
    with ThreadPoolExecutor(max_workers=workers or 1) as pool:
        outcomes = list(pool.map(process, enumerate(groups, 1)))
    elapsed = round(monotonic() - started, 3)
    rows = [row for result, _ in outcomes for row in result["papers"]]
    completed = sum(row["status"] == "completed" for row in rows)
    report = {
        "workers": workers or 1,
        "schema_prompt": schema_prompt,
        "wall_seconds": elapsed,
        "requested_count": len(rows),
        "completed_count": completed,
        "groups": [{"paper_ids": [row["paper_id"] for row in result["papers"]],
                    "attempts": attempts} for result, attempts in outcomes],
    }
    if split or workers is None:
        report["papers"] = rows
    write(output / "run.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, choices=(1, 2, 4),
                        help="Run the fixed 24-paper benchmark, or set parallelism for --split")
    parser.add_argument("--split", action="store_true", help="Read all 47 in chunks of at most 12")
    parser.add_argument("--schema-prompt", action="store_true", help="Use the production schema format hint")
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args()
    result = run(load_papers(args.papers), args.output, workers=args.workers,
                 split=args.split, schema_prompt=args.schema_prompt, timeout=args.timeout)
    print(f'{result["completed_count"]}/{result["requested_count"]} in {result["wall_seconds"]} s', flush=True)
    return int(result["completed_count"] != result["requested_count"])


if __name__ == "__main__":
    raise SystemExit(main())
