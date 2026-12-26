"""Independent HTTP contract checks. Only synthetic, demo-provider data is sent."""
import argparse
import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

GATES = ("plan", "outline", "evidence", "final")
SUCCESS = {"complete", "completed", "done", "finished", "succeeded", "success"}
CANCELLED = {"cancelled", "canceled"}
FAILURE = {"failed", "error"} | CANCELLED
KNOWN = SUCCESS | FAILURE | {"queued", "running", "waiting", "paused", "pausing", "cancelling", "canceling"}
DENIED = {401, 403}
CONFLICT = {409, 412}
CASES = """
health.ready auth.chat auth.session auth.memory
session.chat session.read session.isolation session.clear
memory.create memory.isolation memory.update memory.stale_patch memory.stale_delete memory.delete
task.create auth.task task.isolation task.stale_approval
approval.plan approval.outline approval.evidence approval.final task.completion
stream.first stream.reconnect auth.stream stream.isolation
pdf.download auth.pdf pdf.isolation
task.pause task.resume task.cancel
""".split()


def endpoint(value):
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or url.username is not None or
            url.password is not None or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError
    host = "127.0.0.1" if url.hostname == "localhost" else url.hostname
    address = ipaddress.ip_address(host or "")
    if not address.is_loopback or "%" in str(address) or url.port == 0:
        raise ValueError
    return url.scheme, str(address), url.port


def version(obj, key="version"):
    value = obj.get(key)
    return value if type(value) is int and value >= 0 else None


def state(obj):
    status = obj.get("status")
    return status if isinstance(status, str) and status in KNOWN else "unknown"


def gate(obj):
    waiting = obj.get("waiting")
    if isinstance(waiting, dict):
        values = [waiting.get(k) for k in ("stage", "step", "kind", "type", "checkpoint", "name", "id")]
    else:
        values = [waiting]
    return next((v for v in values if isinstance(v, str) and v in GATES), None)


def snapshot(obj):
    return {"status": state(obj), "version": version(obj, "plan_version"), "gate": gate(obj)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def first_event(response, deadline, previous):
    """Parse UTF-8 SSE records. Ignore heartbeats, retry directives and comments."""
    data, event_id, consumed = [], None, 0
    while time.monotonic() < deadline and consumed < 2_000_000:
        line = response.readline(262145)
        if not line or len(line) > 262144:
            break
        consumed += len(line)
        line = line.decode("utf-8-sig").rstrip("\r\n")
        if not line:
            if data:
                fingerprint = digest("\n".join(data).encode())
                if previous is None or not previous[0] or event_id != previous[0]:
                    return event_id, fingerprint
            data = []
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "data":
            data.append(value)
        elif field == "id" and "\x00" not in value:
            event_id = value
    return None


class Evaluation:
    def __init__(self, address, project, token):
        self.address, self.project, self.token = address, project, token
        self.nonce = secrets.token_hex(8)
        self.other = "control-" + self.nonce
        self.started = time.monotonic()
        self.requests = []
        self.results = {key: {"result": "blocked"} for key in CASES}
        self.errors = []
        self.tasks = []

    def check(self, key, condition, **data):
        self.results[key] = {"result": "pass" if condition else "fail", **data}

    def request(self, method, path, payload=None, *, project=None, auth=True,
                mode="json", previous=None, connected=None):
        scheme, host, port = self.address
        client = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        conn = client(host, port, timeout=10 if mode == "sse" else 30)
        headers = {"X-Project": project or self.project, "Connection": "close",
                   "Accept": {"sse": "text/event-stream", "pdf": "application/pdf"}.get(mode, "application/json")}
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        if previous and previous[0] and re.fullmatch(r"[ -~]{1,512}", previous[0]):
            headers["Last-Event-ID"] = previous[0]
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        start = time.monotonic()
        log = {"at_ms": round(1000 * (start - self.started)), "method": method, "path": path,
               "project": "other" if project == self.other else "primary", "auth": auth}
        if payload and "version" in payload:
            log["version"] = payload["version"]
        self.requests.append(log)
        try:
            conn.request(method, path, body=body, headers=headers)
            if connected:
                connected.set()
            response = conn.getresponse()
            code = log["http"] = response.status
            mime = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            if mode == "sse":
                log["event_stream"] = mime == "text/event-stream"
                log["sent_cursor"] = "Last-Event-ID" in headers
                if code != 200 or not auth or project == self.other or not log["event_stream"]:
                    return code, None
                event = first_event(response, start + 12, previous)
                if event:
                    log.update(has_id=bool(event[0]), data_sha256=event[1])
                return code, event
            if mode == "pdf":
                prefix = response.read(1024)
                log["pdf_magic"] = b"%PDF-" in prefix
                log["pdf_mime"] = mime == "application/pdf"
                return code, log["pdf_magic"]
            raw = response.read(2_000_001)
            obj = json.loads(raw) if raw and mime.endswith("json") else {}
            obj = obj if isinstance(obj, dict) else {}
            if "status" in obj and path.startswith("/api/tasks"):
                log.update(observed=snapshot(obj))
            return code, obj
        except (OSError, ValueError, http.client.HTTPException) as exc:
            log["error"] = type(exc).__name__
            return 0, {} if mode == "json" else None
        finally:
            if connected:
                connected.set()
            conn.close()
            log["elapsed_ms"] = round(1000 * (time.monotonic() - start))

    def sessions(self):
        name = "thread-" + self.nonce
        path = "/api/sessions/" + name
        primary, secondary = "alpha" + self.nonce, "beta" + self.nonce

        def talk(marker, **kwargs):
            return self.request("POST", "/api/chat",
                                {"thread": name, "text": "Write an abstract about " + marker + ".",
                                 "use_model": False}, **kwargs)

        code, _ = talk(primary, auth=False)
        self.check("auth.chat", code in DENIED, http=code)
        code, obj = talk(primary)
        fields = ["intent", "section", "prompt", "version"]
        missing = [key for key in fields if key not in obj]
        self.check("session.chat", 200 <= code < 300 and not missing and version(obj) is not None,
                   http=code, missing=missing, version=version(obj))
        code, _ = self.request("GET", path, auth=False)
        self.check("auth.session", code in DENIED, http=code)
        code, record = self.request("GET", path)
        turns = record.get("turns")
        self.check("session.read", code == 200 and isinstance(turns, list) and
                   primary in json.dumps(turns) and version(record) is not None and
                   version(record) == version(obj), http=code, version=version(record))
        code, before = self.request("GET", path, project=self.other)
        empty = code == 404 or (code == 200 and before.get("turns") == [])
        written, _ = talk(secondary, project=self.other)
        a_code, a = self.request("GET", path)
        b_code, b = self.request("GET", path, project=self.other)
        first, second = json.dumps(a.get("turns")), json.dumps(b.get("turns"))
        self.check("session.isolation", empty and 200 <= written < 300 and a_code == b_code == 200
                   and primary in first and primary not in second and secondary in second
                   and secondary not in first, other_initial_http=code, other_write_http=written)
        deleted, _ = self.request("DELETE", path)
        code, cleared = self.request("GET", path)
        other_code, intact = self.request("GET", path, project=self.other)
        cleaned, _ = self.request("DELETE", path, project=self.other)
        self.check("session.clear", 200 <= deleted < 300 and 200 <= cleaned < 300 and
                   (code == 404 or (code == 200 and cleared.get("turns") == [])) and
                   other_code == 200 and secondary in json.dumps(intact.get("turns")),
                   delete_http=deleted, read_http=code, other_delete_http=cleaned)

    def memory(self):
        root = "/api/memory"
        key = "memo-" + self.nonce
        path = root + "/" + key
        original, changed, other = ("original " + self.nonce, "updated " + self.nonce, "other " + self.nonce)

        def read(project=None):
            code, data = self.request("GET", root, project=project)
            rows = data.get("memories")
            if code != 200 or not isinstance(rows, list):
                return None
            matches = [r for r in rows if isinstance(r, dict) and r.get("key") == key]
            return matches[0] if len(matches) == 1 else ({} if not matches else None)

        def add(text, project=None):
            return self.request("POST", root, {"key": key, "text": text, "source": "contract-test"},
                                project=project)[0]

        def delete(v, project=None):
            return self.request("DELETE", path + "?version=" + str(v), project=project)[0]

        code, _ = self.request("GET", root, auth=False)
        self.check("auth.memory", code in DENIED, http=code)
        code = add(original)
        row = read() or {}
        old = version(row)
        self.check("memory.create", 200 <= code < 300 and row.get("text") == original and old is not None,
                   http=code, version=old)
        empty = read(self.other) == {}
        other_code = add(other, self.other)
        a, b = read() or {}, read(self.other) or {}
        self.check("memory.isolation", empty and 200 <= other_code < 300 and
                   a.get("text") == original and b.get("text") == other, other_write_http=other_code)
        if old is not None:
            body = {"text": changed, "version": old, "source": "contract-test"}
            code, _ = self.request("PATCH", path, body)
            row = read() or {}
            new = version(row)
            self.check("memory.update", 200 <= code < 300 and row.get("text") == changed
                       and new is not None and new > old, http=code, old=old, new=new)
            if new is not None and new > old:
                code, _ = self.request("PATCH", path, {**body, "text": original})
                current = read() or {}
                self.check("memory.stale_patch", code in CONFLICT and current.get("text") == changed
                           and version(current) == new, http=code, current=version(current))
                code = delete(old)
                current = read() or {}
                self.check("memory.stale_delete", code in CONFLICT and current.get("text") == changed
                           and version(current) == new, http=code, current=version(current))
        current = version(read() or {})
        if current is not None:
            code = delete(current)
            self.check("memory.delete", 200 <= code < 300 and read() == {} and
                       (read(self.other) or {}).get("text") == other, http=code)
        other_version = version(read(self.other) or {})
        if other_version is not None:
            delete(other_version, self.other)

    def create(self, suffix):
        task = "eval-" + self.nonce + "-" + suffix
        self.tasks.append(task)
        code, result = self.request("POST", "/api/tasks", {
            "task_id": task, "provider": "demo", "goal": "Evaluate sparse routing.",
            "experimental_log": "Baseline accuracy: 82%\nRouter accuracy: 91%",
            "language": "en", "approvals": list(GATES),
        })
        return "/api/tasks/" + task, code, result

    def action(self, path, action, v):
        return self.request("POST", path + "/" + action,
                            {"version": v, "note": "Contract evaluation " + action})

    def poll(self, path, predicate, timeout=90):
        deadline = time.monotonic() + timeout
        interval = 0.08
        while True:
            code, obj = self.request("GET", path)
            if code != 200:
                return {}
            if predicate(obj) or state(obj) in SUCCESS | FAILURE or time.monotonic() >= deadline:
                return obj
            time.sleep(interval)
            interval = min(1.2, interval * 1.5)

    def controls(self):
        attempts = []
        paused = None
        for i in range(3):
            path, code, obj = self.create("control" + str(i))
            if code != 202:
                attempts.append({"create_http": code})
                break
            if version(obj, "plan_version") is None:
                _, obj = self.request("GET", path)
            v = version(obj, "plan_version")
            if v is None:
                break
            pause_http, _ = self.action(path, "pause", v)
            after = self.poll(path, lambda o: state(o) in {"paused", "waiting"}, timeout=12)
            attempts.append({"before": snapshot(obj), "http": pause_http, "after": snapshot(after)})
            if 200 <= pause_http < 300 and state(after) == "paused":
                paused = after
                break
            v = version(after, "plan_version")
            if v is not None and state(after) not in SUCCESS | FAILURE:
                self.action(path, "cancel", v)
        if paused is None and attempts and all(
                row.get("before", {}).get("status") == "waiting" for row in attempts):
            self.results["task.pause"] = {"result": "blocked", "reason": "already_waiting",
                                          "attempts": attempts}
        else:
            self.check("task.pause", paused is not None, attempts=attempts)
        if paused:
            v = version(paused, "plan_version")
            if v is not None:
                code, _ = self.action(path, "resume", v)
                after = self.poll(path, lambda o: state(o) == "waiting", timeout=45)
                self.check("task.resume", 200 <= code < 300 and state(after) == "waiting",
                           http=code, after=snapshot(after))
        else:
            path, code, _ = self.create("cancel")
            if code != 202:
                self.check("task.cancel", False, create_http=code)
                return
            after = self.poll(path, lambda o: state(o) == "waiting")
        _, current = self.request("GET", path)
        v = version(current, "plan_version")
        if v is not None:
            code, _ = self.action(path, "cancel", v)
            final = self.poll(path, lambda o: state(o) in CANCELLED, timeout=20)
            self.check("task.cancel", 200 <= code < 300 and state(final) in CANCELLED,
                       http=code, before=snapshot(current), after=snapshot(final))

    def workflow(self):
        path, code, _ = self.create("workflow")
        self.check("task.create", code == 202, http=code)
        if code != 202:
            return
        for name, suffix, mode in (("task", "", "json"), ("stream", "/stream", "sse")):
            code, _ = self.request("GET", path + suffix, auth=False, mode=mode)
            self.check("auth." + name, code in DENIED, http=code)
            code, _ = self.request("GET", path + suffix, project=self.other, mode=mode)
            self.check(name + ".isolation", code == 404, http=code)
        obj = self.poll(path, lambda o: state(o) == "waiting")
        v = version(obj, "plan_version")
        if v is None or state(obj) != "waiting":
            self.check("approval.plan", False, before=snapshot(obj))
            return
        code, _ = self.action(path, "approve", v + 1)
        _, current = self.request("GET", path)
        self.check("task.stale_approval", code in CONFLICT and snapshot(current) == snapshot(obj),
                   http=code, before=snapshot(obj), after=snapshot(current))
        obj, event = current, None
        with ThreadPoolExecutor(max_workers=1) as pool:
            for index, expected in enumerate(GATES):
                v = version(obj, "plan_version")
                if v is None or state(obj) != "waiting":
                    self.check("approval." + expected, False, before=snapshot(obj))
                    return
                if index < 2:
                    ready = threading.Event()
                    stream = pool.submit(self.request, "GET", path + "/stream", mode="sse",
                                         previous=event, connected=ready)
                    ready.wait(timeout=3)
                    time.sleep(0.1)
                code, _ = self.action(path, "approve", v)
                if index < 2:
                    stream_http, frame = stream.result()
                    cursor = bool(event and event[0] and re.fullmatch(r"[ -~]{1,512}", event[0]))
                    valid = stream_http == 200 and bool(frame)
                    if index:
                        self.check("stream.reconnect", valid and bool(event), http=stream_http,
                                   sent_cursor=cursor, different_data=bool(frame and event and frame[1] != event[1]))
                    else:
                        self.check("stream.first", valid, http=stream_http, has_id=bool(frame and frame[0]))
                    event = frame
                if not 200 <= code < 300:
                    self.check("approval." + expected, False, http=code, before=snapshot(obj))
                    return

                def advanced(o):
                    return state(o) == "waiting" and (gate(o) != gate(obj) or version(o, "plan_version") != v)

                next_obj = self.poll(path, advanced, timeout=180 if expected == "final" else 90)
                progressed = state(next_obj) in SUCCESS if expected == "final" else advanced(next_obj)
                self.check("approval." + expected, gate(obj) in {None, expected} and progressed,
                           http=code, before=snapshot(obj), after=snapshot(next_obj))
                obj = next_obj
                if not progressed:
                    break
        self.check("task.completion", state(obj) in SUCCESS and
                   all(self.results["approval." + g]["result"] == "pass" for g in GATES),
                   final=snapshot(obj))
        for key, opts in (("pdf.download", {}), ("auth.pdf", {"auth": False}),
                          ("pdf.isolation", {"project": self.other})):
            code, is_pdf = self.request("GET", path + "/files/pdf", mode="pdf", **opts)
            allowed = code == 200 and is_pdf if not opts else code in (DENIED if "auth" in opts else {404}) and not is_pdf
            self.check(key, allowed, http=code, pdf_magic=bool(is_pdf))

    def run(self):
        code, _ = self.request("GET", "/health/ready", auth=False)
        self.check("health.ready", code == 200, http=code)
        if code:
            for group in (self.sessions, self.memory, self.controls, self.workflow):
                try:
                    group()
                except Exception as exc:
                    self.errors.append({"group": group.__name__, "error": type(exc).__name__})
        counts = {status: sum(r["result"] == status for r in self.results.values())
                  for status in ("pass", "fail", "blocked")}
        return {"summary": counts, "checks": self.results, "errors": self.errors,
                "task_ids": self.tasks, "requests": self.requests,
                "elapsed_ms": round(1000 * (time.monotonic() - self.started))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        address = endpoint(args.base_url)
    except ValueError:
        parser.error("Use a loopback HTTP(S) origin without credentials, query or path.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", args.project):
        parser.error("Project must be a simple ASCII identifier.")
    token = os.environ.get("PAPER_API_TOKEN")
    if not token or not re.fullmatch(r"[!-~]+", token):
        parser.error("A valid PAPER_API_TOKEN is required.")
    if args.project == token:
        parser.error("Use a separate project identifier.")
    evaluation = Evaluation(address, args.project, token)
    with args.output.open("x", encoding="utf-8") as output:
        meta = {"script_sha256": digest(Path(__file__).read_bytes()),
                "start_utc": datetime.now(timezone.utc).isoformat(), "base_url": args.base_url,
                "project": args.project, "other_project": evaluation.other, "provider": "demo"}
        result = evaluation.run()
        output.write(json.dumps({**meta, **result}, ensure_ascii=True, indent=2) + "\n")
    print(json.dumps(result["summary"]))
    return int(bool(result["summary"]["fail"] or result["summary"]["blocked"] or result["errors"]))


if __name__ == "__main__":
    sys.exit(main())
