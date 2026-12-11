"""Store paper feedback, fit user-specific preferences, and rank cached papers."""

import argparse
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from heapq import nsmallest
import json
from math import fsum, tanh
from pathlib import Path
from random import Random
import sqlite3
from struct import Struct

from scholarradar.embeddings import DATABASE, DIMENSIONS, INBOX_SNAPSHOT, REPRESENTATION, VECTOR, paper_text
from scholarradar.metadata import ID


DEFAULT_USER = "local"
MIN_EXPLICIT = 2
MAX_BACKGROUND = 5000
C = 0.05
PCA_C = 0.1
PCA_DIMENSIONS = 256
V = 0.8
S = 5.0
COEFFICIENTS = Struct(f"<{DIMENSIONS}d")
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS paper_feedback (
    user_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    vote INTEGER NOT NULL CHECK (vote IN (-1, 0, 1)),
    PRIMARY KEY (user_id, paper_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS preference_models (
    user_id TEXT PRIMARY KEY,
    representation TEXT NOT NULL,
    coefficients BLOB NOT NULL CHECK (length(coefficients) = {COEFFICIENTS.size}),
    intercept REAL NOT NULL,
    training TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS imported_feedback (
    user_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    vote INTEGER NOT NULL CHECK (vote IN (-1, 1)),
    PRIMARY KEY (user_id, paper_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS preference_background (
    user_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    PRIMARY KEY (user_id, paper_id)
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class PreferenceModel:
    coefficients: tuple
    intercept: float
    training: dict

    def probability(self, vector):
        logit = self.intercept + fsum(a * b for a, b in zip(self.coefficients, VECTOR.unpack(vector), strict=True))
        return 0.5 + 0.5 * tanh(logit / 2)


def _paper_id(value):
    value = value.strip()
    if not value:
        raise ValueError("Paper ID must be nonempty")
    match = ID.fullmatch(value)
    return match["id"] if match else value


def _has_table(store, name):
    return store.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _write_store(database):
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(database, timeout=30)


def _read_store(database):
    return sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)


def set_feedback(database, user_id, paper_id, vote):
    """Persist +1, -1, or 0 (cancel) and invalidate the model on real changes."""
    paper_id = _paper_id(paper_id)
    changed = bool(set_feedback_batch(database, user_id, [paper_id], vote))
    return {"user_id": user_id, "paper_id": paper_id, "vote": vote, "changed": changed}


def set_feedback_batch(database, user_id, paper_ids, vote):
    """Apply one rating to the selected papers in a single transaction."""
    if not user_id.strip() or type(vote) is not int or vote not in (-1, 0, 1):
        raise ValueError("A user ID and a vote of -1, 0 or 1 are required")
    paper_ids = list(dict.fromkeys(map(_paper_id, paper_ids)))
    with closing(_write_store(database)) as store:
        store.executescript(SCHEMA)
        with store:
            store.execute("BEGIN IMMEDIATE")
            current = _feedback(store, user_id)
            changed = [paper_id for paper_id in paper_ids if current.get(paper_id, 0) != vote]
            if changed:
                store.executemany("""
                    INSERT INTO paper_feedback VALUES (?, ?, ?)
                    ON CONFLICT (user_id, paper_id) DO UPDATE SET vote = excluded.vote
                """, ((user_id, paper_id, vote) for paper_id in changed))
                store.execute("DELETE FROM preference_models WHERE user_id = ?", (user_id,))
    return changed


def _feedback(store, user_id):
    imported = _imported_feedback(store, user_id) if _has_table(store, "imported_feedback") else {}
    local = dict(store.execute("SELECT paper_id, vote FROM paper_feedback WHERE user_id = ?", (user_id,)))
    return {**imported, **local}


def _imported_feedback(store, user_id):
    return dict(store.execute("SELECT paper_id, vote FROM imported_feedback WHERE user_id = ?", (user_id,)))


def _background(store, user_id):
    return {paper_id for paper_id, in store.execute(
        "SELECT paper_id FROM preference_background WHERE user_id = ?", (user_id,))}


def import_preferences(database, votes, background_ids, user_id=DEFAULT_USER):
    """Replace a local import atomically while retaining local vote overrides."""
    if not user_id.strip() or any(type(vote) is not int or vote not in (-1, 1) for vote in votes.values()):
        raise ValueError("Imported votes must be explicit positive or negative ratings")
    normalized = {_paper_id(paper_id): vote for paper_id, vote in votes.items()}
    if len(normalized) != len(votes):
        raise ValueError("Duplicate canonical paper IDs in the imported votes")
    pool = {_paper_id(value) for value in background_ids}
    if len(pool - normalized.keys()) <= PCA_DIMENSIONS:
        raise ValueError(f"PCA needs at least {PCA_DIMENSIONS + 1} unrated background papers")
    with closing(_write_store(database)) as store:
        store.executescript(SCHEMA)
        with store:
            store.execute("BEGIN IMMEDIATE")
            if normalized == _imported_feedback(store, user_id) and pool == _background(store, user_id):
                return False
            store.execute("DELETE FROM imported_feedback WHERE user_id = ?", (user_id,))
            store.execute("DELETE FROM preference_background WHERE user_id = ?", (user_id,))
            store.executemany("INSERT INTO imported_feedback VALUES (?, ?, ?)",
                              ((user_id, paper_id, vote) for paper_id, vote in normalized.items()))
            store.executemany("INSERT INTO preference_background VALUES (?, ?)",
                              ((user_id, paper_id) for paper_id in sorted(pool)))
            store.execute("DELETE FROM preference_models WHERE user_id = ?", (user_id,))
    return True


def read_feedback(database, user_id=DEFAULT_USER):
    if not Path(database).is_file():
        return {}
    with closing(_read_store(database)) as store:
        return _feedback(store, user_id) if _has_table(store, "paper_feedback") else {}


def _embedding_ids(store):
    return (paper_id for paper_id, in store.execute("""
        SELECT DISTINCT paper_id FROM paper_embeddings WHERE representation = ? ORDER BY paper_id
    """, (REPRESENTATION,)))


def _embedding(store, paper_id, version=None):
    return store.execute("""
        SELECT version, title, content_hash, embedding FROM paper_embeddings
        WHERE representation = ? AND paper_id = ? AND version = COALESCE(?, version)
        ORDER BY CAST(version AS INTEGER) DESC LIMIT 1
    """, (REPRESENTATION, paper_id, version)).fetchone()


def _sample_weights(positive, negative, background):
    total = positive + negative + background
    normalizer = V * negative + (1 - V) * background
    return (total / positive, total * S * V / normalizer, total * S * (1 - V) / normalizer)


def prefilter_relevance(probability):
    """Remove the training weights' S:1 prior odds for the prefilter's relevance scale."""
    return S * probability / (1 - probability + S * probability)


def train_preferences(database, user_id=DEFAULT_USER, *, seed=0, holdout_ids=(), use_pca=None, persist=True):
    """Train from current feedback. Holdouts are withheld from all three training groups."""
    if not user_id.strip():
        raise ValueError("User ID must be nonempty")
    holdout = {_paper_id(value) for value in holdout_ids}
    with closing(_write_store(database)) as store:
        store.executescript(SCHEMA)
        store.execute("BEGIN")
        feedback = _feedback(store, user_id)
        curated = _background(store, user_id)
        if use_pca is None:
            use_pca = bool(curated)
        available = set(_embedding_ids(store)) - holdout if _has_table(store, "paper_embeddings") else set()
        positive = sorted(key for key, vote in feedback.items() if vote == 1 and key in available)
        negative = sorted(key for key, vote in feedback.items() if vote == -1 and key in available)
        counts = {"positive": len(positive), "explicit_negative": len(negative), "random_negative": 0}
        if not positive or len(positive) + len(negative) < MIN_EXPLICIT:
            return {"status": "insufficient_feedback", **counts}
        pool = sorted((available & curated if curated else available) - feedback.keys())
        background = Random(seed).sample(pool, min(MAX_BACKGROUND, len(pool)))
        counts["random_negative"] = len(background)
        if not negative and not background:
            return {"status": "insufficient_negatives", **counts}
        training_ids = [*positive, *negative, *background]
        explicit = set(positive + negative)
        vectors = b"".join(
            ((key in explicit and _embedding(store, key, INBOX_SNAPSHOT)) or _embedding(store, key))[3]
            for key in training_ids
        )

    if use_pca and len(background) <= PCA_DIMENSIONS:
        return {"status": "insufficient_pca_corpus", **counts}
    try:
        import numpy as np
        from sklearn.decomposition import PCA
        from sklearn.linear_model import LogisticRegression
    except ImportError as error:
        raise ValueError("Install requirements-preferences.txt to train the preference model") from error

    wp, wn, wr = _sample_weights(len(positive), len(negative), len(background))
    labels = [1] * len(positive) + [0] * (len(negative) + len(background))
    weights = [wp] * len(positive) + [wn] * len(negative) + [wr] * len(background)
    features = np.frombuffer(vectors, dtype="<f4").reshape(-1, DIMENSIONS).astype(np.float64)
    c = PCA_C if use_pca else C
    if use_pca:
        projection = PCA(PCA_DIMENSIONS, svd_solver="randomized", random_state=seed)
        projection.fit(features[-len(background):])
        features = projection.transform(features)
    regularization = {"alpha": 1 / c} if "alpha" in LogisticRegression().get_params() else {"C": c}
    classifier = LogisticRegression(solver="lbfgs", max_iter=1000, tol=1e-7, **regularization)
    classifier.fit(features, labels, sample_weight=weights)
    coefficients = classifier.coef_[0]
    intercept = float(classifier.intercept_[0])
    training = {**counts, "C": c, "V": V, "S": S, "seed": seed,
                "dimensions": features.shape[1],
                "weights": {"positive": wp, "explicit_negative": wn, "random_negative": wr}}
    if use_pca:
        # Compose the two affine maps so existing exact-version scorers need only one dot product.
        coefficients = coefficients @ projection.components_
        intercept -= float(projection.mean_ @ coefficients)
        training["pca_explained_variance"] = float(projection.explained_variance_ratio_.sum())
    if not persist:
        return {"status": "trained", "model": PreferenceModel(tuple(coefficients), intercept, training), **training}
    with closing(_write_store(database)) as store, store:
        store.execute("BEGIN IMMEDIATE")
        if feedback != _feedback(store, user_id):
            raise ValueError("Feedback changed during training. Run train again with the current feedback.")
        if curated != _background(store, user_id):
            raise ValueError("The background pool changed during training. Run train again.")
        store.execute("""
            INSERT INTO preference_models VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (user_id) DO UPDATE SET representation = excluded.representation,
                coefficients = excluded.coefficients, intercept = excluded.intercept, training = excluded.training
        """, (user_id, REPRESENTATION, COEFFICIENTS.pack(*coefficients), intercept, json.dumps(training)))
    return {"status": "trained", **training}


def _load_model(store, user_id):
    if not _has_table(store, "preference_models"):
        return None
    row = store.execute("""
        SELECT coefficients, intercept, training FROM preference_models WHERE user_id = ? AND representation = ?
    """, (user_id, REPRESENTATION)).fetchone()
    return PreferenceModel(COEFFICIENTS.unpack(row[0]), row[1], json.loads(row[2])) if row else None


def load_model(database, user_id=DEFAULT_USER):
    if not Path(database).is_file():
        return None
    with closing(_read_store(database)) as store:
        return _load_model(store, user_id)


def score_papers(database, papers, user_id=DEFAULT_USER, *, model=None):
    """Score exact cached candidate versions, leaving missing candidates for the existing prefilter."""
    scores = {}
    if not Path(database).is_file():
        return scores
    with closing(_read_store(database)) as store:
        store.execute("BEGIN")
        if model is None:
            model = _load_model(store, user_id)
        if model is None or not _has_table(store, "paper_embeddings"):
            return scores
        for paper in papers:
            key = paper["paper_id"]
            embedding = _embedding(store, key, str(paper["version"]))
            if embedding is not None:
                digest = sha256(paper_text(paper["title"], paper["abstract"]).encode("utf-8")).hexdigest()
                if digest == embedding[2]:
                    scores[key] = model.probability(embedding[3])
    return scores


def _scored_embeddings(store, model, keys):
    for key in keys:
        if row := _embedding(store, key):
            version, title, _, vector = row
            yield model.probability(vector), key, version, title


def _scored_archive(store, model, catalog, rated):
    store.execute("ATTACH DATABASE ? AS archive", (Path(catalog).resolve().as_uri() + "?mode=ro",))
    rows = store.execute("""
        SELECT e.paper_id, e.version, e.title, e.embedding
        FROM paper_embeddings AS e
        WHERE e.representation = ? AND e.paper_id NOT IN (SELECT value FROM json_each(?))
          AND EXISTS (SELECT 1 FROM archive.catalog_papers AS p WHERE p.paper_id = e.paper_id AND p.version = e.version)
        ORDER BY e.paper_id, CAST(e.version AS INTEGER) DESC
    """, (REPRESENTATION, json.dumps(sorted(rated))))
    previous = None
    for paper_id, version, title, vector in rows:
        if previous != paper_id:
            yield model.probability(vector), paper_id, version, title
            previous = paper_id


def recommend(database, user_id=DEFAULT_USER, *, limit=10, paper_ids=(), catalog=None):
    if limit < 1:
        raise ValueError("Limit must be positive")
    fallback = {"status": "fallback", "papers": []}
    if not Path(database).is_file():
        return fallback
    with closing(_read_store(database)) as store:
        store.execute("BEGIN")
        model = _load_model(store, user_id)
        if model is None or not _has_table(store, "paper_embeddings"):
            return fallback
        rated = {key for key, vote in _feedback(store, user_id).items() if vote}
        if catalog is not None:
            scored = _scored_archive(store, model, catalog, rated)
        else:
            keys = (dict.fromkeys(map(_paper_id, paper_ids)) if paper_ids else
                    (key for key in _embedding_ids(store) if key not in rated))
            scored = _scored_embeddings(store, model, keys)
        ranked = nsmallest(limit, scored, key=lambda row: (-row[0], row[1]))
    return {"status": "personalized", "papers": [
        {"paper_id": key, "version": version, "title": title, "probability": p, "score": 200 * p - 100}
        for p, key, version, title in ranked
    ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATABASE)
    parser.add_argument("--user", default=DEFAULT_USER)
    commands = parser.add_subparsers(dest="command", required=True)
    rate = commands.add_parser("rate", help="Like, dislike or cancel a paper rating")
    rate.add_argument("paper_id")
    rate.add_argument("vote", choices=("like", "dislike", "cancel"))
    train = commands.add_parser("train", help="Train or replace the saved model from current feedback")
    train.add_argument("--seed", type=int, default=0)
    ranking = commands.add_parser("recommend", help="Rank unread cached candidates or the supplied paper IDs")
    ranking.add_argument("paper_ids", nargs="*")
    ranking.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    try:
        if args.command == "rate":
            votes = {"like": 1, "dislike": -1, "cancel": 0}
            result = set_feedback(args.database, args.user, args.paper_id, votes[args.vote])
        elif args.command == "train":
            result = train_preferences(args.database, args.user, seed=args.seed)
        else:
            result = recommend(args.database, args.user, limit=args.limit, paper_ids=args.paper_ids)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"Paper preferences error: {error}\n")


if __name__ == "__main__":
    main()
