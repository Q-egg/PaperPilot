"""Evaluate a dedicated, initially empty knowledge project over HTTP.

Run once per clean project with PAPER_API_TOKEN in the environment:
    python -B benchmarks/service_eval/retrieval.py --base-url http://localhost:8000 \
        --project isolated-test --output /tmp/retrieval.json

Requires PyMuPDF. No service code, model configuration or database access is used.
The project retains its uploaded papers. Keep a separate output path for each run.
"""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
from math import ceil
import os
from pathlib import Path
from statistics import fmean, median
from textwrap import wrap
from time import perf_counter
from urllib.parse import urlsplit

import pymupdf

DATA = Path(__file__).with_name("retrieval_set.json")
DATA_SHA256 = "0ac546cd07d4c33dd1370c1fac050dee6b27e6b5c9cb5f7a3c8c7bf6b61c57cb"
MODES = ("lexical", "dense", "hybrid")
METRICS = ("recall@1", "recall@3", "recall@5", "mrr@5")


def load_set():
    raw = DATA.read_bytes()
    if sha256(raw).hexdigest() != DATA_SHA256:
        raise ValueError("The frozen dataset checksum does not match")
    return json.loads(raw)


def render_pdf(doc):
    """Create only title and abstract, then check the actual serialized PDF."""
    chinese = doc["language"] == "zh"
    font = "china-s" if chinese else "helv"
    lines = wrap(doc["body"], width=33 if chinese else 72, break_on_hyphens=False)
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        page.insert_text((52, 82), doc["title"], fontname=font, fontsize=17)
        page.insert_text((52, 131), "\n".join(lines), fontname=font,
                         fontsize=14 if chinese else 12, lineheight=1.65)
        data = pdf.tobytes(deflate=True, no_new_id=True)
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        actual = pdf[0].get_text().split()
        expected = (doc["title"] + " " + doc["body"]).split()
        sep = "" if chinese else " "
        if len(pdf) != 1 or sep.join(actual) != sep.join(expected):
            raise ValueError(f"PDF text check failed for {doc['doc_id']}")
    return data


def multipart(doc, pdf):
    boundary = "paper-" + sha256(pdf).hexdigest()[:32]
    header = f"--{boundary}\r\nContent-Disposition: form-data; "
    fields = "".join(
        f'{header}name="{key}"\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{doc[key]}\r\n'
        for key in ("doc_id", "title")
    )
    file_header = (f'{header}name="file"; filename="{doc["doc_id"]}.pdf"\r\n'
                   "Content-Type: application/pdf\r\n\r\n")
    body = (fields + file_header).encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


class Service:
    def __init__(self, url, project, token):
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.query or parts.fragment):
            raise ValueError("Expected an HTTP(S) base URL without credentials, query or fragment")
        self.url = parts
        self.headers = {"Authorization": f"Bearer {token}", "X-Project": project}

    def post(self, endpoint, payload, content_type):
        connection = HTTPSConnection if self.url.scheme == "https" else HTTPConnection
        client = connection(self.url.hostname, self.url.port, timeout=180)
        path = self.url.path.rstrip("/") + "/api/knowledge/" + endpoint
        start = perf_counter()
        try:
            client.request("POST", path, payload, {**self.headers, "Content-Type": content_type})
            response = client.getresponse()
            raw = response.read()
            elapsed = round((perf_counter() - start) * 1000, 3)
            if response.status not in ((200, 201) if endpoint == "upload" else (200,)):
                raise RuntimeError(f"{endpoint} returned HTTP {response.status}")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise RuntimeError(f"{endpoint} did not return a JSON object")
            return result, {"http_status": response.status, "elapsed_ms": elapsed,
                            "response_sha256": sha256(raw).hexdigest()}
        except (OSError, HTTPException, ValueError) as exc:
            # Never log request headers, response error text or credentials.
            raise RuntimeError(f"{endpoint} failed ({type(exc).__name__})") from None
        finally:
            client.close()


def score(ranked, relevant):
    """A duplicate consumes its returned rank, but earns no extra recall."""
    gold = set(relevant)
    found = {f"recall@{k}": len(gold.intersection(ranked[:k])) / len(gold)
             for k in (1, 3, 5)}
    found["mrr@5"] = next((1 / rank for rank, key in enumerate(ranked[:5], 1)
                           if key in gold), 0.0)
    return found


def summarize(rows):
    times = sorted(row["elapsed_ms"] for row in rows)
    return {
        "n": len(rows),
        **{metric: fmean(row["metrics"][metric] for row in rows) for metric in METRICS},
        "timing_ms": {"mean": fmean(times), "p50": median(times),
                      "p95": times[ceil(.95 * len(times)) - 1], "total": sum(times)},
    }


def by_group(rows):
    groups = {"all": rows}
    for direction in ("en_to_en", "zh_to_zh", "en_to_zh", "zh_to_en"):
        groups[direction] = [row for row in rows if row["direction"] == direction]
    groups["cross_language"] = groups["en_to_zh"] + groups["zh_to_en"]
    return {name: summarize(group) for name, group in groups.items()}


def evaluate(service, dataset, report):
    docs = dataset["documents"]
    languages = {doc["doc_id"]: doc["language"] for doc in docs}
    # Verify every rendering before the first upload.
    files = [(doc, render_pdf(doc)) for doc in docs]
    aliases = {}
    for doc, pdf in files:
        report["current"] = {"upload": doc["doc_id"]}
        response, timing = service.post("upload", *multipart(doc, pdf))
        remote_id = response.get("doc_id")
        if not isinstance(remote_id, str) or not remote_id or remote_id in aliases:
            raise RuntimeError("Missing or repeated upload ID")
        aliases[remote_id] = doc["doc_id"]
        report["uploads"].append({
            "doc_id": doc["doc_id"], "returned_doc_id": remote_id,
            "pdf_sha256": sha256(pdf).hexdigest(), "pdf_bytes": len(pdf), **timing,
        })

    # Rotate the first mode equally often to distribute any query-cache advantage.
    for index, item in enumerate(dataset["queries"]):
        offset = index % len(MODES)
        gold = item["relevant_doc_ids"]
        target, = {languages[key] for key in gold}
        for mode in MODES[offset:] + MODES[:offset]:
            report["current"] = {"query_id": item["query_id"], "mode": mode}
            request = {"query": item["query"], "limit": 5, "mode": mode}
            payload = json.dumps(request, ensure_ascii=False).encode()
            response, timing = service.post("search", payload, "application/json")
            hits = response.get("hits")
            if not isinstance(hits, list) or len(hits) > 5:
                raise RuntimeError("Expected a ranked list of up to five hits")
            ranking = []
            for rank, hit in enumerate(hits, 1):
                if (not isinstance(hit, dict) or not isinstance(hit.get("doc_id"), str)
                        or hit.get("page") is None):
                    raise RuntimeError("Search hit lacks a document ID or page")
                if hit["doc_id"] not in aliases:
                    raise RuntimeError("Foreign document found. Use an empty project")
                key = aliases[hit["doc_id"]]
                ranking.append({"rank": rank, "doc_id": key, "page": hit["page"],
                                "relevant": key in gold})
            report["results"][mode]["queries"].append({
                **item, "direction": f"{item['language']}_to_{target}", **timing,
                "ranking": ranking, "response": response,
                "metrics": score([hit["doc_id"] for hit in ranking], gold),
            })
    for result in report["results"].values():
        result["summary"] = by_group(result["queries"])
    report.pop("current")
    report["status"] = "complete"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--project", required=True, help="An empty, dedicated evaluation project")
    parser.add_argument("--output", required=True, type=Path, help="New JSON report path")
    args = parser.parse_args()
    token = os.environ.get("PAPER_API_TOKEN", "").strip()
    if not token or not args.project.strip():
        parser.error("PAPER_API_TOKEN and a nonempty project name are required")
    service = Service(args.base_url, args.project, token)
    dataset = load_set()
    report = {
        "status": "incomplete", "started_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url, "project": args.project,
        "dataset_sha256": DATA_SHA256, "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "pymupdf_version": pymupdf.VersionBind,
        "protocol": {
            "limit": 5, "mode_order": "lexical, dense, hybrid rotated left by query index modulo 3",
            "recall": "Unique relevant documents in first k positions divided by total relevant documents",
            "mrr": "Reciprocal first relevant rank in top five, zero on a miss",
            "aggregation": "Unweighted query mean, grouped by query language to document language",
            "timing": "Client request through response body including connection, nearest-rank p95",
        },
        "uploads": [], "results": {mode: {"queries": []} for mode in MODES},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        start = perf_counter()
        try:
            evaluate(service, dataset, report)
        finally:
            report["elapsed_ms"] = round((perf_counter() - start) * 1000, 3)
            report["finished_utc"] = datetime.now(timezone.utc).isoformat()
            json.dump(report, output, indent=2, ensure_ascii=False, allow_nan=False)
            output.write("\n")
    print(json.dumps({mode: result["summary"] for mode, result in report["results"].items()},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
