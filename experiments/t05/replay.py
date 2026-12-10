"""Replay the saved T05 ranking inputs against the restored T04 paper corpus."""

import argparse
import json
from pathlib import Path

from scholarradar.prefilter import CONFIG, rank


HERE = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def score(corpus, config, metadata, budget, *, details=False):
    output = rank(corpus, config, metadata, budget=budget, seed="2026-12-09")
    papers = output["papers"]
    selected = {
        row["paper_id"]: row["selection"] for row in papers if row["selection"]
    }
    authors = [author for row in papers for author in row["authors"]]
    coverage = {
        "papers_with_authors": sum(bool(row["authors"]) for row in papers),
        "paper_author_rows": len(authors),
        "author_rows_with_affiliation": sum(
            bool(author.get("institutions") or author.get("affiliations")) for author in authors
        ),
        "author_rows_with_openalex_id": sum(bool(author.get("openalex_id")) for author in authors),
        "author_rows_with_history": sum(author.get("prior_works") is not None for author in authors),
        "papers_with_affiliation": sum(
            any(author.get("affiliations") or author.get("institutions") for author in row["authors"])
            for row in papers
        ),
        "papers_with_named_institution": sum(bool(row["institutions"]) for row in papers),
        "papers_with_ror": sum(any(i["ror"] for i in row["institutions"]) for row in papers),
        "papers_with_priority_institution": sum(
            any(i["priority_listed"] for i in row["institutions"]) for row in papers
        ),
        "papers_with_history": sum(
            any(author.get("prior_works") is not None for author in row["authors"]) for row in papers
        ),
    }
    return {
        **{k: v for k, v in output.items() if k not in ("batches", "papers")},
        "coverage": coverage,
        "batches": [{p["paper_id"]: selected[p["paper_id"]] for p in batch}
                    for batch in output["batches"]],
        "ranked": ([{k: v for k, v in row.items() if k not in ("authors", "title")} for row in papers]
                   if details else [row["paper_id"] for row in papers]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path, help="Restored T04 corpus")
    args = parser.parse_args()
    metadata = read(HERE / "metadata.json")
    config = read(CONFIG)
    for key in ("weights", "exploration_mechanisms", "frontier_budget", "historical_budget"):
        config.pop(key, None)
    corpus = []
    for paper in read(args.corpus):
        source = metadata["arxiv_authors"][paper["paper_id"]]
        if paper["version"] != source["version"]:
            parser.error(f"Unexpected source version for {paper['paper_id']}")
        primary = paper["subject"].rsplit("(", 1)[-1].removesuffix(")")
        corpus.append({**paper, "authors": source["authors"], "primary_category": primary})
    manifest = read(HERE.parent / "t04" / "manifest.json")
    if [p["paper_id"] for p in corpus] != [p["paper_id"] for p in manifest]:
        parser.error("Expected the 100 frozen T04 papers in manifest order")
    result = {
        "development_60": score(corpus[:60], config, metadata, 50),
        "holdout_40": score(corpus[60:], config, metadata, 50),
        "all_100_budget_50": score(corpus, config, metadata, 50, details=True),
        "all_100_budget_100": score(corpus, config, metadata, 100),
        "all_100_without_openalex": score(corpus, config, None, 50),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
