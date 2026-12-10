"""Read arXiv metadata and optionally enrich it with batched OpenAlex lookups."""

from itertools import islice
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
ID = re.compile(r"(?P<id>\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v(?P<version>\d+))?")
DOI_PREFIX = "https://doi.org/10.48550/arxiv."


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


def _collect(entity, key, values, fields, errors):
    for group in _groups(values):
        try:
            yield from _query(entity, key, group, fields)
        except HTTPError as error:
            errors.append({"entity": entity, "http_status": error.code, "requested": len(group)})
            if error.code in (401, 403, 429):
                break
        except (URLError, TimeoutError, ValueError, KeyError):
            errors.append({"entity": entity, "error": "response_unavailable", "requested": len(group)})


def fetch_openalex(papers):
    """Fetch by exact arXiv DOI and then by author ID. Missing data stays missing."""
    paper_ids = {str(p["paper_id"]).casefold() for p in papers}
    errors = []
    works = {}
    requested = [f"10.48550/arxiv.{paper_id}" for paper_id in sorted(paper_ids)]
    for row in _collect("works", "doi", requested, "id,doi,authorships,is_authors_truncated", errors):
        doi = (row.get("doi") or "").casefold()
        paper_id = doi.removeprefix(DOI_PREFIX)
        if doi.startswith(DOI_PREFIX) and paper_id in paper_ids:
            # A non-canonical or ambiguous work is not safe to join by name.
            works[paper_id] = row if paper_id not in works else None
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
            author = item.get("author") or {}
            author_id = author.get("id")
            timeline = timelines.get(author_id)
            previous = (sum(row["works_count"] for row in timeline if year - 5 <= row["year"] < year)
                        if timeline is not None and any(row["year"] < year for row in timeline) else None)
            authors.append({
                "name": item.get("raw_author_name") or author.get("display_name") or "",
                "openalex_id": author_id,
                "affiliations": item.get("raw_affiliation_strings") or [],
                "institutions": [
                    {"name": institution["display_name"], "ror": institution.get("ror")}
                    for institution in (item.get("institutions") or []) if institution.get("display_name")
                ],
                "prior_works": previous,
            })
        enriched[paper_id] = {
            "work_id": work["id"], "authors": authors,
            "authors_truncated": work.get("is_authors_truncated", False),
        }
    return {"source": "OpenAlex", "requested": len(paper_ids), "work_matches": len(enriched),
            "author_ids": len(author_ids), "author_timelines": len(timelines),
            "errors": errors, "papers": enriched}
