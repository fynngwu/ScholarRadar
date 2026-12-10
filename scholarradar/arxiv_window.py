"""Rebuild arXiv first-announcement snapshots from saved archive listing pages."""

import argparse
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import urlencode
from xml.etree.ElementTree import ParseError

from scholarradar.daily import ARXIV_ARCHIVES, ATOM_API, download, fetch_atom
from scholarradar.inbox_alignment import read_json
from scholarradar.metadata import ID, read_atom
from scholarradar.scholar_inbox import save_json


DAY_BLOCK = re.compile(r"<h3>([^<]+)</h3>(.*?)(?=<h3>|</dl>)", re.S)
LISTING = re.compile(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", re.S)
PAGE_SIZE = 150


def recent_entries(pages, day):
    """Check the listing count and ignore cross-listings in the requested date block."""
    expected = set()
    entries = {}
    for source in pages:
        for header, block in DAY_BLOCK.findall(source):
            stamp, separator, _ = header.partition(" (")
            if not separator:
                continue
            try:
                listing_date = parsedate_to_datetime(stamp + " 00:00:00 GMT").date()
            except ValueError:
                continue
            if listing_date != day:
                continue
            size = re.search(r"showing (?:first |last )?(\d+) of (\d+) entries", header)
            rows = LISTING.findall(block)
            if size is None or len(rows) != int(size[1]):
                raise ValueError(f"Incomplete arXiv listing block for {day}")
            expected.add(int(size[2]))
            for identifier, details in rows:
                link = re.search(r'href\s*=\s*["\']/abs/([^"\']+)["\']', identifier)
                primary = re.search(r'class=["\']primary-subject["\'][^>]*>[^<]+ \(([^()]+)\)', details)
                if not link or not primary or not ID.fullmatch(link[1]) or link[1] in entries:
                    raise ValueError(f"Duplicated or malformed arXiv listing entry for {day}")
                entries[link[1]] = (None if "(cross-list from " in identifier else primary[1])
    if expected != {len(entries)}:
        raise ValueError(f"Missing or incomplete arXiv listing for {day}")
    return len(entries), {key: category for key, category in entries.items() if category}


def assemble(listings, day):
    expected = {}
    feeds = {}
    for archive, sources in listings.items():
        count, entries = recent_entries(sources, day)
        for paper_id, category in entries.items():
            if expected.setdefault(paper_id, category) != category:
                raise ValueError(f"Conflicting primary categories for {paper_id}")
        feeds[archive] = {"url": f"https://arxiv.org/list/{archive}/recent",
                          "counts": {"new": len(entries), "cross": count - len(entries)}}
    return feeds, expected


def hydrate(listings, known, cache, *, offline=False):
    expected = set().union(*(items.keys() for _, items in listings.values()))
    papers = {paper["paper_id"]: paper for paper in known
              if paper["paper_id"] in expected and str(paper["version"]) == "1"
              and paper.get("submitted_at") and paper.get("abstract")}
    missing = sorted(expected - papers.keys())
    cache.mkdir(parents=True, exist_ok=True)
    for start in range(0, len(missing), PAGE_SIZE):
        ids = missing[start:start + PAGE_SIZE]
        cache_key = sha256("\n".join(ids).encode()).hexdigest()[:20]
        path = cache / f"atom-{cache_key}.json"
        if path.is_file():
            found = read_json(path)
        elif offline:
            raise ValueError(f"arXiv metadata for {len(missing)} papers requires the Atom cache")
        else:
            rows = [{"paper_id": paper_id, "version": "1"} for paper_id in ids]
            found = [paper for page in fetch_atom(rows, batch_size=PAGE_SIZE) for paper in read_atom(page)]
            found = [paper for paper in found if paper["paper_id"] in ids and paper["version"] == "1"
                     and paper.get("submitted_at") and paper.get("abstract")]
        if ({item["paper_id"] for item in found} != set(ids) or len(found) != len(ids)):
            raise ValueError(f"Atom returned {len(found)} of {len(ids)} exact first versions")
        if not path.is_file():
            save_json(path, found)
            print(f"Resolved {start + len(ids)}/{len(missing)} missing Atom records", flush=True)
        papers.update((paper["paper_id"], paper) for paper in found)
    return papers


def atom_background(start, before, target, cache):
    """Cache an independent public corpus from a bounded historical submission window."""
    if start >= before or target < 1:
        raise ValueError("Specify a nonempty date range and a positive corpus size")
    query = f"submittedDate:[{start:%Y%m%d}0000 TO {(before - timedelta(days=1)):%Y%m%d}2359]"
    size = 500
    offset = 0
    papers = {}
    while len(papers) < target:
        params = {"search_query": query, "start": offset, "max_results": size,
                  "sortBy": "submittedDate", "sortOrder": "ascending"}
        path = cache / f"{start}_{before}-{offset:05}.json"
        if path.is_file():
            rows = read_json(path)
        else:
            rows = read_atom(download(ATOM_API + "?" + urlencode(params)))
            if rows:
                save_json(path, rows)
        for row in rows:
            submitted = (row.get("submitted_at") or "")[:10]
            if row["version"] == "1" and start.isoformat() <= submitted < before.isoformat() and row.get("abstract"):
                if row["paper_id"] in papers:
                    raise ValueError("arXiv shifted its results during background pagination")
                papers[row["paper_id"]] = row
        offset += size
        if len(rows) < size:
            break
    if len(papers) < target:
        raise ValueError(f"The time window yielded only {len(papers)} of {target} requested first versions")
    return {"source": "arXiv Atom", "submitted_from": start.isoformat(), "submitted_before": before.isoformat(),
            "papers": list(papers.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listings", type=Path, required=True, help="Directory of ARCHIVE-all-recent[-OFFSET].html")
    parser.add_argument("--archive", action="append", choices=ARXIV_ARCHIVES, required=True)
    parser.add_argument("--day", action="append", type=date.fromisoformat, required=True)
    parser.add_argument("--known", action="append", type=Path, default=[], help="Reuse exact v1 metadata from snapshots")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    try:
        sources = {archive: [path.read_text(encoding="utf-8")
                             for path in sorted(args.listings.glob(f"{archive}-all-recent*.html"))]
                   for archive in dict.fromkeys(args.archive)}
        listings = {day: assemble(sources, day) for day in args.day}
        known = [paper for path in args.known for paper in read_json(path)["papers"]]
        papers = hydrate(listings, known, args.output / "atom", offline=args.offline)
        for day, (feeds, expected) in listings.items():
            rows = [papers[paper_id] for paper_id in sorted(expected)]
            if any(paper["primary_category"] != expected[paper["paper_id"]] for paper in rows):
                raise ValueError(f"arXiv listing and Atom disagree on the primary category for {day}")
            save_json(args.output / f"daily-{day}.json",
                      {"publication_date": day.isoformat(), "feeds": feeds, "papers": rows})
            print(f"{day}: {len(rows)} first announcements from {len(feeds)} archives")
    except (OSError, ValueError, KeyError, ParseError) as error:
        parser.exit(2, f"arXiv window error: {error}\n")


if __name__ == "__main__":
    main()
