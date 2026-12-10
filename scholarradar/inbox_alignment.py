"""Compare a local Scholar Inbox digest with one ScholarRadar arXiv release."""

import argparse
from collections import Counter
from datetime import date
import gzip
import json
from pathlib import Path
from xml.etree.ElementTree import ParseError

from scholarradar.prefilter import CONFIG, rank
from scholarradar.scholar_inbox import PRIVATE, arxiv_identity, save_json


def read_json(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def rate(numerator, denominator):
    return {"count": numerator, "denominator": denominator,
            "fraction": numerator / denominator if denominator else None}


def ids(rows):
    return list(dict.fromkeys(row["arxiv_id"] for row in rows if row["arxiv_id"]))


def rank_agreement(reference, local_rank):
    local_order = sorted(reference, key=local_rank.__getitem__)
    positions = {paper_id: position for position, paper_id in enumerate(local_order)}
    order = [positions[paper_id] for paper_id in reference]
    n = len(order)
    if n < 2:
        return {"shared": n, "spearman": None, "kendall_tau": None}
    squared_shift = sum((i - j) ** 2 for i, j in enumerate(order))
    inversions = sum(prior > current for i, current in enumerate(order) for prior in order[:i])
    return {"shared": n, "spearman": 1 - 6 * squared_shift / (n * (n * n - 1)),
            "kendall_tau": 1 - 4 * inversions / (n * (n - 1))}


def compare(digest, daily, config, *, ranked=None, other_days=(), arxiv_metadata=()):
    papers = daily["papers"]
    available = {paper["paper_id"]: paper for paper in papers}
    arxiv = {paper["paper_id"]: paper for paper in arxiv_metadata}
    other_releases = {}
    for snapshot in other_days:
        for paper in snapshot["papers"]:
            paper_id = paper["paper_id"]
            arxiv.setdefault(paper_id, paper)
            other_releases.setdefault(paper_id, []).append(snapshot["publication_date"])

    ranking_source = "saved_rank" if ranked is not None else "keyword_replay"
    if ranked is None:
        ranked = rank(papers, config, seed=daily["publication_date"])
    local_rows = {row["paper_id"]: row for row in ranked["papers"]}
    if local_rows.keys() != available.keys() or len(ranked["papers"]) != len(available):
        raise ValueError("The saved ranking and this release must have the same unique arXiv IDs")
    local_scores = {paper_id: i for i, paper_id in enumerate(local_rows, 1)}
    selected = [paper_id for paper_id, row in local_rows.items() if row["selection"]]
    selected_positions = {paper_id: i for i, paper_id in enumerate(selected, 1)}
    included_categories = set(daily["feeds"])
    reported = digest["recommended_count"]
    if type(reported) is not int or not 0 <= reported <= len(digest["papers"]):
        raise ValueError("The digest does not contain its reported recommendations")

    rows = []
    for index, item in enumerate(digest["papers"], 1):
        paper_id, _ = arxiv_identity(item["arxiv_id"])
        if item["rank"] != index:
            raise ValueError("Digest ranks must be continuous in the original order")
        local = local_rows.get(paper_id)
        evidence = available.get(paper_id) or arxiv.get(paper_id, {})
        primary = evidence.get("primary_category")
        version = evidence.get("version")
        releases = sorted(set(other_releases.get(paper_id, [])))
        if local is not None:
            if local["selection"]:
                reason = local["selection"]
            elif local.get("selection_relevance", local.get("preference_relevance", local["relevance"])) >= config["minimum_relevance"]:
                reason = "relevance_budget"
            elif local.get("matched_mechanisms"):
                reason = "exploration_capacity"
            else:
                reason = "below_relevance_gate"
        elif not paper_id:
            reason = "arxiv_id_unavailable"
        elif primary and primary not in included_categories and primary.split(".")[0] not in included_categories:
            reason = "primary_category_outside_collection"
        elif releases:
            reason = "different_arxiv_release"
        elif primary:
            reason = "absent_from_target_release"
        else:
            reason = "arxiv_metadata_unavailable"
        local_rank = local_scores.get(paper_id)
        rows.append({
            **item,
            "arxiv_id": paper_id,
            "inbox_recommended": index <= reported,
            "local_rank": local_rank,
            "local_selected_rank": selected_positions.get(paper_id),
            "rank_delta": local_rank - index if local_rank is not None else None,
            "primary_category": primary,
            "arxiv_submitted_at": evidence.get("submitted_at"),
            "matched_arxiv_version": version,
            "arxiv_version_differs": bool(item.get("arxiv_version") and version
                                          and str(version) != item["arxiv_version"]),
            "other_arxiv_releases": releases,
            "local_score": local["score"] if local else None,
            "local_signals": ({key: local[key] for key in
                               ("relevance", "institution_bonus", "history_bonus", "matched_topics",
                                "matched_mechanisms", "preference_probability", "author_bonus", "topic_bonus")
                               if key in local}
                              if local else None),
            "reason": reason,
        })

    recommended_rows = [row for row in rows if row["inbox_recommended"]]
    recommend_ids = ids(recommended_rows)
    arxiv_ids = ids(rows)
    overlap = set(recommend_ids).intersection(selected)
    shared = [paper_id for paper_id in recommend_ids if paper_id in available]
    selected_shared = [paper_id for paper_id in recommend_ids if paper_id in selected_positions]
    return {
        "inbox_from": digest["from_date"],
        "inbox_to": digest["to_date"],
        "inbox_reported_candidates": digest.get("total_papers_reported"),
        "inbox_returned_rows": len(rows),
        "inbox_reported_recommendations": reported,
        "arxiv_release": daily["publication_date"],
        "ranking_source": ranking_source,
        "local_candidates": len(available),
        "local_selected": len(selected),
        "reasons_for_recommended_rows": dict(Counter(row["reason"] for row in recommended_rows)),
        "metrics": {
            "id_resolution": rate(sum(bool(row["arxiv_id"]) for row in rows), len(rows)),
            "collection_coverage": rate(sum(paper_id in available for paper_id in arxiv_ids), len(arxiv_ids)),
            "recommended_collection_coverage": rate(len(shared), len(recommend_ids)),
            "recommendation_recall": rate(len(overlap), len(recommend_ids)),
            "recommendation_recall_given_collected": rate(len(overlap), len(shared)),
            "scholarradar_selection_overlap": rate(len(overlap), len(selected)),
            "recommendation_jaccard": rate(len(overlap), len(set(recommend_ids).union(selected))),
            "overlap_at_k": {str(k): {
                "count": len(set(recommend_ids[:k]).intersection(selected[:k])),
                "inbox_size": len(recommend_ids[:k]), "scholarradar_size": len(selected[:k]),
            } for k in (5, 10, 30)},
            "candidate_rank_agreement": rank_agreement(shared, local_scores),
            "selection_rank_agreement": rank_agreement(selected_shared, selected_positions),
        },
        "papers": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("digest", type=Path, help="Digest collected by scholarradar.scholar_inbox")
    parser.add_argument("daily", type=Path, help="arXiv daily JSON or pipeline source.json, optionally gzip compressed")
    parser.add_argument("--config", type=Path, help="Override the archived or default configuration")
    parser.add_argument("--ranked", type=Path, help="Saved prefilter output or pipeline metadata.json")
    parser.add_argument("--other-day", type=Path, action="append", default=[], help="Other arXiv daily JSON for release evidence")
    parser.add_argument("--arxiv-metadata", type=Path, help="Additional exact-ID metadata as a papers object")
    args = parser.parse_args()
    try:
        ranked = read_json(args.ranked) if args.ranked else None
        if ranked is not None and "selection" in ranked:
            ranked = ranked["selection"]
        source = read_json(args.daily)
        config = read_json(args.config) if args.config else source.get("config")
        output = compare(
            read_json(args.digest), source.get("listing", source), config if config is not None else read_json(CONFIG),
            ranked=ranked, other_days=[read_json(path) for path in args.other_day],
            arxiv_metadata=read_json(args.arxiv_metadata)["papers"] if args.arxiv_metadata else (),
        )
        start, end, release = map(date.fromisoformat, (output["inbox_from"], output["inbox_to"], output["arxiv_release"]))
        path = PRIVATE / "comparisons" / f"{start}_{end}-vs-{release}.json"
        save_json(path, output)
        print(f"{path} ({len(output['papers'])} rows)")
    except (OSError, ValueError, KeyError, TypeError, ParseError) as error:
        parser.exit(2, f"Digest alignment error: {error}\n")


if __name__ == "__main__":
    main()
