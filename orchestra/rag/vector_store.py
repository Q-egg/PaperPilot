"""Operations on an injected, project-specific Chroma collection."""

import re


def language(text):
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    return "zh" if cjk > 0 and cjk * 4 >= len(re.findall("[a-zA-Z]", text)) else "other"


def replace_vectors(col, encoder, doc_id, passages):
    wanted = {p["evidence_id"] for p in passages}
    existing = set(col.get(where={"doc": doc_id}, include=[])["ids"])
    for start in range(0, len(passages), 64):
        batch = passages[start : start + 64]
        texts = [f"{p['title']} {p['section']} {p['text']}".strip() for p in batch]
        col.upsert(
            ids=[p["evidence_id"] for p in batch],
            embeddings=encoder.encode(texts),
            metadatas=[
                {
                    "doc": doc_id,
                    "version": p["version"],
                    "page": p["page"],
                    "language": language(p["text"]),
                }
                for p in batch
            ],
        )
    stale = list(existing - wanted)
    for start in range(0, len(stale), 128):
        col.delete(ids=stale[start : start + 128])
