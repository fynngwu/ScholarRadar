"""Index paper titles and abstracts with GTE-Large and find similar papers."""

import argparse
from contextlib import closing
from hashlib import sha256
from heapq import nlargest
import json
import math
import os
from pathlib import Path
import sqlite3
from struct import Struct
from time import perf_counter


MODEL = "thenlper/gte-large"
REVISION = "4bef63f39fcc5e2d6b0aae83089f307af4970164"
MAX_TOKENS = 512
DIMENSIONS = 1024
INBOX_SNAPSHOT = "scholar-inbox"
VECTOR = Struct(f"<{DIMENSIONS}f")
REPRESENTATION = f"{MODEL}@{REVISION}:title-sep-abstract:mean-l2:{MAX_TOKENS}:v1"
DATABASE = Path("data/archive/analysis.sqlite3")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS paper_embeddings (
    representation TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    version TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    title TEXT NOT NULL,
    embedding BLOB NOT NULL CHECK (length(embedding) = {VECTOR.size}),
    PRIMARY KEY (representation, paper_id, version)
) WITHOUT ROWID
"""
UPSERT = """
INSERT INTO paper_embeddings (representation, paper_id, version, content_hash, title, embedding)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (representation, paper_id, version) DO UPDATE SET
    content_hash = excluded.content_hash,
    title = excluded.title,
    embedding = excluded.embedding
WHERE paper_embeddings.content_hash != excluded.content_hash
"""


class GTEEncoder:
    def __init__(self, *, device="cpu", offline=False):
        try:
            import torch
            from transformers import AutoModel, AutoTokenizer
        except ImportError as error:
            raise ValueError("Install requirements-embeddings.txt to encode papers") from error

        self.torch = torch
        self.device = torch.device(device)
        if self.device.type == "cuda" and not torch.cuda.is_available():
            raise ValueError("A CUDA device was requested, but CUDA is unavailable")
        options = {"revision": REVISION, "local_files_only": offline}
        self.tokenizer = AutoTokenizer.from_pretrained(MODEL, **options)
        self.model = AutoModel.from_pretrained(MODEL, use_safetensors=True, **options).to(self.device).eval()
        if self.device.type == "mps":
            self.model.half()

    def __call__(self, texts):
        torch = self.torch
        inputs = self.tokenizer(texts, padding=True, truncation=True, max_length=MAX_TOKENS,
                                return_tensors="pt").to(self.device)
        with torch.inference_mode():
            hidden = self.model(**inputs).last_hidden_state.float()
            mask = inputs.attention_mask.unsqueeze(-1)
            pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1)
            return torch.nn.functional.normalize(pooled, dim=1).cpu().tolist()


def paper_text(title, abstract):
    return " [SEP] ".join(" ".join(field.split()) for field in (title, abstract))


def _papers(rows):
    if not isinstance(rows, list):
        raise ValueError("Expected a paper list or an object with a papers list")
    papers = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Expected each paper to be a JSON object")
        fields = [row.get(key) for key in ("paper_id", "title", "abstract")]
        if not all(isinstance(field, str) and field.strip() for field in fields):
            raise ValueError("Each paper needs a nonempty paper_id, title and abstract")
        paper_id, title = (" ".join(field.split()) for field in fields[:2])
        version = str(row.get("version"))
        if version not in ("openalex", INBOX_SNAPSHOT):
            if not version.isascii() or not version.isdecimal() or int(version) < 1:
                raise ValueError(f"Invalid version for {paper_id}")
            version = str(int(version))
        text = paper_text(title, fields[2])
        paper = (title, text, sha256(text.encode("utf-8")).hexdigest())
        key = (paper_id, version)
        if papers.setdefault(key, paper) != paper:
            raise ValueError(f"Conflicting content for paper {paper_id}, version {version}")
    return papers


def index_papers(database, rows, *, batch_size=8, encoder=None, device="cpu", offline=False):
    if batch_size < 1:
        raise ValueError("Batch size must be positive")
    started = perf_counter()
    papers = _papers(rows)
    database.parent.mkdir(parents=True, exist_ok=True)
    encoded = 0
    batches = 0
    with closing(sqlite3.connect(database, timeout=30)) as store:
        store.execute(SCHEMA)
        pending = []
        for (paper_id, version), (title, text, digest) in papers.items():
            key = (REPRESENTATION, paper_id, version)
            cached = store.execute("""
                SELECT content_hash FROM paper_embeddings WHERE representation = ? AND paper_id = ? AND version = ?
            """, key).fetchone()
            if cached != (digest,):
                pending.append((key, title, text, digest))

        for offset in range(0, len(pending), batch_size):
            batch = pending[offset:offset + batch_size]
            if encoder is None:
                encoder = GTEEncoder(device=device, offline=offline)
            vectors = encoder([text for _, _, text, _ in batch])
            records = []
            for (key, title, _, digest), vector in zip(batch, vectors, strict=True):
                if len(vector) != DIMENSIONS or not math.isclose(math.hypot(*vector), 1, abs_tol=1e-5):
                    raise ValueError("Encoder returned an invalid normalized vector")
                records.append((*key, digest, title, VECTOR.pack(*vector)))
            with store:
                store.executemany(UPSERT, records)
            encoded += len(records)
            batches += 1

    return {"representation": REPRESENTATION, "dimensions": DIMENSIONS, "papers": len(papers),
            "encoded": encoded, "cached": len(papers) - encoded, "encoded_batches": batches,
            "elapsed_seconds": perf_counter() - started}


def index_for_preferences(database, papers):
    return index_papers(database, sorted(papers, key=lambda row: len(row["abstract"])),
                        batch_size=int(os.environ.get("SCHOLARRADAR_EMBEDDING_BATCH_SIZE", "8")),
                        device=os.environ.get("SCHOLARRADAR_EMBEDDING_DEVICE", "cpu"),
                        offline=os.environ.get("SCHOLARRADAR_EMBEDDINGS_OFFLINE", "0") == "1")


def similar_papers(database, paper_id, *, version=None, limit=5):
    if limit < 1:
        raise ValueError("Limit must be positive")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as store:
        store.execute("BEGIN")
        query = store.execute("""
            SELECT version, title, embedding FROM paper_embeddings
            WHERE representation = ? AND paper_id = ? AND version = COALESCE(?, version)
            ORDER BY CAST(version AS INTEGER) DESC LIMIT 1
        """, (REPRESENTATION, paper_id, version)).fetchone()
        if query is None:
            raise ValueError(f"No cached embedding for paper {paper_id} (version {version or 'latest'})")
        query_version, query_title, raw_vector = query
        vector = VECTOR.unpack(raw_vector)
        candidates = store.execute("""
            WITH latest AS (
                SELECT paper_id, COALESCE(MAX(CAST(NULLIF(version, 'openalex') AS INTEGER)), 'openalex') AS version
                FROM paper_embeddings WHERE representation = ? AND paper_id != ? AND version != ? GROUP BY paper_id
            )
            SELECT p.paper_id, p.version, p.title, p.embedding FROM latest AS l
            JOIN paper_embeddings AS p ON p.representation = ? AND p.paper_id = l.paper_id AND p.version = l.version
            ORDER BY p.paper_id
        """, (REPRESENTATION, paper_id, INBOX_SNAPSHOT, REPRESENTATION))
        scored = ((math.fsum(a * b for a, b in zip(vector, VECTOR.unpack(blob))), candidate_id, ver, title)
                  for candidate_id, ver, title, blob in candidates)
        neighbors = nlargest(limit, scored, key=lambda item: item[0])
    return {"paper_id": paper_id, "version": query_version, "title": query_title, "neighbors": [
        {"paper_id": key, "version": ver, "title": title, "cosine": max(-1.0, min(1.0, cosine))}
        for cosine, key, ver, title in neighbors
    ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATABASE)
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", help="Encode new or changed papers from a JSON snapshot")
    index.add_argument("papers", type=Path)
    index.add_argument("--batch-size", type=int, default=8)
    index.add_argument("--device", default="cpu", help="PyTorch device, e.g. cpu or cuda:0")
    index.add_argument("--offline", action="store_true", help="Load the model only from the local Hugging Face cache")
    similar = commands.add_parser("similar", help="Retrieve nearest neighbors of a cached paper")
    similar.add_argument("paper_id")
    similar.add_argument("--version")
    similar.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    try:
        if args.command == "index":
            source = json.loads(args.papers.read_text(encoding="utf-8"))
            rows = source.get("papers") if isinstance(source, dict) else source
            result = index_papers(args.database, rows, batch_size=args.batch_size,
                                  device=args.device, offline=args.offline)
        else:
            result = similar_papers(args.database, args.paper_id, version=args.version, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"Paper embeddings error: {error}\n")


if __name__ == "__main__":
    main()
