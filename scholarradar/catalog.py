"""A rebuildable SQLite FTS5 index of the published daily snapshots."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3

from scholarradar.prefilter import tokens


SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_days (
    publication_date TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    statistics TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_papers (
    id INTEGER PRIMARY KEY,
    publication_date TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    version TEXT NOT NULL,
    source TEXT NOT NULL,
    priority REAL NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE(publication_date, paper_id, version, source)
);
CREATE INDEX IF NOT EXISTS catalog_identity
    ON catalog_papers(paper_id, version, publication_date DESC, source);
CREATE VIRTUAL TABLE IF NOT EXISTS paper_search USING fts5 (
    title, abstract, metadata, tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS delete_search AFTER DELETE ON catalog_papers
BEGIN
    DELETE FROM paper_search WHERE rowid = old.id;
END;
"""


def compatible_day(day):
    """Fill fields absent from older frontier-only archives."""
    stats = day["statistics"]
    stats.setdefault("historical_selected", 0)
    stats.setdefault("historical_completed", 0)
    stats.setdefault("frontier_completed", stats.get("completed_count", 0))
    day.setdefault("historical_papers", [])
    return day


def _payload(paper, date, source):
    reading = (paper.get("reading") or {}).get("result") or {}
    authors = [author.get("name", "") if isinstance(author, dict) else str(author)
               for author in paper.get("authors", [])]
    institutions = [item.get("name", "") for item in paper.get("institutions", [])]
    metadata = " ".join([paper["paper_id"], *paper.get("aliases", []), *authors, *institutions,
                         *paper.get("categories", []), reading.get("summary") or "", reading.get("mechanism") or ""])
    payload = {**paper, "publication_date": date, "source": source}
    return json.dumps(payload, ensure_ascii=False), metadata


def sync_catalog(root):
    """Index each immutable archive revision once, including pre-V1 archives."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    database = root / "catalog.sqlite3"
    with closing(sqlite3.connect(database, timeout=30)) as store:
        store.executescript(SCHEMA)
        with store:
            store.execute("BEGIN IMMEDIATE")
            known = dict(store.execute("SELECT publication_date, fingerprint FROM catalog_days"))
            present = set()
            for path in sorted(root.glob("????-??-??/day.json")):
                date = path.parent.name
                try:
                    stat = path.stat()
                    fingerprint = f"{stat.st_mtime_ns}:{stat.st_size}:{stat.st_ino}"
                    if known.get(date) == fingerprint:
                        present.add(date)
                        continue
                    day = compatible_day(json.loads(path.read_text(encoding="utf-8")))
                except FileNotFoundError:
                    continue
                present.add(date)
                store.execute("DELETE FROM catalog_papers WHERE publication_date = ?", (date,))
                store.execute("INSERT OR REPLACE INTO catalog_days VALUES (?, ?, ?)",
                              (date, fingerprint, json.dumps(day["statistics"], ensure_ascii=False)))
                for source, papers in (("frontier", day["papers"]), ("historical", day["historical_papers"])):
                    for paper in papers:
                        payload, metadata = _payload(paper, date, source)
                        row = store.execute("""
                            INSERT INTO catalog_papers (publication_date, paper_id, version, source, priority, payload)
                            VALUES (?, ?, ?, ?, ?, ?)
                        """, (date, paper["paper_id"], str(paper["version"]), source, paper.get("score", 0), payload))
                        store.execute("INSERT INTO paper_search (rowid, title, abstract, metadata) VALUES (?, ?, ?, ?)",
                                      (row.lastrowid, paper["title"], paper.get("abstract", ""), metadata))
            for date in known.keys() - present:
                store.execute("DELETE FROM catalog_papers WHERE publication_date = ?", (date,))
                store.execute("DELETE FROM catalog_days WHERE publication_date = ?", (date,))
    return database


def list_days(database):
    with closing(sqlite3.connect(database)) as store:
        rows = store.execute("SELECT publication_date, statistics FROM catalog_days ORDER BY publication_date DESC")
        return [{"publication_date": date, **json.loads(stats)} for date, stats in rows]


def search_papers(database, *, query="", source="all", limit=20, offset=0, exclude=()):
    if source not in {"all", "frontier", "historical"}:
        raise ValueError("Unknown paper source")
    terms = list(dict.fromkeys(tokens(query)))[:16]
    if query.strip() and not terms:
        return [], 0
    conditions = []
    parameters = []
    tables = "catalog_papers AS paper"
    order = "paper.publication_date DESC, paper.priority DESC, paper.paper_id, paper.version"
    if terms:
        tables += " JOIN paper_search ON paper_search.rowid = paper.id"
        conditions.append("paper_search MATCH ?")
        parameters.append(" AND ".join(f'"{term}"*' for term in terms))
        order = "bm25(paper_search, 6, 1, 2), " + order
    source_filter = ""
    if source != "all":
        conditions.append("paper.source = ?")
        parameters.append(source)
        source_filter = "AND newer.source = paper.source"
    conditions.append(f"""NOT EXISTS (
        SELECT 1 FROM catalog_papers AS newer
        WHERE newer.paper_id = paper.paper_id AND newer.version = paper.version {source_filter}
          AND (newer.publication_date, newer.id) > (paper.publication_date, paper.id)
    )""")
    if exclude:
        conditions.append("paper.paper_id NOT IN (SELECT value FROM json_each(?))")
        parameters.append(json.dumps(list(exclude)))
    where = " AND ".join(conditions)
    with closing(sqlite3.connect(database)) as store:
        store.execute("BEGIN")
        total = store.execute(f"SELECT COUNT(*) FROM {tables} WHERE {where}", parameters).fetchone()[0]
        rows = store.execute(f"SELECT paper.payload FROM {tables} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                             [*parameters, limit, offset])
        return [json.loads(payload) for payload, in rows], total


def find_papers(database, identities):
    """Look up requested paper IDs and optional versions in one read snapshot."""
    found = {}
    with closing(sqlite3.connect(database)) as store:
        store.execute("BEGIN")
        for paper_id, version in identities:
            row = store.execute("""
                SELECT payload FROM catalog_papers WHERE paper_id = ? AND version = COALESCE(?, version)
                ORDER BY CAST(version AS INTEGER) DESC, publication_date DESC LIMIT 1
            """, (paper_id, version)).fetchone()
            if row:
                found[paper_id, version] = json.loads(row[0])
    return found
