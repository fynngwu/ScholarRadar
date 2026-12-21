"""Collect one complete day of first announcements from arXiv subject RSS."""

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from itertools import islice
from http.client import HTTPSConnection
import json
import os
from ssl import SSLError
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.error import URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from xml.etree import ElementTree as ET

from scholarradar.metadata import ARXIV, ID, read_atom
from scholarradar.prefilter import CONFIG


RSS = "https://rss.arxiv.org/rss/"
ATOM_API = "https://export.arxiv.org/api/query"
DC = "{http://purl.org/dc/elements/1.1/}"
ANNOUNCEMENTS = ("new", "cross", "replace", "replace-cross")
ARXIV_ARCHIVES = (
    "astro-ph", "cond-mat", "cs", "econ", "eess", "gr-qc", "hep-ex", "hep-lat", "hep-ph",
    "hep-th", "math", "math-ph", "nlin", "nucl-ex", "nucl-th", "physics", "q-bio", "q-fin",
    "quant-ph", "stat",
)


class PendingRelease(ValueError):
    """Feeds are still updating or the current batch is already processed."""


class EmptyRelease(PendingRelease):
    def __init__(self, publication_date):
        super().__init__("arXiv 当前批次没有公告")
        self.publication_date = publication_date


class _ArxivConnection(HTTPSConnection):
    def connect(self):
        try:
            super().connect()
        except SSLError:
            raise
        except OSError as error:
            raise ConnectionError(f"arXiv 连接失败：{error}") from error
        self.sock.settimeout(30)


class _ArxivHandler(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(_ArxivConnection, request)


def download(url):
    request = Request(url, headers={"User-Agent": "ScholarRadar/0.1 (arXiv metadata)"})
    try:
        opener = build_opener(ProxyHandler({}), _ArxivHandler())
        try:
            response = opener.open(request, timeout=5)
        except URLError as error:
            proxy = os.getenv("SCHOLARRADAR_ARXIV_PROXY")
            if not proxy or not isinstance(error.reason, ConnectionError):
                raise
            request.set_proxy(proxy, "http")
            response = opener.open(request, timeout=5)
        with response:
            return response.read()
    except OSError as error:
        error.add_note(url.partition("?")[0])
        raise
    finally:
        time.sleep(3)


def read_rss(source, category):
    channel = ET.fromstring(source).find("channel")
    if channel is None or channel.findtext("title") != f"{category} updates on arXiv.org":
        raise ValueError(f"Unexpected RSS channel for {category}")
    publication = parsedate_to_datetime(channel.findtext("pubDate", ""))
    build = parsedate_to_datetime(channel.findtext("lastBuildDate", ""))
    if publication.tzinfo is None or build.tzinfo is None or build < publication:
        raise PendingRelease(f"Unfinished RSS feed for {category}")
    counts = Counter(dict.fromkeys(ANNOUNCEMENTS, 0))
    papers = []
    for item in channel.findall("item"):
        kind = item.findtext(ARXIV + "announce_type")
        if kind not in counts or parsedate_to_datetime(item.findtext("pubDate", "")) != publication:
            raise ValueError(f"Unexpected announcement type or day in {category}")
        counts[kind] += 1
        if kind != "new":
            continue
        guid = item.findtext("guid", "").removeprefix("oai:arXiv.org:")
        match = ID.fullmatch(guid)
        categories = [node.text for node in item.findall("category")]
        title = " ".join(item.findtext("title", "").split())
        header, _, body = item.findtext("description", "").partition("Abstract:")
        abstract = " ".join(body.split())
        primary = categories[0] if categories else ""
        in_feed = primary == category or (category in ARXIV_ARCHIVES and any(
            subject == category or subject.startswith(category + ".") for subject in categories
        ))
        if (not match or match["version"] != "1" or not in_feed
                or f"arXiv:{guid} Announce Type: new" != header.strip() or not title or not abstract):
            raise ValueError(f"Incomplete or invalid first announcement in {category}: {guid}")
        authors = [{"name": name.strip()} for name in item.findtext(DC + "creator", "").split(",")
                   if name.strip()]
        papers.append({
            "paper_id": match["id"], "version": "1", "title": title, "abstract": abstract,
            "categories": categories, "primary_category": primary, "authors": authors,
            "submitted_at": None,
        })
    return publication.date().isoformat(), build.isoformat(), counts, papers


def collect(categories, *, expected_date=None, rss_dir=None):
    papers = {}
    feeds = {}
    today = datetime.now(timezone(timedelta(hours=8))).date()
    categories = list(dict.fromkeys(categories))
    categories = [category for category in categories if category.split(".")[0] not in categories
                  or "." not in category]
    for category in categories:
        source = RSS + category
        raw = (rss_dir / f"{category}.xml").read_bytes() if rss_dir else download(source)
        day, build, counts, entries = read_rss(raw, category)
        if expected_date is None:
            if not rss_dir and today.weekday() < 5 and day < today.isoformat():
                raise PendingRelease(f"arXiv {category} 仍为 {day}，等待 {today} 公告")
            expected_date = day
        if day != expected_date:
            raise PendingRelease(f"{category} returned {day}, expected {expected_date}")
        feeds[category] = {"url": source, "last_build_at": build, "counts": dict(counts)}
        for paper in entries:
            paper_id = paper["paper_id"]
            if paper_id in papers and (category not in ARXIV_ARCHIVES or papers[paper_id] != paper):
                raise ValueError(f"Conflicting first announcement: {paper_id}")
            papers.setdefault(paper_id, paper)
    if not feeds or not any(sum(feed["counts"].values()) for feed in feeds.values()):
        # The feed date can roll over before arXiv populates the items.
        if feeds and not rss_dir and today.weekday() < 5 and expected_date == today.isoformat():
            raise PendingRelease(f"arXiv {today} 各学科公告均为空，等待发布")
        raise EmptyRelease(expected_date)
    return {"publication_date": expected_date, "feeds": feeds, "papers": list(papers.values())}


def fetch_atom(papers, *, batch_size=60):
    """Query the exact RSS versions for submission metadata."""
    ids = iter(f"{paper['paper_id']}v{paper['version']}" for paper in papers)
    while group := list(islice(ids, batch_size)):
        query = urlencode({"id_list": ",".join(group), "max_results": len(group)})
        yield download(f"{ATOM_API}?{query}")


def add_atom(papers, sources):
    by_id = {paper["paper_id"]: paper for paper in papers}
    for source in sources:
        for entry in read_atom(source):
            paper = by_id.get(entry["paper_id"])
            if paper is None or entry["version"] != paper["version"]:
                continue
            if entry["primary_category"] != paper["primary_category"]:
                raise ValueError(f"RSS and Atom disagree on primary category: {entry['paper_id']}")
            paper["submitted_at"] = entry["submitted_at"]
            if entry["authors"]:
                paper["authors"] = entry["authors"]


def require_submission_dates(papers):
    missing = [paper["paper_id"] for paper in papers if not paper.get("submitted_at")]
    if missing:
        raise ValueError(f"Atom lacks submission dates for {len(missing)} papers ({missing[0]} etc.)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--date", type=date.fromisoformat, help="Require this arXiv listing date")
    parser.add_argument("--rss-dir", type=Path, help="Replay saved CATEGORY.xml feeds")
    parser.add_argument("--all-archives", action="store_true", help="Collect all arXiv archive RSS feeds")
    atom = parser.add_mutually_exclusive_group()
    atom.add_argument("--atom", action="store_true", help="Fetch exact-version submission metadata")
    atom.add_argument("--atom-dir", type=Path, help="Replay saved atom-*.xml responses")
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        categories = ARXIV_ARCHIVES if args.all_archives else config.get("daily_categories", config["preferred_categories"])
        batch = collect(categories,
                        expected_date=args.date.isoformat() if args.date else None,
                        rss_dir=args.rss_dir)
        if args.atom:
            add_atom(batch["papers"], fetch_atom(batch["papers"]))
        elif args.atom_dir:
            add_atom(batch["papers"], (path.read_bytes() for path in sorted(args.atom_dir.glob("atom-*.xml"))))
        if args.atom or args.atom_dir:
            require_submission_dates(batch["papers"])
        print(json.dumps(batch, indent=2, ensure_ascii=False))
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        parser.exit(2, f"arXiv daily feed error: {error}\n")


if __name__ == "__main__":
    main()
