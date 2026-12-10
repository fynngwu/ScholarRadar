"""Evaluate the declared preference on the fixed T09.2 arXiv corpus."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import perf_counter

from sklearn.metrics import ndcg_score, roc_auc_score

from scholarradar.embeddings import REPRESENTATION, SCHEMA
from scholarradar.preferences import recommend, set_feedback, train_preferences


def evaluate(source, labels):
    train, test = labels["train"], labels["test"]
    if train.keys() & test.keys():
        raise ValueError("Training and test labels must be disjoint")

    with TemporaryDirectory() as directory:
        database = Path(directory) / "evaluation.sqlite3"
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as originals:
            rows = originals.execute("SELECT * FROM paper_embeddings WHERE representation = ?",
                                     (REPRESENTATION,)).fetchall()
        paper_ids = {row[1] for row in rows}
        if len(paper_ids) != 121 or not (train.keys() | test.keys()) <= paper_ids:
            raise ValueError("Expected the 121-paper T09.2 corpus including all labeled papers")
        with closing(sqlite3.connect(database)) as copy, copy:
            copy.execute(SCHEMA)
            copy.executemany("INSERT INTO paper_embeddings VALUES (?, ?, ?, ?, ?, ?)", rows)

        user = "isolated-test"
        for paper_id, (vote, _) in train.items():
            set_feedback(database, user, paper_id, vote)
        started = perf_counter()
        training = train_preferences(database, user, holdout_ids=test)
        training_seconds = perf_counter() - started
        if training["status"] != "trained" or training["random_negative"] != len(paper_ids) - len(train) - len(test):
            raise ValueError("Unexpected training set size")

        started = perf_counter()
        ranking = recommend(database, user, paper_ids=list(test), limit=len(test))["papers"]
        ranking_seconds = perf_counter() - started

    if {row["paper_id"] for row in ranking} != test.keys():
        raise ValueError("The ranking did not cover every held-out paper")
    observed = [int(test[row["paper_id"]][0] == 1) for row in ranking]
    probabilities = [row["probability"] for row in ranking]
    return {
        "documents": len(paper_ids), "training": training,
        "training_seconds": training_seconds, "ranking_seconds": ranking_seconds,
        "test_count": len(test), "roc_auc": roc_auc_score(observed, probabilities),
        "ndcg_at_5": ndcg_score([observed], [probabilities], k=5),
        "precision_at_4": sum(observed[:4]) / 4,
        "ranking": [{**row, "test_vote": test[row["paper_id"]][0]} for row in ranking],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Path to the read-only T09.2 benchmark database")
    args = parser.parse_args()
    labels = json.loads(Path(__file__).with_name("labels.json").read_text(encoding="utf-8"))
    print(json.dumps(evaluate(args.database, labels), ensure_ascii=False, indent=2, allow_nan=False))
