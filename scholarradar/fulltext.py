"""Fetch bounded public PDFs and extract page-addressable research text."""

import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from subprocess import PIPE, TimeoutExpired, run
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from scholarradar.historical import OPENALEX_ID
from scholarradar.metadata import ID, openalex_request


MAX_PDF_BYTES = 32 * 1024 * 1024
MAX_TEXT = 180_000
OPEN_PDF_HOSTS = frozenset({
    "arxiv.org", "www.arxiv.org", "export.arxiv.org", "optimization-online.org",
    "www.optimization-online.org", "proceedings.mlr.press", "proceedings.neurips.cc",
    "proceedings.iclr.cc", "openreview.net", "openaccess.thecvf.com", "aclanthology.org", "hal.science", "inria.hal.science",
})


class FullTextUnavailable(ValueError):
    """No usable publicly available text was located for this candidate."""


def _trusted_pdf_url(url):
    try:
        parts = urlsplit(url)
        pmlr = parts.hostname == "raw.githubusercontent.com" and re.fullmatch(
            r"/mlresearch/v\d+/main/assets/([\w-]+)/\1\.pdf", parts.path)
        return (parts.scheme == "https" and (parts.hostname in OPEN_PDF_HOSTS or bool(pmlr))
                and parts.port in (None, 443) and parts.username is None)
    except ValueError:
        return False


class _PublicPDFRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        if not _trusted_pdf_url(new_url):
            raise FullTextUnavailable("PDF redirected outside supported repositories")
        return super().redirect_request(request, file, code, message, headers, new_url)


def _canonical_pdf(paper):
    match = ID.fullmatch(paper["paper_id"])
    if match is None:
        return None
    version = str(paper["version"]).removeprefix("v")
    suffix = f"v{version}" if version.isascii() and version.isdigit() else ""
    return f"https://arxiv.org/pdf/{match['id']}{suffix}"


def _openalex_pdf(paper):
    work_id = paper.get("work_id", "")
    if not isinstance(work_id, str) or OPENALEX_ID.fullmatch(work_id) is None:
        return None
    work = openalex_request(f"works/{work_id}", {"select": "best_oa_location,locations"})
    locations = [work.get("best_oa_location") or {}, *(work.get("locations") or [])]
    return next((location["pdf_url"] for location in locations if location.get("is_oa")
                 and location.get("pdf_url") and _trusted_pdf_url(location["pdf_url"])), None)


def _download_pdf(url):
    request = Request(url, headers={"User-Agent": "ScholarRadar/1.0 (research full text)",
                                    "Accept": "application/pdf"})
    opener = build_opener(_PublicPDFRedirects())
    with opener.open(request, timeout=30) as response:
        data = response.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
        raise FullTextUnavailable("Document is outside supported PDF bounds")
    return data


def pdf_path(root, paper_id, version):
    """Return the path for an optionally supplied local copy of a candidate PDF."""
    key = sha256(f"{paper_id}\0{version}".encode()).hexdigest()
    return Path(root) / "fulltext" / f"{key}.pdf"


def _load_pdf(root, paper, *, download=True):
    path = pdf_path(root, paper["paper_id"], paper["version"])
    url = _canonical_pdf(paper)
    if path.is_file():
        if path.stat().st_size > MAX_PDF_BYTES:
            raise FullTextUnavailable("Local PDF exceeds size limit")
        data = path.read_bytes()
        if not url:
            origin = path.with_suffix(".source")
            url = origin.read_text(encoding="utf-8").strip() if origin.is_file() else paper.get("url") or ""
    else:
        if not download:
            raise FullTextUnavailable("No local PDF")
        direct = paper.get("pdf_url", "")
        url = url or (direct if _trusted_pdf_url(direct) else _openalex_pdf(paper))
        if not url:
            raise FullTextUnavailable("No PDF in a supported public repository")
        data = _download_pdf(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as file:
            staging = Path(file.name)
            try:
                file.write(data)
                file.close()
                if not _canonical_pdf(paper):
                    path.with_suffix(".source").write_text(url, encoding="utf-8")
                staging.replace(path)
            finally:
                staging.unlink(missing_ok=True)

    if not data.startswith(b"%PDF-"):
        raise FullTextUnavailable("Local document is not a PDF")
    return url, data


def _extract(data, last_page, *options):
    try:
        extracted = run(["pdftotext", "-q", "-enc", "UTF-8", "-f", "1", "-l", str(last_page),
                         *options, "-", "-"],
                        input=data, stdout=PIPE, stderr=PIPE, timeout=30, check=False)
    except TimeoutExpired as error:
        raise FullTextUnavailable("PDF text extraction timed out") from error
    if extracted.returncode:
        raise FullTextUnavailable("PDF text extraction failed")
    return extracted.stdout.decode("utf-8", errors="replace")


def _reading_order(lines):
    # A repeated start of long prose, with prose on its left, indicates two columns.
    starts = Counter(m.end() for line in lines for m in re.finditer(r"   +(?=\S)", line)
                     if m.end() >= 55 and len(line[m.end():].split()) >= 6)
    if not starts:
        return lines
    column, count = starts.most_common(1)[0]
    if count < 10 or sum(len(line[:column].split()) >= 6 for line in lines) < 10:
        return lines
    left, right = [], []
    for line in lines:
        # Keep spanning headings and table rows together.
        gaps = [m.end() for m in re.finditer(r"  +", line) if abs(m.end() - column) <= 9]
        if len(line) <= column or gaps:
            split = min(gaps, key=lambda x: abs(x - column)) if gaps else column
            left.append(line[:split])
            right.append(line[split:])
        else:
            left.extend(right)
            right.clear()
            left.append(line)
    return left + right


def clean_pages(data):
    """Keep the original page numbers and word order, including table rows."""
    pages = [page.strip().splitlines() for page in _extract(data, 500, "-layout").split("\f")]
    repeats = Counter(line.strip() for lines in pages if lines for line in (lines[0], lines[-1]))
    for number, lines in enumerate(pages, 1):
        body = [line for i, line in enumerate(lines)
                if i not in (0, len(lines) - 1) or
                (not line.strip().isdigit() and repeats[line.strip()] < 3)]
        kept = [" ".join(line.split()) for line in _reading_order(body) if line.strip()]
        if kept:
            yield {"page": number, "text": "\n".join(kept)}


def select_pages(pages, limit):
    if sum(len(p["text"]) for p in pages) <= limit:
        return pages
    # Prefer problem, method and experiment pages, including appendix ablations.
    important = re.compile(r"(?im)^(?:[\d.A-Z]+\s+)?(?:introduction|method|evaluation|experiment|"
                           r"ablation|discussion|limitation|related work|table \d|figure \d)")
    def priority(page):
        body = page["text"]
        return (page["page"] == 1, bool(important.search(body)), "references" not in body.lower())
    selected = []
    for page in sorted(pages, key=priority, reverse=True):
        if limit < 200:
            break
        selected.append({**page, "text": page["text"][:limit]})
        limit -= len(selected[-1]["text"])
    return sorted(selected, key=lambda p: p["page"])


def load_fulltext(root, paper, *, limit=MAX_TEXT):
    url, data = _load_pdf(root, paper)
    pages = list(clean_pages(data))
    total = sum(len(p["text"]) for p in pages)
    if total < 800:
        raise FullTextUnavailable("PDF has insufficient extractable body text")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        url = ""
    return {"url": url, "sha256": sha256(data).hexdigest(), "pages": select_pages(pages, limit),
            "truncated": total > limit or any(p["page"] == 500 for p in pages)}
