"""Replay the T06 weights and exploration policy over one frozen arXiv day."""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path

from scholarradar.prefilter import T05_WEIGHTS, rank


HERE = Path(__file__).resolve().parent


def read(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    return json.loads(path.read_text(encoding="utf-8"))


def disposition(row, floor):
    if row["selection"]:
        return row["selection"]
    if row["relevance"] >= floor:
        return "relevance_budget"
    if "matched_mechanisms" not in row:
        return "below_relevance_gate"
    return "exploration_capacity" if row["matched_mechanisms"] else "no_transfer_signal"


def summarize(output, floor):
    rows = output["papers"]
    selected = [row for row in rows if row["selection"]]
    explore = [row for row in selected if row["selection"] == "exploration"]
    return {
        **{k: v for k, v in output.items() if k not in ("papers", "batches")},
        "exploration_fraction_actual": len(explore) / len(selected) if selected else 0,
        "exploration_without_direct_topic": sum(not row["matched_topics"] for row in explore),
        "exploration_audit": [row["paper_id"] for row in explore if row.get("exploration_audit")],
        "exploration_categories": dict(sorted(Counter(row["primary_category"] for row in explore).items())),
        "eligible_for_exploration": (sum(row["relevance"] < floor and bool(row["matched_mechanisms"])
                                         for row in rows) if rows and "matched_mechanisms" in rows[0] else None),
        "dispositions": dict(Counter(disposition(row, floor) for row in rows)),
        "batches": [[p["paper_id"] for p in batch] for batch in output["batches"]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=Path)
    parser.add_argument("--affiliations", type=Path, default=HERE / "affiliations.json")
    parser.add_argument("--metadata", type=Path, default=HERE / "openalex.json")
    parser.add_argument("--analysis-input", type=Path, help="Export the selected batch in arXiv ID order")
    args = parser.parse_args()
    day, config = read(args.day), read(HERE / "priority.json")
    verified, metadata = read(args.affiliations), read(args.metadata)
    papers = {paper["paper_id"]: paper for paper in day["papers"]}
    for paper_id, check in verified.items():
        if papers[paper_id]["version"] != check["version"]:
            parser.error(f"Institution evidence is from a different version for {paper_id}")
        papers[paper_id]["verified_institutions"] = [{"name": name} for name in check["institutions"]]

    baseline = {**config, "weights": T05_WEIGHTS}
    legacy = {k: v for k, v in baseline.items() if k != "exploration_mechanisms"}
    profiles = {"t05_weights_and_exploration": legacy, "85_10_5": baseline, "55_15_30": config}
    floor = config["minimum_relevance"]
    outputs = {name: rank(list(papers.values()), profile, metadata, seed=day["publication_date"])
               for name, profile in profiles.items()}
    cases = {name: summarize(output, floor) for name, output in outputs.items()}
    metrics = {category: {"rss": feed["counts"], "with_raw_affiliation": 0,
                          "with_named_institution": 0, "with_priority_institution": 0,
                          "selected_with_named_institution": 0,
                          "dispositions": {name: Counter() for name in profiles}}
               for category, feed in day["feeds"].items()}
    details = {}
    for name, output in outputs.items():
        eligible_rank = 0
        for position, row in enumerate(output["papers"], 1):
            paper_id = row["paper_id"]
            reason = disposition(row, floor)
            eligible = row["relevance"] >= floor
            eligible_rank += eligible
            by_field = metrics[row["primary_category"]]
            by_field["dispositions"][name][reason] += 1
            detail = details.setdefault(paper_id, {"profiles": {}})
            detail["profiles"][name] = {"rank": position, "eligible_rank": eligible_rank if eligible else None,
                                        "score": row["score"], "history_bonus": row["history_bonus"],
                                        "institution_bonus": row["institution_bonus"], "reason": reason}
            if name == "55_15_30":
                raw = any(author.get("affiliations") for author in row["authors"])
                named = bool(row["institutions"])
                by_field["with_raw_affiliation"] += raw
                by_field["with_named_institution"] += named
                by_field["with_priority_institution"] += any(i["priority_listed"] for i in row["institutions"])
                by_field["selected_with_named_institution"] += named and bool(row["selection"])
                detail.update({k: row[k] for k in ("title", "version", "primary_category", "relevance",
                                                    "matched_topics", "matched_mechanisms", "institutions")})
                detail.update(submitted_at=papers[paper_id]["submitted_at"], raw_affiliation=raw,
                              exploration_audit=bool(row.get("exploration_audit")),
                              institution_source=verified.get(paper_id, {}).get("source"))
    final = outputs["55_15_30"]
    if args.analysis_input:
        if len(final["batches"]) != 1:
            parser.error("The T06 experiment expects exactly one batch")
        batch = sorted(final["batches"][0], key=lambda paper: paper["paper_id"])
        args.analysis_input.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result = {"publication_date": day["publication_date"], "feeds": day["feeds"], "profiles": cases,
              "openalex": {k: v for k, v in metadata.items() if k != "papers"},
              "categories": metrics, "papers": dict(sorted(details.items()))}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
