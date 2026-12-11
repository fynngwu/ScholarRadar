"""Stage, verify, activate, and roll back the T22 knowledge graph."""

import argparse
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
import json
import os
import sqlite3
from tempfile import NamedTemporaryFile

from scholarradar import knowledge_graph as graph
from scholarradar.batch import DEFAULT_TIMEOUT
from scholarradar.fulltext import load_fulltext, pdf_path
from scholarradar.knowledge import _absorb, prepare_store
from scholarradar.locks import try_lock
from scholarradar.pipeline import _locked_archive, _save


LEGACY = ("ideas", "idea_evidence", "idea_revisions")
PRESERVED = ("knowledge_runs", "deep_readings", "inspirations")
MARKER = "t22-migration.json"


@contextmanager
def _connect(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as store:
        store.execute("BEGIN")
        yield store


def _copy(source, target):
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        with closing(sqlite3.connect(target)) as new:
            old.backup(new)


def _snapshot(store):
    return {name: list(store.execute(f"SELECT * FROM {name} ORDER BY 1,2")) for name in (*LEGACY, *PRESERVED)}


def _check(store):
    if store.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or store.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Knowledge database failed SQLite integrity checks")


def _migration_input(snapshot):
    known = {}
    for _, _, raw in snapshot["idea_evidence"]:
        row = json.loads(raw)
        known[graph.evidence_key(row)] = row
    readings = []
    present = set()
    for _, _, status, raw in snapshot["deep_readings"]:
        if status != "integrated":
            continue
        for original in json.loads(raw)["ideas"]:
            evidence = [item for item in original["evidence"] if graph.evidence_key(item) in known]
            if evidence:
                readings.append({**original, "evidence": evidence})
                present.update(map(graph.evidence_key, evidence))
    links = {}
    for idea, _, raw in snapshot["idea_evidence"]:
        link = graph.evidence_key(json.loads(raw))
        links.setdefault(idea, set()).add(link)
    for idea, _, raw, _ in snapshot["ideas"]:
        missing = links.get(idea, set()) - present
        if missing:
            readings.append({**json.loads(raw), "evidence": [known[ref] for ref in sorted(missing)]})
            present.update(missing)
    return readings, known, links


def _retire_legacy(store, snapshot, links):
    active = graph.active_concepts(store)
    successors = {}
    for old, refs in links.items():
        successors[old] = sorted({node for node, in store.execute(
            "SELECT DISTINCT concept_id FROM application_concepts JOIN application_evidence USING(application_id) "
            "WHERE evidence_id IN (SELECT value FROM json_each(?))", (graph.dump(sorted(refs)),)) if node in active})
    for old, _, raw, _ in snapshot["ideas"]:
        if old not in successors:
            successors[old] = []
        if successors[old]:
            store.executemany("INSERT INTO concept_redirects VALUES (?,?)", ((old, node) for node in successors[old]))
    store.execute("INSERT INTO concept_history(operation,payload) VALUES (?,?)", ("legacy_migration", graph.dump({
        "records": {name: snapshot[name] for name in LEGACY}, "successors": successors,
    })))
    for table in ("ideas_fts", "idea_evidence", "idea_revisions", "ideas"):
        store.execute(f"DROP TABLE {table}")
    return successors


def _supplement(source, candidates, evidence, excerpts):
    papers = {(row["paper_id"], str(row["version"])): row for row in evidence.values()}
    for item in excerpts:
        ref = papers[item["paper_id"], str(item["version"])]
        if not pdf_path(source, ref["paper_id"], ref["version"]).is_file():
            raise ValueError("Supplementary evidence must come from a cached PDF")
        pdf = load_fulltext(source, {**ref, "abstract": ""})
        pages = {page["page"]: page["text"] for page in pdf["pages"]}
        if pdf["sha256"] != ref["pdf_sha256"] or item["quote"] not in pages.get(item["page"], ""):
            raise ValueError("Supplementary evidence did not match the cached PDF")
        anchor = {**ref, "page": item["page"], "quote": item["quote"]}
        evidence[graph.evidence_key(anchor)] = anchor
        candidates.append({"title": ref["title"], "evidence": [anchor]})


def prepare(source, stage, *, timeout=DEFAULT_TIMEOUT, today=None, excerpts=(), vocabulary=None):
    stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = stage / "knowledge-v1.sqlite3"
    target = graph.database(stage)
    if not backup.exists():
        _copy(graph.database(source), backup)
    if not target.exists():
        _copy(backup, target)
    # The remaining archive can be copied for site verification. Preserve its existing
    # runner cache, so cache hits and all attempt records survive a migration retry.
    analysis = stage / "analysis.sqlite3"
    if not analysis.exists():
        _copy(source / analysis.name, analysis)
    with _connect(backup) as store:
        snapshot = _snapshot(store)
    readings, evidence, links = _migration_input(snapshot)
    fingerprint = graph.key("v1-", snapshot)
    _supplement(source, readings, evidence, excerpts)
    with closing(sqlite3.connect(target)) as store:
        prepare_store(store, migrating=True)
        existing = store.execute("SELECT result FROM knowledge_checkpoints WHERE id=?", (fingerprint,)).fetchone()
        if existing:
            manifest = json.loads(existing[0])
            _check(store)
        else:
            report = {"call_ids": [], "errors": []}
            with store:
                result = _absorb(store, stage, fingerprint, readings, timeout, migration=True, report=report, vocabulary=vocabulary)
                if result is None:
                    raise ValueError(f"Migration synthesis incomplete: {report}")
                retained = {ref for ref, in store.execute("SELECT DISTINCT evidence_id FROM application_evidence")}
                if not evidence.keys() <= retained:
                    raise ValueError("Some legacy evidence is absent from graph applications")
                successors = _retire_legacy(store, snapshot, links)
                for name in PRESERVED:
                    if store.execute(f"SELECT * FROM {name} ORDER BY 1,2").fetchall() != snapshot[name]:
                        raise ValueError(f"Migration changed preserved table {name}")
                manifest = {"fingerprint": fingerprint, "date": today or date.today().isoformat(), "old_ideas": len(snapshot["ideas"]), "evidence": len(evidence),
                            "inspirations": len(snapshot["inspirations"]), "successors": successors, **result, **report}
                store.execute("INSERT INTO knowledge_checkpoints VALUES (?,?,?,?)",
                              (fingerprint, "migration", "{}", graph.dump(manifest)))
                _check(store)
    _save(stage / MARKER, manifest)
    return manifest


@contextmanager
def _pause(root):
    lock = try_lock(root / ".automation.lock")
    if lock is None:
        raise ValueError("Archive has a running job")
    with lock, _locked_archive(root):
        yield


def _publish(source, target):
    with NamedTemporaryFile(dir=target.parent, delete=False) as staged:
        path = Path(staged.name)
    try:
        _copy(source, path)
        with _connect(path) as store:
            _check(store)
        os.replace(path, target)
    finally:
        path.unlink(missing_ok=True)


def activate(root, stage):
    manifest = json.loads((stage / MARKER).read_text())
    target = graph.database(root)
    with _pause(root):
        with _connect(target) as store:
            if store.execute("SELECT 1 FROM sqlite_master WHERE name='concepts'").fetchone():
                row = store.execute("SELECT 1 FROM knowledge_checkpoints WHERE id=?",
                                    (manifest["fingerprint"],)).fetchone()
                if row:
                    return manifest
                raise ValueError("An unrelated graph is already active")
            if graph.key("v1-", _snapshot(store)) != manifest["fingerprint"]:
                raise ValueError("Source changed since backup; stage a fresh snapshot")
        _publish(graph.database(stage), target)
    return manifest


def rollback(root, stage):
    target = graph.database(root)
    manifest = json.loads((stage / MARKER).read_text())
    with _pause(root):
        with _connect(target) as store:
            if not store.execute("SELECT 1 FROM sqlite_master WHERE name='concepts'").fetchone():
                return
            if not store.execute("SELECT 1 FROM knowledge_checkpoints WHERE id=?",
                                 (manifest["fingerprint"],)).fetchone():
                raise ValueError("Active graph has no matching migration checkpoint")
        # Keep all post-cutover work as a separate recovery snapshot.
        with NamedTemporaryFile(prefix="knowledge-v2-rollback-", suffix=".sqlite3", dir=stage, delete=False) as file:
            recovery = Path(file.name)
        _copy(target, recovery)
        _publish(stage / "knowledge-v1.sqlite3", target)
    return recovery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "activate", "rollback"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--vocabulary", type=Path, help="Optional reviewed standard names for a migration")
    parser.add_argument("--evidence", type=Path, help="Optional page-addressed excerpts from cached PDFs")
    args = parser.parse_args()
    if args.root.resolve() == args.stage.resolve():
        parser.error("Use a separate staging archive")
    if args.action == "prepare":
        excerpts = json.loads(args.evidence.read_text()) if args.evidence else ()
        vocabulary = json.loads(args.vocabulary.read_text()) if args.vocabulary else None
        result = prepare(args.root, args.stage, today=args.date.isoformat() if args.date else None,
                         excerpts=excerpts, vocabulary=vocabulary)
    elif args.action == "activate":
        result = activate(args.root, args.stage)
    else:
        result = {"recovery": str(rollback(args.root, args.stage) or "")}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
