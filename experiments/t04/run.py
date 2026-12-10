"""Run the fixed T04 workload serially through the T03 Python entry point.

From the repo root, use python -m experiments.t04.run CORPUS OUTPUT_DIRECTORY.
CORPUS is a JSON array of versioned title/abstract metadata in manifest order.
Use a new output directory for a first-pass experiment.
"""
import argparse
import hashlib
import json
from pathlib import Path
import time

from scholarradar.batch import Paper, read_attempts, run_batch


DIRECTORY = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--timeout", type=int, default=220)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--core-only", action="store_true", help="compare 10, 25 and 50 on the first 50")
    scope.add_argument("--probe-100", action="store_true", help="also run one 100-paper capacity probe")
    args = parser.parse_args()

    notes = read(DIRECTORY / "method-notes.json")
    corpus = read(args.corpus)
    manifest = read(DIRECTORY / "manifest.json")
    if len(corpus) != len(manifest) or any(
        any(row.get(key) != expected[key] for key in ("paper_id", "version", "title"))
        or hashlib.sha256(row["abstract"].encode()).hexdigest() != expected["abstract_sha256"]
        for row, expected in zip(corpus, manifest, strict=True)
    ):
        parser.error("corpus does not match the frozen T04 manifest")
    papers = [
        Paper(row["paper_id"], row["version"], row["title"], row["abstract"],
              notes.get(row["paper_id"], {}).get("text", ""))
        for row in corpus
    ]
    if len(papers) != 100 or len({paper.paper_id for paper in papers}) != 100:
        parser.error("the experiment requires 100 distinct papers")
    task = (DIRECTORY / "task.txt").read_text(encoding="utf-8")
    context = (DIRECTORY / "reference.json").read_text(encoding="utf-8")
    schema = read(DIRECTORY / "schema.json")

    # The first 50 papers yield a complete baseline before the optional arm.
    schedule = [(size, start) for size in (50, 25, 10) for start in range(0, 50, size)]
    if not args.core_only:
        schedule += [(100, 0)]
    if not args.core_only and not args.probe_100:
        schedule += [(size, start) for size in (50, 25, 10) for start in range(50, 100, size)]

    args.output.mkdir(parents=True, exist_ok=True)
    for size, start in schedule:
        target = args.output / f"{size}-{start}.json"
        if target.exists():
            continue
        database = args.output / f"{size}.sqlite3"
        print(f"start size={size} offset={start}", flush=True)
        started = time.monotonic()
        selected = papers[start:start + size]
        result = run_batch(selected, database, task=task, result_schema=schema,
                           reference_context=context, timeout=args.timeout, backend="luna")
        result["runner_seconds"] = round(time.monotonic() - started, 3)
        for paper, row in zip(selected, result["papers"], strict=True):
            evidence = row["result"]["e"] if row["result"] else ""
            row["literal_evidence"] = bool(
                evidence.strip() and any(evidence in text for text in
                                         (paper.title, paper.abstract, paper.method_text))
            )
        write(target, result)
        write(args.output / f"{size}-calls.json", read_attempts(database))
        attempt = result["attempt"] or {}
        print(f"end size={size} offset={start} rows={result['completed_count']}/{size} "
              f"elapsed={result['runner_seconds']} status={attempt.get('status')} "
              f"usage={attempt.get('usage')}", flush=True)
        if attempt.get("quota_status") == "rate_limited":
            raise SystemExit("Luna reported a rate or quota limit")


if __name__ == "__main__":
    main()
