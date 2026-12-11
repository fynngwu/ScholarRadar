"""Read arXiv metadata and optionally enrich it with batched OpenAlex lookups."""

from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from itertools import islice
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
ID = re.compile(r"(?P<id>\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v(?P<version>\d+))?")
DOI_PREFIX = "https://doi.org/10.48550/arxiv."
ORCID = re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b", re.I)
AUTHOR_ID = re.compile(r"A\d+", re.I)
INDEPENDENT = re.compile(r"^(unaffiliated|independent (?:researcher|scholar|scientist))(?:\b|$)", re.I)
ORGANIZATION = re.compile(
    r"\b(?:universit\w*|universid\w*|universität|institute|institut|laborator\w*|college|academy|"
    r"research (?:center|centre|lab\w*)|inc|ltd|corporation|gmbh|llc|"
    r"google|deepmind|microsoft|nvidia|openai|anthropic|meta ai|inria|cnrs|csiro|cern|"
    r"iit|iisc|kaist|mit|eth z[uü]rich|epfl|caltech|dense-ai|qyro|amazon science|cerebras systems|"
    r"klingai research|fusionbrain|higher school of economics|advanced micro devices)\b", re.I)
BYLINE_END = re.compile(r"^(?:abstract\b|keywords?\s*[:—]|index terms\b|(?:1|I)\.?\s+introduction\b)", re.I)
LEGAL_SUFFIX = re.compile(r"^(?:inc|ltd|llc|gmbh|corp|co)\.?(?:\s*\([^)]+\))?$", re.I)


def independent_affiliation(name):
    return bool(INDEPENDENT.match(name.strip()))


def _orcid(value):
    match = ORCID.search(value or "")
    return match[0].upper() if match else ""


def _text(node, tag, default=""):
    return " ".join(node.findtext(tag, default).split())


def read_atom(text):
    papers = []
    for entry in ET.fromstring(text).findall(f"{ATOM}entry"):
        identifier = _text(entry, ATOM + "id").removeprefix("https://").removeprefix("http://")
        match = ID.fullmatch(identifier.partition("/abs/")[2])
        # Error and informational Atom entries have no arXiv identifier.
        if not match:
            continue
        papers.append({
            "paper_id": match["id"],
            "version": match["version"] or "1",
            "title": _text(entry, ATOM + "title"),
            "abstract": _text(entry, ATOM + "summary"),
            "submitted_at": _text(entry, ATOM + "published") or None,
            "categories": [c.attrib["term"] for c in entry.findall(ATOM + "category")],
            "primary_category": entry.find(ARXIV + "primary_category").get("term", "")
            if entry.find(ARXIV + "primary_category") is not None else "",
            "authors": [
                {"name": _text(author, ATOM + "name"),
                 **({"orcid": identifier} if (identifier := _orcid(_text(author, ARXIV + "orcid"))) else {}),
                 "affiliations": [" ".join((a.text or "").split())
                                  for a in author.findall(ARXIV + "affiliation") if a.text]}
                for author in entry.findall(ATOM + "author")
            ],
        })
    return papers


def load_papers(path: Path):
    source = path.read_text(encoding="utf-8")
    if source.lstrip().startswith("<"):
        return read_atom(source)
    document = json.loads(source)
    if isinstance(document, dict) and {"publication_date", "feeds", "papers"} <= document.keys():
        return document["papers"]
    return document


def submission_year(paper_id):
    code = int(paper_id.rsplit("/", 1)[-1][:2])
    return 1900 + code if "/" in paper_id and code >= 90 else 2000 + code


def _groups(values, size=40):
    values = iter(values)
    while group := list(islice(values, size)):
        yield group


def openalex_request(entity, params):
    query = urlencode(params)
    request = Request(f"https://api.openalex.org/{entity}?{query}",
                      headers={"User-Agent": "ScholarRadar/0.1 (public bibliographic metadata)"})
    if api_key := os.environ.get("OPENALEX_API_KEY"):
        request.add_header("Authorization", f"Bearer {api_key}")
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def _query(entity, key, values, fields):
    return openalex_request(entity, {"filter": f"{key}:{'|'.join(values)}",
                                     "select": fields, "per_page": len(values)})["results"]


def _collect(entity, key, values, fields, errors, outcomes=None):
    for group in _groups(values):
        try:
            rows = _query(entity, key, group, fields)
            if outcomes is not None:
                outcomes.update(dict.fromkeys(group, "no_exact_doi_match"))
            yield from rows
        except HTTPError as error:
            errors.append({"entity": entity, "http_status": error.code, "requested": len(group)})
            if outcomes is not None:
                outcomes.update(dict.fromkeys(group, f"http_{error.code}"))
            if error.code in (401, 403, 429):
                break
        except (URLError, TimeoutError, ValueError, KeyError):
            errors.append({"entity": entity, "error": "response_unavailable", "requested": len(group)})
            if outcomes is not None:
                outcomes.update(dict.fromkeys(group, "response_unavailable"))


def openalex_authorship(item):
    author = item.get("author") or {}
    return {
        "name": item.get("raw_author_name") or author.get("display_name") or "",
        "openalex_id": author.get("id"),
        **({"orcid": identifier} if (identifier := _orcid(author.get("orcid"))) else {}),
        "affiliations": item.get("raw_affiliation_strings") or [],
        "institutions": [
            {"name": institution["display_name"], "ror": institution.get("ror")}
            for institution in (item.get("institutions") or []) if institution.get("display_name")
        ],
    }


def fetch_openalex(papers):
    """Fetch by exact arXiv DOI and then by author ID. Missing data stays missing."""
    paper_ids = {str(p["paper_id"]).casefold() for p in papers}
    errors = []
    works = {}
    requested = [f"10.48550/arxiv.{paper_id}" for paper_id in sorted(paper_ids)]
    outcomes = dict.fromkeys(requested, "not_queried")
    for row in _collect("works", "doi", requested, "id,doi,authorships,is_authors_truncated", errors, outcomes):
        doi = (row.get("doi") or "").casefold()
        paper_id = doi.removeprefix(DOI_PREFIX)
        if doi.startswith(DOI_PREFIX) and paper_id in paper_ids:
            # A non-canonical or ambiguous work is not safe to join by name.
            works[paper_id] = row if paper_id not in works else None
            outcomes[doi.removeprefix("https://doi.org/")] = "matched" if works[paper_id] else "ambiguous"
    works = {paper_id: row for paper_id, row in works.items() if row is not None}
    author_ids = {
        author_id.rsplit("/", 1)[-1] for work in works.values() for item in work["authorships"]
        if (author_id := (item.get("author") or {}).get("id"))
    }
    timelines = {
        row["id"]: row["counts_by_year"]
        for row in _collect("authors", "openalex", sorted(author_ids), "id,counts_by_year", errors)
        if row.get("id") and isinstance(row.get("counts_by_year"), list)
    }

    enriched = {}
    for paper_id, work in works.items():
        year = submission_year(paper_id)
        authors = []
        for item in work["authorships"]:
            author = openalex_authorship(item)
            timeline = timelines.get(author["openalex_id"])
            previous = (sum(row["works_count"] for row in timeline if year - 5 <= row["year"] < year)
                        if timeline is not None and any(row["year"] < year for row in timeline) else None)
            authors.append({**author, "prior_works": previous})
        enriched[paper_id] = {
            "work_id": work["id"], "authors": authors,
            "authors_truncated": work.get("is_authors_truncated", False),
        }
    return {"source": "OpenAlex", "requested": len(paper_ids), "work_matches": len(enriched),
            "author_ids": len(author_ids), "author_timelines": len(timelines),
            "errors": errors, "works_status": {doi.split("arxiv.", 1)[1]: status for doi, status in outcomes.items()},
            "papers": enriched}


def first_page_affiliations(paper, page, source):
    """Read only the byline and explicit author-address footnotes."""
    from scholarradar.prefilter import normalized, tokens

    names = [normalized(author["name"]) for author in paper.get("authors", []) if author.get("name")]
    name_pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(name) for name in names if name)
                              + r")(?:\d+[a-z]*|[a-f])?(?!\w)") if any(names) else None
    lines = [line.strip() for line in page.splitlines()]
    end = next((i for i, line in enumerate(lines) if BYLINE_END.match(line)), min(len(lines), 28))
    start = next((i for i, line in enumerate(lines[:end])
                  if name_pattern and name_pattern.search(normalized(line))), None)
    if start is None:
        return [], {}, False
    byline = lines[start:end][:22]
    found = {}
    independent = False

    def extract(block):
        parts = re.split(r"[,;](?=\s)", block)
        for i, part in enumerate(parts):
            part = re.sub(r"^(?:[a-g]|\d{1,2})\s+(?=[A-Z])", "", part.strip())
            if i + 1 < len(parts) and LEGAL_SUFFIX.fullmatch(parts[i + 1].strip()):
                part += ", " + parts[i + 1].strip()
            if (i + 1 < len(parts) and part in ("University of California", "The Chinese University of Hong Kong")
                    and parts[i + 1].strip() in ("Berkeley", "Davis", "Irvine", "Merced", "Riverside",
                                                  "San Diego", "San Francisco", "Santa Barbara", "Santa Cruz", "Shenzhen")):
                part += ", " + parts[i + 1].strip()
            if (ORGANIZATION.search(part) and 1 <= len(tokens(part)) <= 14
                    and not part.endswith(("-", " and")) and not LEGAL_SUFFIX.fullmatch(part)):
                found.setdefault(normalized(part), {"name": part.strip(" .,"), "source": source,
                                                    "evidence": block})

    for line in byline:
        for block in re.split(r"\s{3,}|\s+(?=\d{1,2}\s+[A-Z]{2,}\b)", line):
            block = re.sub(r"^[\W\d_]+", "", block).strip()
            independent |= independent_affiliation(block)
            if block and "@" not in block and not block.startswith(("arXiv:", "http", "ORCID")):
                extract(block)
    orcids = {names[0]: identifier for line in byline
              if (identifier := _orcid(line)) and re.search(r"orcid", line, re.I)} if len(names) == 1 else {}
    footnote_start = max(end, len(lines) - 24)
    for i in range(footnote_start, len(lines)):
        column = re.split(r"\s{5,}", lines[i], maxsplit=1)[0].strip()
        following = re.split(r"\s{5,}", lines[i + 1], maxsplit=1)[0].strip() if i + 1 < len(lines) else ""
        if match := re.search(r"\b(?:is|are) with\b", column, re.I):
            preceding = re.split(r"\s{5,}", lines[i - 1], maxsplit=1)[0]
            if not any(name and name.split()[-1] in tokens(preceding + " " + column[:match.start()]) for name in names):
                continue
            extract(re.sub(r"\s+\S+@\S+.*$", "", column[match.end():] + " " + following).strip())
        elif marker := re.match(r"^([∗*†‡§]|\d{1,2})(?:\s|$)", column):
            address = column[marker.end():].strip() or following
            author_marker = marker[1] in " ".join(byline[:3])
            if author_marker and address and not address[0].isdigit():
                extract(re.sub(r"\s+\S+@\S+.*$", "", address))
    return list(found.values()), orcids, independent


PROFILE_FIELDS = "id,display_name,display_name_alternatives,orcid,observed_orcids,affiliations,last_known_institutions,topics"
AUTHOR_WORK_FIELDS = "id,display_name,publication_date,authorships,primary_topic"
TOPIC_STOP = frozenset("the a an of for in to and with on from by model models learning using based "
                       "method methods approach via data system systems novel analysis".split())


def _observed_authors(works):
    """Index dated, paper-level affiliations, without using any inferred outputs."""
    observations = defaultdict(dict)
    for work in works:
        if not work.get("published_at") or not work.get("work_id"):
            continue
        authors = work.get("authors", [])
        for author in authors:
            if (author_id := author.get("openalex_id")) and not author_id.endswith("/A9999999999"):
                observations[author_id][work["work_id"]] = {
                    "date": work["published_at"], "title": work["title"], "topic": work.get("topic"),
                    "author": author, "coauthors": [other["name"] for other in authors if other is not author],
                }
    return observations


def _profile_evidence(paper, author, author_id, profile, works):
    from scholarradar.prefilter import _author_key, tokens

    cutoff = date.fromisoformat(paper["submitted_at"][:10])
    preceding = [(date.fromisoformat(work["date"]), wid, work)
                 for wid, work in works.items() if work["date"] < cutoff.isoformat()]
    identifier = _orcid(author.get("orcid"))
    profile_orcids = {_orcid(value) for value in (profile.get("observed_orcids") or [])}
    profile_orcids.update(_orcid(value) for value in [profile.get("orcid"), *(
        work["author"].get("orcid") for _, _, work in preceding)])
    profile_orcids.discard("")
    if len(profile_orcids) > 1 or (identifier and profile_orcids and profile_orcids != {identifier}):
        return []
    if author.get("openalex_id") == author_id:
        identity = "work_author_id"
    elif identifier and identifier in profile_orcids:
        identity = "orcid"
    else:
        current = _author_key(author)
        variants = [profile.get("display_name") or "", *(profile.get("display_name_alternatives") or []),
                    *(work["author"]["name"] for _, _, work in preceding)]
        if not current or not any(_author_key({"name": name}) == current for name in variants):
            return []
        peers = {_author_key(other) for other in paper["authors"]} - {current}
        terms = set(tokens(paper["title"] + " " + paper["abstract"])) - TOPIC_STOP
        for _, _, work in preceding:
            shared = peers & {_author_key({"name": name}) for name in work["coauthors"]}
            topic = set(tokens(work["title"] + " " + (work["topic"] or ""))) - TOPIC_STOP
            if shared and len(terms & topic) >= 2:
                break
        else:
            return []
        identity = "coauthor_and_topic"

    dated = []
    for when, wid, work in preceding:
        institutions = work["author"].get("institutions") or [
            {"name": name} for name in work["author"].get("affiliations", [])
            if ORGANIZATION.search(name)
        ]
        institutions = [item for item in institutions if not independent_affiliation(item["name"])]
        if institutions and cutoff - when <= timedelta(days=1096):
            dated.append((when, wid, institutions))
    if dated:
        when, source, institutions = max(dated)
        signature = {item.get("ror") or item["name"].casefold() for item in institutions}
        if any({item.get("ror") or item["name"].casefold() for item in peers} != signature
               for stamp, _, peers in dated if when - stamp <= timedelta(days=90)):
            return []
        observed_at, confidence = when.isoformat(), "contemporaneous" if cutoff - when <= timedelta(days=365) else "recent"
    else:
        known = profile.get("last_known_institutions") or []
        if len(known) != 1:
            return []
        institution = known[0]
        years = [year for entry in (profile.get("affiliations") or [])
                 if entry["institution"]["id"] == institution["id"] for year in entry.get("years", [])]
        prior_years = [year for year in years if cutoff.year - 3 <= year < cutoff.year]
        if not prior_years or max(years) > cutoff.year:
            return []
        institutions = [{"name": institution["display_name"], "ror": institution.get("ror")}]
        observed_at, source, confidence = str(max(prior_years)), author_id, "recent"
    return [{**item, "source": source, "author": author["name"], "author_id": author_id,
             "identity": identity, "observed_at": observed_at, "confidence": confidence}
            for item in institutions]


def enrich_affiliations(root, papers, openalex, stats, *, pdf_budget, api_budget):
    """Add evidence to a bounded queue of papers before the final ranking."""
    from scholarradar.fulltext import load_first_page, pdf_path
    from scholarradar.historical import cached_works
    from scholarradar.prefilter import _author_key, _authors, normalized

    def request(entity, **params):
        singleton = "/" in entity
        if (stats["api_requests"] >= api_budget or stats.get("api_blocked")
                or (not singleton and stats.get("api_list_blocked"))):
            return {}
        stats["api_requests"] += 1
        try:
            return openalex_request(entity, params)
        except (HTTPError, URLError, TimeoutError, ValueError) as error:
            status = getattr(error, "code", None)
            if status == 404 and singleton:
                stats["api_not_found"] = stats.get("api_not_found", 0) + 1
            else:
                stats.setdefault("api_errors", []).append({"entity": entity.split("/")[0],
                                                           "status": status or "unavailable"})
            if status == 429 and not singleton:
                stats["api_list_blocked"] = status
            elif status in (401, 403, 429):
                stats["api_blocked"] = status
            return {}

    work_authors = openalex["papers"]
    local = _observed_authors(cached_works(root / "historical.sqlite3"))

    with closing(sqlite3.connect(root / "author-affiliations.sqlite3")) as store, store:
        store.execute("CREATE TABLE IF NOT EXISTS authors (id TEXT PRIMARY KEY, profile TEXT NOT NULL, works TEXT NOT NULL)")
        cached = {aid: (json.loads(profile), json.loads(works))
                  for aid, profile, works in store.execute("SELECT id, profile, works FROM authors")}
        names = defaultdict(set)
        for aid in set(local) | set(cached):
            profile, works = cached.get(aid, ({}, {}))
            variants = [profile.get("display_name") or "", *(profile.get("display_name_alternatives") or []),
                        *(row["author"]["name"] for row in (*local[aid].values(), *works.values()))]
            for name in variants:
                if name:
                    names[_author_key({"name": name})].add(aid)
            if identifier := _orcid(profile.get("orcid")):
                names[identifier].add(aid)

        def save(aid, profile, works):
            cached[aid] = profile, works
            store.execute("INSERT OR REPLACE INTO authors (id, profile, works) VALUES (?, ?, ?)",
                          (aid, json.dumps(profile), json.dumps(works)))

        searches = {}
        downloaded = {}
        for paper in papers:
            pid = paper["paper_id"]
            authors = _authors(paper, work_authors.get(pid, {}))
            if paper.get("verified_institutions") or any(
                a.get("institutions") or a.get("affiliations") for a in authors
            ):
                continue
            if not authors:
                continue
            work_status = openalex.get("works_status", {}).get(pid)
            if (not work_authors.get(pid) and work_status not in ("no_exact_doi_match", "ambiguous")
                    and stats.get("work_lookups", 0) < api_budget // 2 and not stats.get("api_blocked")):
                stats["work_lookups"] = stats.get("work_lookups", 0) + 1
                raw = request(f"works/doi:10.48550/arxiv.{pid}", select=AUTHOR_WORK_FIELDS + ",doi")
                if (raw.get("doi") or "").casefold() == DOI_PREFIX + pid.casefold():
                    work = {"work_id": raw["id"], "authors": [openalex_authorship(a) for a in raw.get("authorships", [])]}
                    merged = _authors(paper, work)
                    if any(a.get("openalex_id") or a.get("institutions") or a.get("affiliations") for a in merged):
                        work_authors[pid] = work
                        authors = merged
                        verified = [
                            {**item, "source": raw["id"]} for author in authors
                            for item in (author.get("institutions") or [
                                {"name": name} for name in author.get("affiliations", [])
                                if ORGANIZATION.search(name)
                            ]) if item.get("name") and not independent_affiliation(item["name"])
                        ]
                        if verified:
                            paper["verified_institutions"] = verified
                            paper.pop("inferred_institutions", None)
                            continue
            is_local = pdf_path(root, pid, paper["version"]).is_file()
            if is_local or stats["pdf_requests"] < pdf_budget:
                stats["pdf_cache_hits" if is_local else "pdf_requests"] += 1
                try:
                    page = load_first_page(root, paper, download=not is_local)
                    verified, orcids, independent = first_page_affiliations(paper, page[1], page[0])
                except (OSError, ValueError) as error:
                    stats.setdefault("pdf_errors", {})[pid] = getattr(error, "code", type(error).__name__)
                    verified, orcids, independent = [], {}, False
                if independent:
                    continue
                if verified:
                    paper["verified_institutions"] = verified
                    paper.pop("inferred_institutions", None)
                    continue
                for author in authors:
                    if not author.get("orcid") and (identifier := orcids.get(normalized(author["name"]))):
                        author["orcid"] = identifier
            if paper.get("inferred_institutions") or not paper.get("submitted_at"):
                continue
            for author in sorted(authors, key=lambda a: not (a.get("orcid") or a.get("openalex_id")))[:3]:
                key = _author_key(author)
                known = author.get("openalex_id")
                if known and known.endswith("/A9999999999"):
                    known = None
                identifier = _orcid(author.get("orcid"))
                profiles = {}
                for aid in sorted({known} if known else names[key] | names[identifier]):
                    profile, works = cached.get(aid, ({}, {}))
                    work_evidence = {**local[aid], **works}
                    if evidence := _profile_evidence(paper, author, aid, profile, work_evidence):
                        profiles[aid] = (evidence, profile, work_evidence, True)
                if not profiles:
                    # Cache results by lookup string for the current release, including misses.
                    lookup = known or identifier or author["name"]
                    if lookup not in searches:
                        if known or identifier:
                            identity = known.rsplit("/", 1)[-1] if known else f"https://orcid.org/{identifier}"
                            reply = request(f"authors/{identity}", select=PROFILE_FIELDS)
                            searches[lookup] = [reply] if reply.get("id") else []
                        elif len(key) >= 2:
                            reply = request("authors", search=author["name"], select=PROFILE_FIELDS, per_page=8)
                            searches[lookup] = reply.get("results") or []
                        else:
                            searches[lookup] = []
                    for profile in searches[lookup]:
                        aid = profile.get("id", "")
                        short = aid.rsplit("/", 1)[-1]
                        if not AUTHOR_ID.fullmatch(short):
                            continue
                        variants = [profile.get("display_name") or "", *(profile.get("display_name_alternatives") or [])]
                        if not (known or identifier) and not any(_author_key({"name": n}) == key for n in variants):
                            continue
                        old_works = cached.get(aid, ({}, {}))[1]
                        if aid not in downloaded:
                            reply = request("works", filter=f"author.id:{short},to_publication_date:{paper['submitted_at'][:10]}",
                                            select=AUTHOR_WORK_FIELDS, sort="publication_date:desc", per_page=24)
                            downloaded[aid] = _observed_authors(
                                {"work_id": row["id"], "published_at": row.get("publication_date"),
                                 "title": row.get("display_name") or "", "topic": (row.get("primary_topic") or {}).get("display_name"),
                                 "authors": [openalex_authorship(item) for item in row.get("authorships", [])]}
                                for row in reply.get("results", [])
                            )[aid]
                        works = {**local[aid], **old_works, **downloaded[aid]}
                        if evidence := _profile_evidence(paper, author, aid, profile, works):
                            profiles[aid] = (evidence, profile, works, False)
                if len(profiles) == 1:
                    aid, (evidence, profile, works, local_match) = next(iter(profiles.items()))
                    stats["author_cache_hits"] += local_match
                    save(aid, profile, works)
                    paper["inferred_institutions"] = evidence
                    break

        # Current work matches are independent observations for subsequent releases.
        fresh = _observed_authors(
            {**work, "published_at": paper["submitted_at"][:10], "title": paper["title"],
             "authors": _authors(paper, work)}
            for paper in papers if (work := work_authors.get(paper["paper_id"])) and paper.get("submitted_at"))
        for aid, works in fresh.items():
            profile, old = cached.get(aid, ({}, {}))
            save(aid, profile, {**old, **works})
