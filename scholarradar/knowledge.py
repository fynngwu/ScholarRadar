"""Consolidate evidence-backed research ideas from a day's completed readings."""

from collections import Counter, deque
from contextlib import closing, contextmanager
from datetime import date
from functools import partial
import json
from pathlib import Path
import sqlite3
from urllib.error import HTTPError, URLError

from scholarradar.batch import DEFAULT_TIMEOUT, STOP_ERRORS, Paper, read_attempts, run_batch
from scholarradar.fulltext import FullTextUnavailable, load_fulltext
from scholarradar.metadata import ID
from scholarradar import knowledge_graph as graph
from scholarradar.knowledge_graph import database as _database, dump as _json, key as _key


MAX_DEEP_READS = 3
MAX_FALLBACK_PDFS = 2
MAX_EVIDENCE_FAILURES = 2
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
CREATE TABLE IF NOT EXISTS inspirations (
    id TEXT PRIMARY KEY,
    title_key TEXT UNIQUE NOT NULL,
    hypothesis_key TEXT UNIQUE NOT NULL,
    payload TEXT NOT NULL
);
COMMIT;
"""


def prepare_store(store, *, migrating=False):
    if not migrating and store.execute("SELECT 1 FROM sqlite_master WHERE name='ideas'").fetchone():
        raise ValueError("旧知识库需要先执行 T22 迁移")
    store.execute("PRAGMA foreign_keys=ON")
    store.executescript(SCHEMA + graph.GRAPH_SCHEMA)


def _text(maximum=400, minimum=1):
    return {"type": "string", "minLength": minimum, "maxLength": maximum}


def _array(item, maximum, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


DEEP_FIELDS = dict(
    title=_text(100), summary=_text(400), principle=_text(650), category=_text(90),
    aliases=_array(_text(100), 8), conditions=_array(_text(170), 4),
    complexity=_text(280, 0), limitations=_array(_text(170), 4),
    importance={"type": "integer", "minimum": 1, "maximum": 5},
)
QUOTE_SCHEMA = {"type": "integer", "minimum": 1}
STEPS = ("background", "failure", "reasoning", "innovation", "comparison", "experiments", "hypothesis")
ANALYSIS = _object(**{name: _object(text=_text(900, 0), evidence=_array(QUOTE_SCHEMA, 3)) for name in STEPS})
DEEP_SCHEMA = _object(analysis=ANALYSIS, ideas={"type": "array", "items": _object(
    **DEEP_FIELDS, evidence=_array(QUOTE_SCHEMA, 4, 1),
)})
CONCEPT_FIELDS = dict(
    name=_text(12, 2), english=_text(80), aliases=_array(_text(64), 12),
    group=_text(24), level={"type": "integer", "minimum": 0, "maximum": 2},
    domains=_array(_text(28), 8, 1), definition=_text(145), problem=_text(150),
    conditions=_array(_text(120), 4), limitations=_array(_text(120), 4),
)
REF = _text(48)
RELATION = _object(source=REF, target=REF, relation={"enum": list(graph.RELATIONS)})
INSPIRATION = _object(title=_text(110), hypothesis=_text(360), idea_keys=_array(REF, 6, 1),
                      design=_text(460), baseline=_text(200), metric=_text(150), falsification=_text(260))
DAILY_SCHEMA = _object(
    concepts=_array(_object(key=REF, **CONCEPT_FIELDS), 40),
    applications=_array(_object(ideas=_array(REF, 20, 1), evidence=_array(REF, 20, 1), domains=_array(_text(28), 6, 1),
                                problem=_text(220), method=_text(560), conditions=_array(_text(135), 6),
                                effect=_text(240, 0), effect_evidence=_text(48, 0)), 40),
    relations=_array(RELATION, 65),
)
MAINTENANCE_SCHEMA = _object(
    concepts=_array(_object(key=REF, **CONCEPT_FIELDS), 8),
    edits=_array(_object(key=REF, **CONCEPT_FIELDS), 24),
    merges=_array(_object(source=REF, target=REF), 24),
    relations=_array(RELATION, 40),
    inspirations=_array(INSPIRATION, 3),
)
PROBLEM_SCHEMA = _object(hypotheses=_array(_object(
    idea_ids=_array(REF, 8, 1), application_ids=_array(REF, 8),
    suggestion=_text(460), experiment=_text(420),
), 3))

DEEP_TASK = """用简体中文，基于带页码的 PDF 片段，训练读者重新发明论文。analysis 七步，各约 100–250 字，重内容不凑字数。
background：还原论文之前已有工具、最相近前人和具体约束，不透露答案。
failure：用最小具体失效案例发现问题，自拟数字必须标注推演。
reasoning：不提作者方案，给出决策变量、已知与未知、朴素解及失败原因。属于事后路径重建，不能声称作者真实想法。
innovation：由失败推导关键创新，解释哪些复杂性来自问题，哪些可简化，提炼统一规律。
comparison：点名最接近的前序工作，区分继承、真正新增和工程实现。只读本文时明确为作者陈述、创新性未独立核实。
experiments：对照基线、指标、条件、数值、消融、公平性、失效区间、混杂解释与缺失实验，特别找摘要外现象。不能从图题猜曲线。
hypothesis：至多两个有价值且未被本文解决的假设，给出最低成本实验、简单强基线、控制变量、指标及明确证伪条件。无依据留空。
各步内标明事实、推演或假设。evidence 只填正文方括号中的片段编号（整数）。background 和 innovation 必须有直接依据，缺证据明确待确认，纯推演可无引句。
ideas 仅提取 0–2 个有原文依据的可复用根基思想，包括已解决问题、负结果、被证伪假设与失效条件，勿将推演当知识。
每条思想至少一条正文引句，非标题摘要。效果须有单独实验引句。未报告复杂度留空。
优先选择直接包含实验结果和比较对象的片段，不能用方法说明来证明效果。不要自行抄写引句。正文不足时不编造。
"""
DAILY_TASK = """Preserve supported negative findings, failure conditions, falsified assumptions and solved cases in applications and limitations. Seek common underlying principles without judging complexity. Build a periodic table of reusable research ideas using the supplied verified reading extracts.
Separate foundations/standard methods from paper-specific applications. Prefer reuse by ID across domains.
Before proposing an ID, test independence, transfer, irreducibility against all known names, and atomicity.
If the name includes the source paper's object, context, mechanism combination or measured outcome, put those
details in the application. For example, the same Attention mechanism scores route candidates and
interacting population members. Both use 注意力; a standard 指针网络 is a separately reusable compound. Name it with an established Chinese term, generally 2–6 Chinese characters; longer standard terms
are allowed. Give a canonical English name and genuine alternate names. Use the identical name and ID across
papers. Avoid method titles, descriptive sentences, speculative mechanisms, generic domain labels and loosely
similar names for different meanings. A recognized compound method with a distinct role may be retained;
link it to constituents with composed_of. L0/L1/L2 are flexible display hints, not limits on links or classification.
Use short recurring mechanism groups such as 表示, 分解, 近似, 搜索, 复用, 反馈 and 并行 when suitable.
Use the five relation types: is_a child→parent, composed_of compound→constituent, depends_on method→prerequisite,
derived_from variant→base, complements symmetric. A prerequisite must be explicitly present in the source
concept's definition or conditions. A method's specific implementation on a graph does not make its general
mathematical mechanism depend on graph representation. Keep implementation details in applications. New keys are new-1, new-2, etc.
For each application, use only verified IDs from evidence, one paper/version per application. Cite the principal
mechanism passage first. Record problem, concrete method, domains and conditions. Cite the evidence ID directly
supporting the specific measured effect; otherwise leave effect and effect_evidence empty. Evidence proving that
a technique was used does not itself prove a performance claim. Do not write hypotheses. A paper may add zero
concepts or applications. All prose is Simplified Chinese, except canonical English names and foreign synonyms.
Each newly added concept needs a direct application or a meaningful link to one. Prefer fewer concepts with
stronger explanatory value. No taxonomy-only filler."""

MAINTENANCE_TASK = """Maintain the same periodic table of short canonical reusable ideas. Use only supplied IDs
for edits, merges and relations. Merge genuine synonyms or duplicates only, never erase different mechanisms.
Preserve the canonical stable ID (prefer the concept with better paper coverage). Keep official names brief.
For weekly work, tidy duplicates, names, classification and typed relations; inspirations must be empty.
A typed dependency is a conceptual prerequisite, not a procedure that happened to be used in one application.
The prerequisite's name must appear in the source concept's definition or conditions. Add complements only when
you can identify operations that make each method useful in combination, not merely co-occurrence.
For monthly work, distill a shared explanatory mechanism into existing concepts or typed relationships, and
suggest cross-field hypotheses with a falsifiable experiment where evidence warrants it. Do not overwrite evidence.
For monthly work, `concepts` may introduce a missing standard fundamental idea with distinct explanatory
value. Connect each new idea via is_a or composed_of to existing evidence-backed concepts with at least two distinct
papers between them. Weekly `concepts` must be empty. Use new-1, etc. for new keys. No changes is a valid outcome.
All prose Simplified Chinese."""
PROBLEM_TASK = """Given one research question and retrieved concepts and applications, suggest at most three
plausible transfers, each with concrete conditions and a falsifiable experiment. Cite only supplied IDs.
Label them as hypotheses in substance; do not restate guesses as established results. Never claim evidence
for the target configuration if sources study a different problem. Empty is valid. Use Simplified Chinese."""


@contextmanager
def _reader(root):
    path = _database(root)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as store:
        ready = store.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_runs'").fetchone()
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


def deep_input(paper, source):
    """IDs refer to exact, bounded passages of this version, never model-generated text."""
    quotes = {}
    passages = []
    for page in source["pages"]:
        words = page["text"].split()
        for start in range(0, len(words), 22):
            text = " ".join(words[start:start + 22])
            number = len(quotes) + 1
            quotes[number] = {"page": page["page"], "quote": text}
            passages.append(f"[{number}] {text}")
    payload = Paper(paper["paper_id"], str(paper["version"]), paper["title"], paper["abstract"],
                    "\n".join(passages))
    return payload, quotes


def _valid_quotes(result, paper, quotes):
    for name, step in result["analysis"].items():
        if name in {"background", "innovation"} and not step["evidence"]:
            return False
        if not all(i in quotes for i in step["evidence"]):
            return False
    for idea in result["ideas"]:
        if not _has_text(idea, ("title", "summary", "principle", "category")):
            return False
        refs = idea["evidence"]
        if not all(i in quotes for i in refs):
            return False
        if not any(quotes[i]["quote"] not in paper["abstract"] and quotes[i]["quote"] not in paper["title"]
                   for i in refs):
            return False
    return True


def resolve_quotes(result, quotes):
    def resolve(row):
        return {**row, "evidence": [quotes[i] for i in dict.fromkeys(row["evidence"])]}
    return {"analysis": {name: resolve(row) for name, row in result["analysis"].items()},
            "ideas": [resolve(row) for row in result["ideas"]]}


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
            source = paper.get("_source") or load_fulltext(root, paper)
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
        item, source["quotes"] = deep_input(paper, source)
        sources[paper_id] = source
        inputs.append(item)
    if not inputs:
        return False

    batch = run_batch(inputs, root / "analysis.sqlite3", task=DEEP_TASK, result_schema=DEEP_SCHEMA,
                      batch_size=1, timeout=timeout, retry_limit=1,
                      accept_result=lambda paper, result: _valid_quotes(result, papers[paper.paper_id],
                                                                       sources[paper.paper_id]["quotes"]))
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
            result = resolve_quotes(row["result"], source["quotes"])
            evidence = {"paper_id": paper_id, "version": paper["version"], "title": paper["title"],
                        "url": source["url"], "pdf_sha256": source["sha256"], "publication_date": publication_date}
            ideas = [{**idea, "evidence": [{**quote, **evidence} for quote in idea["evidence"]]}
                     for idea in result["ideas"]]
            store.execute("UPDATE deep_readings SET status = 'read', result = ? "
                          "WHERE publication_date = ? AND paper_id = ?",
                          (_json({"ideas": ideas, "call_id": row["call_id"], "analysis": result["analysis"],
                                  "source": evidence, "truncated": source.get("truncated", False), "cache_key": row["cache_key"]}), run_key, paper_id))
        _save_report(store, run_key, report)
    exhausted = [key for key in batch["pending_paper_ids"] if failures[key] >= MAX_EVIDENCE_FAILURES]
    if exhausted and not paused:
        remaining = [row["paper_id"] for row in reserve]
        return _deep_read(store, root, run_key, publication_date, papers, exhausted, remaining, report, timeout, eligible)
    return paused


def _collect_evidence(readings):
    passages = {}
    candidates = []
    for row in readings:
        refs = []
        for evidence in row["evidence"]:
            ref = graph.evidence_key(evidence)
            passages.setdefault(ref, evidence)
            refs.append(ref)
        candidates.append({**row, "evidence": refs})
    return candidates, passages


def _valid_names(items, active, *, editing=False):
    identities = {spelling: ref for ref, node in active.items() for spelling in graph.names(node)}
    seen = set()
    for item in items:
        ref = item["key"]
        if (ref in seen or (ref in active if not editing else ref not in active)
                or (not editing and (not ref.startswith("new-") or not ref[4:].isdigit()))
                or not graph.valid_concept(item)):
            return False
        for spelling in graph.names(item):
            if identities.setdefault(spelling, ref) != ref:
                return False
        seen.add(ref)
    return True


def _valid_edges(relations, allowed, previous, nodes):
    edges = []
    for item in relations:
        source, target, kind = (item[key] for key in ("source", "target", "relation"))
        if source == target or source not in allowed or target not in allowed:
            return False
        if kind == "depends_on":
            scope = graph.norm(" ".join((nodes[source]["definition"], *nodes[source]["conditions"])))
            if not any(name in scope if graph.HAN.search(name) else f" {name} " in f" {scope} "
                       for name in graph.names(nodes[target])):
                return False
        edges.append(graph.edge_tuple(source, target, kind))
    return len(edges) == len(set(edges)) and not graph.has_cycle([*previous, *edges])


def _valid_daily(value, references, context, active, previous, *, complete=False, monthly_papers=None):
    new = {item["key"] for item in value["concepts"]}
    allowed = (context.keys() & active.keys()) | new
    nodes = {**active, **{item["key"]: item for item in value["concepts"]}}
    if not _valid_names(value["concepts"], active) or not _valid_edges(value["relations"], allowed, previous, nodes):
        return False
    if monthly_papers is not None:
        if value["applications"]:
            return False
        for node in new:
            linked = set()
            for edge in value["relations"]:
                pair = {edge["source"], edge["target"]}
                if node in pair and edge["relation"] in {"is_a", "composed_of"}:
                    for ref in pair - new:
                        linked.update(monthly_papers.get(ref, []))
            if len(linked) < 2:
                return False
        return True
    anchors = set()
    used = set()
    used_ideas = set()
    for app in value["applications"]:
        cited = set(app["evidence"])
        effect = app["effect_evidence"]
        anchor = app["evidence"][0]
        if (not set(app["ideas"]) <= allowed or not cited <= references.keys() or anchor in anchors
                or len({(references[ref]["paper_id"], str(references[ref]["version"])) for ref in cited}) != 1
                or bool(app["effect"].strip()) != bool(effect) or (effect and effect not in cited)
                or not _has_text(app, ("problem", "method")) or not all(tag.strip() for tag in app["domains"])):
            return False
        anchors.add(anchor)
        used.update(cited)
        used_ideas.update(app["ideas"])
    pairs = [{edge["source"], edge["target"]} for edge in value["relations"]]
    while (expanded := set().union(used_ideas, *(pair for pair in pairs if used_ideas & pair))) != used_ideas:
        used_ideas = expanded
    return new <= used_ideas and (not complete or used == references.keys())


def _valid_maintenance(value, active, previous, phase, context, papers):
    merges = {item["source"]: item["target"] for item in value["merges"]}
    targets = set(merges.values())
    survivors = active.keys() - merges.keys()
    eligible = survivors & context.keys()
    new = {item["key"] for item in value["concepts"]}
    if (len(merges) != len(value["merges"]) or not (merges.keys() | targets) <= context.keys()
            or not merges.keys() <= active.keys() or not targets <= survivors
            or not _valid_names(value["edits"], {key: active[key] for key in survivors}, editing=True)
            or not {item["key"] for item in value["edits"]} <= eligible
            or (phase == "weekly" and (new or value["inspirations"]))):
        return False
    reviewed = {**active, **{item["key"]: item for item in value["edits"]}}
    if not _valid_daily({"concepts": value["concepts"], "applications": [], "relations": value["relations"]},
                        {}, {node: active[node] for node in eligible}, reviewed,
                        graph.remap_edges(previous, merges), monthly_papers=papers):
        return False
    return all(set(item["idea_keys"]) <= (eligible | new)
               and _has_text(item, ("title", "hypothesis", "design", "baseline", "metric", "falsification"))
               for item in value["inspirations"])


def _request(root, identity, payload, task, schema, validate, timeout, *, database=None, report=None):
    item = Paper(identity, "1", "Research ideas", _json(payload))
    output = run_batch([item], database or Path(root) / "analysis.sqlite3", task=task, result_schema=schema,
                       timeout=timeout, retry_limit=1, accept_result=lambda _, value: validate(value))
    if report is not None:
        _record_attempts(report, identity, output)
    value = output["papers"][0]["result"]
    return value if value is not None and validate(value) else None


def _absorb(store, root, identity, readings, timeout, *, migration=False, report=None, vocabulary=None):
    candidates, references = _collect_evidence(readings)
    if not references:
        return {}
    active = graph.active_concepts(store)
    previous = graph.edges(store)
    context = graph.recall(store, " ".join(_json(item) for item in candidates))
    payload = {"readings": candidates, "evidence": references, "existing": context, "migration": migration}
    if active.keys() - context.keys():
        payload["other_known_names"] = {node_id: {field: active[node_id][field] for field in ("name", "english", "aliases")}
                                        for node_id in active.keys() - context.keys()}
    task = DAILY_TASK + (" Migration: retain all supplied evidence IDs in the output applications." if migration else "")
    if vocabulary:
        payload["reviewed_vocabulary"] = vocabulary
        task += """ The vocabulary is a list of standard mechanisms audited against these papers.
Use only exactly these Chinese/English name pairs for new concepts. A name in the list does not require creating
the node. Prefer general concepts to method-specific labels. Preserve precise applications; use notes to place
concepts only where the numbered evidence supports them. When different domains use the same operation, reuse
the same concept reference in their respective applications. Use separate applications for distinct paper mechanisms."""
    validate = lambda value: _valid_daily(value, references, active, active, previous, complete=migration) and (
        not vocabulary or all(vocabulary.get(item["name"], {}).get("english") == item["english"]
                              for item in value["concepts"]))
    value = _request(root, identity, payload, task, DAILY_SCHEMA, validate, timeout, report=report)
    if value is None:
        return None
    return graph.absorb(store, value, references)


def _integrate(store, root, run_key, report, timeout, allowed_ids=None):
    readings = [(key, json.loads(raw)) for key, raw in store.execute(
        "SELECT paper_id,result FROM deep_readings WHERE publication_date=? AND status='read' ORDER BY paper_id",
        (run_key,)) if allowed_ids is None or key in allowed_ids]
    if not readings:
        return
    selected = [idea for _, result in readings for idea in result["ideas"]]
    with store:
        counts = _absorb(store, root, f"knowledge:daily:{run_key}", selected, timeout, report=report)
        if counts is None:
            _error(report, "knowledge_synthesis_pending")
            return
        for key, value in counts.items():
            report[key] = report.get(key, 0) + value
        store.executemany("UPDATE deep_readings SET status='integrated' WHERE publication_date=? AND paper_id=?",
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
        prepare_store(store)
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
            _integrate(store, root, run_key, report, timeout,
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


def _list_inspirations(store, *, limit):
    active = graph.active_concepts(store)
    items = []
    for raw, in store.execute("SELECT payload FROM inspirations ORDER BY json_extract(payload,'$.publication_date') "
                              "DESC,id LIMIT ?", (limit,)):
        item = json.loads(raw)
        item["idea_ids"] = graph.resolve(store, item["idea_ids"], active)
        item["ideas"] = [{"id": ref, "name": active[ref]["name"]} for ref in item["idea_ids"]]
        items.append(item)
    return items


def list_inspirations(root, *, limit=50):
    with graph.graph_reader(root) as store:
        return _list_inspirations(store, limit=limit) if store is not None else []


def _period_payload(store, active, phase, period):
    relations = graph.edges(store)
    papers = {}
    context = {}
    last = store.execute("SELECT result FROM knowledge_checkpoints WHERE stage=? AND result IS NOT NULL "
                         "ORDER BY rowid DESC LIMIT 1", (phase,)).fetchone()
    known = json.loads(last[0]).get("fingerprints", {}) if last else {}
    fingerprints = {}
    examples = {}
    for node, item in active.items():
        applications = [graph._read_application(store, app) for app in graph._application_ids(store, node)]
        eligible = [app for app in applications if app["publication_date"] <= period]
        if applications and not eligible:
            continue
        if not applications and item["created_at"][:10] > period:
            continue
        applications = eligible
        papers[node] = sorted({f"{app['paper_id']}:{app['version']}" for app in applications})
        examples[node] = [{field: app[field] for field in ("paper_id", "version", "problem", "method", "conditions")}
                          for app in applications[:2]]
        fingerprints[node] = _key("", [item, applications, [edge for edge in relations if node in edge[:2]]])
    active = {node: active[node] for node in fingerprints}
    changed = sorted((node for node in active if known.get(node) != fingerprints[node]),
                     key=lambda node: (known.get(node) is not None, active[node]["updated_at"], node))
    if not changed:
        return None, fingerprints, papers
    chosen = changed[:24]
    neighbors = [other for source, target, _ in relations for node, other in ((source, target), (target, source))
                 if node in chosen]
    neighbors = [node for node in neighbors if node in active]
    for node in chosen:
        neighbors.extend(item["id"] for item in graph.ranked_nodes(active, _json(active[node]), problem=True)[:5])
    selected = list(dict.fromkeys([*chosen, *neighbors, *active]))[:36]
    context = {node: {**active[node], "papers": papers[node][:8],
                      **({"examples": examples[node]} if phase == "monthly" else {})} for node in selected}
    return {"period_type": phase, "ideas": context, "changed": chosen,
            "relations": [edge for edge in relations if set(edge[:2]) <= context.keys()]}, fingerprints, papers


def review_period(root, phase, period, *, timeout=DEFAULT_TIMEOUT):
    with closing(sqlite3.connect(_database(root))) as store:
        prepare_store(store)
        active = graph.active_concepts(store)
        payload, _, papers = _period_payload(store, active, phase, period)
        if payload is None:
            return {"status": "completed", "noop": True, "period": period}
        prior = graph.edges(store)
        identity = _key(f"knowledge:{phase}:", [period, payload])
        report = {"status": "partial", "period": period, "errors": [], "call_ids": []}
        context = payload["ideas"]
        value = _request(root, identity, payload, MAINTENANCE_TASK, MAINTENANCE_SCHEMA,
                         lambda plan: _valid_maintenance(plan, active, prior, phase, context, papers),
                         timeout, report=report)
        if value is None:
            return report
        with store:
            new_keys = graph.add_concepts(store, value["concepts"])
            remapped = {**value, "relations": [{**edge,
                "source": new_keys.get(edge["source"], edge["source"]),
                "target": new_keys.get(edge["target"], edge["target"])} for edge in value["relations"]]}
            report.update(graph.maintain(store, remapped, active, period, new_keys))
            report.update(status="completed", ideas_added=len(new_keys))
            after = graph.active_concepts(store)
            _, updated, _ = _period_payload(store, after, phase, period)
            prior_run = store.execute("SELECT result FROM knowledge_checkpoints WHERE stage=? AND result IS NOT NULL "
                                      "ORDER BY rowid DESC LIMIT 1", (phase,)).fetchone()
            previous_marks = json.loads(prior_run[0]).get("fingerprints", {}) if prior_run else {}
            marks = {node: stamp for node, stamp in previous_marks.items() if node in after}
            examined = context.keys() | set(new_keys.values())
            for node in examined & updated.keys():
                marks[node] = updated[node]
            store.execute("INSERT OR REPLACE INTO knowledge_checkpoints VALUES (?,?,?,?)",
                          (identity, phase, _json(payload), _json({**report, "fingerprints": marks})))
        return report


def investigate(root, question, *, timeout=DEFAULT_TIMEOUT):
    sources = graph.problem_sources(root, question)
    ideas = {node["id"] for node in sources["ideas"]}
    applications = {item["id"]: set(item["idea_ids"]) for item in sources["applications"]}
    answer = {"evidence": sources, "hypotheses": [], "status": "insufficient"}
    if not ideas:
        return answer
    validate = lambda value: all(set(item["idea_ids"]) <= ideas and set(item["application_ids"]) <= applications.keys()
                                 and all(set(item["idea_ids"]) & applications[ref] for ref in item["application_ids"])
                                 and _has_text(item, ("suggestion", "experiment")) for item in value["hypotheses"])
    result = _request(root, _key("knowledge:problem:", question), {"question": question, **sources},
                      PROBLEM_TASK, PROBLEM_SCHEMA, validate, timeout)
    if result is None:
        return {**answer, "status": "pending"}
    return {**answer, **result, "status": "completed"}
