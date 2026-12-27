"""Project-local PDF indexes, citation provenance and approval tracking."""
import json
from collections import defaultdict
from threading import Lock

from research_core.common.hash_utils import scope_digest as digest
from research_core.common.project_store import ProjectStore
from research_core.manuscript.text import norm

from .citation_verifier import _supports, claims, verify_claim
from .document_parser import parse_pdf
from .hybrid_retriever import HybridIndex, expand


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
        record, passages = parse_pdf(path, doc_id, title, authors=authors, year=year, doi=doi, venue=venue)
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


    def verify(self, claim, doc_id, *, evidence_id=None):
        _, groups, _ = self._load()
        return verify_claim(claim, groups.get(doc_id), evidence_id=evidence_id)

    def _citation_snapshot(self, citations):
        """Use the current document snapshot, respecting an explicitly empty registry."""
        records, groups, _ = self._load()
        if citations is None:
            citations = {record["citation_key"]: record for record in records.values()}
        return records, groups, citations

    def supporting_keys(self, claim, citations=None):
        """Suggest only registered, current sources with a direct textual match."""
        records, groups, citations = self._citation_snapshot(citations)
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
        records, groups, citations = self._citation_snapshot(citations)
        approved = set(approvals)
        rows = []
        for row in claims(sections):
            key = row["cite_key"]
            item = citations.get(key) or {}
            doc_id = item.get("doc_id") or key
            verdict = verify_claim(row["claim"], groups.get(doc_id), evidence_id=item.get("evidence_id"),
                                   adjacent_quote=row.get("adjacent_quote"))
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
