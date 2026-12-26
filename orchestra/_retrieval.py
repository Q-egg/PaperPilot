"""Local BM25 and sparse character-vector retrieval, with deterministic reranking."""
from collections import Counter
from math import log, sqrt
import re

from ._quality import norm


_WORD = re.compile(r"[a-z]+[0-9]*|\d+(?:\.\d+)?%?|[\u3400-\u9fff]+")
_FILLER = frozenset("a an and are as at be can do for from how in is it of on or paper papers "
                    "please search that the these this to using was were what which with".split())
# Aliases expand retrieval only. They never decide that a source entails a claim.
_ALIASES = (
    ("rag", "retrieval augmented generation", "检索增强生成"),
    ("llm", "large language model", "大语言模型"),
    ("cnn", "convolutional neural network", "卷积神经网络"),
    ("nlp", "natural language processing", "自然语言处理"),
    ("f1", "f score", "f measure"),
    ("latency", "response time", "延迟", "响应时间"),
    ("precision", "查准率", "精确率"), ("recall", "查全率", "召回率"),
    ("accuracy", "classification accuracy", "准确率"),
    ("segmentation", "图像分割"), ("baseline", "基线"),
    ("ablation", "消融实验"), ("training", "训练"), ("inference", "推理"),
)


def _words(text):
    for word in _WORD.findall(norm(text)):
        if word in _FILLER:
            continue
        if word[0] >= "\u3400" and len(word) > 1:
            yield from (word[i:i+2] for i in range(len(word)-1))
        else:
            yield word


def _features(words):
    # Character trigrams capture inflections and partial matches. CJK terms are bigrams.
    counts = Counter()
    for word, frequency in words.items():
        if len(word) < 3 or word[0].isdigit():
            counts[word] += frequency
        else:
            padded = "^" + word + "$"
            for i in range(len(word)):
                counts[padded[i:i+3]] += frequency
    return counts


def expand(query):
    query = norm(query)
    words = [term for term in _WORD.findall(query) if term not in _FILLER]
    for aliases in _ALIASES:
        if any(phrase in query if phrase[0] >= "\u3400" else
               re.search(r"\b" + re.escape(phrase) + r"\b", query) for phrase in aliases):
            for alias in aliases:
                words.extend(_WORD.findall(alias))
    return " ".join(dict.fromkeys(words))


def _rrf(scores):
    positive = (idx for idx, value in enumerate(scores) if value > 0)
    return {idx: 12 / (12 + rank)
            for rank, idx in enumerate(sorted(positive, key=scores.__getitem__, reverse=True))}


class HybridIndex:
    """A snapshot over one project's active document versions only."""
    def __init__(self, hits):
        self.hits = hits
        self.words = []
        self.vectors = []
        df, feature_df = Counter(), Counter()
        for hit in hits:
            terms = Counter(_words(f"{hit['title']} {hit['section']} {hit['text']}"))
            self.words.append(terms)
            df.update(terms.keys())
            counts = _features(terms)
            self.vectors.append(counts)
            feature_df.update(counts.keys())
        n = len(hits)
        self.idf = {term: log(1 + (n - size + .5) / (size + .5)) for term, size in df.items()}
        self.vector_idf = {key: 1 + log((n + 1) / (size + 1)) for key, size in feature_df.items()}
        self.lengths = [sum(terms.values()) for terms in self.words]
        self.avg = (sum(self.lengths) / max(n, 1)) or 1
        self.vectors = [self._normalize(vec) for vec in self.vectors]

    def _normalize(self, counts):
        vector = {key: (1 + log(freq)) * self.vector_idf.get(key, 1)
                  for key, freq in counts.items()}
        length = sqrt(sum(v * v for v in vector.values())) or 1
        return {key: value / length for key, value in vector.items()}

    def rank(self, query):
        terms = Counter(_words(query))
        if not terms:
            return []
        q = self._normalize(_features(terms))
        lexical, vector, coverage = [], [], []
        for i, words in enumerate(self.words):
            overlap = words.keys() & terms.keys()
            coverage.append(len(overlap) / len(terms))
            k = 1.2 * (.25 + .75 * self.lengths[i] / self.avg)
            lexical.append(sum(self.idf[word] * 2.2 * words[word] / (words[word] + k)
                               for word in sorted(overlap)))
            vector.append(sum(value * self.vectors[i].get(f, 0) for f, value in q.items()))
        left, right = _rrf(lexical), _rrf(vector)
        ranked = []
        for i in left.keys() | right.keys():
            if not lexical[i] and vector[i] < .24:
                continue
            hit = self.hits[i]
            # Re-rank the union. Favor evidence in the body over a title-only hit.
            body = norm(hit["text"])
            phrase = float(norm(query).strip() in body)
            in_text = len(terms.keys() & set(_words(body))) / len(terms)
            score = (.15 * left.get(i, 0) + .15 * right.get(i, 0) + .2 * vector[i]
                     + .1 * coverage[i] + .25 * in_text + .15 * phrase)
            ranked.append({**hit, "score": round(score, 6), "bm25": round(lexical[i], 6),
                           "cosine": round(vector[i], 6), "coverage": round(in_text, 6)})
        return sorted(ranked, key=lambda row: (-row["score"], row["doc_id"], row["page"],
                                               row["ordinal"]))
