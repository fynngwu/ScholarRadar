"""Rank a day of arXiv candidates locally and emit inputs for the Luna batch CLI."""

import argparse
from collections import Counter, deque
import hashlib
import json
import math
from pathlib import Path
import re
import unicodedata
from xml.etree.ElementTree import ParseError

from scholarradar.metadata import ID, fetch_openalex, load_papers


CONFIG = Path(__file__).with_name("priority.json")
BATCH_SIZE = 50
WORDS = re.compile(r"[^\W_]+", re.UNICODE)


def tokens(text):
    return WORDS.findall(unicodedata.normalize("NFKC", text).casefold())


def normalized(text):
    return " ".join(tokens(text))


def _author_key(author):
    return tuple(sorted(tokens(author["name"])))


def _authors(paper, metadata):
    original = paper.get("authors") or []
    enriched = metadata.get("authors") or []
    if not original:
        return enriched

    names = Counter(map(_author_key, original))
    enriched_names = Counter(map(_author_key, enriched))
    unique = {_author_key(author): author for author in enriched
              if enriched_names[_author_key(author)] == 1}
    output = []
    for author in original:
        key = _author_key(author)
        match = unique.get(key, {}) if key and names[key] == 1 else {}
        entry = {**match, "name": author["name"]}
        # Explicit arXiv affiliations belong to the input version.
        if affiliations := author.get("affiliations"):
            entry["affiliations"] = affiliations
            entry.pop("institutions", None)
        output.append(entry)
    return output


class Priorities:
    def __init__(self, config):
        self.aliases = {}
        self.rors = {}
        for rule in config["institutions"]:
            for name in [rule["name"], *rule.get("aliases", [])]:
                alias = normalized(name)
                if not alias or (alias in self.aliases and self.aliases[alias] is not rule):
                    raise ValueError(f"Empty or ambiguous institution alias: {name}")
                self.aliases[alias] = rule
            if ror := rule.get("ror"):
                key = str(ror).rstrip("/").casefold()
                if key in self.rors:
                    raise ValueError(f"Duplicate institution ROR: {ror}")
                self.rors[key] = rule
            for value in [rule["priority"], *rule.get("fields", {}).values()]:
                if type(value) not in (int, float) or not 0 <= value <= 1:
                    raise ValueError(f"Institution priorities must be between 0 and 1: {rule['name']}")

    def resolve(self, authors):
        institutions = {}
        for author in authors:
            for known in author.get("institutions", []):
                ror = (known.get("ror") or "").rstrip("/").casefold()
                rule = self.rors.get(ror) or self.aliases.get(normalized(known["name"]))
                name = rule["name"] if rule else known["name"]
                key = normalized(name)
                previous = institutions.get(key, {})
                canonical_ror = known.get("ror") or previous.get("ror") or (rule or {}).get("ror")
                institutions[key] = {"name": name, "ror": canonical_ror,
                                     "priority_listed": bool(rule)}
            for raw in author.get("affiliations", []):
                parts = re.split(r"[,;]", raw)
                adjacent = [f"{left} {right}" for left, right in zip(parts, parts[1:])]
                for label in [raw, *parts, *adjacent]:
                    if rule := self.aliases.get(normalized(label)):
                        institutions.setdefault(normalized(rule["name"]), {
                            "name": rule["name"], "ror": rule.get("ror"), "priority_listed": True,
                        })
        return sorted(institutions.values(), key=lambda record: record["name"])

    def score(self, institutions, primary_category):
        rules = (self.aliases[normalized(institution["name"])] for institution in institutions
                 if institution["priority_listed"])
        return max((rule.get("fields", {}).get(primary_category, rule["priority"])
                    for rule in rules), default=0.0)


def _topic_patterns(config):
    patterns = {}
    for topic, aliases in config["topics"].items():
        phrases = [phrase for alias in aliases if (phrase := normalized(alias))]
        if phrases:
            alternatives = "|".join(map(re.escape, phrases))
            patterns[topic] = re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)")
    return patterns


def _rank_paper(paper, metadata, priorities, patterns, categories):
    title = normalized(paper["title"])
    text = normalized(paper["abstract"])
    matches = [topic for topic, pattern in patterns.items() if pattern.search(title) or pattern.search(text)]
    primary = paper.get("primary_category") or next(iter(paper.get("categories", [])), "")
    title_match = any(patterns[topic].search(title) for topic in matches)
    relevance = min(1.0, round(0.32 * len(matches) + 0.10 * title_match
                              + 0.10 * (primary in categories), 4))
    authors = _authors(paper, metadata)
    institutions = priorities.resolve(authors)
    histories = [author["prior_works"] for author in authors
                 if type(author.get("prior_works")) is int and author["prior_works"] >= 0]
    history = (sum(min(1.0, math.log1p(count) / math.log1p(50)) for count in histories) / len(histories)
               if histories else 0.0)
    institution = priorities.score(institutions, primary)
    return {
        "paper_id": paper["paper_id"], "version": str(paper["version"]), "title": paper["title"],
        "primary_category": primary, "matched_topics": matches,
        "authors": authors, "institutions": institutions, "work_id": metadata.get("work_id"),
        "authors_truncated": bool(metadata.get("authors_truncated")) and not paper.get("authors"),
        "relevance": relevance, "history_bonus": round(0.10 * history, 4),
        "institution_bonus": round(0.05 * institution, 4),
        "score": round(0.85 * relevance + 0.10 * history + 0.05 * institution, 4),
        "selection": None,
    }


def _latest(papers):
    latest = {}
    for paper in papers:
        paper_id = paper["paper_id"]
        match = ID.fullmatch(paper_id)
        if not match or match["version"]:
            raise ValueError(f"Expected an unversioned arXiv paper ID: {paper_id}")
        version = str(paper["version"])
        if not re.fullmatch(r"[0-9]+", version) or int(version) < 1:
            raise ValueError(f"Invalid arXiv version for {paper_id}")
        if not paper["title"].strip() or not paper["abstract"].strip():
            raise ValueError(f"Missing or invalid version, title or abstract: {paper_id}")
        if paper_id not in latest or int(version) > int(latest[paper_id]["version"]):
            latest[paper_id] = {**paper, "version": str(int(version))}
    return latest


def _sample_exploration(rows, main, slots, seed):
    if not slots:
        return []

    def known(row):
        return any(institution["priority_listed"] for institution in row["institutions"])

    def shuffle_key(value):
        return hashlib.sha256(f"{seed}:{value}".encode()).digest()

    main_categories = {row["primary_category"] for row in main}
    by_category = {}
    for row in rows:
        by_category.setdefault(row["primary_category"], []).append(row)
    for candidates in by_category.values():
        candidates.sort(key=lambda row: (known(row), -row["relevance"], shuffle_key(row["paper_id"])))
    order = sorted(by_category, key=lambda cat: (cat in main_categories,
                                                 known(by_category[cat][0]), shuffle_key(cat)))
    queues = deque(deque(by_category[cat]) for cat in order)
    selected = []
    while queues and len(selected) < slots:
        queue = queues.popleft()
        selected.append(queue.popleft())
        if queue:
            queues.append(queue)
    return selected


def rank(papers, config, metadata=None, *, budget=None, seed="scholarradar"):
    if not isinstance(papers, list):
        raise ValueError("Expected a JSON array of papers or an arXiv Atom feed")
    budget = config["daily_budget"] if budget is None else budget
    fraction = config["exploration_fraction"]
    floor = config["minimum_relevance"]
    if type(budget) is not int or not 1 <= budget <= 100:
        raise ValueError("Daily budget must be an integer between 1 and 100")
    if not 0 <= fraction <= 0.5 or not 0 <= floor <= 1:
        raise ValueError("Invalid exploration fraction or relevance threshold")

    papers = _latest(papers)
    metadata = (metadata or {}).get("papers", {})
    priorities = Priorities(config)
    patterns = _topic_patterns(config)
    categories = set(config["preferred_categories"])
    rows = [_rank_paper(p, metadata.get(pid.casefold(), {}), priorities, patterns, categories)
            for pid, p in papers.items()]
    rows.sort(key=lambda row: (-row["score"], -row["relevance"], row["paper_id"]))
    limit = min(budget, len(rows))
    eligible = [row for row in rows if row["relevance"] >= floor]
    slots = math.ceil(fraction * limit)
    main = eligible[:limit - slots]
    for row in main:
        row["selection"] = "relevance"
    explore = _sample_exploration([row for row in rows if row["selection"] is None], main, slots, seed)
    for row in explore:
        row["selection"] = "exploration"

    # Spread exploration across submission batches so the first batch includes it.
    total = len(main) + len(explore)
    main_iter, explore_iter = iter(main), iter(explore)
    selected = []
    for i in range(total):
        use_explore = (i + 1) * len(explore) // total > i * len(explore) // total
        row = next(explore_iter if use_explore else main_iter)
        paper = papers[row["paper_id"]]
        selected.append({**{key: paper[key] for key in ("paper_id", "title", "abstract")},
                         "version": str(paper["version"])})

    return {
        "candidates": len(rows), "eligible": len(eligible), "daily_budget": budget,
        "exploration_slots": slots, "selected": total, "exploration": len(explore), "seed": seed,
        "papers": rows,
        "batches": [selected[start:start + BATCH_SIZE] for start in range(0, total, BATCH_SIZE)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers", type=Path, help="Candidate JSON array or saved arXiv Atom XML")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--seed", default="scholarradar", help="Use a date or a batch identifier for replay")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--metadata", type=Path, help="Read a saved OpenAlex metadata snapshot")
    source.add_argument("--fetch-openalex", type=Path, help="Fetch public OpenAlex metadata into a new snapshot")
    args = parser.parse_args()

    try:
        papers = load_papers(args.papers)
        config = json.loads(args.config.read_text(encoding="utf-8"))
        metadata = None
        if args.metadata:
            metadata = json.loads(args.metadata.read_text(encoding="utf-8"))
        elif args.fetch_openalex:
            if args.fetch_openalex.exists():
                raise ValueError("Use --metadata to reuse an existing snapshot")
            if not isinstance(papers, list):
                raise ValueError("Expected a JSON array of papers or an arXiv Atom feed")
            candidates = _latest(papers)
            metadata = fetch_openalex(list(candidates.values()))
            with args.fetch_openalex.open("x", encoding="utf-8") as snapshot:
                json.dump(metadata, snapshot, ensure_ascii=False, indent=2)
                snapshot.write("\n")
        result = rank(papers, config, metadata, budget=args.budget, seed=args.seed)
        if metadata is not None:
            result["metadata"] = {key: value for key, value in metadata.items() if key != "papers"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError, ParseError) as error:
        parser.exit(2, f"Prefilter input error: {error}\n")


if __name__ == "__main__":
    main()
