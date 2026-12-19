"""Maintain and rank a pool of historical papers and citation evidence."""

from contextlib import closing
import json
from collections import Counter, defaultdict
import re
import sqlite3
from urllib.parse import unquote, urlsplit

from scholarradar.metadata import ID, openalex_authorship
from scholarradar.prefilter import match, normalized
from scholarradar import publication


SELECT = ("id,doi,display_name,publication_year,publication_date,authorships,abstract_inverted_index,primary_topic,"
          "type,is_retracted,locations,cited_by_count,citation_normalized_percentile,fwci,referenced_works")
OPENALEX_ID = re.compile(r"W\d+", re.IGNORECASE)


def identity(value):
    value = value.strip()
    if value.startswith("openreview:"):
        return value
    if match := ID.fullmatch(value):
        return match["id"]
    match = OPENALEX_ID.fullmatch(value.removeprefix("https://openalex.org/"))
    if match:
        return match[0].upper()
    doi = value.casefold().removeprefix("https://doi.org/").removeprefix("doi:")
    if doi.startswith("10.") and "/" in doi:
        if doi.startswith("10.48550/arxiv.") and (match := ID.fullmatch(doi.split("arxiv.", 1)[1])):
            return match["id"]
        return "doi:" + doi
    return None


def title_key(title):
    key = normalized(title)
    return "title:" + key if len(key.split()) >= 5 else None


def _arxiv_identity(url):
    if not url:
        return None
    parts = urlsplit(url)
    if parts.hostname not in ("arxiv.org", "www.arxiv.org", "export.arxiv.org"):
        return None
    path = unquote(parts.path)
    if path.startswith(("/abs/", "/pdf/")):
        return identity(path[5:].removesuffix(".pdf"))
    return None


def _work(raw):
    work_id = (raw.get("id") or "").removeprefix("https://openalex.org/")
    if not OPENALEX_ID.fullmatch(work_id) or not raw.get("display_name"):
        return None
    doi = raw.get("doi")
    locations = raw.get("locations") or []
    aliases = {work_id, identity(doi or ""), title_key(raw["display_name"])}
    for location in locations:
        aliases.add(identity(location.get("doi") or ""))
        aliases.add(_arxiv_identity(location.get("landing_page_url")))
    arxiv_ids = sorted(alias for alias in aliases if alias and ID.fullmatch(alias))
    inverted = raw.get("abstract_inverted_index") or {}
    tokens = sorted((position, word) for word, positions in inverted.items() for position in positions)
    topic = raw.get("primary_topic") or {}
    return {
        "paper_id": arxiv_ids[0] if arxiv_ids else identity(doi or "") or work_id,
        "work_id": work_id, "doi": doi, "aliases": sorted(aliases - {None}),
        "url": f"https://openalex.org/{work_id}", "title": raw["display_name"],
        "abstract": " ".join(word for _, word in tokens), "year": raw.get("publication_year"),
        "published_at": raw.get("publication_date"), "topic": topic.get("display_name"),
        "authors": [openalex_authorship(item) for item in (raw.get("authorships") or [])],
        "field": (topic.get("field") or {}).get("display_name"), "type": raw.get("type"),
        "retracted": bool(raw.get("is_retracted")), "cited_by_count": raw.get("cited_by_count") or 0,
        "normalized_percentile": (raw.get("citation_normalized_percentile") or {}).get("value"),
        "fwci": raw.get("fwci"), "references": raw.get("referenced_works") or [],
    }


def signature(paper):
    return normalized(paper["title"]), tuple(normalized(a["name"]) for a in paper.get("authors", []))


def citation_context(database, references):
    """Reuse exact bibliographic matches from the local OpenAlex cache as leads only."""
    pool, cited = {}, Counter(identity(ref) for ref in references)
    if database.is_file():
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as cache:
            for data, in cache.execute("SELECT data FROM works"):
                row = json.loads(data)
                if row["retracted"] or not row.get("authors"):
                    continue
                key = signature(row)
                pool[key] = row if key not in pool else None
                if match(row)["match"]:
                    cited.update(identity(ref) for ref in row["references"])
    return pool, cited


def select_historical(database, config, *, budget, cutoff, excluded, references=(), refresh=True):
    errors, candidates = [], []
    if budget:
        with closing(sqlite3.connect(database)) as store:
            publication.initialize(store)
            if refresh:
                errors = publication.refresh(store, config["conferences"])
            events = defaultdict(list)
            store.row_factory = sqlite3.Row
            for event in store.execute("SELECT * FROM publication_events ORDER BY checked_at, status"):
                events[event["work_id"]].append(dict(event))
            pool, cited = citation_context(database.with_name("historical-llm-serving.sqlite3"), references)
            titles = {r["work_id"]: r["title"] for r in pool.values() if r}
            for key, submission, data in store.execute(
                    "SELECT work_id, submission_id, data FROM versions ORDER BY version DESC"):
                if key in excluded:
                    continue
                work = json.loads(data)
                title = title_key(work["title"])
                if (title and title in excluded or not work["abstract"] or
                        cutoff and (not work["published_at"] or work["published_at"] >= cutoff)):
                    continue
                accepted = [e for e in events[key] if e["track"] == "Main" and
                            e["status"] in ("accepted", "published") and not any(
                                d["submission_id"] == e["submission_id"] and d["checked_at"] >= e["checked_at"]
                                and d["status"] in ("rejected", "withdrawn") for d in events[key])]
                if not accepted:
                    continue
                ranking = match(work, conference=True)
                if not ranking["match"]:
                    continue
                event = max(accepted, key=lambda e: (e["status"] == "published", e["year"], e["checked_at"]))
                if (submission != event["submission_id"] or
                        (event["status"] == "published" and work["url"] != event["evidence_url"])):
                    continue
                local = pool.get(signature(work))
                if local:
                    work["work_id"] = local["work_id"]
                    work["references"] = local["references"]
                    known = {identity(ref) for ref in local["references"]} & titles.keys()
                    work["predecessors"] = [{"title": titles[ref], "url": f"https://openalex.org/{ref}"}
                                            for ref in sorted(known, key=lambda x: (-cited[x], x))[:5]]
                candidates.append({**work, **ranking, "selection": "conference", "publication": event,
                                   "events": events[key], "aliases": [key, title] if title else [key],
                                   "citations_in_pool": cited[work.get("work_id")]})
    candidates.sort(key=lambda r: (-r["score"], -r["citations_in_pool"], -r["year"], r["paper_id"]))
    papers = []
    for row in candidates:
        if len(papers) == budget:
            break
        if not excluded.intersection(row["aliases"]):
            papers.append(row)
            excluded.update(row["aliases"])
    return {"papers": papers, "pool_size": len(candidates), "errors": errors,
            "counts": dict(Counter(r["publication"]["venue"] for r in papers))}
