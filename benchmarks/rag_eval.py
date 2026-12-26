"""Offline black-box comparison. Run from the repository root with

paper/bin/python -B benchmarks/rag_eval.py --output acceptance/agent_eval/rag.json
"""
import argparse
import json
import os
import platform
import sys
from collections import Counter
from contextlib import chdir
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from textwrap import wrap

import pymupdf

DATASET = Path(__file__).resolve().with_name("blind_rag.json")
FROZEN_SHA256 = "51087479d5c43a8f3512dec5870077ecda762b86e3f2a8c5ff8633b950cb5d5a"
CUTOFF = 5
METRICS = ("recall@1", "recall@3", "recall@5", "mrr@5")


def load_dataset():
    raw = DATASET.read_bytes()
    if sha256(raw).hexdigest() != FROZEN_SHA256:
        raise ValueError("The dataset differs from the frozen benchmark")
    data = json.loads(raw)
    docs, questions = data["documents"], data["queries"]
    lookup = {doc["id"]: doc for doc in docs}
    if len(lookup) != len(docs) or len({q["id"] for q in questions}) != len(questions):
        raise ValueError("Duplicate document or query ID")
    for q in questions:
        gold = q["relevant"]
        if not gold or len(set(gold)) != len(gold) or not set(gold) <= lookup.keys():
            raise ValueError(f"Invalid relevance labels in {q['id']}")
    summary = {
        "file": DATASET.name, "sha256": FROZEN_SHA256,
        "version": data["version"], "synthetic": data["synthetic"],
        "description": data["description"], "relevance": data["relevance"],
        "documents": len(docs), "queries": len(questions),
        "documents_by_language": Counter(d["lang"] for d in docs),
        "queries_by_language": Counter(q["lang"] for q in questions),
        "documents_by_topic": Counter(d["topic"] for d in docs),
        "queries_by_topic": Counter(q["topic"] for q in questions),
        "queries_by_number_of_relevant_documents": Counter(len(q["relevant"]) for q in questions),
        "distinct_relevant_documents": len({d for q in questions for d in q["relevant"]}),
    }
    return lookup, questions, summary


def write_pdf(path, doc):
    """One research note per page. Check all characters survived PDF creation."""
    chinese = doc["lang"] == "zh"
    font = "china-s" if chinese else "helv"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        y = 76
        for key, size, width in (("title", 15, 31 if chinese else 54),
                                 ("text", 12, 39 if chinese else 72)):
            for line in wrap(doc[key], width, break_on_hyphens=False):
                page.insert_text((54, y), line, fontname=font, fontsize=size)
                y += size * 1.75
            y += 15
        pdf.save(path, no_new_id=True)
    with pymupdf.open(path) as pdf:
        actual = "".join(pdf[0].get_text().split())
    expected = "".join((doc["title"] + doc["text"]).split())
    if actual != expected:
        raise ValueError(f"Text did not survive rendering for {doc['id']}")


def score(ranked, relevant):
    gold = set(relevant)
    result = {f"recall@{k}": len(gold.intersection(ranked[:k])) / len(gold)
              for k in (1, 3, 5)}
    result["mrr@5"] = next((1 / i for i, doc in enumerate(ranked[:5], 1) if doc in gold), 0.0)
    return result


def aggregate(rows):
    return {"queries": len(rows), **{
        metric: round(fmean(row["metrics"][metric] for row in rows), 8)
        for metric in METRICS
    }}


def evaluate(library, questions, docs, rounds):
    rows = []
    for q in questions:
        hits = library.search(q["query"], limit=CUTOFF, rounds=rounds)
        raw = [{"doc_id": hit["doc_id"], "page": hit.get("page")} for hit in hits[:CUTOFF]]
        ranked = list(dict.fromkeys(hit["doc_id"] for hit in raw))
        if not set(ranked) <= docs.keys():
            raise ValueError(f"Unexpected document ID for {q['id']}")
        rows.append({
            "query_id": q["id"], "lang": q["lang"], "topic": q["topic"],
            "relevant": q["relevant"], "raw_hits": raw, "ranked_doc_ids": ranked,
            "metrics": score(ranked, q["relevant"])
        })
    return {
        "summary": aggregate(rows),
        "by_language": {lang: aggregate([r for r in rows if r["lang"] == lang])
                        for lang in sorted({r["lang"] for r in rows})},
        "by_topic": {name: aggregate([r for r in rows if r["topic"] == name])
                     for name in sorted({r["topic"] for r in rows})},
        "by_relevance": {name: aggregate([r for r in rows if (len(r["relevant"]) > 1) == multi])
                         for name, multi in (("single", False), ("multiple", True))},
        "results": rows,
    }


def run(root):
    from research_core.rag.evidence_library import EvidenceLibrary

    docs, questions, summary = load_dataset()
    # Sorting by a digest separates document order from topic and gold label order.
    order = sorted(docs, key=lambda key: sha256(key.encode()).digest())
    library = EvidenceLibrary(root / "index", "blind_user", "blind_project")
    for key in order:
        path = root / f"{key}.pdf"
        write_pdf(path, docs[key])
        library.index_pdf(path, doc_id=key, title=docs[key]["title"])
    return {
        "dataset": summary,
        "protocol": {
            "scope": "Synthetic, same-language queries on one mixed English/Chinese corpus. No claims about real literature, OCR, cross-language retrieval, or answer quality.",
            "index": "One temporary EvidenceLibrary shared by both runs. One generated text PDF per document, one page each. PDF text verified before indexing.",
            "index_order": order,
            "search": "Original query only, limit=5, rounds=0 then rounds=1. Deduplicate the first five hits by doc_id in returned order, keeping the first occurrence, with no refill.",
            "recall@k": "Number of distinct relevant documents in the first k unique results divided by the total relevant documents for the query.",
            "mrr@5": "Reciprocal rank of the first relevant document at ranks 1 through 5, or zero if absent.",
            "aggregation": "Unweighted mean of query scores, including empty results. Aggregates rounded to 8 decimal places.",
            "python": platform.python_version(), "pymupdf": pymupdf.VersionBind,
        },
        "rounds": {str(n): evaluate(library, questions, docs, n) for n in (0, 1)},
    }


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Network access is disabled during the benchmark")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("acceptance/agent_eval/rag.json"))
    output = parser.parse_args().output.resolve()
    sys.path.insert(0, str(DATASET.parent.parent))
    sys.addaudithook(offline)
    with TemporaryDirectory(prefix="blind-rag-") as temp, chdir(temp):
        os.environ["HOME"] = temp
        report = run(Path.cwd())
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for rounds, result in report["rounds"].items():
        print(f"rounds={rounds}", result["summary"])


if __name__ == "__main__":
    main()
