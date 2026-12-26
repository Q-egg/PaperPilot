"""Project-isolated local PDF library. Retrieval scores never certify a claim."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from threading import Lock

import pymupdf

from ._quality import CITE, ProjectStore, digest, norm, paragraphs, prose, sentences
from ._retrieval import HybridIndex, expand


_PDF_LOCK = Lock()
_HEADING = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)*[.)、]?\s+|[IVX]+[.]\s+|第[一二三四五六七八九十\d]+[章节]\s*)"
    r"[^\n。.!?！？,，]{1,88}|"
    r"abstract|introduction|background|related work|methods?|methodology|experiments?|"
    r"evaluation|results(?: and discussion)?|discussion|conclusions?|references|"
    r"摘要|引言|研究背景|相关工作|方法|实验|实验结果|结果与讨论|讨论|结论|参考文献", re.I
)
_BIB_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.-]{0,159}")
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?")
_NEGATION = re.compile(r"\b(?:not|no|never|without|cannot|fails?|failed)\b|并非|没有|未能|不能|无法|不")


def _passages(document):
    by_page = {page: title for _, title, page in document.get_toc() if page > 0}
    section = ""
    for page_no, page in enumerate(document, 1):
        section = by_page.get(page_no, section)
        for block in page.get_text("blocks", sort=True):
            if block[6] != 0:
                continue
            lines = []
            for line in block[4].splitlines():
                line = line.strip()
                if not line:
                    continue
                heading = _HEADING.fullmatch(line.rstrip(":："))
                if heading or sum(map(len, lines)) + len(line) > 1200:
                    if lines:
                        yield page_no, section, "\n".join(lines)
                        lines = []
                if heading:
                    section = line
                elif not (line == str(page_no) and
                          (block[1] < 30 or block[3] > page.rect.height - 30)):
                    lines.append(line)
            if lines:
                yield page_no, section, "\n".join(lines)


def _canonical(text):
    text = norm(prose(text))
    # Paired quotation marks around a whole sentence are presentation only.
    # Keep qualifiers, attributions and negation outside a quote in the claim.
    for opening, closing in (('"', '"'), ('“', '”'), ('「', '」'), ('``', "''")):
        if text.startswith(opening) and text.endswith(closing):
            text = text[len(opening):-len(closing)].strip().rstrip(".!?。！？")
            break
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"(?<=\d)\s+%", "%", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return " ".join(text.split())


def _supports(claim, quote):
    """Use verbatim sentence evidence, never infer entailment from topic overlap."""
    target = _canonical(claim)
    if len(target) < 4 or not re.search(r"[^\W\d_]", target):
        return False
    return any(target == _canonical(sentence) for _, sentence in sentences(quote))


def _reason(claim, quote):
    claim, quote = _canonical(claim), _canonical(quote)
    if bool(_NEGATION.search(claim)) != bool(_NEGATION.search(quote)):
        return "polarity_conflict"
    if _NUMBER.search(quote) and not set(_NUMBER.findall(claim)).issubset(_NUMBER.findall(quote)):
        return "numeric_conflict"
    return "review_required"


def _reference(doc_id):
    return doc_id if _BIB_KEY.fullmatch(doc_id) else "Local" + digest(doc_id)[:20]


def _claims(sections):
    for section, number, _, _, visible in paragraphs(sections):
        last = ""
        for offset, sentence in sentences(visible):
            claim = prose(sentence)
            for match in CITE.finditer(sentence):
                for key in match[1].split(","):
                    yield {"section": section, "paragraph": number,
                           "claim": claim or last, "cite_key": key.strip(),
                           "start": offset + match.start(1), "end": offset + match.end(1)}
            if claim:
                last = claim


class EvidenceLibrary(ProjectStore):
    def __init__(self, root, user, project, *, rewriter=None):
        super().__init__(root, user, project)
        self._rewriter = rewriter or expand
        self._snapshot_lock = Lock()
        self._snapshot = None
        with self.connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS library (
                doc_id TEXT PRIMARY KEY, version TEXT NOT NULL, metadata TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS fragments (
                evidence_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                section TEXT NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL)""")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS fragment_order ON fragments(doc_id, ordinal)")

    def index_pdf(self, path, doc_id=None, title=None, *, authors=None, year=None, doi=None, venue=None):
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
            passages = list(_passages(pdf))
            pages = len(pdf)
        if not passages:
            raise ValueError("No extractable PDF text. Index an OCR text layer first.")
        if authors is None:
            authors = metadata.get("author", "")
        if isinstance(authors, str):
            authors = re.split(r"\s+and\s+|[;；]", authors)
        if year is not None and not re.fullmatch(r"[12]\d{3}", str(year)):
            raise ValueError("Provide a four-digit publication year.")
        abstract = " ".join(text for _, section, text in passages
                            if re.search(r"\babstract\b|摘要", section, re.I))
        record = {
            "doc_id": doc_id, "paper_id": doc_id, "citation_key": _reference(doc_id),
            "title": str(title or metadata.get("title") or doc_id).strip(),
            "year": int(year) if year else None, "doi": doi, "venue": venue,
            "authors": [name.strip() for name in authors if name.strip()],
            "version": version, "pages": pages, "fragments": len(passages),
            "abstract": abstract[:2000], "verification": "local_pdf",
        }
        return self._replace_document(record, passages)

    def _replace_document(self, record, passages):
        doc_id, version = record["doc_id"], record["version"]
        serialized = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self.connect(write=True) as db:
            prev = db.execute("SELECT metadata FROM library WHERE doc_id=?", (doc_id,)).fetchone()
            if prev and prev[0] == serialized:
                return record
            db.execute("DELETE FROM fragments WHERE doc_id=?", (doc_id,))
            db.executemany("INSERT INTO fragments VALUES(?,?,?,?,?,?)", (
                (digest(self.scope, doc_id, version, i, section, page, text),
                 doc_id, i, section, page, text)
                for i, (page, section, text) in enumerate(passages)
            ))
            db.execute("REPLACE INTO library VALUES(?,?,?)", (doc_id, version, serialized))
        return record

    def remove(self, doc_id):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM fragments WHERE doc_id=?", (doc_id,))
            return bool(db.execute("DELETE FROM library WHERE doc_id=?", (doc_id,)).rowcount)

    def documents(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT metadata FROM library ORDER BY doc_id")]

    def _load(self):
        # Check for another process's imports without sharing private results between scopes.
        with self._snapshot_lock, self.connect() as db:
            records = {row[0]: json.loads(row[1]) for row in
                       db.execute("SELECT doc_id,metadata FROM library ORDER BY doc_id")}
            if self._snapshot and records == self._snapshot[0]:
                return self._snapshot
            groups = defaultdict(list)
            hits = []
            for row in db.execute("SELECT * FROM fragments ORDER BY doc_id,ordinal"):
                info = records[row["doc_id"]]
                hit = {**dict(row), "title": info["title"], "version": info["version"]}
                groups[row["doc_id"]].append(hit)
                hits.append(hit)
            self._snapshot = (records, groups, HybridIndex(hits))
            return self._snapshot

    def lookup(self, evidence_id):
        with self.connect() as db:
            row = db.execute("""SELECT f.*,d.version,d.metadata FROM fragments f
                JOIN library d USING(doc_id) WHERE evidence_id=?""", (evidence_id,)).fetchone()
            if not row:
                return None
            hit = dict(row)
            hit["title"] = json.loads(hit.pop("metadata"))["title"]
            return hit

    def rewrite(self, query):
        return self._rewriter(query).strip()

    def _search(self, index, query, limit, rounds):
        if type(limit) is not int or limit < 1 or type(rounds) is not int or rounds < 0:
            raise ValueError("limit must be positive and rounds must be non-negative.")
        seen, candidates = set(), {}
        for attempt in range(rounds + 1):
            if not query.strip() or query in seen:
                break
            seen.add(query)
            for hit in index.rank(query):
                identity = (hit["version"], " ".join(norm(hit["text"]).split()))
                if identity not in candidates or hit["score"] > candidates[identity]["score"]:
                    candidates[identity] = {**hit, "query": query, "round": attempt}
            if (attempt == rounds or (len(candidates) >= limit
                                       and max(h["coverage"] for h in candidates.values()) >= .8)):
                break
            query = self.rewrite(query)
        return sorted(candidates.values(), key=lambda hit: -hit["score"])

    def search(self, query, limit=5, *, rounds=0):
        return self._search(self._load()[2], query, limit, rounds)[:limit]

    def citation_map(self, query, limit=5, *, rounds=0):
        records, _, index = self._load()
        results = {}
        for hit in self._search(index, query, limit, rounds):
            record = records[hit["doc_id"]]
            key = record["citation_key"]
            if key not in results:
                if len(results) >= limit:
                    continue
                results[key] = {**record, "authors": list(record["authors"]), "evidence": []}
            if len(results[key]["evidence"]) < 3:
                results[key]["evidence"].append(hit)
        return results

    @staticmethod
    def _verify(claim, passages, *, evidence_id=None):
        if not passages:
            return {"exists": False, "supported": False, "evidence": None, "reason": "missing_document"}
        if evidence_id is not None:
            passages = [hit for hit in passages if hit["evidence_id"] == evidence_id]
            if not passages:
                return {"exists": True, "supported": False, "evidence": None, "reason": "stale_evidence"}
        for hit in passages:
            if _supports(claim, hit["text"]):
                return {"exists": True, "supported": True, "evidence": dict(hit), "reason": "text_match"}
        ranked = HybridIndex(passages).rank(claim) if not evidence_id else []
        hit = ranked[0] if ranked else dict(passages[0]) if evidence_id else None
        return {"exists": True, "supported": False, "evidence": hit,
                "reason": _reason(claim, hit["text"]) if hit else "no_matching_passage"}

    def verify(self, claim, doc_id, *, evidence_id=None):
        _, groups, _ = self._load()
        return self._verify(claim, groups.get(doc_id), evidence_id=evidence_id)

    def supporting_keys(self, claim, citations=None):
        """Suggest only registered, current sources with a direct textual match."""
        records, groups, _ = self._load()
        if citations is None:
            citations = {record["citation_key"]: record for record in records.values()}
        keys = []
        for key, item in citations.items():
            doc_id = item.get("doc_id") or key
            if doc_id not in records or item.get("version", records[doc_id]["version"]) != records[doc_id]["version"]:
                continue
            if any((not item.get("evidence_id") or hit["evidence_id"] == item["evidence_id"])
                   and _supports(claim, hit["text"]) for hit in groups[doc_id]):
                keys.append(key)
        return keys

    def audit(self, sections, citations=None, *, approvals=()):
        records, groups, _ = self._load()
        if citations is None:
            citations = {record["citation_key"]: record for record in records.values()}
        approved = set(approvals)
        rows = []
        for row in _claims(sections):
            key = row["cite_key"]
            item = citations.get(key) or {}
            doc_id = item.get("doc_id") or key
            verdict = self._verify(row["claim"], groups.get(doc_id), evidence_id=item.get("evidence_id"))
            if key not in citations:
                verdict.update(exists=False, supported=False, evidence=None, reason="unregistered_key")
            elif (doc_id in records and item.get("version")
                  and item["version"] != records[doc_id]["version"]):
                verdict.update(supported=False, evidence=None, reason="stale_version")
            elif (doc_id not in records and item.get("verification") in {"cross_checked", "single_source", "metadata_only"}
                  and (item.get("doi") or item.get("paper_id"))):
                verdict.update(exists=True, reason="metadata_only")
            evidence = verdict["evidence"]
            if verdict["reason"] == "no_matching_passage":
                # A translated paraphrase may have no shared words. Only display a
                # candidate after resolving its ID against the active local PDF.
                pinned = {hit["evidence_id"]: hit for hit in groups.get(doc_id, ())}
                evidence = next((dict(pinned[hit["evidence_id"]]) for hit in item.get("evidence", [])
                                 if hit.get("evidence_id") in pinned), None)
                verdict["evidence"] = evidence
            approval_id = None
            if evidence and row["claim"]:
                approval_id = digest(self.scope, row["section"], row["paragraph"], row["claim"],
                                     key, doc_id, evidence["version"], evidence["evidence_id"])
                if approval_id in approved and not verdict["supported"]:
                    verdict.update(supported=True, reason="manual_approval")
            rows.append({**row, **verdict, "doc_id": doc_id, "approval_id": approval_id})
        return rows
