"""Fetch bounded public PDFs and extract page-addressable research text."""

from hashlib import sha256
from pathlib import Path
from subprocess import PIPE, TimeoutExpired, run
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from scholarradar.historical import OPENALEX_ID
from scholarradar.metadata import ID, openalex_request


MAX_PDF_BYTES = 32 * 1024 * 1024
MAX_PAGES = 32
MAX_TEXT = 16_000
MAX_PAGE_TEXT = 3_000
OPEN_PDF_HOSTS = frozenset({
    "arxiv.org", "www.arxiv.org", "export.arxiv.org", "optimization-online.org",
    "www.optimization-online.org", "proceedings.mlr.press", "proceedings.neurips.cc",
    "openaccess.thecvf.com", "aclanthology.org", "hal.science", "inria.hal.science",
})


class FullTextUnavailable(ValueError):
    """No usable publicly available text was located for this candidate."""


def _trusted_pdf_url(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in OPEN_PDF_HOSTS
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
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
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
        url = url or _openalex_pdf(paper)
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


def load_first_page(root, paper, *, download=True):
    """Return the versioned PDF's first page with line spacing for byline parsing."""
    url, data = _load_pdf(root, paper, download=download)
    return f"{url}#page=1", _extract(data, 1, "-layout")


def load_fulltext(root, paper):
    """Return the supplied PDF's URL, fingerprint and bounded page passages."""
    url, data = _load_pdf(root, paper)
    pages = []
    remaining = MAX_TEXT
    for number, page in enumerate(_extract(data, MAX_PAGES).split("\f"), 1):
        passage = " ".join(page.split())[:MAX_PAGE_TEXT]
        if passage:
            pages.append({"page": number, "text": passage[:remaining]})
            remaining -= min(remaining, len(passage))
        if remaining == 0:
            break
    if MAX_TEXT - remaining < 800:
        raise FullTextUnavailable("PDF has insufficient extractable body text")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        url = ""
    return {"url": url, "sha256": sha256(data).hexdigest(), "pages": pages}
