"""Repeatable black-box load test for a local demo service.

Run with PAPER_API_TOKEN already set in the environment:
paper/bin/python benchmarks/service_eval/load.py --base-url http://127.0.0.1:8000 \
    --project benchmark --output result.json

Exit 0 on all checks passing, 1 on measured failures, 2 on bad arguments.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import re
from threading import Barrier
from time import perf_counter as now, sleep
from urllib.parse import urlsplit
from uuid import uuid4


WORKERS, TASKS, GETS = 8, 16, 200
POLL_SECONDS, HTTP_TIMEOUT = 0.1, 15
FINAL = {"completed", "paused", "waiting", "draft", "failed", "cancelled"}
STATES = FINAL | {"queued", "running"}
INPUT = {
    "provider": "demo",
    "goal": "Evaluate sparse routing.",
    "experimental_log": "Baseline accuracy: 82%\nRouter accuracy: 91%",
    "language": "en",
}
ERRORS = (OSError, http.client.HTTPException, ValueError, RecursionError)


def distribution(samples):
    values = sorted(samples)
    def percentile(q):
        return round(values[math.ceil(q * len(values)) - 1], 3) if values else None
    return {"n": len(values), "p50": percentile(.5), "p95": percentile(.95)}


def tally(values):
    return dict(sorted(Counter(str(value) for value in values).items()))


def rate(count, seconds):
    return round(count / seconds, 3) if seconds > 0 else None


def parallel(items, operation):
    """Start the first wave together. Do not synchronize subsequent requests."""
    n = min(WORKERS, len(items))
    if not n:
        return []
    gate = Barrier(n)
    def worker(pair):
        index, item = pair
        if index < n:
            gate.wait(timeout=10)
        return operation(item)
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(worker, enumerate(items)))


class Client:
    def __init__(self, url, project, token):
        self.connection = (http.client.HTTPConnection if url.scheme == "http"
                           else http.client.HTTPSConnection)
        self.host = "127.0.0.1" if url.hostname == "localhost" else url.hostname
        self.port = url.port
        self.path = url.path.rstrip("/") + "/api/tasks"
        self.headers = {"Authorization": "Bearer " + token, "X-Project": project}

    @contextmanager
    def request(self, suffix="", body=None, headers=None, timeout=HTTP_TIMEOUT):
        # A fresh connection for every request. No redirects, proxies or retries.
        connection = self.connection(self.host, self.port, timeout=timeout)
        fields = {**self.headers, **(headers or {})}
        if body is not None:
            fields["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        try:
            connection.request("POST" if body else "GET", self.path + suffix, body, fields)
            with connection.getresponse() as response:
                yield response, connection
        finally:
            connection.close()

    def sample(self, task_id, kind):
        start = now()
        row = {"task_id": task_id, "http": None, "ok": False, "_start": start}
        post = kind in ("submit", "race", "conflict")
        body = dict(INPUT, task_id=task_id) if post else None
        if kind == "conflict":
            body["goal"] += " Changed."
        suffix = "" if post else "/" + task_id
        if kind == "pdf":
            suffix += "/files/pdf"
        try:
            with self.request(suffix, body) as (response, _):
                row["http"] = code = response.status
                raw = response.read()
                if kind == "conflict":
                    row["ok"] = code == 409
                elif kind == "pdf":
                    row.update(bytes=len(raw), mime_pdf=response.headers.get_content_type()
                               == "application/pdf", header=raw.startswith(b"%PDF-"),
                               eof=raw.rstrip().endswith(b"%%EOF"))
                    row["ok"] = code == 200 and row["header"] and row["eof"]
                elif code in (200, 202):
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise ValueError
                    state = data.get("status")
                    row["state"] = state if isinstance(state, str) and state in STATES else None
                    row["id_matches"] = data.get("task_id", None if post else task_id) == task_id
                    valid_code = code == (202 if post else 200) or kind == "race"
                    row["ok"] = valid_code and row["id_matches"] and row["state"] is not None
        except ERRORS as exc:
            # Never store response bodies, request headers or exception text.
            row["error"] = type(exc).__name__
        row["_end"] = now()
        row["ms"] = round((row["_end"] - start) * 1000, 3)
        return row


def summary(rows):
    valid = [r for r in rows if r["ok"]]
    seconds = max(r["_end"] for r in rows) - min(r["_start"] for r in rows)
    return {
        "requests": len(rows), "valid": len(valid),
        "http": tally(r["http"] for r in rows),
        "states": tally(r["state"] for r in rows if r.get("state")),
        "errors": tally(r["error"] for r in rows if "error" in r),
        "latency_ms": distribution(r["ms"] for r in valid),
        "elapsed_s": round(seconds, 6), "valid_per_s": rate(len(valid), seconds),
    }


def public(row):
    return {key: value for key, value in row.items() if not key.startswith("_")}


def observe(client, submissions, timeout):
    """Poll with up to eight workers. Measure to the first observed final state."""
    pending, results, checks = {}, {}, []
    for row in submissions:
        if row["ok"]:
            pending.setdefault(row["task_id"], row["_start"])
    with ThreadPoolExecutor(WORKERS) as pool:
        while pending:
            due = now() + POLL_SECONDS
            for task_id in list(pending):
                if now() >= pending[task_id] + timeout:
                    results[task_id] = {"state": "timeout"}
                    del pending[task_id]
            for row in pool.map(lambda key: client.sample(key, "status"), list(pending)):
                checks.append(row)
                if row["ok"] and row["state"] in FINAL:
                    start = pending.pop(row["task_id"])
                    elapsed = row["_end"] - start
                    results[row["task_id"]] = {
                        "state": row["state"] if elapsed <= timeout else "timeout",
                        "elapsed_ms": round(1000 * elapsed, 3), "_end": row["_end"],
                    }
            if pending:
                sleep(max(0, due - now()))
    first = min(r["_start"] for r in submissions)
    settled = [r for r in results.values() if r["state"] in FINAL]
    completed = [r for r in settled if r["state"] == "completed"]
    seconds = max([r["_end"] for r in settled] + [r["_end"] for r in submissions]) - first
    if len(settled) != len(results):
        seconds = now() - first
    return {
        "states": tally(r["state"] for r in results.values()),
        "e2e_ms": distribution(r["elapsed_ms"] for r in settled),
        "completed_e2e_ms": distribution(r["elapsed_ms"] for r in completed),
        "elapsed_s": round(seconds, 6), "completed_per_s": rate(len(completed), seconds),
        "polls": summary(checks) if checks else None,
        "tasks": {key: public(value) for key, value in results.items()},
    }


def events(response, deadline):
    """Parse SSE frames, ignoring comments and heartbeat lines."""
    event_id, event, data = None, "message", []
    while True:
        if now() >= deadline:
            raise TimeoutError
        raw = response.readline(1024 * 1024)
        if not raw:
            if data:
                raise ValueError
            return
        line = raw.decode("utf-8-sig").rstrip("\r\n")
        if not line:
            if data:
                if not event_id or not re.fullmatch("[0-9]+", event_id):
                    raise ValueError
                payload = json.loads("\n".join(data))
                state = payload.get("status") if isinstance(payload, dict) else None
                yield int(event_id), event, state if isinstance(state, str) and state in STATES else None
            event_id, event, data = None, "message", []
        else:
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "id":
                event_id = value
            elif field == "event":
                event = value
            elif field == "data":
                data.append(value)


def reconnect(client, task_id, timeout):
    start = now()
    deadline = start + timeout
    ids, states = [], []
    result = {"ok": False, "http": [], "closed": False, "status_events": 0}
    try:
        for resume in (False, True):
            headers = {"Accept": "text/event-stream"}
            if resume:
                if not ids:
                    raise ValueError
                result["last_event_id"] = ids[-1]
                headers["Last-Event-ID"] = str(ids[-1])
            with client.request("/" + task_id + "/stream", headers=headers,
                                timeout=max(.1, deadline - now())) as (response, conn):
                result["http"].append(response.status)
                if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
                    raise ValueError
                for event_id, name, state in events(response, deadline):
                    ids.append(event_id)
                    result["status_events"] += int(name == "status")
                    if state:
                        states.append(state)
                    if not resume:
                        result["first_event_ms"] = round((now() - start) * 1000, 3)
                        break
                    if state in FINAL and conn.sock:
                        conn.sock.settimeout(5)
                else:
                    result["closed"] = resume
    except ERRORS as exc:
        result["error"] = type(exc).__name__
    increasing = all(a < b for a, b in zip(ids, ids[1:]))
    result.update(events=len(ids), resumed_events=max(0, len(ids) - 1),
                  first_resumed_id=ids[1] if len(ids) > 1 else None,
                  last_id=ids[-1] if ids else None, duplicate_ids=len(ids) - len(set(ids)),
                  strictly_increasing=increasing, state_counts=tally(states),
                  last_state=states[-1] if states else None,
                  elapsed_ms=round((now() - start) * 1000, 3))
    result["ok"] = bool(result["closed"] and increasing and len(ids) >= 2
                        and result["last_state"] in FINAL)
    return result


def benchmark(client, timeout):
    run = "load-" + uuid4().hex[:12]
    ids = [f"{run}-{i:02d}" for i in range(TASKS)]
    shared = run + "-shared"
    report = {
        "run": run, "utc": datetime.now(timezone.utc).isoformat(),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "python": platform.python_version(), "config": {
            "concurrency": WORKERS, "unique": TASKS, "contenders": WORKERS,
            "status_gets": GETS, "input": INPUT, "task_timeout_s": timeout,
            "http_timeout_s": HTTP_TIMEOUT, "poll_interval_s": POLL_SECONDS,
            "percentiles": "nearest rank on valid responses",
            "e2e": "POST start to first observed final state via polling after submissions",
            "throughput": "valid responses or completed tasks divided by batch wall seconds",
            "connections": "fresh per request, no redirects or HTTP retries",
        },
    }
    posts = parallel(ids, lambda key: client.sample(key, "submit"))
    report["submit"] = summary(posts)
    report["submit"]["samples"] = [public(row) for row in posts]
    unique = report["unique"] = observe(client, posts, timeout)
    race = parallel([shared] * WORKERS, lambda key: client.sample(key, "race"))
    contention = report["contention"] = summary(race)
    contention["samples"] = [public(row) for row in race]
    contention["matching_ids"] = sum(r.get("id_matches", False) for r in race)
    contention["scope"] = "One observable resource ID. Internal execution count cannot be inferred."
    accepted = [r for r in race if r["ok"]]
    if accepted:
        with ThreadPoolExecutor(1) as pool:
            stream = pool.submit(reconnect, client, shared, timeout)
            contention["conflict"] = public(client.sample(shared, "conflict"))
            contention["outcome"] = observe(client, [min(accepted, key=lambda r: r["_start"])], timeout)
            contention["sse"] = stream.result()
    outcomes = {**unique["tasks"], **contention.get("outcome", {}).get("tasks", {})}
    settled = [key for key in ids + [shared] if outcomes.get(key, {}).get("state") in FINAL]
    pdfs = parallel(settled, lambda key: client.sample(key, "pdf"))
    report["pdf"] = {"checked": len(pdfs), "valid": sum(r["ok"] for r in pdfs),
                     "samples": [public(r) for r in pdfs]}
    reads = parallel([settled[i % len(settled)] for i in range(GETS)] if settled else [],
                     lambda key: client.sample(key, "status"))
    report["status_get"] = summary(reads) if reads else None
    stable = sum(r["ok"] and r["state"] == outcomes[r["task_id"]]["state"] for r in reads)
    if reads:
        report["status_get"]["consistent"] = stable
    sse = contention.get("sse", {})
    checks = report["checks"] = {
        "unique_accepted": report["submit"]["valid"] == TASKS,
        "unique_completed": unique["states"].get("completed", 0) == TASKS,
        "shared_id": contention["valid"] == WORKERS,
        "changed_input_rejected": contention.get("conflict", {}).get("ok", False),
        "shared_completed": outcomes.get(shared, {}).get("state") == "completed",
        "sse_resume_and_close": sse.get("ok", False),
        "sse_matches_get": bool(sse.get("last_state")) and sse["last_state"] == outcomes[shared]["state"],
        "pdfs_valid": report["pdf"]["valid"] == TASKS + 1,
        "get_consistent": stable == GETS,
        "polls_valid": all(p and p["valid"] == p["requests"] for p in (
            unique["polls"], contention.get("outcome", {}).get("polls"))),
    }
    report["ok"] = all(checks.values())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=180, help="task deadline in seconds")
    args = parser.parse_args()
    try:
        url = urlsplit(args.base_url)
        valid = (url.scheme in {"http", "https"} and url.hostname in {"localhost", "127.0.0.1", "::1"}
                 and url.username is None and not url.query and not url.fragment and url.port != 0
                 and re.fullmatch(r"[/A-Za-z0-9_-]*", url.path))
    except ValueError:
        valid = False
    if not valid:
        parser.error("use a loopback HTTP(S) base URL without credentials, query or fragment")
    token = os.environ.get("PAPER_API_TOKEN", "")
    if not re.fullmatch("[!-~]+", token) or not re.fullmatch("[!-~]+", args.project):
        parser.error("PAPER_API_TOKEN and --project must be nonempty printable ASCII without spaces")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    with args.output.open("x", encoding="utf-8") as dest:
        report = benchmark(Client(url, args.project, token), args.timeout)
        report.update(base_url=args.base_url, project=args.project)
        json.dump(report, dest, indent=2, sort_keys=True, allow_nan=False)
        dest.write("\n")
    print(json.dumps({"run": report["run"], "ok": report["ok"], "checks": report["checks"]}))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
