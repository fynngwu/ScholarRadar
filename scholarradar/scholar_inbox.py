"""Read Scholar Inbox digests and explicit preferences using a local Playwright session."""

import argparse
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.parse import unquote, urlencode, urlsplit

from scholarradar.metadata import ID


PROJECT = Path(__file__).resolve().parents[1]
PRIVATE = PROJECT / "data" / "scholar-inbox"
AUTH = PRIVATE / "auth.json"
SITE = "https://www.scholar-inbox.com"
API = "https://api.scholar-inbox.com/api"
ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
PAGE_DELAY = 1.0


def read_api(context, endpoint, *, data=None, **params):
    url = f"{API}/{endpoint}"
    if params:
        url += "?" + urlencode(params)
    options = {"headers": {"Origin": SITE}, "timeout": 30_000, "max_redirects": 0}
    if data is None:
        response = context.request.get(url, **options)
    else:
        response = context.request.post(url, data=data, **options)
    try:
        if response.status == 429:
            retry_after = response.headers.get("retry-after")
            hint = f" Retry-After: {retry_after}." if retry_after else ""
            raise ValueError(f"Scholar Inbox rate limit reached.{hint} Retry later.")
        if not response.ok:
            raise ValueError(f"Scholar Inbox returned HTTP {response.status} for {endpoint or 'Digest'}")
        payload = response.json()
    finally:
        response.dispose()
    if not isinstance(payload, dict):
        raise ValueError("Scholar Inbox returned an unexpected JSON response")
    return payload


def logged_in(context):
    return read_api(context, "session_info").get("is_logged_in") is True


def save_json(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def scholar_state(state):
    def scholar_host(host):
        return bool(host) and (host == "scholar-inbox.com" or host.endswith(".scholar-inbox.com"))

    return {
        "cookies": [cookie for cookie in state["cookies"] if scholar_host(cookie["domain"].lstrip("."))],
        "origins": [origin for origin in state["origins"] if scholar_host(urlsplit(origin["origin"]).hostname)],
    }


def arxiv_identity(value):
    if not isinstance(value, str):
        return None, None
    value = unquote(value.strip())
    if value.startswith(("https://", "http://")):
        url = urlsplit(value)
        if url.hostname in ARXIV_HOSTS:
            value = re.sub(r"^/(?:abs|pdf|html)/", "", url.path).removesuffix(".pdf")
        elif url.hostname in {"doi.org", "dx.doi.org"}:
            value = url.path.lstrip("/")
        else:
            return None, None
    value = re.sub(r"^(?:10\.48550/)?arxiv:\s*", "", value, flags=re.I)
    value = re.sub(r"^10\.48550/arxiv\.", "", value, flags=re.I)
    match = ID.fullmatch(value.casefold())
    return (match["id"], match["version"]) if match else (None, None)


def paper_record(paper, position):
    identifier = paper.get("paper_id")
    title = paper.get("title")
    if not isinstance(identifier, (str, int)) or not isinstance(title, str) or not title.strip():
        raise ValueError("Scholar Inbox returned a paper with an unknown ID or title format")
    arxiv_id, version = next(
        (identity for field in ("arxiv_id", "url", "doi", "arxives_doi")
         if (identity := arxiv_identity(paper.get(field)))[0]),
        (None, None),
    )
    return {
        "rank": position,
        "inbox_paper_id": str(identifier),
        "arxiv_id": arxiv_id,
        "arxiv_version": version,
        "title": title.strip(),
        "source": paper.get("source"),
        "publication_date": paper.get("publication_date"),
        "digest_date": paper.get("digest_date"),
        "category": paper.get("category"),
        "venue": paper.get("display_venue"),
        "ranking_score": paper.get("ranking_score"),
    }


def inbox_date(value):
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%m-%d-%Y"):
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
        try:
            return parsedate_to_datetime(value).date()
        except (TypeError, ValueError):
            pass
    raise ValueError("Scholar Inbox returned a missing or invalid digest date")


def fetch_digest(context, day=None, end=None, *, max_pages=100):
    def api_date(value):
        return value.strftime("%m-%d-%Y")

    params = {}
    if day is not None:
        params = {"date": api_date(day)} if end is None else {"from": api_date(day), "to": api_date(end)}
    rows = []
    seen = set()
    for page in range(max_pages):
        if page:
            time.sleep(PAGE_DELAY)
        payload = read_api(context, "", **params, **({"p": page} if page else {}))
        page_rows = payload.get("digest_df")
        more = payload.get("has_more_papers_in_digest")
        if payload.get("success") is not True or not isinstance(page_rows, list) or type(more) is not bool:
            raise ValueError("Scholar Inbox returned an unexpected digest payload")
        if page == 0:
            first = payload
            start_date = inbox_date(payload.get("from_date"))
            end_date = inbox_date(payload.get("to_date"))
            if start_date > end_date or (day is not None and end is None and end_date != day):
                raise ValueError("The returned Scholar Inbox digest does not end on the requested date")
            if end is not None and (start_date, end_date) != (day, end):
                raise ValueError("The returned Scholar Inbox digest range differs from the requested range")
        elif (inbox_date(payload.get("from_date")), inbox_date(payload.get("to_date"))) != (start_date, end_date):
            raise ValueError("Scholar Inbox switched digest dates during pagination")
        if not page_rows and more:
            raise ValueError("The digest claims there are more results after an empty page")
        for item in page_rows:
            row = paper_record(item, len(rows) + 1)
            identifier = row["inbox_paper_id"]
            if identifier in seen:
                raise ValueError("Scholar Inbox returned a duplicate record across digest pages")
            seen.add(identifier)
            rows.append(row)
        if not more:
            break
    else:
        raise ValueError("Digest exceeded the page limit. Narrow the date range or raise --max-pages.")

    boundary = first.get("first_paper_id_below_decision_boundary")
    relevant = first.get("digest_papers")
    if type(relevant) is not int or not 0 <= relevant <= len(rows):
        raise ValueError("Digest ended before the reported number of recommendations")
    boundary_rank = next((row["rank"] for row in rows if row["inbox_paper_id"] == str(boundary)), None)
    total = first.get("total_papers")
    if isinstance(total, str) and total.isascii() and total.isdecimal():
        total = int(total)
    return {
        "schema_version": 1,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "from_date": start_date.isoformat(),
        "to_date": end_date.isoformat(),
        "prev_date": inbox_date(first["prev_date"]).isoformat() if first.get("prev_date") else None,
        "pages": page + 1,
        "total_papers_reported": total,
        "recommended_count": relevant,
        "first_below_boundary_rank": boundary_rank,
        "papers": rows,
    }


def interaction_pages(context, label, max_pages):
    seen = set()
    for page in range(max_pages):
        time.sleep(PAGE_DELAY)
        payload = read_api(context, "interactions", column="ranking_score", type=label, ascending=0,
                           **({"p": page} if page else {}))
        rows = payload.get("digest_df")
        more = payload.get("has_next")
        if (payload.get("success") is not True or not isinstance(rows, list)
                or type(more) is not bool or (not rows and more)):
            raise ValueError("Unexpected Scholar Inbox interaction page")
        for raw in rows:
            row = paper_record(raw, len(seen) + 1)
            identifier = row["inbox_paper_id"]
            if identifier in seen:
                raise ValueError("Duplicate Scholar Inbox interaction")
            seen.add(identifier)
            yield row, raw
        if not more:
            return
    raise ValueError("Scholar Inbox interactions exceeded the page limit")


def fetch_votes(context, *, max_pages=100):
    counts = read_api(context, "interactions/counts")
    if counts.get("success") is not True:
        raise ValueError("Could not read the Scholar Inbox interaction counts")
    votes = []
    seen = set()
    for label, vote, counter in (("positive", 1, "liked_count"), ("negative", -1, "disliked_count")):
        expected = counts.get(counter)
        if type(expected) is not int or expected < 0:
            raise ValueError("Invalid Scholar Inbox vote count")
        start = len(votes)
        for row, raw in interaction_pages(context, label, max_pages) if expected else ():
            identifier = row["inbox_paper_id"]
            if identifier in seen or raw.get("rating") != vote:
                raise ValueError("Conflicting positive and negative Scholar Inbox interaction")
            seen.add(identifier)
            votes.append({
                **{key: row[key] for key in ("inbox_paper_id", "arxiv_id", "arxiv_version", "title",
                                            "source", "publication_date", "digest_date", "category")},
                "abstract": raw.get("abstract"),
                "vote": vote,
            })
        if len(votes) - start != expected:
            raise ValueError("Scholar Inbox interaction count changed during collection")
    return votes


def collection_arxiv_ids(context):
    listing = read_api(context, "get_all_user_collections")
    collections = listing.get("collections")
    if listing.get("success") is not True or not isinstance(collections, list):
        raise ValueError("Could not read Scholar Inbox collections")
    collection_ids = {group["id"] for group in collections}
    if not collection_ids:
        return []
    contents = read_api(context, "get_collections", data={"collection_ids": sorted(collection_ids)})
    groups = contents.get("collections")
    if (contents.get("success") is not True or not isinstance(groups, list)
            or {group["id"] for group in groups} != collection_ids):
        raise ValueError("Could not read the selected Scholar Inbox collection contents")
    records = (paper_record(raw, 0) for group in groups for raw in group["papers"])
    return sorted({row["arxiv_id"] for row in records if row["arxiv_id"]})


def fetch_profile(context, *, max_pages=100):
    if not logged_in(context):
        raise ValueError("Scholar Inbox session expired or is absent. Sign in again through Chromium.")
    settings = read_api(context, "settings")
    if settings.get("success") is not True:
        raise ValueError("Could not read the Scholar Inbox settings")
    classifier = read_api(context, "settings/classifier")
    votes = fetch_votes(context, max_pages=max_pages)
    read_ids = {row["arxiv_id"] for row, _ in interaction_pages(context, "read", max_pages) if row["arxiv_id"]}
    return {
        "schema_version": 1,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "settings": {key: settings[key] for key in ("threshold", "arxiv_mode", "digest_flags", "user_categories")
                     if key in settings},
        "classifier_diagnostics": {
            key: classifier[key] for key in ("weights", "cases", "recommender_timestamp",
                                             "last_morning_routine_date", "show_plots")
            if key in classifier
        },
        "votes": votes,
        "read_arxiv_ids": sorted(read_ids),
        "collection_arxiv_ids": collection_arxiv_ids(context),
    }


def collect(context, args):
    if not logged_in(context):
        raise ValueError("Scholar Inbox session expired or is absent. Sign in again through Chromium.")
    days = args.date or [None]
    end = args.end
    for day in days:
        for offset in range(args.previous + 1):
            if day != days[0] or offset:
                time.sleep(PAGE_DELAY)
            digest = fetch_digest(context, day, end, max_pages=args.max_pages)
            name = digest["to_date"] if end is None else f"{digest['from_date']}_{digest['to_date']}"
            output = PRIVATE / "digests" / f"digest-{name}.json"
            save_json(output, digest)
            print(f"{output.relative_to(PROJECT)} ({len(digest['papers'])} papers, "
                  f"{digest['pages']} pages)", flush=True)
            if offset == args.previous or not digest["prev_date"]:
                break
            previous = date.fromisoformat(digest["prev_date"])
            if previous >= date.fromisoformat(digest["to_date"]):
                raise ValueError("Scholar Inbox returned a non-decreasing previous digest date")
            day = previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    sign_in = action.add_parser("import-session", help="Keep the Scholar Inbox state from a Playwright CLI export")
    sign_in.add_argument("state", type=Path)
    scrape = action.add_parser("fetch", help="Collect current or historical digests headlessly")
    scrape.add_argument("--date", action="append", type=date.fromisoformat, help="Digest end date (repeatable)")
    scrape.add_argument("--end", type=date.fromisoformat, help="Treat --date and --end as a date range")
    scrape.add_argument("--previous", type=int, default=0, help="Also collect this many previous digests")
    scrape.add_argument("--max-pages", type=int, default=100)
    profile = action.add_parser("profile", help="Export direct explicit votes and recommendation settings locally")
    profile.add_argument("--max-pages", type=int, default=100)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "import-session":
        try:
            state = scholar_state(json.loads(args.state.read_text(encoding="utf-8")))
            if not state["cookies"]:
                raise ValueError("The state file contains no Scholar Inbox cookies")
            save_json(AUTH, state)
        except (OSError, ValueError, TypeError, KeyError) as error:
            parser.exit(2, f"Cannot import Scholar Inbox session: {error}\n")
        print("Saved local Scholar Inbox authentication state.")
        return

    if args.max_pages < 1 or getattr(args, "previous", 0) < 0:
        parser.error("--max-pages must be positive and --previous cannot be negative")
    if args.action == "fetch" and args.end is not None:
        if len(args.date or []) != 1 or args.previous:
            parser.error("A date range requires exactly one --date and no --previous")
        if args.end <= args.date[0]:
            parser.error("Specify a nonempty date range")
    if not AUTH.is_file():
        parser.exit(2, "Sign in with Playwright CLI and run import-session first.\n")
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        parser.exit(2, "Install requirements-scholar-inbox.txt first.\n")
    try:
        with sync_playwright() as playwright:
            if args.action == "profile":
                from types import SimpleNamespace

                request = playwright.request.new_context(storage_state=AUTH)
                try:
                    snapshot = fetch_profile(SimpleNamespace(request=request), max_pages=args.max_pages)
                    output = PRIVATE / "profile.json"
                    save_json(output, snapshot)
                    print(f"Saved {len(snapshot['votes'])} explicit votes to {output.relative_to(PROJECT)}")
                finally:
                    request.dispose()
            else:
                browser = playwright.chromium.launch(headless=True)
                try:
                    collect(browser.new_context(storage_state=AUTH), args)
                finally:
                    browser.close()
    except (Error, OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"Scholar Inbox error: {error}\n")


if __name__ == "__main__":
    main()
