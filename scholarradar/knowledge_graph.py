"""SQLite graph of reusable concepts and evidence-backed paper applications."""

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import unicodedata


RELATIONS = ("is_a", "composed_of", "depends_on", "derived_from", "complements")
GRAPH_SCHEMA = """
CREATE TABLE IF NOT EXISTS concepts (
    id TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS concept_edges (
    source TEXT NOT NULL REFERENCES concepts(id),
    target TEXT NOT NULL REFERENCES concepts(id),
    relation TEXT NOT NULL CHECK (relation IN ('is_a','composed_of','depends_on','derived_from','complements')),
    CHECK (source <> target), PRIMARY KEY (source,target,relation)
);
CREATE INDEX IF NOT EXISTS edge_target ON concept_edges(target);
CREATE TABLE IF NOT EXISTS applications (
    id TEXT PRIMARY KEY, paper_id TEXT NOT NULL, version TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS application_concepts (
    application_id TEXT NOT NULL REFERENCES applications(id),
    concept_id TEXT NOT NULL REFERENCES concepts(id),
    PRIMARY KEY (application_id,concept_id)
);
CREATE INDEX IF NOT EXISTS application_concept ON application_concepts(concept_id);
CREATE TABLE IF NOT EXISTS graph_evidence (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS application_evidence (
    application_id TEXT NOT NULL REFERENCES applications(id),
    evidence_id TEXT NOT NULL REFERENCES graph_evidence(id),
    PRIMARY KEY (application_id,evidence_id)
);
CREATE TABLE IF NOT EXISTS concept_history (
    id INTEGER PRIMARY KEY, operation TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS concept_redirects (
    old_id TEXT NOT NULL, successor TEXT NOT NULL REFERENCES concepts(id),
    PRIMARY KEY (old_id,successor)
);
CREATE TABLE IF NOT EXISTS knowledge_checkpoints (
    id TEXT PRIMARY KEY, stage TEXT NOT NULL, input TEXT NOT NULL, result TEXT
);
"""
HAN = re.compile(r"[\u3400-\u9fff]+")
WORD = re.compile(r"[^\W_]+", re.UNICODE)


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def key(prefix, value):
    return prefix + sha256(dump(value).encode()).hexdigest()[:24]


def database(root):
    return Path(root) / "knowledge.sqlite3"


@contextmanager
def graph_reader(root):
    path = database(root)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as store:
        store.execute("BEGIN")
        ready = store.execute("SELECT 1 FROM sqlite_master WHERE name='concepts'").fetchone()
        yield store if ready else None


def norm(name):
    return " ".join(WORD.findall(unicodedata.normalize("NFKC", name).casefold()))


def names(node):
    return {norm(name) for name in (node["name"], node["english"], *node["aliases"])} - {""}


def valid_concept(node):
    name = node["name"]
    return (
        name == name.strip() and len(name) <= 12 and HAN.search(name) is not None
        and any(char.isascii() and char.isalpha() for char in node["english"])
        and all(node[field].strip() for field in ("definition", "problem", "group"))
        and all(item.strip() for field in ("aliases", "domains", "conditions", "limitations") for item in node[field])
    )


def active_concepts(store):
    return {node_id: {"id": node_id, **json.loads(raw)} for node_id, raw in store.execute(
        "SELECT id,payload FROM concepts WHERE NOT EXISTS "
        "(SELECT 1 FROM concept_redirects WHERE old_id=id) ORDER BY id")}


def edges(store):
    return store.execute("SELECT source,target,relation FROM concept_edges ORDER BY source,target,relation").fetchall()


def edge_tuple(source, target, relation):
    if relation == "complements":
        source, target = sorted((source, target))
    return source, target, relation


def has_cycle(relations):
    groups = defaultdict(set)
    for source, target, relation in relations:
        if relation in {"is_a", "composed_of", "derived_from"}:
            groups[relation].add((source, target))
    for pairs in groups.values():
        parents = defaultdict(list)
        incoming = defaultdict(int)
        for source, target in pairs:
            parents[source].append(target)
            incoming[source] += 0
            incoming[target] += 1
        ready = [node for node, count in incoming.items() if not count]
        while ready:
            for parent in parents[ready.pop()]:
                incoming[parent] -= 1
                if incoming[parent] == 0:
                    ready.append(parent)
        if any(incoming.values()):
            return True
    return False


def evidence_key(evidence):
    return key("e-", [str(evidence[field]) for field in ("paper_id", "version", "pdf_sha256", "page", "quote")])


def resolve(store, node_ids, active):
    pending = list(node_ids)
    found = []
    seen = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        successors = [row[0] for row in store.execute(
            "SELECT successor FROM concept_redirects WHERE old_id=? ORDER BY successor", (node,))]
        if successors:
            pending.extend(reversed(successors))
        elif node in active:
            found.append(node)
    return sorted(found)


def _put_concept(store, node_id, fields, now, previous=None):
    fields = {key: value for key, value in fields.items() if key != "id"}
    fields["created_at"] = (previous or {}).get("created_at", now)
    if previous and all(value == previous.get(key) for key, value in fields.items() if key != "updated_at"):
        return 0
    fields["updated_at"] = now
    store.execute("INSERT INTO concepts VALUES (?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                  (node_id, dump(fields)))
    return 1


def _application(store, item, references, keys):
    cited = [references[ref] for ref in item["evidence"]]
    source = cited[0]
    paper = (source["paper_id"], str(source["version"]))
    app_id = key("a-", [*paper, evidence_key(source)])
    concept_ids = [keys.get(ref, ref) for ref in item["ideas"]]
    refs = [evidence_key(evidence) for evidence in cited]
    existing = store.execute("""
        SELECT a.id FROM applications a JOIN application_evidence e ON e.application_id=a.id
        WHERE (a.paper_id,a.version)=(?,?) AND e.evidence_id IN (SELECT value FROM json_each(?))
          AND EXISTS (SELECT 1 FROM application_concepts c WHERE c.application_id=a.id
                       AND c.concept_id IN (SELECT value FROM json_each(?)))
        GROUP BY a.id ORDER BY COUNT(*) DESC,a.id LIMIT 1
    """, (*paper, dump(refs), dump(concept_ids))).fetchone()
    if existing:
        app_id = existing[0]
    data = {field: item[field] for field in ("problem", "method", "conditions", "domains", "effect")}
    data.update(title=source["title"], version=paper[1], paper_id=paper[0], url=source["url"],
                publication_date=source["publication_date"],
                effect_evidence_id=evidence_key(references[item["effect_evidence"]]) if item["effect"] else None)
    new = store.execute("INSERT OR IGNORE INTO applications VALUES (?,?,?,?)",
                        (app_id, *paper, dump(data))).rowcount
    if not new and data["effect"]:
        raw, = store.execute("SELECT payload FROM applications WHERE id=?", (app_id,)).fetchone()
        old = json.loads(raw)
        if not old["effect"]:
            old.update(effect=data["effect"], effect_evidence_id=data["effect_evidence_id"])
            store.execute("UPDATE applications SET payload=? WHERE id=?", (dump(old), app_id))
    store.executemany("INSERT OR IGNORE INTO application_concepts VALUES (?,?)",
                      ((app_id, concept) for concept in concept_ids))
    for evidence_id, evidence in zip(refs, cited, strict=True):
        store.execute("INSERT OR IGNORE INTO graph_evidence VALUES (?,?)", (evidence_id, dump(evidence)))
        store.execute("INSERT OR IGNORE INTO application_evidence VALUES (?,?)", (app_id, evidence_id))
    return new


def record_inspirations(store, proposals, keys, date):
    count = 0
    for proposed in proposals:
        title = norm(proposed["title"])
        hypothesis = norm(proposed["hypothesis"])
        ref = key("h-", hypothesis)
        payload = {field: value for field, value in proposed.items() if field != "idea_keys"}
        payload.update(id=ref, publication_date=date,
                       idea_ids=sorted({keys.get(item, item) for item in proposed["idea_keys"]}))
        count += store.execute("INSERT OR IGNORE INTO inspirations VALUES (?,?,?,?)",
                               (ref, title, hypothesis, dump(payload))).rowcount
    return count


def add_concepts(store, items):
    now = datetime.now(UTC).isoformat(timespec="seconds")
    keys = {}
    for item in items:
        fields = {field: value for field, value in item.items() if field != "key"}
        node_id = key("c-", norm(fields["english"]))
        _put_concept(store, node_id, fields, now)
        keys[item["key"]] = node_id
    return keys


def absorb(store, plan, references):
    keys = add_concepts(store, plan["concepts"])
    changed = 0
    for item in plan["applications"]:
        changed += _application(store, item, references, keys)
    relations = [edge_tuple(keys.get(edge["source"], edge["source"]), keys.get(edge["target"], edge["target"]),
                            edge["relation"]) for edge in plan["relations"]]
    links = store.executemany("INSERT OR IGNORE INTO concept_edges VALUES (?,?,?)", relations).rowcount
    if keys or changed or links:
        store.execute("INSERT INTO concept_history(operation,payload) VALUES (?,?)", ("absorption", dump({
            "new_ids": keys, "evidence": sorted(references), "relations": relations,
        })))
    return {"ideas_added": len(keys), "applications_added": changed, "ideas_updated": 0,
            "ideas_superseded": 0, "inspirations_added": 0}


def maintain(store, plan, active, date, new_keys):
    now = datetime.now(UTC).isoformat(timespec="seconds")
    merges = {item["source"]: item["target"] for item in plan["merges"]}
    historical_edges = edges(store)
    if merges:
        for source, target in merges.items():
            store.execute("INSERT OR IGNORE INTO application_concepts SELECT application_id,? "
                          "FROM application_concepts WHERE concept_id=?", (target, source))
            store.execute("DELETE FROM application_concepts WHERE concept_id=?", (source,))
            store.execute("INSERT OR IGNORE INTO concept_redirects SELECT old_id,? "
                          "FROM concept_redirects WHERE successor=?", (target, source))
            store.execute("DELETE FROM concept_redirects WHERE successor=?", (source,))
            store.execute("INSERT INTO concept_redirects VALUES (?,?)", (source, target))
            store.execute("DELETE FROM concept_edges WHERE source=? OR target=?", (source, source))
        store.executemany("INSERT OR IGNORE INTO concept_edges VALUES (?,?,?)", remap_edges(historical_edges, merges))
    edits = {item["key"]: {field: value for field, value in item.items() if field != "key"} for item in plan["edits"]}
    for source, target in merges.items():
        follower, survivor = active[source], active[target]
        fields = edits.setdefault(target, survivor.copy())
        existing = names(fields)
        fields["aliases"] = list(dict.fromkeys([*fields["aliases"], *(name for name in
            (follower["name"], follower["english"], *follower["aliases"]) if norm(name) not in existing)]))
        fields["domains"] = sorted(set(fields["domains"]) | set(follower["domains"]))
    updated = 0
    for node_id, fields in edits.items():
        previous = active[node_id]
        known = names(fields)
        fields["aliases"] = list(dict.fromkeys([*fields["aliases"], *(name for name in
            (previous["name"], previous["english"], *previous["aliases"]) if norm(name) not in known)]))
        updated += _put_concept(store, node_id, fields, now, previous)
    additions = [edge_tuple(item["source"], item["target"], item["relation"]) for item in plan["relations"]]
    connection_count = store.executemany("INSERT OR IGNORE INTO concept_edges VALUES (?,?,?)", additions).rowcount
    if merges or updated or connection_count:
        store.execute("INSERT INTO concept_history(operation,payload) VALUES (?,?)", ("maintenance", dump({
            "date": date, "plan": plan, "previous": {node: active[node] for node in set(edits) | merges.keys()},
            "edges": historical_edges,
        })))
    return {"ideas_updated": updated, "ideas_superseded": len(merges), "relations_added": connection_count,
            "inspirations_added": record_inspirations(store, plan["inspirations"], new_keys, date)}


def remap_edges(relations, merges):
    for source, target, relation in relations:
        source, target = merges.get(source, source), merges.get(target, target)
        if source != target:
            yield edge_tuple(source, target, relation)


def _grams(text):
    return {part[i:i + 2] for part in HAN.findall(text) for i in range(len(part) - 1)}


def ranked_nodes(active, query, *, problem=False):
    query = norm(query)
    if not query:
        return list(active.values())
    grams = _grams(query) - {"如何", "怎样", "不同", "提高", "方法", "问题"}
    english = {word for word in WORD.findall(query) if word.isascii() and len(word) >= 3}
    matched = []
    for node in active.values():
        spellings = names(node)
        searchable = norm(" ".join((node["definition"], node["problem"], node["group"], *node["domains"], *spellings)))
        if problem:
            named = sum(1 for name in spellings if len(name) >= 2 and (
                name in query if HAN.search(name) else f" {name} " in f" {query} "))
            overlap = len(grams & _grams(searchable)) + len(english & set(WORD.findall(searchable)))
            score = 20 * named + overlap if named or overlap >= 3 else 0
        else:
            score = 10 * (query in spellings) + (query in searchable)
        if score:
            matched.append((-score, node["id"], node))
    return [node for _, _, node in sorted(matched)]


def _index(store, active):
    totals = dict(store.execute("""
        SELECT concept_id,COUNT(DISTINCT json_array(paper_id,version)) FROM application_concepts
        JOIN applications ON applications.id=application_id GROUP BY concept_id
    """))
    domains = defaultdict(set)
    for node_id, raw in store.execute("SELECT concept_id,payload FROM application_concepts JOIN applications "
                                     "ON applications.id=application_id"):
        domains[node_id].update(json.loads(raw)["domains"])
    return {node_id: {**{field: node[field] for field in ("id", "name", "english", "group", "level")},
                      "domains": sorted(set(node["domains"]) | domains[node_id]), "paper_count": totals.get(node_id, 0)}
            for node_id, node in active.items()}


def catalog(root, query="", domain="", level=None, offset=0, limit=100):
    with graph_reader(root) as store:
        if store is None:
            return {"ideas": [], "domains": [], "total": 0}
        active = active_concepts(store)
        index = _index(store, active)
        candidates = [index[row["id"]] for row in ranked_nodes(active, query)
                      if (not domain or domain in index[row["id"]]["domains"])
                      and (level is None or row["level"] == level)]
        if not query:
            candidates.sort(key=lambda item: (item["group"], item["level"], item["name"]))
        return {"ideas": candidates[offset:offset + limit], "total": len(candidates),
                "domains": sorted({domain for row in index.values() for domain in row["domains"]})}


def tree(root, domain=""):
    with graph_reader(root) as store:
        if store is None:
            return {"ideas": [], "relations": []}
        index = _index(store, active_concepts(store))
        selected = {node_id: item for node_id, item in index.items() if not domain or domain in item["domains"]}
        return {"ideas": list(selected.values()), "relations": [edge for edge in edges(store)
                if edge[2] == "is_a" and edge[0] in selected and edge[1] in selected]}


def _read_application(store, app_id):
    row = store.execute("SELECT payload FROM applications WHERE id=?", (app_id,)).fetchone()
    if row is None:
        return None
    source = [dict(id=id_, **json.loads(raw)) for id_, raw in store.execute(
        "SELECT id,payload FROM graph_evidence JOIN application_evidence ON evidence_id=id "
        "WHERE application_id=? ORDER BY json_extract(payload,'$.page'),id", (app_id,))]
    return {**json.loads(row[0]), "id": app_id, "evidence": source, "idea_ids": [node for node, in store.execute(
        "SELECT concept_id FROM application_concepts WHERE application_id=? ORDER BY concept_id", (app_id,))]}


def application(root, app_id):
    with graph_reader(root) as store:
        if store is None or (item := _read_application(store, app_id)) is None:
            return None
        active = active_concepts(store)
        return {**item, "ideas": [{"id": node, "name": active[node]["name"]} for node in item["idea_ids"]]}


def _application_ids(store, node_id, limit=-1, offset=0):
    return [app for app, in store.execute(
        "SELECT application_id FROM application_concepts JOIN applications ON application_id=id WHERE concept_id=? "
        "ORDER BY json_extract(payload,'$.publication_date') DESC,id LIMIT ? OFFSET ?", (node_id, limit, offset))]


def detail(root, node_id, offset=0, limit=20):
    with graph_reader(root) as store:
        if store is None:
            return None
        active = active_concepts(store)
        index = _index(store, active)
        if node_id not in active:
            successors = [index[node] for node in resolve(store, [node_id], active)]
            return {"successors": successors} if successors else None
        links = [{"idea": index[target if node_id == source else source], "relation": relation,
                  "outgoing": node_id == source} for source, target, relation in edges(store)
                 if node_id in (source, target)]
        return {**active[node_id], **index[node_id], "links": links,
                "applications_total": len(_application_ids(store, node_id)),
                "applications": [_read_application(store, app) for app in _application_ids(store, node_id, limit, offset)]}


def neighborhood(root, node_id, relations=(), *, limit=20):
    with graph_reader(root) as store:
        if store is None:
            return None
        index = _index(store, active_concepts(store))
        if node_id not in index:
            return None
        visible = [edge for edge in edges(store) if node_id in edge[:2] and (not relations or edge[2] in relations)]
        applications = _application_ids(store, node_id, 5) if not relations or "applied_in" in relations else []
        result = [index[node_id]]
        connected = list(dict.fromkeys(other for edge in visible for other in edge[:2] if other != node_id))
        connected = connected[:limit - len(applications)]
        result.extend(index[other] for other in connected)
        for app in applications:
            title, = store.execute("SELECT json_extract(payload,'$.title') FROM applications WHERE id=?", (app,)).fetchone()
            result.append({"id": app, "name": title, "level": 3})
        ids = {node["id"] for node in result}
        return {"ideas": result, "relations": [edge for edge in visible if set(edge[:2]) <= ids]
                + [(node_id, app, "applied_in") for app in applications]}


def _compact(node):
    return {field: node[field] for field in ("id", "name", "english", "aliases", "definition", "problem", "domains")}


def recall(store, query, limit=28):
    active = active_concepts(store)
    if len(active) <= limit:
        return {node_id: _compact(node) for node_id, node in active.items()}
    selected = [node["id"] for node in ranked_nodes(active, query, problem=True)[:limit - 5]]
    neighbors = [other for source, target, _ in edges(store) for node, other in ((source, target), (target, source))
                 if node in selected]
    ordered = dict.fromkeys([*selected, *neighbors, *(node_id for node_id, node in active.items() if node["level"] == 0)])
    return {node_id: _compact(active[node_id]) for node_id in list(ordered)[:limit]}


def problem_sources(root, question):
    with graph_reader(root) as store:
        if store is None:
            return {"ideas": [], "applications": [], "relations": []}
        active = active_concepts(store)
        ranked = ranked_nodes(active, question, problem=True)[:8]
        ids = {node["id"] for node in ranked}
        applications = list(dict.fromkeys(app for node in ranked for app in _application_ids(store, node["id"], 2)))
        return {"ideas": [_compact(node) for node in ranked], "relations": [edge for edge in edges(store)
                if set(edge[:2]) <= ids], "applications": [_read_application(store, app) for app in applications[:8]]}
