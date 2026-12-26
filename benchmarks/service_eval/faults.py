"""Run in a throwaway service container. The only killed process is our own synthetic child."""
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from subprocess import Popen
from unittest.mock import patch
from uuid import uuid4

import pymupdf

from research_core.runtime.reliability import GatewayError, call, execution_scope
from research_core.workflow.executor import Superseded
from server import demo
from server.repositories import job_repository as jobs
from server.repositories import mysql_repository as db
from server.repositories import vector_repository as vectors
from server.repositories.library_repository import VectorUnavailable, synchronize
from server.repositories.redis_repository import redis_sessions
from server.services.project_factory import open_project


def ensure(value, reason):
    if not value:
        raise AssertionError(reason)


def poll(check, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.12)
    raise TimeoutError("condition not met within test deadline")


def exercise_cas(p):
    mem = p.memory
    mem.remember("retain baseline", "author", key="rule")
    def revise(i):
        try:
            mem.correct("rule", "revision "+str(i), "author", expected_version=1)
            return 1
        except ValueError:
            return 0
    with mem.snapshot() as version:
        with ThreadPoolExecutor(max_workers=8) as pool:
            changed = sum(pool.map(revise, range(8)))
        ensure("retain baseline" in mem.context("writer")["text"], "mixed memory snapshots")
        with mem.publication(version) as current:
            ensure(not current, "stale publication")
    sess = p.stores.sessions
    base, _ = sess.read("batch")
    def submit(i):
        try:
            sess.append("batch", {"id": i}, expected_version=base)
            return 1
        except ValueError:
            return 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        written = sum(pool.map(submit, range(8)))
    fresh, rows = sess.read("batch")
    lifetime = redis_sessions().ttl(sess._key("batch"))
    ensure(changed == written == len(rows) == 1 and 0 < lifetime <= 86400, "lost update or missing TTL")
    sess.clear("batch")
    try:
        sess.append("batch", {}, expected_version=fresh)
    except ValueError:
        pass
    else:
        raise AssertionError("stale response after clear")
    return dict(mysql_winners=changed, redis_winners=written, contenders=8, ttl_seconds=lifetime,
                snapshot_pinned=True, stale_publication_blocked=True, late_write_rejected=True)


def exercise_gateway(p):
    def failure():
        raise GatewayError("unavailable")
    def invoke(op):
        with execution_scope(p.root, "faults", *p.owner.values(), op):
            return call("model", provider, op, failure if op == "intent" else lambda:"ok")
    provider = "fixture-" + uuid4().hex[:8]
    with patch.dict(os.environ, ORCHESTRA_LIMITS_JSON=json.dumps({
            "model/"+provider: {"min_samples": 3, "cooldown": 30, "backoff": .003}})):
        outcomes = []
        for op in ("intent", "intent", "rewrite"):
            try:
                outcomes.append(invoke(op))
            except GatewayError as exc:
                outcomes.append(exc.code)
        stats = p.trace("faults")
    ensure(outcomes == ["unavailable","circuit_open","ok"] and stats["retries"] == 2, "breaker")
    return dict(outcomes=outcomes, attempts=stats["attempts"], retries=stats["retries"])


def exercise_chroma(p):
    lib = p.library
    def unavailable():
        raise ConnectionError("controlled offline test")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"one.pdf"
        def publish(text):
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((40,100), text)
                path.write_bytes(pdf.tobytes(no_new_id=True))
            return lib.index_pdf(path, doc_id="sample", title="Ocean response")
        publish("Tidal turbulence breaks down waves.")
        old = lib.retrieve("tidal turbulence", mode="dense")["hits"][0]["evidence_id"]
        with patch.object(vectors, "client", unavailable):
            record = publish("Thermal mixing occurs in deep water.")
            fallback = lib.retrieve("thermal mixing")
            ensure(record["vector_state"]=="pending" and fallback["mode"]=="lexical"
                   and fallback["degraded"] and fallback["hits"], "index outage fallback")
            try:
                lib.retrieve("thermal", mode="dense")
            except VectorUnavailable:
                pass
            else:
                raise AssertionError("dense search silently downgraded")
        poll(lambda: synchronize(lib.scope, "sample"), 20)
        after = lib.retrieve("deep water", mode="dense")["hits"][0]
        ensure(lib.lookup(old) is None and after["evidence_id"] != old, "old evidence survived")
        ensure("Thermal" in after["text"], "wrong document version")
        lib.remove("sample")
        ensure(not lib.retrieve("deep water")["hits"], "document survived delete")
        ensure(vectors.collection(lib.scope).count() == 0, "orphan vectors")
        return dict(simulated_client_failure=True, lexical_fallback=True, reindexed=True,
                    version_invalidated=True, deleted_vectors=True)


def exercise_crash(user, project):
    p = open_project(user, project, provider="demo", register=True)
    task, lease = "kill-probe", uuid4().hex
    inputs = p.inputs("Synthetic restart probe", demo.LOG, language="en")
    # Registration and immediate claim race with the outbox; redelivery must lose to the first claim.
    jobs.new_job(p, task, inputs, "demo", "qa")
    row = jobs.state_for(p.stores.scope, task)
    key = row["job_id"]
    ensure(jobs.claim(key, 1, lease), "probe lost the initial job")
    ensure(jobs.claim(key, 1, uuid4().hex) is None, "duplicate claim")
    child_code = """
from server.services.project_factory import open_project
from server import demo
from research_core.services.project_service import Project
import asyncio,sys,time
user, project, lease, task = sys.argv[1:]
p=open_project(user,project,provider='demo',lease=lease)
agents=demo.nodes()
def delayed(ctx,operation,private):
    if operation=='plot':
        time.sleep(100)
    return demo.predict(ctx,operation,private)
agents.ask=delayed
probe=Project(p.root,user,project,stores=p.stores,agents=agents,settings=p.settings)
asyncio.run(probe.run(task))
"""
    child = Popen([sys.executable, "-B", "-c", child_code, user, project, lease, task])
    try:
        def ready():
            state = p.status(task)
            return state if state["nodes"].get("search",{}).get("status")=="completed" and \
                state["nodes"].get("plot",{}).get("status")=="running" else None
        before = poll(ready, 30)
        ensure(child.poll() is None, "no live probe")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
    killed = time.monotonic()
    def completed():
        saved = jobs.state_for(p.stores.scope, task)
        return saved if saved["status"] not in jobs.ACTIVE else None
    final = poll(completed, 95)
    after = json.loads(final["state_json"])
    ensure(final["status"]=="completed" and final["generation"]==2, "real recovery failed")
    ensure(before["results"]["search"]["catalog_id"]==after["results"]["search"]["catalog_id"],
           "re-fetched literature")
    ensure(after["nodes"]["plot"]["attempts"]==2 and after["nodes"]["search"]["attempts"]==1,
           "unexpected attempts")
    ensure(Path(after["results"]["compile"]["pdf"]).read_bytes().startswith(b"%PDF-"), "no pdf")
    stale = open_project(user, project, provider="demo", lease=lease)
    try:
        with stale.stores.checkpoint(p.root, user, project, task).transaction():
            pass
    except Superseded:
        pass
    else:
        raise AssertionError("stale write accepted")
    return dict(child_status=child.returncode, generation=final["generation"], lease_seconds=jobs.LEASE,
                recovered_in_seconds=round(time.monotonic()-killed,3), search_attempts=1, plot_attempts=2,
                pdf_created=True, stale_worker_blocked=True, duplicate_claim_blocked=True)


def main():
    user, project = "service-qa", uuid4().hex
    p = open_project(user, project, register=True)
    report = {"project":project,"database":db.one("SELECT DATABASE() AS db")["db"]}
    report["concurrency"] = exercise_cas(p)
    report["gateway"] = exercise_gateway(p)
    print("Testing worker loss", file=sys.stderr, flush=True)
    report["recovery"] = exercise_crash(user, project)
    report["vectors"] = exercise_chroma(p)
    print(json.dumps(report))


if __name__=="__main__":
    main()
