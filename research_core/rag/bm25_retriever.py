"""Tokenization, local vocabulary expansion and BM25 document statistics."""

import re
from collections import Counter
from math import log

from research_core.manuscript.text import norm

_WORD = re.compile(r"[a-z]+[0-9]*|\d+(?:\.\d+)?%?|[\u3400-\u9fff]+")
_FILLER = frozenset(
    "a an and are as at be can do for from how in is it of on or paper papers "
    "please search that the these this to using was were what which with".split()
)
# Aliases expand retrieval only. They never decide that a source entails a claim.
_ALIASES = (
    ("rag", "retrieval augmented generation", "检索增强生成"),
    ("llm", "large language model", "大语言模型"),
    ("cnn", "convolutional neural network", "卷积神经网络"),
    ("nlp", "natural language processing", "自然语言处理"),
    ("f1", "f score", "f measure"),
    ("latency", "response time", "延迟", "响应时间"),
    ("precision", "查准率", "精确率"),
    ("recall", "查全率", "召回率"),
    ("accuracy", "classification accuracy", "准确率"),
    ("segmentation", "图像分割"),
    ("baseline", "基线"),
    ("ablation", "消融实验"),
    ("training", "训练"),
    ("inference", "推理"),
)


def words(text):
    for word in _WORD.findall(norm(text)):
        if word in _FILLER:
            continue
        if word[0] >= "\u3400" and len(word) > 1:
            yield from (word[i : i + 2] for i in range(len(word) - 1))
        else:
            yield word


def expand(query):
    query = norm(query)
    words = [term for term in _WORD.findall(query) if term not in _FILLER]
    for aliases in _ALIASES:
        if any(
            phrase in query
            if phrase[0] >= "\u3400"
            else re.search(r"\b" + re.escape(phrase) + r"\b", query)
            for phrase in aliases
        ):
            for alias in aliases:
                words.extend(_WORD.findall(alias))
    return " ".join(dict.fromkeys(words))


class BM25Index:
    def __init__(self, corpus):
        self.words = corpus
        df = Counter(term for terms in corpus for term in terms)
        n = len(corpus)
        self.idf = {term: log(1 + (n - size + 0.5) / (size + 0.5)) for term, size in df.items()}
        self.lengths = [sum(terms.values()) for terms in corpus]
        self.avg = (sum(self.lengths) / max(n, 1)) or 1

    def score(self, terms):
        lexical, coverage = [], []
        for i, words in enumerate(self.words):
            overlap = words.keys() & terms.keys()
            coverage.append(len(overlap) / len(terms))
            k = 1.2 * (0.25 + 0.75 * self.lengths[i] / self.avg)
            lexical.append(
                sum(self.idf[word] * 2.2 * words[word] / (words[word] + k) for word in sorted(overlap))
            )
        return lexical, coverage
