"""Restore the versioned T04 input from its manifest and verify the source text."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
from pathlib import Path
import re
from urllib.request import urlopen

from experiments.t04.run import DIRECTORY, read, write


TITLE = re.compile(r'<h1[^>]*class="title[^>]*>\s*<span[^>]*>Title:</span>(.*?)</h1>', re.S)
ABSTRACT = re.compile(
    r'<blockquote[^>]*class="abstract[^>]*>\s*<span[^>]*>Abstract:</span>(.*?)</blockquote>', re.S
)


def source_text(pattern, page):
    match = pattern.search(page)
    if not match:
        raise ValueError("Missing title or abstract in arXiv response")
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", match[1])).split())


def restore(row):
    url = f"https://arxiv.org/abs/{row['paper_id']}v{row['version']}"
    with urlopen(url, timeout=20) as response:
        page = response.read().decode("utf-8")
    title = source_text(TITLE, page)
    abstract = source_text(ABSTRACT, page)
    if title != row["title"] or hashlib.sha256(abstract.encode()).hexdigest() != row["abstract_sha256"]:
        raise ValueError(f"arXiv source no longer matches the frozen input for {url}")
    return {**row, "abstract": abstract}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with ThreadPoolExecutor(max_workers=4) as pool:
        papers = list(pool.map(restore, read(DIRECTORY / "manifest.json")))
    write(args.output, papers)


if __name__ == "__main__":
    main()
