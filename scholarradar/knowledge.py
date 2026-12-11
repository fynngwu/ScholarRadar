"""Consolidate evidence-backed research ideas from a day's completed readings."""

from collections import Counter, deque
from contextlib import closing, contextmanager
from datetime import date
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError, URLError

from scholarradar.batch import DEFAULT_TIMEOUT, STOP_ERRORS, Paper, read_attempts, run_batch
from scholarradar.fulltext import FullTextUnavailable, load_fulltext
from scholarradar.metadata import ID


MAX_DEEP_READS = 3
MAX_FALLBACK_PDFS = 2
MAX_EVIDENCE_FAILURES = 2
MAX_RELATED_IDEAS = 12
SUMMARY_EVIDENCE = 8
WORD = re.compile(r"[^\W_]+", re.UNICODE)
NEW_KEY = re.compile(r"new-[1-9][0-9]?\Z")
IDEA_ORDER = "json_extract(payload, '$.importance') DESC, json_extract(payload, '$.updated_on') DESC, id"

SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS knowledge_runs (
    publication_date TEXT PRIMARY KEY,
    plan TEXT NOT NULL,
    report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deep_readings (
    publication_date TEXT NOT NULL REFERENCES knowledge_runs(publication_date),
    paper_id TEXT NOT NULL,
    status TEXT NOT NULL,
    result TEXT,
    PRIMARY KEY (publication_date, paper_id)
);
CREATE TABLE IF NOT EXISTS ideas (
    id TEXT PRIMARY KEY,
    active INTEGER NOT NULL DEFAULT 1,
    payload TEXT NOT NULL,
    successors TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS idea_evidence (
    idea_id TEXT NOT NULL REFERENCES ideas(id),
    evidence_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (idea_id, evidence_id)
);
CREATE TABLE IF NOT EXISTS idea_revisions (
    revision INTEGER PRIMARY KEY,
    idea_id TEXT NOT NULL REFERENCES ideas(id),
    publication_date TEXT NOT NULL,
    previous TEXT NOT NULL,
    successors TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inspirations (
    id TEXT PRIMARY KEY,
    title_key TEXT UNIQUE NOT NULL,
    hypothesis_key TEXT UNIQUE NOT NULL,
    payload TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS ideas_fts USING fts5(
    idea_id UNINDEXED, title, text, tokenize='unicode61 remove_diacritics 2'
);
COMMIT;
"""


def _text(maximum=400, minimum=1):
    return {"type": "string", "minLength": minimum, "maxLength": maximum}


def _array(item, maximum, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


IDEA_FIELDS = dict(
    title=_text(100), summary=_text(400), principle=_text(650), category=_text(90),
    aliases=_array(_text(100), 8), conditions=_array(_text(170), 4),
    complexity=_text(280, 0), limitations=_array(_text(170), 4),
    importance={"type": "integer", "minimum": 1, "maximum": 5},
)
DEEP_SCHEMA = _object(ideas=_array(_object(
    **IDEA_FIELDS, evidence=_array(_object(page={"type": "integer", "minimum": 1}, quote=_text(210, 20)), 1, 1),
), 2))
SYNTHESIS_SCHEMA = _object(
    edits=_array(_object(**IDEA_FIELDS, key=_text(24), prior_ids=_array(_text(24), MAX_RELATED_IDEAS),
                         candidate_ids=_array(_text(24), 2 * MAX_DEEP_READS), related_keys=_array(_text(24), 8)), 10),
    discarded=_array(_object(candidate_id=_text(24), reason=_text(160)), 2 * MAX_DEEP_READS),
    inspirations=_array(_object(title=_text(110), hypothesis=_text(360), idea_keys=_array(_text(24), 4, 2),
                                design=_text(460), baseline=_text(200), metric=_text(150),
                                falsification=_text(260)), 2),
)

DEEP_TASK = """Read the page-addressed PDF text in `method_text`. Extract at most two independently reusable
mathematical ideas, algorithmic mechanisms, data structures or computing techniques. Prioritize a precise operation
and invariant, bound or performance mechanism over broad application claims. Describe the principle, applicable
conditions, complexity or speed gain when supported, and limitations. Use an empty complexity when undocumented.
Use category as a concise hierarchy such as 组合优化 / 局部搜索. Rank importance from 1 (narrow) to 5 (broad or foundational).
Write prose in Simplified Chinese. Keep established names and genuine cross-field aliases in their original forms.
For each idea, copy one contiguous phrase of 8 to 22 words directly from a numbered PDF body's page. Preserve case
and punctuation and prefer ordinary prose without mathematical typesetting or hyphenation. Use a statement that
supports the specific mechanism. Return ideas=[] when the body text does not support a transferable idea."""

SYNTHESIS_TASK = """The input is a dated collection of verified research evidence and a shortlist from an existing
mathematical idea database. Consolidate around reusable mechanisms. Prefer retaining the existing idea ID for
synonyms, corrections and evidence additions. Abstract the shared principle, place it in a meaningful category
hierarchy, split an overbroad idea only when the components have distinct mechanisms, and combine genuinely
equivalent ideas. Keep descriptions compact and prioritize broadly useful ideas. Do not generalize empirical
speedups to asymptotic improvements or transfer a guarantee beyond its conditions. Keep mathematical details,
complexity, limitations and cross-domain aliases if the supporting evidence justifies them. Write in Simplified Chinese
and retain original mathematical names. Importance ranges from 1 (narrow) to 5 (broad or foundational).
For each edit choose an existing ID or new-1, new-2, etc. `prior_ids` lists the existing ideas whose evidence
belongs to the resulting mechanism, including its own ID when updating. An existing ID listed in prior_ids without
its own edit will be superseded, so do this only in a true merge or split. `candidate_ids` is the list of new evidence
supporting this edit. Each candidate must appear in at least one edit or exactly one discarded item with a reason.
Do not rewrite supplied evidence or invent IDs. Keep distinct mechanisms separate and use related_keys to link their
known IDs when the link would help a researcher navigate. Add at most two genuinely different, falsifiable transfer
or combination hypotheses, each built from at least two active idea keys. Specify the target problem and measurable
prediction, proposed controlled experiment, meaningful baseline, metric, and concrete outcome that would falsify
the prediction. Omit inspirations if the links are superficial, prior hypotheses already cover them, or an experiment
cannot distinguish success from failure. The proposals are hypotheses, not established findings."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _key(prefix, value):
    return f"{prefix}{sha256(_json(value).encode()).hexdigest()[:16]}"


def _database(root):
    return Path(root) / "knowledge.sqlite3"


@contextmanager
def _reader(root):
    path = _database(root)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path)) as store:
        ready = store.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ideas'").fetchone()
        yield store if ready else None


def _select_papers(day, limit, excluded):
    def eligible(row):
        reading = (row.get("reading") or {}).get("result") or {}
        return row["paper_id"] not in excluded and bool(reading.get("mechanism") and reading.get("evidence"))

    papers = [row for row in day["papers"] if eligible(row)]
    by_id = {row["paper_id"]: row for row in papers}
    featured = [by_id[key] for key in day.get("featured_paper_ids", []) if key in by_id]
    historical = [row for row in day.get("historical_papers", []) if eligible(row)]
    historical.sort(key=lambda row: ID.fullmatch(row["paper_id"]) is None)
    picks = [*featured[:1], *historical[:1], *featured[1:], *papers, *historical]
    return list(dict.fromkeys(paper["paper_id"] for paper in picks))[:limit]


def _valid_quotes(result, paper, source):
    pages = {page["page"]: page["text"] for page in source["pages"]}
    abstract = " ".join(paper["abstract"].split())
    title = " ".join(paper["title"].split())
    for idea in result["ideas"]:
        if not _has_text(idea, ("title", "summary", "principle", "category")):
            return False
        quotes = idea["evidence"]
        if any(quote["quote"] != quote["quote"].strip() or len(quote["quote"].split()) > 25
               or quote["quote"] not in pages.get(quote["page"], "") for quote in quotes):
            return False
        if not any(quote["quote"] not in abstract and quote["quote"] not in title for quote in quotes):
            return False
    return True


def _has_text(row, fields):
    return all(row[field].strip() for field in fields)


def _error(report, code, paper_id=None, detail=None):
    issue = {"code": code}
    if paper_id:
        issue["paper_id"] = paper_id
    if detail:
        issue["detail"] = detail
    report["errors"].append(issue)


def _record_attempts(report, stage, batch):
    for attempt in batch["attempts"]:
        report["call_ids"].append(attempt["call_id"])
    stage_errors = {issue["code"] for attempt in batch["attempts"] for issue in attempt["errors"]}
    if batch["pending_paper_ids"]:
        for code in sorted(stage_errors):
            _error(report, code, detail=stage)
    return bool(STOP_ERRORS.intersection(stage_errors))


def _mark_unavailable(store, publication_date, paper_id, report, reason, reserve, *, code="fulltext_unavailable"):
    _error(report, code, paper_id, reason)
    replacement = next(reserve, None)
    with store:
        store.execute("UPDATE deep_readings SET status = 'unavailable', result = ? "
                      "WHERE publication_date = ? AND paper_id = ?",
                      (_json({"detail": reason}), publication_date, paper_id))
        if replacement:
            store.execute("UPDATE deep_readings SET status = 'pending' WHERE publication_date = ? AND paper_id = ?",
                          (publication_date, replacement["paper_id"]))
    return replacement


def _evidence_failures(attempts):
    return Counter(issue["paper_id"] for attempt in attempts for issue in attempt["errors"]
                   if issue["code"] == "unverified_evidence" and issue.get("paper_id"))


def _deep_read(store, root, run_key, publication_date, papers, pending, reserves, report, timeout, eligible):
    sources = {}
    inputs = []
    retry_counts = report.setdefault("deep_retry_counts", {})
    failures = Counter(report.get("deep_evidence_failures", {}))
    if "deep_evidence_failures" not in report and (previous := set(report["call_ids"])):
        attempts = read_attempts(root / "analysis.sqlite3", after_id=min(previous) - 1)
        failures.update(_evidence_failures(attempt for attempt in attempts if attempt["call_id"] in previous))
    queue = deque(sorted(pending, key=lambda key: retry_counts.get(key, 0)))
    reserve = iter(papers[key] for key in reserves)
    while queue:
        paper = papers[queue.popleft()]
        paper_id = paper["paper_id"]
        if paper_id not in eligible:
            continue
        if failures[paper_id] >= MAX_EVIDENCE_FAILURES:
            replacement = _mark_unavailable(store, run_key, paper_id, report,
                                            "Repeated failures to verify PDF evidence", reserve,
                                            code="pdf_evidence_retry_exhausted")
            if replacement:
                queue.append(replacement["paper_id"])
            continue
        try:
            source = load_fulltext(root, paper)
        except FullTextUnavailable as error:
            replacement = _mark_unavailable(store, run_key, paper_id, report, str(error), reserve)
            if replacement:
                queue.append(replacement["paper_id"])
            continue
        except HTTPError as error:
            if error.code in (403, 404, 410):
                replacement = _mark_unavailable(store, run_key, paper_id, report, f"PDF HTTP {error.code}", reserve)
                if replacement:
                    queue.append(replacement["paper_id"])
            else:
                _error(report, "fulltext_download_failed", paper_id, f"HTTP {error.code}")
            continue
        except FileNotFoundError:
            _error(report, "pdftotext_missing", paper_id)
            continue
        except (OSError, URLError, ValueError) as error:
            _error(report, "fulltext_download_failed", paper_id, type(error).__name__)
            continue
        sources[paper_id] = source
        inputs.append(Paper(paper_id, str(paper["version"]), paper["title"], paper["abstract"],
                            _json(source["pages"])))
    if not inputs:
        return False

    batch = run_batch(inputs, root / "analysis.sqlite3", task=DEEP_TASK, result_schema=DEEP_SCHEMA,
                      batch_size=len(inputs), timeout=timeout, retry_limit=1,
                      accept_result=lambda paper, result: _valid_quotes(result, papers[paper.paper_id],
                                                                       sources[paper.paper_id]))
    failures.update(_evidence_failures(batch["attempts"]))
    report["deep_evidence_failures"] = dict(failures)
    for attempt in batch["attempts"]:
        if attempt.get("phase") == "retry":
            for key in attempt["pending_paper_ids"]:
                retry_counts[key] = retry_counts.get(key, 0) + 1
    paused = _record_attempts(report, "deep_reading", batch)
    with store:
        for row in batch["papers"]:
            if row["result"] is None:
                continue
            paper_id = row["paper_id"]
            paper = papers[paper_id]
            source = sources[paper_id]
            evidence = {"paper_id": paper_id, "version": paper["version"], "title": paper["title"],
                        "url": source["url"], "pdf_sha256": source["sha256"], "publication_date": publication_date}
            ideas = [{**idea, "evidence": [{**quote, **evidence} for quote in idea["evidence"]]}
                     for idea in row["result"]["ideas"]]
            store.execute("UPDATE deep_readings SET status = 'read', result = ? "
                          "WHERE publication_date = ? AND paper_id = ?",
                          (_json({"ideas": ideas, "call_id": row["call_id"]}), run_key, paper_id))
        _save_report(store, run_key, report)
    exhausted = [key for key in batch["pending_paper_ids"] if failures[key] >= MAX_EVIDENCE_FAILURES]
    if exhausted and not paused:
        remaining = [row["paper_id"] for row in reserve]
        return _deep_read(store, root, run_key, publication_date, papers, exhausted, remaining, report, timeout, eligible)
    return paused


def _fts_phrase(tokens, joiner):
    return joiner.join(f'"{token}"' for token in tokens)


def _related_ideas(store, candidates):
    terms = dict.fromkeys(word.casefold() for candidate in candidates.values()
                          for field in (candidate["title"], candidate["category"], *candidate["aliases"])
                          for word in WORD.findall(field) if len(word) >= 3)
    matched = []
    if terms:
        matched = store.execute("SELECT idea_id FROM ideas_fts WHERE ideas_fts MATCH ? ORDER BY rank, idea_id LIMIT ?",
                                (_fts_phrase(list(terms)[:32], " OR "), MAX_RELATED_IDEAS - 3)).fetchall()
    high_priority = store.execute(f"SELECT id FROM ideas WHERE active = 1 ORDER BY {IDEA_ORDER} LIMIT ?",
                                  (MAX_RELATED_IDEAS,)).fetchall()
    keys = list(dict.fromkeys(key for key, in (*matched, *high_priority)))[:MAX_RELATED_IDEAS]
    result = {}
    for key in keys:
        idea = json.loads(store.execute("SELECT payload FROM ideas WHERE id = ?", (key,)).fetchone()[0])
        idea["evidence"] = _read_evidence(store, key, limit=2)
        result[key] = idea
    return result


def _valid_synthesis(result, candidates, prior):
    edits = {edit["key"]: edit for edit in result["edits"]}
    if len(edits) != len(result["edits"]):
        return False
    retired = set()
    assigned = set()
    prior_uses = Counter(key for edit in edits.values() for key in set(edit["prior_ids"]))
    for key, edit in edits.items():
        previous = set(edit["prior_ids"])
        new = set(edit["candidate_ids"])
        split_source = any(prior_uses[source] > 1 for source in previous)
        if (not _has_text(edit, ("title", "summary", "principle", "category"))
                or not previous <= prior.keys() or not new <= candidates.keys()
                or (key in prior and key not in previous)
                or (key not in prior and not NEW_KEY.fullmatch(key))
                or (not new and len(previous) < 2 and not split_source)):
            return False
        retired.update(previous - edits.keys())
        assigned.update(new)
    discarded = {item["candidate_id"] for item in result["discarded"]}
    if (len(discarded) != len(result["discarded"]) or assigned & discarded
            or assigned | discarded != candidates.keys()):
        return False
    active = (prior.keys() | edits.keys()) - retired
    if any(not set(edit["related_keys"]) <= active - {key} for key, edit in edits.items()):
        return False
    return all(_has_text(item, ("title", "hypothesis", "design", "baseline", "metric", "falsification"))
               and len(set(item["idea_keys"])) >= 2 and set(item["idea_keys"]) <= active for item in result["inspirations"])


def _read_evidence(store, idea_id, *, limit=-1):
    return [json.loads(payload) for payload, in store.execute("""
        SELECT payload FROM idea_evidence WHERE idea_id = ?
        ORDER BY json_extract(payload, '$.publication_date'), evidence_id LIMIT ?
    """, (idea_id, limit))]


def _index_idea(store, idea):
    text = " ".join((idea["summary"], idea["principle"], idea["category"], idea["complexity"],
                     *idea["aliases"], *idea["conditions"], *idea["limitations"]))
    store.execute("DELETE FROM ideas_fts WHERE idea_id = ?", (idea["id"],))
    store.execute("INSERT INTO ideas_fts(idea_id, title, text) VALUES (?, ?, ?)",
                  (idea["id"], idea["title"], text))


def _apply_synthesis(store, publication_date, result, candidates, prior):
    edits = result["edits"]
    keys = {}
    for edit in edits:
        key = edit["key"]
        new_evidence = [candidates[candidate_id] for candidate_id in edit["candidate_ids"]]
        keys[key] = key if key in prior else _key("i-", [publication_date, key, new_evidence, edit["prior_ids"]])
    updates = {"ideas_added": 0, "ideas_updated": 0, "ideas_superseded": 0, "inspirations_added": 0}
    prior_evidence = {key: _read_evidence(store, key) for key in {key for edit in edits for key in edit["prior_ids"]}}
    successors = {}
    for edit in edits:
        key = keys[edit["key"]]
        earlier = prior.get(key, {})
        if earlier:
            store.execute("INSERT INTO idea_revisions(idea_id, publication_date, previous, successors) VALUES (?, ?, ?, ?)",
                          (key, publication_date, _json(earlier), _json([key])))
        fields = {field: edit[field] for field in IDEA_FIELDS}
        related = [keys.get(other, other) for other in edit["related_keys"]]
        idea = {**fields, "id": key, "updated_on": max(publication_date, earlier.get("updated_on", publication_date)),
                "related_idea_ids": list(dict.fromkeys((*earlier.get("related_idea_ids", []), *related)))[:16]}
        store.execute("INSERT INTO ideas(id, payload) VALUES (?, ?) "
                      "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload", (key, _json(idea)))
        _index_idea(store, idea)
        updates["ideas_updated" if key in prior else "ideas_added"] += 1
        evidence = [source for candidate_id in edit["candidate_ids"] for source in candidates[candidate_id]["evidence"]]
        for previous in edit["prior_ids"]:
            successors.setdefault(previous, []).append(key)
            evidence.extend(prior_evidence[previous])
        store.executemany("INSERT OR IGNORE INTO idea_evidence VALUES (?, ?, ?)", (
            (key, _key("e-", [source[field] for field in ("paper_id", "version", "pdf_sha256", "page", "quote")]),
             _json(source)) for source in evidence))

    for old_id, replacement_ids in successors.items():
        if old_id in keys:
            continue
        replacements = _json(list(dict.fromkeys(replacement_ids)))
        store.execute("INSERT INTO idea_revisions(idea_id, publication_date, previous, successors) VALUES (?, ?, ?, ?)",
                      (old_id, publication_date, _json(prior[old_id]), replacements))
        store.execute("UPDATE ideas SET active = 0, successors = ? WHERE id = ?", (replacements, old_id))
        store.execute("DELETE FROM ideas_fts WHERE idea_id = ?", (old_id,))
        updates["ideas_superseded"] += 1

    for proposed in result["inspirations"]:
        idea_ids = list(dict.fromkeys(keys.get(key, key) for key in proposed["idea_keys"]))
        title_key = " ".join(WORD.findall(proposed["title"].casefold()))
        hypothesis_key = " ".join(WORD.findall(proposed["hypothesis"].casefold()))
        inspiration_id = _key("h-", hypothesis_key)
        inspiration = {key: value for key, value in proposed.items() if key != "idea_keys"}
        inspiration.update(id=inspiration_id, idea_ids=idea_ids, publication_date=publication_date)
        row = store.execute("INSERT OR IGNORE INTO inspirations VALUES (?, ?, ?, ?)",
                            (inspiration_id, title_key, hypothesis_key, _json(inspiration)))
        updates["inspirations_added"] += row.rowcount
    return updates


def _integrate(store, root, run_key, publication_date, report, timeout, allowed_ids=None):
    readings = store.execute("SELECT paper_id, result FROM deep_readings WHERE publication_date = ? "
                             "AND status = 'read' ORDER BY paper_id", (run_key,)).fetchall()
    if allowed_ids is not None:
        readings = [(key, raw) for key, raw in readings if key in allowed_ids]
    candidates = {}
    for _, raw in readings:
        for idea in json.loads(raw)["ideas"]:
            candidates[f"C{len(candidates) + 1}"] = idea
    result = None
    if candidates:
        prior = _related_ideas(store, candidates)
        earlier_inspirations = [{"title": item["title"], "hypothesis": item["hypothesis"]} for item in
                                _list_inspirations(store, limit=8)]
        payload = {"publication_date": publication_date, "candidates": candidates, "prior_ideas": prior,
                   "prior_inspirations": earlier_inspirations}
        request = Paper(f"knowledge:{run_key}", "1", "Research idea consolidation and research hypotheses",
                        _json(payload))
        batch = run_batch([request], root / "analysis.sqlite3", task=SYNTHESIS_TASK, result_schema=SYNTHESIS_SCHEMA,
                          timeout=timeout, retry_limit=1,
                          accept_result=lambda _, value: _valid_synthesis(value, candidates, prior))
        _record_attempts(report, "knowledge_synthesis", batch)
        result = batch["papers"][0]["result"]
        if result is None:
            _error(report, "knowledge_synthesis_pending")
            return
    with store:
        if result is not None:
            for key, value in _apply_synthesis(store, publication_date, result, candidates, prior).items():
                report[key] += value
            report["candidates_discarded"] += len(result["discarded"])
        store.executemany("UPDATE deep_readings SET status = 'integrated' WHERE publication_date = ? AND paper_id = ?",
                          ((run_key, key) for key, _ in readings))
        _save_report(store, run_key, report)


def _save_report(store, publication_date, report):
    store.execute("UPDATE knowledge_runs SET report = ? WHERE publication_date = ?", (_json(report), publication_date))


def run_knowledge(root, day, *, deep_limit=MAX_DEEP_READS, timeout=DEFAULT_TIMEOUT,
                  picked=None, run_key=None, read=True, integrate=True, allowed_ids=None, skipped=()):
    """Deep-read and consolidate one completed release day, under the archive's writer lock."""
    if type(deep_limit) is not int or not 0 <= deep_limit <= MAX_DEEP_READS:
        raise ValueError(f"Knowledge deep-read limit must be between 0 and {MAX_DEEP_READS}")
    publication_date = date.fromisoformat(day["publication_date"]).isoformat()
    run_key = run_key or publication_date
    report = {"status": "skipped", "selected": 0, "deep_completed": 0, "ideas_added": 0,
              "ideas_updated": 0, "ideas_superseded": 0, "inspirations_added": 0, "candidates_discarded": 0,
              "pending_paper_ids": [], "unavailable_paper_ids": [], "readings": [], "call_ids": [], "errors": []}
    if not deep_limit:
        return report
    rows = {row["paper_id"]: row for row in (*day["papers"], *day.get("historical_papers", []))}
    excluded = {key for key, row in rows.items() if (key, str(row["version"])) in skipped}
    eligible = (rows.keys() if allowed_ids is None else allowed_ids) - excluded
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(_database(root))) as store:
        store.execute("PRAGMA foreign_keys = ON")
        store.executescript(SCHEMA)
        checkpoint = store.execute("SELECT plan, report FROM knowledge_runs WHERE publication_date = ?",
                                   (run_key,)).fetchone()
        if checkpoint:
            plan, report = map(json.loads, checkpoint)
            if report["status"] == "completed" and all(
                    row["status"] not in ("skipped", "read") for row in report["readings"]):
                return report
        elif read and (plan := picked if picked is not None else _select_papers(
                day, deep_limit + MAX_FALLBACK_PDFS, excluded)):
            report.update(status="partial", selected=min(deep_limit, len(plan)))
            with store:
                store.execute("INSERT INTO knowledge_runs VALUES (?, ?, ?)",
                              (run_key, _json(plan), _json(report)))
                store.executemany("INSERT INTO deep_readings VALUES (?, ?, ?, NULL)",
                                  ((run_key, key, "pending" if index < deep_limit else "reserve")
                                   for index, key in enumerate(plan)))
        else:
            return report
        report["errors"] = [] if read else [issue for issue in report["errors"]
                                           if issue["code"] != "knowledge_synthesis_pending"
                                           and issue.get("detail") != "knowledge_synthesis"]
        states = dict(store.execute("SELECT paper_id, status FROM deep_readings WHERE publication_date = ?",
                                    (run_key,)))
        pending = [key for key in plan if states[key] == "pending" and key in eligible]
        reserves = sorted((key for key in plan if states[key] == "reserve" and key in rows), key=excluded.__contains__)
        paused = read and _deep_read(store, root, run_key, publication_date, rows, pending, reserves, report, timeout, eligible)
        if integrate and not paused:
            _integrate(store, root, run_key, publication_date, report, timeout,
                       eligible if excluded or allowed_ids is not None else None)
        states = {key: (state, json.loads(result) if result else {}) for key, state, result in store.execute(
            "SELECT paper_id, status, result FROM deep_readings WHERE publication_date = ?", (run_key,))}
        report["readings"] = [{"paper_id": key,
                               "status": "skipped" if key in excluded and states[key][0] == "pending" else states[key][0],
                               "ideas": len(states[key][1].get("ideas", [])), "detail": states[key][1].get("detail")}
                              for key in plan if states[key][0] != "reserve"]
        report["pending_paper_ids"] = [row["paper_id"] for row in report["readings"]
                                       if row["status"] in ("pending", "read") and row["paper_id"] not in excluded]
        report["unavailable_paper_ids"] = [row["paper_id"] for row in report["readings"]
                                           if row["status"] == "unavailable"]
        report["deep_completed"] = sum(row["status"] in ("read", "integrated") for row in report["readings"])
        skipped_pending = sum(row["status"] == "skipped" for row in report["readings"])
        report["status"] = ("partial" if report["pending_paper_ids"]
                            or report["deep_completed"] + skipped_pending < report["selected"] else "completed")
        with store:
            _save_report(store, run_key, report)
        return report


read_deep = partial(run_knowledge, integrate=False)
synthesize_day = partial(run_knowledge, read=False)


def fulltext_results(root, run_key):
    with _reader(root) as store:
        if store is None:
            return {}
        rows = store.execute("SELECT paper_id, status, result FROM deep_readings WHERE publication_date = ? "
                             "AND status IN ('read', 'integrated')", (run_key,))
        return {key: {**json.loads(result), "status": status} for key, status, result in rows}


def knowledge_status(root, run_key):
    with _reader(root) as store:
        if store is None:
            return None
        row = store.execute("SELECT report FROM knowledge_runs WHERE publication_date = ?", (run_key,)).fetchone()
        return json.loads(row[0]) if row else None


def _active_ids(store, keys):
    pending = list(keys)
    seen = set()
    result = []
    while pending:
        key = pending.pop(0)
        if key in seen:
            continue
        seen.add(key)
        row = store.execute("SELECT active, successors FROM ideas WHERE id = ?", (key,)).fetchone()
        if row is None:
            continue
        active, successors = row
        if active:
            result.append(key)
        else:
            pending.extend(json.loads(successors))
    return result


def _enrich_idea(store, idea, *, limit):
    idea["related_idea_ids"] = [key for key in _active_ids(store, idea["related_idea_ids"]) if key != idea["id"]]
    idea["evidence"] = _read_evidence(store, idea["id"], limit=limit)
    idea["evidence_count"] = store.execute("SELECT COUNT(*) FROM idea_evidence WHERE idea_id = ?",
                                           (idea["id"],)).fetchone()[0]
    return idea


def list_ideas(root, query="", *, limit=50):
    """List active ideas with evidence previews and optional full-text search."""
    query = query.strip()
    with _reader(root) as store:
        if store is None:
            return []
        if query:
            terms = WORD.findall(query)[:20]
            match = _fts_phrase(terms, " AND ")
            rows = store.execute(f"""SELECT payload FROM ideas WHERE active = 1 AND (
                id IN (SELECT idea_id FROM ideas_fts WHERE ideas_fts MATCH ?)
                OR id IN (SELECT idea_id FROM ideas_fts WHERE instr(lower(title), lower(?)) > 0
                         OR instr(lower(text), lower(?)) > 0)) ORDER BY {IDEA_ORDER} LIMIT ?
            """, (match or '""', query, query, limit))
        else:
            rows = store.execute(f"SELECT payload FROM ideas WHERE active = 1 ORDER BY {IDEA_ORDER} LIMIT ?", (limit,))
        return [_enrich_idea(store, json.loads(payload), limit=SUMMARY_EVIDENCE) for payload, in rows]


def get_idea(root, idea_id):
    """Return the complete evidence for one active idea."""
    with _reader(root) as store:
        if store is None:
            return None
        row = store.execute("SELECT payload FROM ideas WHERE id = ? AND active = 1", (idea_id,)).fetchone()
        return _enrich_idea(store, json.loads(row[0]), limit=-1) if row else None


def _list_inspirations(store, *, limit):
    rows = store.execute("SELECT payload FROM inspirations ORDER BY json_extract(payload, '$.publication_date') DESC, id "
                         "LIMIT ?", (limit,))
    result = []
    for payload, in rows:
        idea = json.loads(payload)
        idea["idea_ids"] = _active_ids(store, idea["idea_ids"])
        result.append(idea)
    return result


def list_inspirations(root, *, limit=50):
    """List falsifiable research proposals and their current source ideas."""
    with _reader(root) as store:
        return _list_inspirations(store, limit=limit) if store is not None else []
