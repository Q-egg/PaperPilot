"""Local BM25 and sparse character TF-IDF ranking over a versioned corpus."""

from collections import Counter
from math import log, sqrt

from research_core.manuscript.text import norm

from .bm25_retriever import BM25Index, expand, words
from .reranker import reciprocal_rank

__all__ = ["HybridIndex", "expand"]


def _features(words):
    # Character trigrams capture inflections and partial matches. CJK terms are bigrams.
    counts = Counter()
    for word, frequency in words.items():
        if len(word) < 3 or word[0].isdigit():
            counts[word] += frequency
        else:
            padded = "^" + word + "$"
            for i in range(len(word)):
                counts[padded[i : i + 3]] += frequency
    return counts


class HybridIndex:
    """A snapshot over one project's active document versions only."""

    def __init__(self, hits):
        self.hits = hits
        corpus = [Counter(words(f"{hit['title']} {hit['section']} {hit['text']}")) for hit in hits]
        self.lexical = BM25Index(corpus)
        self.vectors = [_features(terms) for terms in corpus]
        feature_df = Counter(key for vector in self.vectors for key in vector)
        n = len(hits)
        self.vector_idf = {key: 1 + log((n + 1) / (size + 1)) for key, size in feature_df.items()}
        self.vectors = [self._normalize(vec) for vec in self.vectors]

    def _normalize(self, counts):
        vector = {key: (1 + log(freq)) * self.vector_idf.get(key, 1) for key, freq in counts.items()}
        length = sqrt(sum(v * v for v in vector.values())) or 1
        return {key: value / length for key, value in vector.items()}

    def rank(self, query):
        terms = Counter(words(query))
        if not terms:
            return []
        q = self._normalize(_features(terms))
        lexical, coverage = self.lexical.score(terms)
        vector = [sum(value * vec.get(f, 0) for f, value in q.items()) for vec in self.vectors]
        left, right = reciprocal_rank(lexical), reciprocal_rank(vector)
        ranked = []
        for i in left.keys() | right.keys():
            if not lexical[i] and vector[i] < 0.24:
                continue
            hit = self.hits[i]
            # Re-rank the union. Favor evidence in the body over a title-only hit.
            body = norm(hit["text"])
            phrase = float(norm(query).strip() in body)
            in_text = len(terms.keys() & set(words(body))) / len(terms)
            score = (
                0.15 * left.get(i, 0)
                + 0.15 * right.get(i, 0)
                + 0.2 * vector[i]
                + 0.1 * coverage[i]
                + 0.25 * in_text
                + 0.15 * phrase
            )
            ranked.append(
                {
                    **hit,
                    "score": round(score, 6),
                    "bm25": round(lexical[i], 6),
                    "cosine": round(vector[i], 6),
                    "coverage": round(in_text, 6),
                }
            )
        return sorted(ranked, key=lambda row: (-row["score"], row["doc_id"], row["page"], row["ordinal"]))
