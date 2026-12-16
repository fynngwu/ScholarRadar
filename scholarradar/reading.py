"""Manage explicit reading choices and reuse the daily readers for selected papers."""

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import date
from hashlib import sha256
import json
from urllib.parse import unquote, urlencode, urlsplit
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path

from scholarradar.batch import Paper, run_batch
from scholarradar.catalog import find_papers, sync_catalog
from scholarradar.daily import ATOM_API, download
from scholarradar.fulltext import MAX_PDF_BYTES, load_fulltext, pdf_path
from scholarradar.historical import SELECT, _work, identity
from scholarradar.knowledge import MAX_DEEP_READS, fulltext_results, read_deep, synthesize_day
from scholarradar.metadata import ID, openalex_request, read_atom
from scholarradar.pipeline import _read, latest_checkpoint, rough_checkpoint
from scholarradar.prefilter import PROFILE


@contextmanager
def _store(root):
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "reading.sqlite3")) as store:
        store.execute("""CREATE TABLE IF NOT EXISTS reading (
            paper_id TEXT NOT NULL, version TEXT NOT NULL, paper TEXT NOT NULL,
            imported INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0,
            saved INTEGER NOT NULL DEFAULT 0, depth TEXT NOT NULL DEFAULT 'rough',
            include_ideas INTEGER NOT NULL DEFAULT 0, rough TEXT, deep_run TEXT,
            PRIMARY KEY (paper_id, version))""")
        yield store


def reading_list(root):
    if not (root / "reading.sqlite3").is_file():
        return []
    with _store(root) as store:
        rows = store.execute("SELECT paper, imported, skipped, saved, depth, include_ideas, rough, deep_run FROM reading")
        return [{**json.loads(paper), "imported": bool(imported), "skipped": bool(skipped), "saved": bool(saved),
                 "depth": depth, "include_ideas": bool(include), "reading": json.loads(rough) if rough else None,
                 "deep_run": deep_run} for paper, imported, skipped, saved, depth, include, rough, deep_run in rows]


def _key(paper):
    return paper["paper_id"], str(paper["version"])


def choices(root, papers):
    items = {_key(row): row for row in reading_list(root)}
    fields = ("imported", "skipped", "saved", "depth", "include_ideas", "deep_run")
    return [{**paper, **{key: item[key] for key in fields},
             "reading": item["reading"] or paper.get("reading")} if (item := items.get(_key(paper))) else paper
            for paper in papers]


def skipped_papers(root):
    return {_key(row) for row in reading_list(root) if row["skipped"]}


def ranked_papers(root):
    # A re-ranked release may coexist with a frozen report for another profile.
    for directory in sorted(root.glob("????-??-??"), reverse=True):
        release = directory.name
        replay = directory / PROFILE / "rough.json"
        if replay.is_file():
            day = _read(replay)
        else:
            path = directory / "metadata.json"
            if not path.is_file():
                continue
            metadata = _read(path)
            if metadata.get("profile", "aad") != PROFILE:
                continue
            day = rough_checkpoint(directory)
            if not day or day.get("manual_only"):
                break
        return [{**row, "source": source, "publication_date": release}
                for source, rows in (("frontier", day["papers"]), ("historical", day.get("historical_papers", [])))
                for row in rows if row.get("selection")]
    else:
        return []
    originals = {_key(row): row for row in metadata["papers"]}
    frontier = [{**originals[_key(row)], **row, "source": "frontier",
                 "url": f"https://arxiv.org/abs/{row['paper_id']}v{row['version']}"}
                for row in metadata["selection"]["papers"] if row.get("selection")]
    path = root / release / "historical-selection.json"
    historical = [{**row, "source": "historical"} for row in _read(path)["papers"]] if path.is_file() else []
    return [{**row, "publication_date": release} for row in (*frontier, *historical)]


def resolve_papers(root, keys):
    keys = list(dict.fromkeys(keys))
    found = {_key(row): row for row in (*ranked_papers(root), *reading_list(root))}
    missing = [key for key in keys if key not in found]
    if missing:
        found.update(find_papers(sync_catalog(root), missing))
    if any(key not in found for key in keys):
        raise ValueError("部分论文版本已不在推荐或归档中")
    return [found[key] for key in keys]


def _upsert(store, paper):
    store.execute("INSERT OR IGNORE INTO reading(paper_id, version, paper) VALUES (?, ?, ?)",
                  (*_key(paper), json.dumps(paper, ensure_ascii=False)))


def update_choices(root, keys, action):
    column, value = {"skip": ("skipped", 1), "restore": ("skipped", 0),
                     "save": ("saved", 1), "unsave": ("saved", 0)}[action]
    papers = resolve_papers(root, keys)
    with _store(root) as store, store:
        for paper in papers:
            _upsert(store, paper)
            store.execute(f"UPDATE reading SET {column}=? WHERE paper_id=? AND version=?", (value, *_key(paper)))
    return {"count": len(papers)}


def _add(root, paper, depth, include_ideas):
    paper["publication_date"] = latest_checkpoint(root, "source.json") or date.today().isoformat()
    with _store(root) as store, store:
        _upsert(store, paper)
        store.execute("UPDATE reading SET imported=1, depth=?, include_ideas=? WHERE paper_id=? AND version=?",
                      (depth, include_ideas, *_key(paper)))
    return choices(root, [paper])[0]


def add_reference(root, reference, depth, include_ideas):
    value = reference.strip()
    url = urlsplit(value)
    if url.hostname in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        parts = unquote(url.path).strip("/").split("/", 1)
        if len(parts) == 2 and parts[0] in {"abs", "pdf", "html"}:
            value = parts[1].removesuffix(".pdf")
    if match := ID.fullmatch(value):
        query = urlencode({"id_list": value, "max_results": 1})
        rows = read_atom(download(f"{ATOM_API}?{query}"))
        paper = next((row for row in rows if row["paper_id"] == match["id"] and
                      (not match["version"] or row["version"] == match["version"])), None)
        if not paper:
            raise ValueError("arXiv 没有返回该论文版本")
        paper["url"] = f"https://arxiv.org/abs/{paper['paper_id']}v{paper['version']}"
    elif (doi := identity(value)) and (doi.startswith("doi:") or ID.fullmatch(doi)):
        canonical = doi.removeprefix("doi:") if doi.startswith("doi:") else f"10.48550/arxiv.{doi}"
        works = openalex_request("works", {"filter": f"doi:{canonical}", "per_page": 2, "select": SELECT})["results"]
        if len(works) != 1 or not (paper := _work(works[0])) or paper["retracted"]:
            raise ValueError("OpenAlex 没有返回唯一可用的 DOI 记录")
        paper["version"] = "openalex"
    else:
        raise ValueError("请输入 arXiv ID、arXiv 链接或 DOI")
    return _add(root, paper, depth, include_ideas)


def add_pdf(root, content, title, depth, include_ideas):
    if not 0 < len(content) <= MAX_PDF_BYTES or not content.startswith(b"%PDF-"):
        raise ValueError("请选择不超过 32 MiB 的 PDF")
    paper = {"paper_id": "pdf:" + sha256(content).hexdigest(), "version": "1",
             "title": title.strip() or "本地 PDF", "abstract": ""}
    path = pdf_path(root, *_key(paper))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        text = load_fulltext(root, paper)
    else:
        with TemporaryDirectory(dir=path.parent) as staging:
            temporary_root = Path(staging)
            temporary_pdf = pdf_path(temporary_root, *_key(paper))
            temporary_pdf.parent.mkdir()
            temporary_pdf.write_bytes(content)
            text = load_fulltext(temporary_root, paper)
            temporary_pdf.replace(path)
    paper["abstract"] = text["pages"][0]["text"]
    return _add(root, paper, depth, include_ideas)


def run_selected(root, stage, keys, include_ideas, progress):
    papers = [row for row in resolve_papers(root, keys) if not row.get("skipped")]
    if not papers:
        raise ValueError("请先选择至少一篇未跳过的论文")
    if len({paper["paper_id"] for paper in papers}) != len(papers):
        raise ValueError("一次运行每篇论文只可选择一个版本")
    database = root / "analysis.sqlite3"
    with _store(root) as store, store:
        for paper in papers:
            _upsert(store, paper)
    progress("rough_reading" if stage == "rough" else "deep")
    if stage == "rough":
        inputs = [Paper(*_key(row), row["title"], row["abstract"]) for row in papers if row.get("abstract")]
        results = run_batch(inputs, database, retry_limit=1)["papers"] if inputs else []
        with _store(root) as store, store:
            for row in results:
                store.execute("UPDATE reading SET rough=? WHERE paper_id=? AND version=?",
                              (json.dumps(row, ensure_ascii=False), *_key(row)))
        completed = sum(row["status"] == "completed" for row in results)
    else:
        results = {key: fulltext_results(root, key) for key in {row["deep_run"] for row in papers if row.get("deep_run")}}
        reused = [row for row in papers if row["paper_id"] in results.get(row.get("deep_run"), {})]
        if include_ideas is not None:
            with _store(root) as store, store:
                store.executemany("UPDATE reading SET include_ideas=? WHERE paper_id=? AND version=?",
                                  [(include_ideas, *_key(row)) for row in reused])
        completed = len(reused)
        reused_keys = set(map(_key, reused))
        pending = defaultdict(list)
        for row in papers:
            if _key(row) not in reused_keys:
                pending[row.get("deep_run"), row["publication_date"]].append(row)
        groups = ((key, release, rows[offset:offset + MAX_DEEP_READS]) for (key, release), rows in pending.items()
                  for offset in range(0, len(rows), MAX_DEEP_READS))
        for key, release, group in groups:
            work_key = key or "selected:" + sha256(json.dumps(sorted(map(_key, group))).encode()).hexdigest()[:24]
            ids = [row["paper_id"] for row in group]
            with _store(root) as store, store:
                plan = [item for item, in store.execute(
                    "SELECT paper_id FROM reading WHERE deep_run=?", (key,))] if key else ids
                store.executemany("UPDATE reading SET depth='deep', deep_run=?, include_ideas=? "
                                  "WHERE paper_id=? AND version=?",
                                  ((work_key, include_ideas if include_ideas is not None else row.get("include_ideas", False),
                                    *_key(row)) for row in group))
            read_deep(root, {"publication_date": release, "papers": group}, picked=plan, run_key=work_key, allowed_ids=set(ids))
            completed += len(fulltext_results(root, work_key).keys() & ids)
    return {"chosen": len(papers), "completed": completed, "partial": completed != len(papers)}


def synthesize_selected(root, release=None, keys=()):
    groups = {}
    for row in reading_list(root):
        if (row["deep_run"] and row["include_ideas"] and not row["skipped"]
                and (release is None or row["publication_date"] == release) and (not keys or _key(row) in keys)):
            groups.setdefault(row["deep_run"], []).append(row)
    pending = 0
    for group, papers in groups.items():
        synthesize_day(root, {"publication_date": papers[0]["publication_date"], "papers": papers},
                      deep_limit=len(papers), run_key=group, allowed_ids={row["paper_id"] for row in papers})
        results = fulltext_results(root, group)
        pending += sum(results.get(row["paper_id"], {}).get("status") != "integrated" for row in papers)
    return {"manual_groups": len(groups), "pending": pending}


def selected_readings(root, release=None):
    rows = [row for row in reading_list(root) if release is None or row["publication_date"] == release]
    results = {key: fulltext_results(root, key) for key in {row["deep_run"] for row in rows if row["deep_run"]}}
    return [{**row, "deep_result": results.get(row["deep_run"], {}).get(row["paper_id"])} for row in rows]
