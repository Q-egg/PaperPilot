"""Dense retrieval with language centering computed only from active project documents."""

import numpy as np

from .vector_store import language


def centroids(col, samples):
    # Estimate language offsets from this project's active *documents* only.
    # One sample per paper prevents longer articles dominating the centroids.
    by_key = dict(samples)
    result = col.get(ids=list(by_key), include=["embeddings"])
    groups = {"zh": [], "other": []}
    for key, embedding in zip(result["ids"], result["embeddings"]):
        groups[by_key[key]].append(embedding)
    if min(map(len, groups.values())) < 4:
        return {}
    return {key: np.mean(rows, axis=0) for key, rows in groups.items()}


def language_samples(rows):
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


def nearest(col, encoder, query, size, rows, centroids_for, *, samples=None):
    size = min(size, col.count())
    if size == 0:
        raise RuntimeError("Vector index empty")
    raw = encoder.encode([query], query=True)
    if samples is None:
        samples = language_samples(rows)
    means = centroids_for(samples) if samples else {}
    if not means:
        result = col.query(query_embeddings=raw, n_results=size, include=["distances"])
        return [(k, 1.0 - float(d)) for k, d in zip(result["ids"][0], result["distances"][0])]
    # Retrieve within each language, then compare in a shared centered space.
    q = np.asarray(raw[0]) - means[language(query)]
    direction = _unit(q)
    combined = []
    for lang, center in means.items():
        result = col.query(
            query_embeddings=[_unit(q + center).tolist()],
            where={"language": lang},
            n_results=size,
            include=["embeddings"],
        )
        for key, vector in zip(result["ids"][0], result["embeddings"][0]):
            combined.append((key, float(direction @ _unit(np.asarray(vector) - center))))
    return sorted(combined, key=lambda pair: (-pair[1], pair[0]))[:size]
