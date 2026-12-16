"""Rank a day of arXiv candidates locally and emit inputs for serial analysis."""

import argparse
from collections import Counter, deque
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
from xml.etree.ElementTree import ParseError

from scholarradar.embeddings import DATABASE as PREFERENCES_DATABASE
from scholarradar.metadata import ID, _orcid, fetch_openalex, independent_affiliation, load_papers
from scholarradar.preferences import DEFAULT_USER, prefilter_relevance, score_papers


PROFILE = os.environ.get("SCHOLARRADAR_PROFILE", "llm-serving")
CONFIG = Path(__file__).with_name({"llm-serving": "priority.json", "aad": "aad.json"}[PROFILE])
PROFILE_USERS = {"llm-serving": "llm-serving", "aad": DEFAULT_USER}
PROFILE_USER = PROFILE_USERS[PROFILE]
BATCH_SIZE = 50
T05_WEIGHTS = {"relevance": 0.85, "history": 0.10, "institution": 0.05}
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
    orcids = Counter(_orcid(author.get("orcid")) for author in enriched)
    by_orcid = {identifier: author for author in enriched if (identifier := _orcid(author.get("orcid")))
                and orcids[identifier] == 1}
    output = []
    for author in original:
        key = _author_key(author)
        identifier = _orcid(author.get("orcid"))
        match = by_orcid.get(identifier) or (unique.get(key, {}) if key and names[key] == 1 else {})
        if identifier and match.get("orcid") and identifier != _orcid(match["orcid"]):
            match = {}
        entry = {**match, **author}
        # Explicit arXiv affiliations belong to the input version.
        if author.get("affiliations") and not author.get("institutions"):
            entry.pop("institutions", None)
        elif not author.get("affiliations") and match.get("affiliations"):
            entry["affiliations"] = match["affiliations"]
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

    def resolve(self, authors, verified, inferred=()):
        institutions = {}

        def add(known, confidence):
            if not known.get("name") or independent_affiliation(known["name"]):
                return
            ror = (known.get("ror") or "").rstrip("/").casefold()
            rule = self.rors.get(ror) or self.aliases.get(normalized(known["name"]))
            name = rule["name"] if rule else known["name"]
            ror = ror or (rule or {}).get("ror")
            key = next((key for key, entry in institutions.items() if ror and entry["ror"] == ror),
                       normalized(name).removeprefix("the "))
            previous = institutions.get(key)
            if (previous is None or INSTITUTION_WEIGHT[confidence] > INSTITUTION_WEIGHT[previous["confidence"]]
                    or (confidence == previous["confidence"] and rule and not previous["priority_listed"])):
                institutions[key] = {**known, "name": name, "ror": ror or (previous or {}).get("ror"),
                                     "priority_listed": bool(rule), "confidence": confidence}
            elif ror and confidence == previous["confidence"] and not previous.get("ror"):
                previous["ror"] = ror

        for author in authors:
            for item in author.get("institutions", []):
                add(item, "verified")
            if author.get("institutions"):
                continue
            for raw in author.get("affiliations", []):
                if not raw.strip():
                    continue
                parts = re.split(r"[,;]", raw)
                adjacent = [f"{left} {right}" for left, right in zip(parts, parts[1:])]
                rules = [self.aliases[normalized(label)] for label in [raw, *parts, *adjacent]
                         if normalized(label) in self.aliases]
                for item in rules or [{"name": raw.strip()}]:
                    add({"name": item["name"]}, "verified")
        for item in verified:
            add(item, "verified")
        for item in inferred:
            if item.get("confidence") in ("contemporaneous", "recent"):
                add(item, item["confidence"])
        return sorted(institutions.values(), key=lambda record: record["name"])

    def score(self, institutions, primary_category):
        scores = []
        for institution in institutions:
            if institution["priority_listed"]:
                rule = self.aliases[normalized(institution["name"])]
                scores.append(INSTITUTION_WEIGHT[institution["confidence"]]
                              * rule.get("fields", {}).get(primary_category, rule["priority"]))
        return max(scores, default=0.0)


INSTITUTION_WEIGHT = {"verified": 1.0, "contemporaneous": 0.8, "recent": 0.5}


def _topic_patterns(topics):
    patterns = {}
    for topic, aliases in topics.items():
        phrases = [phrase for alias in aliases if (phrase := normalized(alias))]
        if phrases:
            alternatives = "|".join(map(re.escape, phrases))
            patterns[topic] = re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)")
    return patterns


def _priority_weights(config, key, *, topics=None):
    entries = config.get(key, {})
    if not isinstance(entries, dict):
        raise ValueError(f"{key} must map names to numeric weights")
    weights = {}
    for name, value in entries.items():
        if not isinstance(name, str):
            raise ValueError(f"{key} rule names must be strings")
        canonical = name if topics is not None else name.strip().casefold()
        if (not canonical or canonical in weights or (topics is not None and canonical not in topics)
                or type(value) not in (int, float) or not -1 <= value <= 1):
            raise ValueError(f"Invalid {key} rule for {name}")
        weights[canonical] = value
    return weights


def _rank_paper(paper, metadata, priorities, patterns, mechanisms, categories, weights, preference,
                author_weights, topic_weights, tiers):
    title = normalized(paper["title"])
    text = normalized(paper["abstract"])
    matches = [topic for topic, pattern in patterns.items() if pattern.search(title) or pattern.search(text)]
    primary = paper.get("primary_category") or next(iter(paper.get("categories", [])), "")
    title_match = any(patterns[topic].search(title) for topic in matches)
    relevance = min(1.0, round(0.32 * len(matches) + 0.10 * title_match
                              + 0.10 * (primary in categories), 4))
    if tiers and not matches:
        relevance = 0.0
    elif tiers:
        # Tier dominates term frequency. Generic systems terms need an inference context.
        relevance = max(tiers[name] for name in matches)
        relevance += (.16 if title_match else -.08) + .04 * min(3, len(matches) - 1)
        if re.search(r"\b(llms?|language models?|transformers?|inference|decoding|kv cache|serving)\b", title + " " + text):
            relevance += .08
            if re.search(r"\b(llms?|language models?|inference|decoding|kv cache|serving)\b", title):
                relevance += .06
        elif not title_match or primary not in categories:
            relevance *= .45
        relevance = min(1., round(relevance, 4))
    effective_relevance = relevance if preference is None else round(
        .7 * relevance + .3 * prefilter_relevance(preference), 4)
    authors = _authors(paper, metadata)
    institutions = priorities.resolve(authors, paper.get("verified_institutions", []),
                                      paper.get("inferred_institutions", []))
    histories = [author["prior_works"] for author in authors
                 if type(author.get("prior_works")) is int and author["prior_works"] >= 0]
    history = (sum(min(1.0, math.log1p(count) / math.log1p(50)) for count in histories) / len(histories)
               if histories else 0.0)
    institution = priorities.score(institutions, primary)
    row = {
        "paper_id": paper["paper_id"], "version": str(paper["version"]), "title": paper["title"],
        "primary_category": primary, "matched_topics": matches,
        "authors": authors, "institutions": institutions, "work_id": metadata.get("work_id"),
        "authors_truncated": bool(metadata.get("authors_truncated")) and not paper.get("authors"),
        "relevance": relevance, "history_bonus": round(weights["history"] * history, 4),
        "institution_bonus": round(weights["institution"] * institution, 4),
        "score": round(weights["relevance"] * effective_relevance + weights["history"] * history
                       + weights["institution"] * institution, 4),
        "selection": None,
    }
    if preference is not None:
        row["preference_probability"] = preference
        row["preference_relevance"] = effective_relevance
    if topic_weights:
        adjustment = math.fsum(topic_weights.get(name, 0) for name in matches)
        adjusted = min(1.0, max(0.0, effective_relevance + adjustment))
        row["topic_bonus"] = round(weights["relevance"] * (adjusted - effective_relevance), 4)
        row["selection_relevance"] = adjusted
    if author_weights:
        matches = {}
        for author in authors:
            name = author["name"].strip().casefold()
            author_id = (author.get("openalex_id") or "").casefold()
            key = author_id if author_id in author_weights else name
            if key in author_weights:
                matches[key] = author_weights[key]
        row["author_bonus"] = round(min(1.0, max(-1.0, math.fsum(matches.values()))), 4)
        row["matched_author_priorities"] = list(matches)
    if topic_weights or author_weights:
        row["score"] = round(row["score"] + row.get("topic_bonus", 0) + row.get("author_bonus", 0), 4)
    if mechanisms is not None:
        row["matched_mechanisms"] = [name for name, pattern in mechanisms.items()
                                     if pattern.search(title) or pattern.search(text)]
    return row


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


def _sample_exploration(rows, main, slots, seed, *, mechanism_based=False):
    if not slots:
        return []

    def known(row):
        return any(item["priority_listed"] and item["confidence"] == "verified" for item in row["institutions"])

    def shuffle_key(value):
        return hashlib.sha256(f"{seed}:{value}".encode()).digest()

    main_categories = {row["primary_category"] for row in main}
    by_category = {}
    for row in rows:
        by_category.setdefault(row["primary_category"], []).append(row)
    for candidates in by_category.values():
        if mechanism_based:
            candidates.sort(key=lambda row: (-len(row["matched_mechanisms"]),
                                             shuffle_key(row["paper_id"])))
        else:
            candidates.sort(key=lambda row: (known(row), -row["relevance"], shuffle_key(row["paper_id"])))
    theory = {"math.OC", "math.PR", "cs.DS", "cs.PF", "cs.SY", "eess.SY", "cs.DC"}
    order = sorted(by_category, key=lambda cat: (mechanism_based and cat not in theory,
                                                 cat in main_categories,
                                                 not mechanism_based and known(by_category[cat][0]),
                                                 shuffle_key(cat)))
    queues = deque(deque(by_category[cat]) for cat in order)
    selected = []
    while queues and len(selected) < slots:
        queue = queues.popleft()
        selected.append(queue.popleft())
        if queue:
            queues.append(queue)
    return selected


def _select(rows, eligible, limit, fraction, seed, *, mechanism_based, audit):
    if not mechanism_based:
        slots = math.ceil(fraction * limit)
        main = eligible[:limit - slots]
        main_ids = {row["paper_id"] for row in main}
        explore = _sample_exploration([row for row in rows if row["paper_id"] not in main_ids],
                                      main, slots, seed)
        return main, explore, slots

    eligible_ids = {row["paper_id"] for row in eligible}
    pool = [row for row in rows if row["paper_id"] not in eligible_ids and row["matched_mechanisms"]]
    if eligible:
        slots = min(math.floor(fraction * limit),
                    math.floor(len(eligible) * fraction / (1 - fraction)))
    else:
        # Keep one qualified lead on a day with no regular candidates.
        slots = min(math.ceil(fraction * limit), 1)
    slots = min(slots, len(pool))
    main = eligible[:limit - slots]
    audit_pool = [row for row in rows if not row["matched_topics"] and not row["matched_mechanisms"]
                  and row["paper_id"] not in eligible_ids]
    if audit and slots > 1 and audit_pool:
        explore = _sample_exploration(pool, main, slots - 1, seed, mechanism_based=True)
        # Reuse one mechanism seat to measure misses beyond both vocabularies.
        audit_row, = _sample_exploration(audit_pool, [*main, *explore], 1, f"{seed}:audit",
                                         mechanism_based=True)
        audit_row["exploration_audit"] = True
        explore.append(audit_row)
    else:
        explore = _sample_exploration(pool, main, slots, seed, mechanism_based=True)
    return main, explore, slots


def rank(papers, config, metadata=None, *, budget=None, seed="scholarradar",
         preference_database=None, user_id=None, preference_scores=None):
    if not isinstance(papers, list):
        raise ValueError("Expected a JSON array of papers or an arXiv Atom feed")
    daily_budget = config["daily_budget"]
    split_budget = "frontier_budget" in config or "historical_budget" in config
    if split_budget:
        frontier = config.get("frontier_budget")
        historical = config.get("historical_budget")
        if (any(type(value) is not int or value < 0 for value in (daily_budget, frontier, historical))
                or frontier + historical != daily_budget):
            raise ValueError("Frontier and historical budgets must be nonnegative integers that sum to the daily budget")
        budget = frontier if budget is None else budget
        if type(budget) is not int or not 0 <= budget <= daily_budget:
            raise ValueError(f"Frontier budget must be an integer between 0 and {daily_budget}")
    else:
        budget = daily_budget if budget is None else budget
        if type(budget) is not int or not 1 <= budget <= 200:
            raise ValueError("Daily budget must be an integer between 1 and 200")
    fraction = config["exploration_fraction"]
    floor = config["minimum_relevance"]
    weights = config.get("weights", T05_WEIGHTS)
    if not 0 <= fraction <= 0.5 or not 0 <= floor <= 1:
        raise ValueError("Invalid exploration fraction or relevance threshold")
    if (not isinstance(weights, dict) or weights.keys() != T05_WEIGHTS.keys()
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in weights.values())
            or not math.isclose(sum(weights.values()), 1)):
        raise ValueError("Weights must contain relevance, history and institution and sum to 1")

    papers = _latest(papers)
    user_id = user_id or PROFILE_USERS[config.get("profile", "aad")]
    preferences = (preference_scores if preference_scores is not None else
                   score_papers(preference_database, papers.values(), user_id) if preference_database else {})
    metadata = (metadata or {}).get("papers", {})
    priorities = Priorities(config)
    patterns = _topic_patterns(config["topics"])
    author_weights = _priority_weights(config, "author_weights")
    topic_weights = _priority_weights(config, "topic_weights", topics=patterns)
    mechanisms = (_topic_patterns(config["exploration_mechanisms"])
                  if "exploration_mechanisms" in config else None)
    categories = set(config["preferred_categories"])
    levels = {"P0": .58, "P1": .49, "P2": .41}
    tiers = {}
    if config.get("profile") == "llm-serving":
        for name in patterns:
            level = name.partition(" ")[0]
            if level not in levels:
                raise ValueError("LLM Serving topics require a P0, P1 or P2 prefix")
            tiers[name] = levels[level]
    rows = [_rank_paper(p, metadata.get(pid.casefold(), {}), priorities, patterns, mechanisms,
                       categories, weights, preferences.get(pid), author_weights, topic_weights, tiers)
            for pid, p in papers.items()]
    rows.sort(key=lambda row: (-row["score"], -row["relevance"], row["paper_id"]))
    limit = min(budget, len(rows))
    eligible = [row for row in rows if row.get("selection_relevance",
                                              row.get("preference_relevance", row["relevance"])) >= floor]
    main, explore, slots = _select(rows, eligible, limit, fraction, seed,
                                   mechanism_based=mechanisms is not None,
                                   audit=config.get("exploration_audit", False))
    for row in main:
        row["selection"] = "relevance"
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
        **({"reading_budget": {"total": daily_budget, "frontier": budget, "historical": daily_budget - budget}}
           if split_budget else {}),
        "exploration_slots": slots, "selected": total, "exploration": len(explore), "seed": seed,
        **({"weights": weights} if "weights" in config else {}),
        "papers": rows,
        "batches": [selected[start:start + BATCH_SIZE] for start in range(0, total, BATCH_SIZE)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers", type=Path, help="Daily batch JSON, candidate JSON array or arXiv Atom XML")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--budget", type=int, help="Override the frontier allocation for this run")
    parser.add_argument("--seed", default="scholarradar", help="Use a date or a batch identifier for replay")
    parser.add_argument("--database", type=Path, default=PREFERENCES_DATABASE, help="Read optional preferences from SQLite")
    parser.add_argument("--user")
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
        result = rank(papers, config, metadata, budget=args.budget, seed=args.seed,
                      preference_database=args.database, user_id=args.user)
        if metadata is not None:
            result["metadata"] = {key: value for key, value in metadata.items() if key != "papers"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError, ParseError, sqlite3.Error) as error:
        parser.exit(2, f"Prefilter input error: {error}\n")


if __name__ == "__main__":
    main()
