"""Rank a day of arXiv candidates locally and emit inputs for serial analysis."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from xml.etree.ElementTree import ParseError

from scholarradar.metadata import ID, _orcid, fetch_openalex, load_papers

PROFILE = "llm-serving"
CONFIG = Path(__file__).with_name("priority.json")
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


# Match observable properties of the problem, not the author's vocabulary or affiliation.
TOPICS = {
    "异构协同": r"heterogeneous (?:\w+ ){0,2}(?:gpus?|devices?|accelerators?|clusters?|hardware)|collaborative inference|cooperative inference|hybrid (?:cpu gpu|gpu cpu)",
    "多卡并行": r"multi gpu|distributed (?:llm )?inference|(?:context|pipeline|tensor|(?<!language )model|automatic|expert|sequence) parallel(?:ism)?|parallelization strategies",
    "动态放置": r"disaggregated|prefill decode|pd disaggregation|elastic (?:inference|serving)|autoscaling|(?:model|replica|instance|expert) (?:placement|migration)|dynamic provisioning",
    "混部共享": r"gpu sharing|co location|co located|multi tenant|mixed workloads|gpu partitioning|time sharing",
    "MoE 调度": r"moe|mixture of experts|expert parallelism",
}
LANGUAGE = r"llms?|(?:large |small )?language models?|large reasoning models?|transformer models?"
SERVING = r"serving|inference|prefill|decode|decoding|inference time|batching"
SYSTEM = r"schedul\w*|throughput|goodput|tail latency|slos?|resource allocation|load balancing|offloading|batching|communication overhead|all to all"
# A transfer requires a specific decision AND a shared constraint/information pattern.
STRUCTURES = (
    (r"makespan minimization|(?:machine|job|task|online|deadline|parallel) scheduling|scheduling (?:jobs|tasks)",
     r"unrelated machines|heterogeneous machines|release times|unknown processing times|non clairvoyant|online arrivals|preemption|task graphs",
     "作业调度与异构机器或未知到达约束"),
    (r"online (?:allocation|matching|packing|optimization|resource allocation)",
     r"switching costs?|migration costs?|capacity constraints?|irrevocable|adversarial arrivals",
     "在线分配与容量、切换或不可撤销约束"),
)


def has(pattern, text):
    return bool(re.search(r"\b(?:" + pattern + r")\b", text))


def match(paper, *, conference=False):
    title = normalized(paper["title"])
    text = title + " " + normalized(paper["abstract"])
    topics = [name for name, pattern in TOPICS.items() if has(pattern, text)]
    focus = any(t != "MoE 调度" for t in topics)
    serving = has(LANGUAGE, text) and has(SERVING, text)
    allocation = has(r"schedul\w*|batching|load balancing|offloading|placement|resource (?:allocation|budget|fragmentation)|gpu sharing|slos?|goodput", text)
    resources = has(r"gpus?|clusters?|workers|servers?|throughput|memory bandwidth|goodput|resource contention", text)
    routing = has(r"routing", title) and has(r"workers|servers|replicas|experts|load balancer", text)
    service = has(r"(?:model|llm|inference|agent) serving|serving (?:large language models|llms)|inference systems?|prefill|slos?|tail latency", text)
    targeted = has(SERVING, title) or service
    if serving and (focus or routing or resources and targeted and
                    (allocation or has(r"serving", title))):
        kind = "direct"
        reason = "语言模型推理中的" + ("、".join(topics) if topics else "服务性能与调度")
    elif topics and resources and (has(SYSTEM, title) or focus and (allocation or targeted)):
        kind, reason = "problem", "多设备资源分配、并行或通信约束"
    else:
        reason = next((label for decision, constraint, label in STRUCTURES
                       if has(decision, text) and has(constraint, text)), None)
        if not reason:
            return {"score": 0, "matched_topics": [], "match": None}
        kind = "transfer"
    score = {"direct": .55, "problem": .48, "transfer": .46 if conference else .36}[kind]
    score += .15 * focus + .1 * has(SYSTEM, title) + .1 * has(SERVING, title)
    score += .08 * any(has(TOPICS[t], title) for t in topics)
    return {"match": kind, "matched_topics": topics or ["其他方向"],
            "reason": reason, "score": round(score, 2)}


def rank(papers, config, metadata=None, *, budget=None):
    limit = config["frontier_budget"] if budget is None else budget
    history = config["historical_budget"]
    if not 0 <= limit <= 30 or not 0 <= history <= 5:
        raise ValueError("前沿上限 30，顶会上限 5")
    originals = _latest(papers)
    rows = []
    for pid, paper in originals.items():
        info = (metadata or {}).get("papers", {}).get(pid, {})
        authors = _authors(paper, info)
        names = dict.fromkeys(name for a in authors for name in
                              ([i["name"] for i in a.get("institutions", [])] or a.get("affiliations", [])))
        rows.append({"paper_id": pid, "version": paper["version"], "title": paper["title"],
                     "primary_category": paper.get("primary_category", ""), "authors": authors,
                     "institutions": [{"name": n} for n in names], "work_id": info.get("work_id"),
                     "references": info.get("references", []), "selection": None, **match(paper)})
    rows.sort(key=lambda r: (-r["score"], r["paper_id"]))
    eligible = [r for r in rows if r["match"]]
    selected = []
    for row in eligible[:limit]:
        row["selection"] = "frontier"
        selected.append({k: originals[row["paper_id"]][k] for k in ("paper_id", "title", "abstract", "version")})
    return {"candidates": len(rows), "eligible": len(eligible), "selected": len(selected),
            "exploration": sum(r["match"] == "transfer" for r in eligible[:limit]),
            "reading_budget": {"frontier": limit, "historical": history, "total": limit + history},
            "papers": rows, "batches": [selected] if selected else []}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers", type=Path, help="Daily batch JSON, candidate JSON array or arXiv Atom XML")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--budget", type=int, help="Override the frontier allocation for this run")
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
        result = rank(papers, config, metadata, budget=args.budget)
        if metadata is not None:
            result["metadata"] = {key: value for key, value in metadata.items() if key != "papers"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError, ParseError, sqlite3.Error) as error:
        parser.exit(2, f"Prefilter input error: {error}\n")


if __name__ == "__main__":
    main()
