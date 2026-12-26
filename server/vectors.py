"""Local multilingual embeddings and scoped Chroma ranking."""
from functools import lru_cache
from threading import Lock
import re

import numpy as np

from .config import settings

_init = Lock()


class Encoder:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Padding, Tokenizer, Truncation

        root = settings().models
        ort.disable_telemetry_events()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(root / "model_quantized.onnx"),
                                            sess_options=opts, providers=["CPUExecutionProvider"])
        tokenizer = Tokenizer.from_file(root / "tokenizer.json")
        tokenizer.truncation = Truncation(512)
        tokenizer.padding = Padding(pad_id=1, pad_token="<pad>")
        self.tokenizer = tokenizer.compile()
        self.lock = Lock()

    def encode(self, texts, *, query=False):
        prefix = "query: " if query else "passage: "
        vectors = []
        # Bound peak attention memory. The model runs entirely in the caller's process.
        with self.lock:
            for start in range(0, len(texts), 8):
                tokens = self.tokenizer.encode_batch([prefix + s for s in texts[start:start+8]])
                params = {name: np.asarray([getattr(t, attr) for t in tokens], dtype=np.int64)
                          for name, attr in (("input_ids", "ids"), ("attention_mask", "attention_mask"),
                                             ("token_type_ids", "type_ids"))}
                features = self.session.run(["last_hidden_state"], params)[0]
                mask = params["attention_mask"][..., None].astype(np.float32)
                mean = (features * mask).sum(axis=1) / mask.sum(axis=1).clip(min=1)
                mean /= np.linalg.norm(mean, axis=1, keepdims=True).clip(min=1e-12)
                if not np.isfinite(mean).all() or mean.shape[1] != 384:
                    raise ValueError("Invalid embedding")
                vectors.extend(mean.tolist())
        return vectors


@lru_cache(maxsize=1)
def _encoder():
    return Encoder()


def encoder():
    with _init:
        return _encoder()


@lru_cache(maxsize=1)
def client():
    import chromadb
    from chromadb.config import Settings
    cfg = settings()
    return chromadb.HttpClient(host=cfg.chroma_host, port=cfg.chroma_port,
                               settings=Settings(anonymized_telemetry=False))


def collection(scope):
    # A separate collection per project keeps even the nearest-neighbour candidates scoped.
    return client().get_or_create_collection("paper-e5-" + scope[:48], embedding_function=None,
                                               configuration={"hnsw": {"space": "cosine"}})


def language(text):
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    return "zh" if cjk > 0 and cjk * 4 >= len(re.findall("[a-zA-Z]", text)) else "other"


def replace_vectors(scope, doc_id, passages):
    col = collection(scope)
    wanted = {p["evidence_id"] for p in passages}
    existing = set(col.get(where={"doc": doc_id}, include=[])["ids"])
    for start in range(0, len(passages), 64):
        batch = passages[start:start+64]
        texts = [f"{p['title']} {p['section']} {p['text']}".strip() for p in batch]
        col.upsert(ids=[p["evidence_id"] for p in batch], embeddings=encoder().encode(texts),
                   metadatas=[{"doc": doc_id, "version": p["version"], "page": p["page"],
                               "language": language(p["text"])} for p in batch])
    stale = list(existing - wanted)
    for start in range(0, len(stale), 128):
        col.delete(ids=stale[start:start+128])


@lru_cache(maxsize=48)
def _centroids(scope, samples):
    # Estimate language offsets from this project's active *documents* only.
    # One sample per paper prevents longer articles dominating the centroids.
    by_key = dict(samples)
    result = collection(scope).get(ids=list(by_key), include=["embeddings"])
    groups = {"zh": [], "other": []}
    for key, embedding in zip(result["ids"], result["embeddings"]):
        groups[by_key[key]].append(embedding)
    if min(map(len, groups.values())) < 4:
        return {}
    return {key: np.mean(rows, axis=0) for key, rows in groups.items()}


def _language_samples(rows):
    groups = {"zh": {}, "other": {}}
    for hit in rows:
        group = groups[language(hit["text"])]
        if len(group) < 128:
            group.setdefault(hit["doc_id"], hit["evidence_id"])
    if min(map(len, groups.values())) < 4:
        return ()
    return tuple((k, lang) for lang, entries in groups.items() for k in entries.values())


def _unit(vector):
    return vector / max(float(np.linalg.norm(vector)), 1e-12)


def nearest(scope, query, size, rows):
    col = collection(scope)
    if col.count() == 0:
        raise RuntimeError("Vector index empty")
    raw = encoder().encode([query], query=True)
    samples = _language_samples(rows)
    means = _centroids(scope, samples) if samples else {}
    if not means:
        result = col.query(query_embeddings=raw, n_results=size, include=["distances"])
        return [(k, 1.0-float(d)) for k, d in zip(result["ids"][0], result["distances"][0])]
    # Retrieve within each language, then compare in a shared centered space.
    q = np.asarray(raw[0]) - means[language(query)]
    direction = _unit(q)
    combined = []
    for lang, center in means.items():
        result = col.query(query_embeddings=[_unit(q + center).tolist()], where={"language": lang},
                           n_results=size, include=["embeddings"])
        for key, vector in zip(result["ids"][0], result["embeddings"][0]):
            combined.append((key, float(direction @ _unit(np.asarray(vector)-center))))
    return sorted(combined, key=lambda pair: (-pair[1], pair[0]))[:size]


def fuse(lexical, dense, rows, mode):
    """Weighted reciprocal ranks. Validate identifiers against the SQL read snapshot."""
    by_id = {row["evidence_id"]: row for row in rows}
    valid = [(key, sim) for key, sim in dense if key in by_id]
    if mode == "lexical":
        return lexical
    if mode == "dense":
        return [dict(by_id[key], score=sim, semantic=sim, coverage=0.) for key, sim in valid]
    scores = {}
    for rank, hit in enumerate(lexical[:40], 1):
        # Weak lexical overlaps (e.g. an English stop word) should not overrule
        # cross-language semantic matches. Reward actual body term coverage.
        weight = .30 * max(.05, hit["coverage"])**.5
        entry = dict(hit, lexical=hit["score"], score=weight/(12+rank))
        scores[hit["evidence_id"]] = entry
    for rank, (key, similarity) in enumerate(valid, 1):
        entry = scores.setdefault(key, dict(by_id[key], score=0., coverage=0.))
        entry["semantic"] = similarity
        entry["score"] += 1./(12+rank)
    return sorted(scores.values(), key=lambda row: (-row["score"], row["evidence_id"]))
