"""Reciprocal rank fusion for local text and project-scoped dense candidates."""


def reciprocal_rank(scores):
    positive = (idx for idx, value in enumerate(scores) if value > 0)
    return {
        idx: 12 / (12 + rank)
        for rank, idx in enumerate(sorted(positive, key=scores.__getitem__, reverse=True))
    }


def fuse(lexical, dense, rows, mode):
    """Weighted reciprocal ranks. Validate identifiers against the SQL read snapshot."""
    by_id = {row["evidence_id"]: row for row in rows}
    valid = [(key, sim) for key, sim in dense if key in by_id]
    if mode == "lexical":
        return lexical
    if mode == "dense":
        return [dict(by_id[key], score=sim, semantic=sim, coverage=0.0) for key, sim in valid]
    scores = {}
    for rank, hit in enumerate(lexical[:40], 1):
        # Weak lexical overlaps (e.g. an English stop word) should not overrule
        # cross-language semantic matches. Reward actual body term coverage.
        weight = 0.30 * max(0.05, hit["coverage"]) ** 0.5
        entry = dict(hit, lexical=hit["score"], score=weight / (12 + rank))
        scores[hit["evidence_id"]] = entry
    for rank, (key, similarity) in enumerate(valid, 1):
        entry = scores.setdefault(key, dict(by_id[key], score=0.0, coverage=0.0))
        entry["semantic"] = similarity
        entry["score"] += 1.0 / (12 + rank)
    return sorted(scores.values(), key=lambda row: (-row["score"], row["evidence_id"]))
