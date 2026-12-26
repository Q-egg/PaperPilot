"""Parse and validate one PDF before the repository begins a replacement transaction."""

import hashlib
import re
from pathlib import Path
from threading import Lock

import pymupdf

from research_core.common.hash_utils import scope_digest

from .chunker import passages as extract_passages

_PDF_LOCK = Lock()
_BIB_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.-]{0,159}")


def _reference(doc_id):
    return doc_id if _BIB_KEY.fullmatch(doc_id) else "Local" + scope_digest(doc_id)[:20]


def parse_pdf(path, doc_id=None, title=None, *, authors=None, year=None, doi=None, venue=None):
    path = Path(path)
    doc_id = str(doc_id if doc_id is not None else path.stem).strip()
    if not doc_id:
        raise ValueError("A document ID is required.")
    data = path.read_bytes()
    version = hashlib.sha256(data).hexdigest()
    # Parse before the transaction so a broken replacement leaves the old version intact.
    with _PDF_LOCK, pymupdf.open(stream=data, filetype="pdf") as pdf:
        if not pdf.is_pdf or pdf.needs_pass:
            raise ValueError("An unencrypted PDF is required.")
        metadata = pdf.metadata or {}
        passages = list(extract_passages(pdf))
        pages = len(pdf)
    if not passages:
        raise ValueError("No extractable PDF text. Index an OCR text layer first.")
    if authors is None:
        authors = metadata.get("author", "")
    if isinstance(authors, str):
        authors = re.split(r"\s+and\s+|[;；]", authors)
    if year is not None and not re.fullmatch(r"[12]\d{3}", str(year)):
        raise ValueError("Provide a four-digit publication year.")
    abstract = " ".join(
        text for _, section, text in passages if re.search(r"\babstract\b|摘要", section, re.I)
    )
    record = {
        "doc_id": doc_id,
        "paper_id": doc_id,
        "citation_key": _reference(doc_id),
        "title": str(title or metadata.get("title") or doc_id).strip(),
        "year": int(year) if year else None,
        "doi": doi,
        "venue": venue,
        "authors": [name.strip() for name in authors if name.strip()],
        "version": version,
        "pages": pages,
        "fragments": len(passages),
        "abstract": abstract[:2000],
        "verification": "local_pdf",
    }
    return record, passages
