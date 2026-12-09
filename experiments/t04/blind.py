"""Create a paper-wise anonymized packet and a separate reveal key."""
import argparse
import json
from pathlib import Path
import secrets

from experiments.t04.run import read, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("runs", type=Path)
    parser.add_argument("packet", type=Path)
    parser.add_argument("key", type=Path)
    parser.add_argument("--sizes", type=int, nargs="+", required=True)
    parser.add_argument("--papers", nargs="+", help="identify a subset of the frozen sample")
    args = parser.parse_args()
    if args.packet.exists() or args.key.exists():
        parser.error("use a fresh packet and key")
    sample = read(args.sample)
    arms = {}
    for size in args.sizes:
        arms[size] = {
            row["paper_id"]: (row["result"], row["literal_evidence"])
            for start in range(0, 50, size)
            if (batch := args.runs / f"{size}-{start}.json").is_file()
            for row in read(batch)["papers"]
        }
    packet = {}
    key = {}
    rng = secrets.SystemRandom()
    selected = args.papers or list(sample)
    if any(paper_id not in sample for paper_id in selected):
        parser.error("requested paper is outside the frozen sample")
    if any(paper_id not in arms[size] for size in args.sizes for paper_id in selected):
        parser.error("complete the selected paper's calls before masking results")
    for paper_id in selected:
        order = rng.sample(args.sizes, len(args.sizes))
        key[paper_id] = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", order))
        packet[paper_id] = {
            label: dict(zip(("output", "literal_evidence"), arms[size][paper_id], strict=True))
            for label, size in key[paper_id].items()
        }
    write(args.packet, packet)
    write(args.key, key)


if __name__ == "__main__":
    main()
