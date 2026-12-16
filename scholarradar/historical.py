"""Maintain and rank a pool of historical papers and citation evidence."""

from contextlib import closing
import json
import math
import os
import re
import sqlite3
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit

from scholarradar.metadata import ID, _groups, openalex_authorship, openalex_request
from scholarradar.prefilter import _topic_patterns, normalized


QUOTAS = {"classic": 6, "impact": 6, "citation": 4, "transfer": 4}
CLASSICS = {
    "10.1287/opre.21.2.498": "Lin–Kernighan variable-depth local search",
    "10.1109/3477.484436": "Ant System",
    "10.1126/science.220.4598.671": "Simulated annealing in optimization",
    "10.1287/mnsc.6.1.80": "Dantzig–Ramser vehicle routing formulation",
    "10.1287/opre.12.4.568": "Clarke–Wright savings heuristic",
    "10.1287/ijoc.1.3.190": "Tabu search",
    "10.1007/bf01096763": "Greedy randomized adaptive search procedures",
    "10.1007/3-540-49481-2_30": "Large neighborhood search for routing",
}
IMPACT_SEARCHES = ('"traveling salesman problem"', '"vehicle routing"', '"combinatorial optimization"',
                   '"algorithm configuration"', '"constraint programming"')
TRANSFER_SEARCHES = {
    'astronomy "adaptive mesh refinement"': {"terms": ["adaptive mesh refinement"],
                                               "fields": ["Physics and Astronomy"]},
    'tomography "ordered subsets"': {"terms": ["ordered subsets", "incremental gradient"],
                                     "fields": ["Medicine", "Health Professions"]},
    'statistics "screening rules"': {"terms": ["screening rule", "screening rules", "safe screening"],
                                     "fields": ["Mathematics", "Decision Sciences"]},
    'signal processing "successive interference cancellation"': {"terms": ["successive interference cancellation"],
                                                                "fields": ["Computer Science", "Engineering"]},
}
SELECT = ("id,doi,display_name,publication_year,publication_date,authorships,abstract_inverted_index,primary_topic,"
          "type,is_retracted,locations,cited_by_count,citation_normalized_percentile,fwci,referenced_works")
OPENALEX_ID = re.compile(r"W\d+", re.IGNORECASE)
ORIGINALITY = re.compile(r"\b(?:we (?:propose|introduce|develop|derive|present)|novel (?:method|algorithm))\b")


def identity(value):
    value = value.strip()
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


def _load(store):
    return {work_id: json.loads(data) for work_id, data in store.execute("SELECT id, data FROM works")}


def cached_works(database):
    if not database.is_file():
        return ()
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as store:
        return _load(store).values()


def _query(store, pool, source, *, paginate=False, **params):
    paging = "cursor" if os.environ.get("OPENALEX_API_KEY") else "page"
    key = json.dumps({"params": params, "paging": paging}, sort_keys=True)
    if paginate:
        stored = store.execute("SELECT cursor FROM queries WHERE query = ?", (key,)).fetchone()
        position = stored[0] if stored else None
        params[paging] = (position or "*") if paging == "cursor" else int(position or 1)
    try:
        response = openalex_request("works", {**params, "select": SELECT})
    except HTTPError as error:
        if paginate and position and error.code == 400:
            with store:
                store.execute("DELETE FROM queries WHERE query = ?", (key,))
        raise
    found = {}
    with store:
        for raw in response["results"]:
            if not (work := _work(raw)):
                continue
            work_id = work["work_id"]
            previous = found.get(work_id, pool.get(work_id, {}))
            origins = previous.get("origins", [])
            work["origins"] = origins if source in origins else [*origins, source]
            work["aliases"] = sorted(set(work["aliases"]) | set(previous.get("aliases", [])))
            store.execute("INSERT OR REPLACE INTO works VALUES (?, ?)", (work_id, json.dumps(work)))
            found[work_id] = work
        if paginate:
            meta = response.get("meta", {})
            next_position = meta.get("next_cursor")
            if paging == "page":
                end = params["page"] * params["per_page"]
                next_position = params["page"] + 1 if end < min(meta.get("count") or 0, 10_000) else None
            store.execute("INSERT OR REPLACE INTO queries VALUES (?, ?)", (key, next_position if found else None))
    pool.update(found)
    return list(found)


def _refresh(store, pool, options, featured_ids, completed, errors):
    classics = options.get("classic_dois", CLASSICS)
    searches = options.get("impact_searches", IMPACT_SEARCHES)
    transfers = options.get("transfer_searches", TRANSFER_SEARCHES)
    eligible = "has_abstract:true,is_retracted:false"
    stopped = False

    def fetch(source, **params):
        nonlocal stopped
        if stopped:
            return None
        try:
            return _query(store, pool, source, **params)
        except HTTPError as error:
            errors.append({**source, "http_status": error.code})
            stopped = error.code in (401, 403, 429)
        except (OSError, ValueError, KeyError):
            errors.append({**source, "error": "OpenAlex response unavailable"})
        return None

    for group in _groups(classics):
        fetch({"lane": "classic", "source": "curated DOI"}, filter="doi:" + "|".join(group), per_page=len(group))
    featured_works = []
    for group in _groups([f"10.48550/arxiv.{paper_id}" for paper_id in featured_ids]):
        featured_works.extend(fetch({"lane": "anchor", "source": "prior featured arXiv papers"},
                                    filter="doi:" + "|".join(group), per_page=len(group)) or [])
    for search in searches:
        fetch({"lane": "impact", "query": search}, paginate=True, search=search,
              filter=eligible + ",citation_normalized_percentile.is_in_top_10_percent:true", per_page=16)
    for search in transfers:
        fetch({"lane": "transfer", "query": search}, paginate=True, search=search, filter=eligible, per_page=12)

    # Prior featured and completed papers seed the graph. Classics bootstrap it
    # before there is a reading history. Expand well-cited neighbors thereafter.
    positions = {identity(doi): index for index, doi in enumerate(classics)}
    priority = sorted(pool.values(), key=lambda work: (
        work["work_id"] not in featured_works, not bool(completed.intersection(work["aliases"])),
        positions.get(identity(work["doi"] or ""), len(positions)),
        -(work["normalized_percentile"] or 0), -work["cited_by_count"], work["work_id"],
    ))
    expanded = {work_id for work_id, in store.execute("SELECT id FROM expanded")}
    candidates = [work for work in priority if work["abstract"] and not work["retracted"]
                  and (work["cited_by_count"] > 0 or work["references"])]
    anchors = [work for work in candidates if work["work_id"] not in expanded] or candidates
    for anchor in anchors[:3]:
        work_id = anchor["work_id"]
        failures_before = len(errors)
        if work_id not in expanded and anchor["references"]:
            refs = [item.rsplit("/", 1)[-1] for item in anchor["references"][:80]]
            for group in _groups(refs):
                fetch({"lane": "citation", "anchor": work_id, "direction": "reference"},
                      filter="openalex:" + "|".join(group), per_page=len(group))
        fetch({"lane": "citation", "anchor": work_id, "direction": "citing"},
              filter=f"cites:{work_id},{eligible}", paginate=True, sort="cited_by_count:desc", per_page=16)
        if not stopped and len(errors) == failures_before:
            with store:
                store.execute("INSERT OR IGNORE INTO expanded VALUES (?)", (work_id,))


def _select(pool, config, options, quotas, *, budget, cutoff, excluded, existing, fill_quota):
    topics = _topic_patterns(config["topics"])
    mechanisms = _topic_patterns(config.get("exploration_mechanisms", {}))
    transfer_options = options.get("transfer_searches", TRANSFER_SEARCHES)
    transfers = _topic_patterns({query: rule["terms"] for query, rule in transfer_options.items()})
    transfer_fields = {query: {normalized(field) for field in rule["fields"]}
                       for query, rule in transfer_options.items()}
    classics = {identity(doi): reason for doi, reason in options.get("classic_dois", CLASSICS).items()}
    impact_queries = set(options.get("impact_searches", IMPACT_SEARCHES))
    lanes = {lane: [] for lane in QUOTAS}
    for work in pool.values():
        if (work["retracted"] or work.get("type") in {"book", "book-chapter"} or not work["abstract"] or excluded.intersection(work["aliases"])
                or (cutoff and (not work["published_at"] or work["published_at"] >= cutoff))):
            continue
        title = normalized(work["title"])
        combined = f"{title} {normalized(work['abstract'])}"
        matched = [key for key, pattern in topics.items() if pattern.search(combined)]
        signals = [key for key, pattern in mechanisms.items() if pattern.search(combined)]
        title_hit = any(topics[key].search(title) for key in matched)
        novelty = bool(ORIGINALITY.search(combined))
        percentile = work["normalized_percentile"] or 0
        influence = min(1, math.log1p(work["cited_by_count"]) / math.log1p(2000))
        relevance = min(1, .32 * len(matched) + .25 * title_hit)
        score = .48 * relevance + .25 * percentile + .12 * influence + .10 * novelty + .05 * bool(signals)
        classic_id = next((doi for doi in classics if doi in work["aliases"]), None)
        row = {**work, "version": "openalex", "score": round(score, 4), "matched_topics": matched,
               "matched_mechanisms": signals,
               "originality_signal": novelty, "classic_reason": classics.get(classic_id), "classic_doi": classic_id}
        origins = {source["lane"] for source in row["origins"]}
        if row["classic_reason"]:
            lanes["classic"].append(row)
        if (matched and percentile >= .9 and any(source["lane"] == "impact" and source["query"] in impact_queries
                                                 for source in row["origins"])):
            lanes["impact"].append(row)
        if "citation" in origins and matched:
            lanes["citation"].append(row)
        transfer_queries = [source["query"] for source in row["origins"] if source["lane"] == "transfer"
                            and source["query"] in transfers and transfers[source["query"]].search(combined)
                            and normalized(work["field"] or "") in transfer_fields[source["query"]]]
        if transfer_queries and not title_hit:
            lanes["transfer"].append({**row, "transfer_queries": transfer_queries,
                                      "score": round(.43 * percentile + .22 * influence + .20 * novelty
                                                     + .15 * bool(signals), 4)})

    selected = list(existing)
    occupied = set(excluded)
    counts = dict.fromkeys(QUOTAS, 0)
    for row in existing:
        occupied.update(row["aliases"])
        counts[row["selection"]] += 1
    # Reserve traceable graph members before the broader impact shortlist.
    for lane in ("classic", "citation", "impact", "transfer"):
        rows = sorted((row for row in lanes[lane] if not occupied.intersection(row["aliases"])),
                      key=lambda row: (-row["score"], row["work_id"]))
        if lane == "classic":
            order = {doi: index for index, doi in enumerate(classics)}
            rows.sort(key=lambda row: order[row["classic_doi"]])
        preferred = []
        if lane == "citation" and min(quotas[lane], budget - len(selected)) >= 2:
            for direction in ("reference", "citing"):
                if first := next((row for row in rows if any(source.get("direction") == direction
                                                            for source in row["origins"])), None):
                    preferred.append(first)
        elif lane == "transfer":
            for query in transfers:
                if first := next((row for row in rows if query in row["transfer_queries"]), None):
                    preferred.append(first)
            preferred.sort(key=lambda row: (-row["score"], row["work_id"]))
        for row in (*preferred, *rows):
            if counts[lane] >= quotas[lane] or len(selected) >= budget:
                break
            if occupied.intersection(row["aliases"]):
                continue
            selected.append({**row, "selection": lane})
            occupied.update(row["aliases"])
            counts[lane] += 1
    if fill_quota and len(selected) < (target := min(budget, sum(quotas.values()))):
        # Only topical lanes may fill vacancies. Transfer scores use a different scale.
        reserves = sorted(((lane, row) for lane, rows in lanes.items()
                           if quotas[lane] and lane != "transfer" for row in rows),
                          key=lambda pair: (-pair[1]["score"], pair[1]["work_id"], pair[0]))
        for lane, row in reserves:
            if occupied.intersection(row["aliases"]):
                continue
            selected.append({**row, "selection": lane})
            occupied.update(row["aliases"])
            counts[lane] += 1
            if len(selected) == target:
                break
    return {"candidates": {lane: len(rows) for lane, rows in lanes.items()}, "quotas": quotas,
            "counts": counts, "papers": selected, "pool_size": len(pool)}


def select_historical(database, config, *, budget, cutoff=None, excluded=(), completed=(), featured=(), refresh=True,
                      existing=(), fill_quota=False):
    """Refresh public metadata and select unread papers without a model call."""
    options = config.get("historical", {})
    quotas = {**QUOTAS, **options.get("quotas", {})}
    if quotas.keys() != QUOTAS.keys() or any(type(value) is not int or value < 0 for value in quotas.values()):
        raise ValueError("Historical quotas must be nonnegative integers for classic, impact, citation and transfer")
    if not budget or not any(quotas.values()):
        return {"counts": dict.fromkeys(QUOTAS, 0), "quotas": quotas, "papers": [], "errors": [],
                "candidates": dict.fromkeys(QUOTAS, 0), "pool_size": 0}
    with closing(sqlite3.connect(database)) as store:
        store.executescript("""
            CREATE TABLE IF NOT EXISTS works (id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS queries (query TEXT PRIMARY KEY, cursor TEXT);
            CREATE TABLE IF NOT EXISTS expanded (id TEXT PRIMARY KEY);
        """)
        pool = _load(store)
        errors = []
        if refresh:
            _refresh(store, pool, options, featured, set(completed), errors)
    excluded = set(excluded) | set(completed)
    for row in pool.values():
        if set(completed).intersection(row["aliases"]):
            excluded.update(row["aliases"])
    return {**_select(pool, config, options, quotas, budget=budget, cutoff=cutoff, excluded=excluded,
                      existing=existing, fill_quota=fill_quota),
            "errors": errors}
