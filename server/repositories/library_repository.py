"""MySQL is authoritative. Chroma is a rebuildable, versioned secondary index."""
import json
import logging
from collections import defaultdict
from threading import Lock
from time import time
from uuid import uuid4

from research_core.common.file_utils import try_lock
from research_core.common.hash_utils import scope_digest as digest
from research_core.rag.evidence_library import EvidenceLibrary
from research_core.rag.hybrid_retriever import HybridIndex, expand
from research_core.rag.reranker import fuse
from research_core.runtime.reliability import GatewayError, call, degrade
from server.config import settings
from server.repositories import vector_repository as vectors
from server.repositories.mysql_repository import dumps, many, one, scoped_lock, transaction

logger = logging.getLogger(__name__)
_FRAGMENTS = """SELECT f.evidence_id,f.doc_id,f.ordinal,f.section,f.page,f.body AS `text`,
                      d.version,d.metadata_json
               FROM paper_fragments f INNER JOIN paper_documents d
               ON d.scope=f.scope AND d.doc_id=f.doc_id WHERE f.scope=%s"""


class VectorUnavailable(RuntimeError):
    pass


def _index_job(db, scope, doc_id):
    db.execute("""REPLACE INTO paper_index_jobs(scope,doc_id,revision,attempts,available_at)
                  VALUES (%s,%s,%s,0,%s)""", (scope, doc_id, uuid4().hex, time()))


def _decorate(row):
    row["title"] = json.loads(row.pop("metadata_json"))["title"]
    return row


def synchronize(scope, doc_id):
    # Writer lock spans the upsert, never a database transaction. Newer SQL versions
    # retain their own outbox entry even if they arrive during an older upsert.
    directory = settings().root / "vector-locks"
    directory.mkdir(exist_ok=True, parents=True)
    lock = try_lock(directory / digest(scope, doc_id))
    if lock is None:
        return False
    with lock:
        job = one("SELECT revision,attempts FROM paper_index_jobs WHERE scope=%s AND doc_id=%s",
                  (scope, doc_id))
        if not job:
            return True
        params = (scope, doc_id, job["revision"])
        passages = [_decorate(r) for r in many(_FRAGMENTS + " AND f.doc_id=%s ORDER BY f.ordinal",
                                                (scope, doc_id))]
        try:
            vectors.replace_vectors(scope, doc_id, passages)
        except Exception as exc:
            logger.warning("Vector sync deferred (%s)", type(exc).__name__)
            with transaction() as db:
                db.execute("""UPDATE paper_index_jobs SET attempts=attempts+1, available_at=%s
                    WHERE scope=%s AND doc_id=%s AND revision=%s""",
                           (time() + min(300, 2 ** min(job["attempts"] + 1, 9)), *params))
            return False
        with transaction() as db:
            scoped_lock(db, scope)
            db.execute("DELETE FROM paper_index_jobs WHERE scope=%s AND doc_id=%s AND revision=%s", params)
            if not db.rowcount:
                return False
            db.execute("UPDATE paper_documents SET vector_state='ready' WHERE scope=%s AND doc_id=%s",
                       (scope, doc_id))
        return True


def repair_due():
    for job in many("SELECT scope,doc_id FROM paper_index_jobs WHERE available_at<=%s ORDER BY available_at LIMIT 8",
                    (time(),)):
        synchronize(job["scope"], job["doc_id"])


class MySQLLibrary(EvidenceLibrary):
    def __init__(self, user, project):
        self.scope = digest(user, project)
        self._rewriter = expand
        self._snapshot_lock = Lock()
        self._snapshot = None

    def _replace_document(self, record, passages):
        doc_id, version = record["doc_id"], record["version"]
        if len(doc_id) > 160 or len(passages) > 10000:
            raise ValueError("文献标识过长或文档超过一万个片段。")
        # Many PDFs expose each printed line as a block. Reassemble short spans
        # on the same page/section, never join across an evidence boundary.
        joined = []
        for page, section, text in passages:
            if (joined and joined[-1][:2] == (page, section)
                    and len(joined[-1][2]) + len(text) < 960):
                joined[-1] = (page, section, joined[-1][2] + "\n" + text)
            else:
                joined.append((page, section, text))
        passages = joined
        record = dict(record, fragments=len(passages), index_version=2)
        params = self.scope, doc_id
        with transaction() as db:
            scoped_lock(db, self.scope)
            db.execute("SELECT metadata_json,vector_state FROM paper_documents WHERE scope=%s AND doc_id=%s",
                       params)
            old = db.fetchone()
            if not old or json.loads(old["metadata_json"]) != record:
                db.execute("DELETE FROM paper_fragments WHERE scope=%s AND doc_id=%s", params)
                db.executemany("""INSERT INTO paper_fragments
                    (scope,evidence_id,doc_id,ordinal,section,page,body) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    [(self.scope, digest(self.scope, doc_id, version, i, section, page, text),
                      doc_id, i, section, page, text) for i, (page, section, text) in enumerate(passages)])
                db.execute("""REPLACE INTO paper_documents
                    (scope,doc_id,version,metadata_json,updated_at) VALUES(%s,%s,%s,%s,%s)""",
                           (*params, version, dumps(record), time()))
                _index_job(db, *params)
            elif old["vector_state"] == "ready":
                return dict(record, vector_state="ready")
        ready = synchronize(*params)
        return dict(record, vector_state="ready" if ready else "pending")

    def remove(self, doc_id):
        params = self.scope, doc_id
        with transaction() as db:
            scoped_lock(db, self.scope)
            db.execute("DELETE FROM paper_documents WHERE scope=%s AND doc_id=%s", params)
            if not db.rowcount:
                return False
            db.execute("DELETE FROM paper_fragments WHERE scope=%s AND doc_id=%s", params)
            _index_job(db, *params)
        synchronize(*params)
        return True

    def rebuild(self):
        with transaction() as db:
            scoped_lock(db, self.scope)
            db.execute("SELECT doc_id FROM paper_documents WHERE scope=%s", (self.scope,))
            docs = list(db.fetchall())
            db.execute("UPDATE paper_documents SET vector_state='pending' WHERE scope=%s", (self.scope,))
            for doc in docs:
                _index_job(db, self.scope, doc["doc_id"])
        return len(docs)

    def documents(self):
        return [json.loads(row["metadata_json"]) for row in many(
            "SELECT metadata_json FROM paper_documents WHERE scope=%s ORDER BY doc_id", (self.scope,))]

    def catalog(self):
        return [dict(json.loads(row["metadata_json"]), vector_state=row["vector_state"]) for row in many(
            "SELECT metadata_json,vector_state FROM paper_documents WHERE scope=%s ORDER BY doc_id", (self.scope,))]

    def stage_sources(self, citations):
        # Immutable, content-addressed catalog for one retrieval pass. Never let
        # a later literature refresh silently replace a reviewed reference.
        manifest = sorted((key, record["title"], record.get("doc_id", record.get("paper_id")),
                           record.get("version")) for key, record in citations.items())
        catalog_id = digest(self.scope, manifest)
        with transaction() as db:
            db.executemany("""INSERT INTO paper_citations
                (scope,catalog_id,cite_key,title,doc_id,version) VALUES (%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE catalog_id=catalog_id""",
                           [(self.scope, catalog_id, *entry) for entry in manifest])
        return catalog_id

    def source(self, catalog_id, key):
        return one("""SELECT cite_key,title,doc_id,version FROM paper_citations
                   WHERE scope=%s AND catalog_id=%s AND cite_key=%s""", (self.scope, catalog_id, key))

    def _load(self):
        with self._snapshot_lock, transaction() as db:
            db.execute("SELECT doc_id,metadata_json FROM paper_documents WHERE scope=%s ORDER BY doc_id",
                       (self.scope,))
            records = {row["doc_id"]: json.loads(row["metadata_json"]) for row in db.fetchall()}
            if self._snapshot and records == self._snapshot[0]:
                return self._snapshot
            db.execute("""SELECT evidence_id,doc_id,ordinal,section,page,body AS `text`
                          FROM paper_fragments WHERE scope=%s ORDER BY doc_id,ordinal""", (self.scope,))
            groups = defaultdict(list)
            hits = list(db.fetchall())
            for hit in hits:
                record = records[hit["doc_id"]]
                hit.update(title=record["title"], version=record["version"])
                groups[hit["doc_id"]].append(hit)
            self._snapshot = (records, groups, HybridIndex(hits))
            return self._snapshot

    def lookup(self, evidence_id):
        hit = one(_FRAGMENTS + " AND f.evidence_id=%s", (self.scope, evidence_id))
        return _decorate(hit) if hit else None

    def _rank(self, index, query, mode):
        lexical = index.rank(query) if mode != "dense" else []
        if not index.hits or mode == "lexical":
            return lexical, mode
        try:
            size = min(len(index.hits), 40)
            dense = call("database", "chroma", "query",
                         lambda: vectors.nearest(self.scope, query, size, index.hits), timeout=12, attempts=1)
            if not dense:
                raise VectorUnavailable()
        except Exception as exc:
            if isinstance(exc, GatewayError) and exc.code in {"cancelled", "budget", "deadline"}:
                raise
            if mode == "dense":
                raise VectorUnavailable("向量检索暂不可用") from None
            degrade("unavailable", "chroma", "lexical")
            return lexical, "lexical"
        return fuse(lexical, dense, index.hits, mode), mode

    def retrieve(self, query, limit=5, mode="hybrid"):
        if mode not in {"lexical", "dense", "hybrid"} or not query.strip():
            raise ValueError("请提供有效的检索词与检索方式。")
        ranked, actual = self._rank(self._load()[2], query, mode)
        unique = {}
        for hit in ranked:
            unique.setdefault(hit["doc_id"], hit)
        return {"hits": list(unique.values())[:limit], "mode": actual, "degraded": mode != actual}

    def _search(self, index, query, limit, rounds):
        # Keep base class query expansion, duplicate removal and evidence grouping.
        class ProjectIndex:
            def rank(_, term):
                return self._rank(index, term, "hybrid")[0]
        return super()._search(ProjectIndex(), query, limit, rounds)
