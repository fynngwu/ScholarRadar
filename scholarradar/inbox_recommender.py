"""Migrate explicit Scholar Inbox preferences and replay historical arXiv digests locally."""

import argparse
from collections import Counter
from datetime import date
from itertools import chain
from pathlib import Path
import os
import sqlite3
from xml.etree.ElementTree import ParseError

from scholarradar.arxiv_window import atom_background
from scholarradar.embeddings import INBOX_SNAPSHOT, index_papers
from scholarradar.inbox_alignment import ids, rank_agreement, rate, read_json
from scholarradar.preferences import DEFAULT_USER, import_preferences, score_papers, train_preferences
from scholarradar.prefilter import CONFIG, rank
from scholarradar.scholar_inbox import PRIVATE, arxiv_identity, save_json


def profile_papers(profile):
    if profile.get("schema_version") != 1:
        raise ValueError("Expected a Scholar Inbox profile export")
    papers = {}
    votes = {}
    missing_text = 0
    for row in profile["votes"]:
        paper_id, version = arxiv_identity(row.get("arxiv_id"))
        if not paper_id:
            paper_id = f"inbox:{row['inbox_paper_id']}"
        version = row.get("arxiv_version") or version or INBOX_SNAPSHOT
        vote = row["vote"]
        if type(vote) is not int or vote not in (-1, 1):
            raise ValueError("Expected only explicit positive and negative votes")
        if votes.setdefault(paper_id, vote) != vote:
            raise ValueError(f"Conflicting explicit votes for {paper_id}")
        abstract = row.get("abstract")
        if not isinstance(abstract, str) or not abstract.strip():
            missing_text += 1
            continue
        papers.setdefault(paper_id, {"paper_id": paper_id, "version": version,
                                     "title": row["title"], "abstract": abstract})
    return list(papers.values()), votes, missing_text


def merge_releases(snapshots):
    papers = {}
    feeds = {}
    days = []
    for snapshot in snapshots:
        days.append(snapshot["publication_date"])
        feeds.update(snapshot["feeds"])
        for paper in snapshot["papers"]:
            if paper["paper_id"] in papers and papers[paper["paper_id"]] != paper:
                raise ValueError("Conflicting paper versions across arXiv release snapshots")
            papers[paper["paper_id"]] = paper
    return {"publication_date": max(days), "publication_dates": sorted(set(days)),
            "feeds": feeds, "papers": list(papers.values())}


def agreement(digest, candidate_ids, order, selected):
    ref_rows = digest["papers"][:digest["recommended_count"]]
    reference = ids([row for row in ref_rows if row["source"] == "arxiv"])
    covered = [paper_id for paper_id in reference if paper_id in candidate_ids]
    positions = {paper_id: index for index, paper_id in enumerate(order, 1)}
    common = [paper_id for paper_id in covered if paper_id in positions]
    top_k = {}
    for k in (5, 10, 30):
        full_hits = len(set(reference[:k]).intersection(order[:k]))
        covered_hits = len(set(covered[:k]).intersection(order[:k]))
        top_k[str(k)] = {"full": rate(full_hits, len(reference[:k])),
                         "given_collected": rate(covered_hits, len(covered[:k]))}
    return {
        "arxiv_recommendations": len(reference),
        "coverage": rate(len(covered), len(reference)),
        "scored_candidates": rate(len(order), len(candidate_ids)),
        "full_top_k": top_k,
        "rank_agreement": rank_agreement(common, positions),
        "selected": len(selected),
        "selected_recall": rate(len(set(reference).intersection(selected)), len(reference)),
        "selected_recall_given_collected": rate(len(set(covered).intersection(selected)), len(covered)),
        "selected_precision": rate(len(set(reference).intersection(selected)), len(selected)),
    }


def replay(database, digest, daily, config, *, user_id=DEFAULT_USER, holdout_ids=(), threshold=0.5):
    candidates = daily["papers"]
    candidate_ids = {paper["paper_id"] for paper in candidates}
    holdout = candidate_ids.union(ids(digest["papers"]), holdout_ids)
    baseline = rank(candidates, config, seed=daily["publication_date"])
    rows = baseline["papers"]
    order = [row["paper_id"] for row in rows]
    keyword = agreement(digest, candidate_ids, order, {row["paper_id"] for row in rows if row["selection"]})
    diagnostics = {
        row["arxiv_id"]: {"paper_id": row["arxiv_id"], "inbox_rank": row["rank"],
                          "inbox_probability": row.get("ranking_score"), "in_release_window": row["arxiv_id"] in candidate_ids}
        for row in reversed(digest["papers"][:digest["recommended_count"]])
        if row["source"] == "arxiv" and row["arxiv_id"]
    }
    for position, row in enumerate(rows, 1):
        if record := diagnostics.get(row["paper_id"]):
            record["keyword_rank"] = position
            record["keyword_selection"] = row["selection"]
    models = {}
    for name, use_pca in (("gte_1024", False), ("gte_pca_256", True)):
        fit = train_preferences(database, user_id, holdout_ids=holdout, use_pca=use_pca, persist=False)
        model = fit.pop("model", None)
        if model is None:
            raise ValueError(f"Unable to replay {name}: {fit['status']}")
        probabilities = score_papers(database, candidates, user_id, model=model)
        if probabilities.keys() != candidate_ids:
            raise ValueError(f"Missing exact GTE vectors for {len(candidate_ids - probabilities.keys())} candidates")
        order = sorted(probabilities, key=lambda paper_id: (-probabilities[paper_id], paper_id))
        selected = {paper_id for paper_id, score in probabilities.items() if score >= threshold}
        for position, paper_id in enumerate(order, 1):
            if record := diagnostics.get(paper_id):
                record[name] = {"rank": position, "probability": probabilities[paper_id],
                                "selected": paper_id in selected}
        models[name] = {"training": fit, "threshold": threshold,
                        **agreement(digest, candidate_ids, order, selected)}
    return {
        "schema_version": 1, "inbox_from": digest["from_date"], "inbox_to": digest["to_date"],
        "arxiv_releases": daily["publication_dates"], "candidates": len(candidate_ids),
        "digest_returned_sources": dict(Counter(row["source"] for row in digest["papers"])),
        "vote_timing": "Current explicit votes, timestamps not provided by interaction export",
        "keyword": keyword, **models,
        "papers": sorted(diagnostics.values(), key=lambda row: row["inbox_rank"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=PRIVATE / "preferences.sqlite3")
    parser.add_argument("--user", default=DEFAULT_USER)
    commands = parser.add_subparsers(dest="command", required=True)
    corpus = commands.add_parser("background", help="Collect independent arXiv background metadata")
    corpus.add_argument("--from", type=date.fromisoformat, dest="start", required=True)
    corpus.add_argument("--before", type=date.fromisoformat, required=True)
    corpus.add_argument("--target", type=int, default=5200)
    corpus.add_argument("--output", type=Path, required=True)
    migrate = commands.add_parser("migrate", help="Index feedback and public background papers, then train the local model")
    migrate.add_argument("--profile", type=Path, default=PRIVATE / "profile.json")
    migrate.add_argument("--background", type=Path, action="append", required=True)
    evaluate = commands.add_parser("replay", help="Compare the keyword baseline and both GTE models on a saved Digest")
    evaluate.add_argument("digest", type=Path)
    evaluate.add_argument("--release", type=Path, action="append", required=True)
    evaluate.add_argument("--holdout-release", type=Path, action="append", default=[])
    evaluate.add_argument("--config", type=Path, default=CONFIG)
    evaluate.add_argument("--output", type=Path, required=True)
    thresholds = evaluate.add_mutually_exclusive_group()
    thresholds.add_argument("--threshold", type=float, default=0.5)
    thresholds.add_argument("--threshold-from-profile", type=Path)
    for subcommand in (migrate, evaluate):
        subcommand.add_argument("--device", default="cpu")
        subcommand.add_argument("--batch-size", type=int, default=8)
        subcommand.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.command == "background":
            result = atom_background(args.start, args.before, args.target, args.output.parent / "atom")
            save_json(args.output, result)
            print(f"Saved a public corpus of {len(result['papers'])} first versions")
            return
        index_options = {"device": args.device, "batch_size": args.batch_size, "offline": args.offline}
        if args.command == "migrate":
            profile = read_json(args.profile)
            papers, votes, missing = profile_papers(profile)
            interacted = votes.keys() | set(profile.get("read_arxiv_ids", [])) | set(profile.get("collection_arxiv_ids", []))
            background = [paper for path in args.background for paper in read_json(path)["papers"]
                          if paper["paper_id"] not in interacted]
            for corpus in (papers, background):
                result = index_papers(args.database, sorted(corpus, key=lambda p: len(p["abstract"])), **index_options)
                print(f"Indexed {result['encoded']} new and reused {result['cached']} GTE vectors", flush=True)
            import_preferences(args.database, votes, (paper["paper_id"] for paper in background), args.user)
            result = train_preferences(args.database, args.user)
            if result["status"] != "trained":
                raise ValueError(f"Migration model could not be trained: {result['status']}")
            print(f"Trained {result['dimensions']}-dimensional preferences. "
                  f"Explicit ratings without text: {missing}.")
        else:
            threshold = (read_json(args.threshold_from_profile)["settings"]["threshold"]
                         if args.threshold_from_profile else args.threshold)
            if type(threshold) not in (int, float) or not 0 <= threshold <= 1:
                raise ValueError("Threshold must be between zero and one")
            daily = merge_releases([read_json(path) for path in args.release])
            index_papers(args.database, sorted(daily["papers"], key=lambda p: len(p["abstract"])), **index_options)
            holdout = {paper["paper_id"] for paper in chain.from_iterable(
                read_json(path)["papers"] for path in args.holdout_release)}
            result = replay(args.database, read_json(args.digest), daily, read_json(args.config), user_id=args.user,
                            holdout_ids=holdout, threshold=threshold)
            save_json(args.output, result)
            print(f"Saved metrics for {result['candidates']} candidates")
    except (KeyError, OSError, RuntimeError, ValueError, sqlite3.Error, ParseError) as error:
        parser.exit(2, f"Scholar Inbox recommendation error: {error}\n")


if __name__ == "__main__":
    main()
