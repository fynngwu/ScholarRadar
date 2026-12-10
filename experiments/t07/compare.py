"""Compare T07 outputs with the archived Luna results without changing either run."""

import argparse
from collections import Counter
from pathlib import Path

from experiments.t07.run import T06, load_papers, read, write
from scholarradar.batch import USAGE_FIELDS


def evidence_status(paper, result):
    phrase = result["evidence"]
    if phrase is None:
        return "missing"
    if not phrase.strip() or not any(phrase in source for source in (paper.title, paper.abstract)):
        return "not_exact"
    return "exact" if 3 <= len(phrase.split()) <= 10 else "exact_wrong_length"


def usage_totals(attempts, fields):
    return {field: sum(call[field] for call in attempts) if attempts and
            all(call.get(field) is not None for call in attempts) else None for field in fields}


def compare(papers, deepseek, luna):
    by_model = {name: {row["paper_id"]: row["result"] for row in doc["papers"]}
                for name, doc in (("deepseek", deepseek), ("luna", luna))}
    if any(set(rows) != {p.paper_id for p in papers} or not all(rows.values()) for rows in by_model.values()):
        raise ValueError("Both models must have completed every frozen paper")
    rows = []
    for paper in papers:
        left, right = (by_model[model][paper.paper_id] for model in ("deepseek", "luna"))
        rows.append({"paper_id": paper.paper_id, "version": paper.version, "title": paper.title,
                     "deepseek": left, "luna": right,
                     "evidence_check": {"deepseek": evidence_status(paper, left),
                                        "luna": evidence_status(paper, right)}})
    verdicts = ("recommend", "watch", "skip")
    matrix = {a: {b: 0 for b in verdicts} for a in verdicts}
    recommended = {model: {pid for pid, result in results.items() if result["verdict"] == "recommend"}
                   for model, results in by_model.items()}
    d, l = recommended["deepseek"], recommended["luna"]
    for row in rows:
        matrix[row["deepseek"]["verdict"]][row["luna"]["verdict"]] += 1
    deepseek_calls = [call for group in deepseek["groups"] for call in group["attempts"]]
    metrics = {
        "paper_count": len(rows),
        "verdict_counts": {model: dict(Counter(result["verdict"] for result in results.values()))
                           for model, results in by_model.items()},
        "verdict_matrix_deepseek_by_luna": matrix,
        "verdict_agreement_count": sum(matrix[v][v] for v in verdicts),
        "shared_recommendations": sorted(d & l),
        "deepseek_only_recommendations": sorted(d - l),
        "luna_only_recommendations": sorted(l - d),
        "recommendation_jaccard": len(d & l) / len(d | l) if d or l else None,
        "evidence_counts": {model: dict(Counter(row["evidence_check"][model] for row in rows))
                            for model in by_model},
        "calls": {},
    }
    for model, attempts in (("deepseek", deepseek_calls), ("luna", luna["attempts"])):
        metrics["calls"][model] = {
            "attempts": len(attempts),
            "usage": usage_totals([call["usage"] for call in attempts], USAGE_FIELDS),
            **usage_totals(attempts, ("elapsed_seconds", "gateway_credit")),
        }
    return {"metrics": metrics, "papers": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers", type=Path)
    parser.add_argument("deepseek", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    write(args.output, compare(load_papers(args.papers), read(args.deepseek), read(T06 / "luna.json")))


if __name__ == "__main__":
    main()
