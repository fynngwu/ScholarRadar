"""Official conference schedules and proceedings. No inference from paper type or prestige."""

from collections import Counter
from datetime import date
import html
import json
import re
from urllib.request import urlopen

from scholarradar.prefilter import normalized


PROCEEDINGS = {
    ("ICLR", 2026): "https://proceedings.iclr.cc/paper_files/paper/2026",
    ("ICML", 2026): "https://proceedings.mlr.press/v306/",
    ("NeurIPS", 2025): "https://proceedings.neurips.cc/paper_files/paper/2025/vol38-main-conference",
}


def fetch(url):
    with urlopen(url, timeout=100) as response:
        return response.read().decode()


def paper_key(title, names):
    # Proceedings sometimes drop middle initials. Keep every author and the full title.
    authors = [normalized(re.sub(r"(?<= )\w\.(?= )", "", name)) for name in names]
    return (normalized(title), tuple(authors))


def official_index(venue, year, document):
    """Match PMLR by forum ID. NeurIPS also requires the full ordered author list."""
    if venue == "ICML":
        for block in document.split('<div class="paper">')[1:]:
            forum = re.search(r'openreview\.net/forum\?id=([\w-]+)', block)
            page = re.search(r'href="(https://proceedings\.mlr\.press/v\d+/[\w-]+\.html)"', block)
            if page and forum:
                pdf = re.search(r'href="(https://raw\.githubusercontent\.com/mlresearch/v\d+/main/assets/[\w-]+/[\w-]+\.pdf)"', block)
                yield forum[1], (page[1], pdf[1] if pdf else None)
    elif venue in {"NeurIPS", "ICLR"}:
        for path, title, authors in re.findall(
                r'href="(/paper_files/paper/\d+/hash/\w+-Abstract-Conference.html)">([^<]+)</a>\s*'
                r'<span class="paper-authors">([^<]+)</span>', document):
            page = f"https://proceedings.{venue.lower()}.cc" + path
            if f"/paper/{year}/" in path:
                yield paper_key(html.unescape(title), html.unescape(authors).split(", ")), (
                    page, page.replace("/hash/", "/file/").replace("-Abstract-Conference.html", "-Paper-Conference.pdf"))


def submissions(venue, year, schedule, abstracts, index, checked):
    group = f"https://openreview.net/group?id={venue}.cc/{year}/Conference"
    for row in schedule:
        if row.get("sourceurl") != group:
            continue
        forum = re.fullmatch(r"https://openreview\.net/forum\?id=([\w-]+)", row.get("paper_url") or "")
        if not forum:
            continue
        decision = (row.get("decision") or "").lower()
        status = next((state for prefix, state in (("accept", "accepted"), ("reject", "rejected"),
                                                   ("withdraw", "withdrawn"), ("desk reject", "rejected"))
                       if decision.startswith(prefix)), None)
        if not status:
            continue
        authors = [{"name": a["fullname"], "affiliations": [a["institution"]] if a.get("institution") else []}
                   for a in row["authors"]]
        title = html.unescape(row["name"])
        key = forum[1] if venue == "ICML" else paper_key(title, [a["name"] for a in authors])
        page, pdf = index.get(key, (None, None))
        form = next((x for x in ("Spotlight", "Oral", "Poster") if x.lower() in decision), row.get("eventtype"))
        url = f'https://{venue.lower()}.cc' + row["virtualsite_url"]
        event = dict(venue=venue, year=year, track="Main", presentation=form, status=status,
                     submission_id=forum[1], evidence_url=url, checked_at=checked)
        events = [event]
        version = str(year)
        if page and status == "accepted":
            version += ":published"
            events.append(dict(event, status="published", evidence_url=page))
        yield {"paper_id": "openreview:" + forum[1], "version": version, "title": title,
               "abstract": row.get("abstract") or abstracts.get(str(row["id"])) or "",
               "url": page or forum[0], "pdf_url": pdf or "https://openreview.net/pdf?id=" + forum[1],
               "authors": authors, "year": year, "published_at": (row.get("starttime") or "")[:10],
               "events": events}


def download(venue, year, get=fetch):
    base = f"https://{venue.lower()}.cc/static/virtual/data/{venue.lower()}-{year}-"
    schedule = json.loads(get(base + "orals-posters.json"))["results"]
    abstracts = {} if venue == "NeurIPS" else json.loads(get(base + "abstracts.json"))
    index = {}
    if source := PROCEEDINGS.get((venue, year)):
        entries = list(official_index(venue, year, get(source)))
        counts = Counter(k for k, _ in entries)
        index = {k: v for k, v in entries if counts[k] == 1}
    records = list(submissions(venue, year, schedule, abstracts, index, date.today().isoformat()))
    if not any(r["abstract"] for r in records):
        raise ValueError(f"{venue} {year}: empty main track")
    return records


def initialize(store):
    store.executescript("""
        CREATE TABLE IF NOT EXISTS versions(
          work_id TEXT NOT NULL, paper_id TEXT, version TEXT, submission_id TEXT NOT NULL,
          data TEXT NOT NULL, PRIMARY KEY(paper_id,version));
        CREATE TABLE IF NOT EXISTS publication_events(
          work_id TEXT NOT NULL, submission_id TEXT, venue TEXT, year INTEGER, track TEXT,
          presentation TEXT, status TEXT, evidence_url TEXT, checked_at TEXT,
          PRIMARY KEY(submission_id,venue,year,track,status,evidence_url));
        CREATE TABLE IF NOT EXISTS sync(venue TEXT, year INTEGER, checked_at TEXT,
          PRIMARY KEY(venue,year));
    """)


def record(store, paper, *, work_id=None):
    """Only explicit identifiers join submissions. Retain prior decisions across updates."""
    pid = paper["paper_id"]
    key = work_id or pid
    data = json.dumps({k: v for k, v in paper.items() if k != "events"}, ensure_ascii=False)
    store.execute("INSERT OR REPLACE INTO versions VALUES(?,?,?,?,?)",
                  (key, pid, paper["version"], paper["events"][0]["submission_id"], data))
    for event in paper["events"]:
        store.execute("""INSERT OR REPLACE INTO publication_events VALUES(
            :work_id,:submission_id,:venue,:year,:track,:presentation,:status,:evidence_url,:checked_at)""",
                      dict(event, work_id=key))


def refresh(store, conferences, *, get=fetch):
    errors = []
    for venue, years in conferences.items():
        for year in years:
            if store.execute("SELECT 1 FROM sync WHERE venue=? AND year=? AND checked_at>=date('now','-6 day')",
                             (venue, year)).fetchone():
                continue
            try:
                records = download(venue, year, get)
                with store:
                    for paper in records:
                        record(store, paper)
                    store.execute("INSERT OR REPLACE INTO sync VALUES(?,?,date('now'))", (venue, year))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append({"venue": venue, "year": year, "error": str(exc)})
    return errors
