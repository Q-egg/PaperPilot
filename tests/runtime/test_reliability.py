"""Offline fault injection against the real SQLite runtime, no provider network."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from research_core.runtime.reliability import (
    Charge,
    ContextExecutor,
    GatewayError,
    call,
    check_http,
    dashboard,
    execution_scope,
    recover_local_writes,
    resolve_write,
    stats,
)

ROOT = Path(__file__).resolve().parents[2]


def response(status, after=None):
    return SimpleNamespace(status_code=status, headers={"Retry-After": str(after)} if after else {})


def eventually(condition, timeout=3.):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(.01)
    return False


class RuntimeCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, {
            "ORCHESTRA_LIMITS_JSON": '{"model":{"backoff":0},"image":{"backoff":0}}',
            "ORCHESTRA_PRICES_JSON": "{}", "ORCHESTRA_FALLBACK_MODELS_JSON": "{}",
            "LANGFUSE_SECRET_KEY": "",
        })
        env.start()
        self.addCleanup(env.stop)

    def scope(self, *, task="task", user="alice", project="study", node="write", **kwargs):
        return execution_scope(self.root, task, user, project, node, **kwargs)

    def details(self, task="task"):
        return stats(self.root, task, "alice", "study")

    @contextmanager
    def raises_code(self, code):
        with self.assertRaises(GatewayError) as caught:
            yield
        self.assertEqual(caught.exception.code, code)

    def configure(self, **limits):
        os.environ["ORCHESTRA_LIMITS_JSON"] = json.dumps({"model": limits})


class AdmissionTests(RuntimeCase):
    def test_recovery_third_attempt_persistent_503_and_nonretryable_401_400(self):
        for statuses, expected in [
            ([503, 503, 200], "ok"), ([503] * 3, "unavailable"),
            ([401], "authentication"), ([400], "invalid_request"),
        ]:
            with self.subTest(expected=expected), self.scope(task=expected):
                upstream = Mock(side_effect=[response(code) for code in statuses])

                def send():
                    return check_http(upstream()).status_code

                if expected == "ok":
                    self.assertEqual(call("model", "example", "chat", send), 200)
                else:
                    with self.raises_code(expected):
                        call("model", "example", "chat", send)
                self.assertEqual(upstream.call_count, len(statuses))
                details = self.details(expected)
                self.assertEqual(details["retries"], len(statuses) - 1)
                events = [e for e in details["events"] if e["event"] == "attempt"]
                self.assertEqual(len({e["call_id"] for e in events}), 1)
                self.assertEqual([e["http_status"] for e in events], [c if c != 200 else None for c in statuses])
                summary = stats(self.root, expected, "alice", "study", detailed=False)
                self.assertEqual(summary, {k: details[k] for k in summary})

    def test_retry_after_and_shared_quota(self):
        with self.scope():
            transport = Mock(side_effect=[response(429, .1), response(200)])
            started = time.monotonic()
            call("model", "api", "chat", lambda: check_http(transport()))
            self.assertGreaterEqual(time.monotonic() - started, .095)
            self.assertEqual(transport.call_count, 2)
            self.assertGreaterEqual(dashboard(self.root)["throttles"], 1)
            attempts = [e for e in self.details()["events"] if e["event"] == "attempt"]
            self.assertEqual(attempts[0]["retry_after"], .1)

    def test_backoff_and_queue_wait_do_not_hold_provider_slot(self):
        self.configure(concurrency=1, queue=0, backoff=.25)
        backoff, resume = Event(), Event()
        transport = Mock(side_effect=[response(503), response(200)])

        def wait(scope, seconds):
            self.assertGreaterEqual(seconds, .2)
            self.assertLessEqual(seconds, .3)
            backoff.set()
            self.assertTrue(resume.wait(4))

        with self.scope(), patch("research_core.runtime.reliability.pause", side_effect=wait), ContextExecutor(1) as pool:
            future = pool.submit(call, "model", "api", "chat", lambda: check_http(transport()))
            try:
                self.assertTrue(backoff.wait(3))
                self.assertEqual(call("model", "api", "chat", lambda: 12), 12)
            finally:
                resume.set()
            self.assertEqual(future.result(3).status_code, 200)

    def test_queue_burst_is_bounded_and_independent_providers_progress(self):
        self.configure(concurrency=1, queue=1, user_queue=1, queue_timeout=3)
        running, release = Event(), Event()

        def hold():
            running.set()
            return release.wait(4)

        with self.scope(), ContextExecutor(2) as pool:
            first = pool.submit(call, "model", "api", "chat", hold)
            try:
                self.assertTrue(running.wait(2))
                queued = pool.submit(call, "model", "api", "chat", lambda: "ready")
                self.assertTrue(eventually(lambda: dashboard(self.root)["queue_length"] == 1))
                self.assertFalse(queued.done())
                with self.assertRaises(GatewayError) as caught:
                    call("model", "api", "chat", lambda: self.fail("queue overflow"))
                self.assertEqual(caught.exception.code, "throttled")
                self.assertGreater(caught.exception.retry_after, 0)
                self.assertEqual(dashboard(self.root)["queue_length"], 1)
                self.assertEqual(call("database", "sqlite", "query", lambda: "ok"), "ok")
                self.assertEqual(call("model", "other", "chat", lambda: 42), 42)
            finally:
                release.set()
            self.assertTrue(first.result(2))
            self.assertEqual(queued.result(2), "ready")
            self.assertEqual(dashboard(self.root)["queue_length"], 0)

    def test_burst_of_one_hundred_requests_respects_shared_and_personal_limits(self):
        self.configure(concurrency=6, user_concurrency=2, queue=24, user_queue=12, queue_timeout=5)
        lock = Lock()
        active = [0] * 10
        peak = [0, 0]

        def dispatch(i):
            user = i % len(active)

            def service():
                with lock:
                    active[user] += 1
                    peak[0] = max(sum(active), peak[0])
                    peak[1] = max(active[user], peak[1])
                try:
                    time.sleep(.01)
                    return i
                finally:
                    with lock:
                        active[user] -= 1

            with self.scope(task=f"burst-{i}", user=f"user-{user}"):
                return call("model", "provider", "chat", service)

        with ContextExecutor(24) as pool:
            self.assertEqual(list(pool.map(dispatch, range(100))), list(range(100)))
        self.assertLessEqual(peak[0], 6)
        self.assertLessEqual(peak[1], 2)
        self.assertEqual(sum(active), 0)
        self.assertEqual(dashboard(self.root)["queue_length"], 0)

    def test_personal_rpm_tpm_and_queue_timeout(self):
        for key, limits, tokens in [
            ("rpm", {"user_rpm": 1, "rpm": 3}, 0),
            ("tpm", {"user_tpm": 5, "tpm": 20}, 3),
        ]:
            self.configure(queue_timeout=.08, **limits)
            with self.subTest(key=key), self.scope():
                call("model", key, "chat", lambda: 0, tokens=tokens)
                start = time.monotonic()
                with self.assertRaises(GatewayError) as caught:
                    call("model", key, "chat", lambda: self.fail("personal quota"), tokens=tokens)
                self.assertEqual(caught.exception.code, "throttled")
                self.assertGreater(caught.exception.retry_after, 50)
                self.assertGreaterEqual(time.monotonic() - start, .075)
            with self.scope(user="bob"):
                self.assertTrue(call("model", key, "chat", lambda: True, tokens=tokens))
        self.assertEqual(dashboard(self.root)["queue_length"], 0)

    def test_quota_and_charge_persist_across_process_restart(self):
        self.configure(user_rpm=1, rpm=3, queue=0)
        script = """
import sys
from research_core.runtime.reliability import call,execution_scope
with execution_scope(sys.argv[1],"task","alice","study","write"):
    call("model","provider","chat",lambda: 1,estimated_cost=.05,tokens=10)
"""
        subprocess.run([sys.executable, "-c", script, str(self.root)], cwd=ROOT, timeout=12, check=True)
        self.assertEqual(self.details()["cost"], .05)
        with self.scope(), self.raises_code("throttled"):
            call("model", "provider", "chat", lambda: self.fail("lost quota"))
        with self.scope(user="bob"):
            self.assertEqual(call("model", "provider", "chat", lambda: 1), 1)

    def test_interrupt_releases_slot_without_retry(self):
        self.configure(concurrency=1, queue=0)
        stop = Mock(side_effect=KeyboardInterrupt)
        with self.scope():
            with self.assertRaises(KeyboardInterrupt):
                call("model", "api", "chat", stop)
            stop.assert_called_once()
            self.assertEqual(call("model", "api", "chat", lambda: "ok"), "ok")
        events = [e for e in self.details()["events"] if e["event"] == "attempt"]
        self.assertEqual([e["status"] for e in events], ["cancelled", "ok"])

    def test_cancelled_queued_work_is_removed(self):
        self.configure(user_rpm=1, queue_timeout=4)
        cancel = Event()
        with self.scope(cancelled=cancel.is_set), ContextExecutor(1) as pool:
            call("model", "api", "chat", lambda: 1)
            waiting = pool.submit(call, "model", "api", "chat", lambda: self.fail("cancelled"))
            self.assertTrue(eventually(lambda: dashboard(self.root)["queue_length"] == 1))
            cancel.set()
            with self.raises_code("cancelled"):
                waiting.result(1)
            self.assertEqual(dashboard(self.root)["queue_length"], 0)

    def test_deadline_timeout_cancellation_and_lingering_work_isolation(self):
        self.configure(concurrency=1, queue=0)
        with self.raises_code("deadline"):
            with self.scope(deadline=time.monotonic() - 1):
                self.fail("expired")
        with self.scope():
            stop = Event()
            with self.raises_code("timeout"):
                call("model", "provider", "chat", lambda: stop.wait(3),
                     attempts=1, timeout=.04, on_cancel=stop.set)
            self.assertTrue(stop.is_set())
            # A non-cooperative operation is still counted until it actually returns.
            hang = Event()
            try:
                with self.raises_code("timeout"):
                    call("model", "frozen", "chat", lambda: hang.wait(3),
                         attempts=1, timeout=.04)
                with self.raises_code("throttled"):
                    call("model", "frozen", "chat", lambda: self.fail("leaked capacity"))
            finally:
                hang.set()

            def accessible():
                try:
                    return call("model", "frozen", "chat", lambda: True)
                except GatewayError as exc:
                    if exc.code != "throttled":
                        raise
                    return False

            self.assertTrue(eventually(accessible))

    def test_circuit_window_threshold_probe_mutex_reopen_and_close(self):
        # Real threads exercise the one-probe race. Advance wall time only,
        # so the exact 60s/10/50% and 30s production defaults are tested quickly.
        wall = [time.time()]
        failed = Mock(side_effect=requests.Timeout())

        def run(fn, *, operation="chat", model="A"):
            return call("model", "provider", operation, fn, attempts=1, model=model)

        with self.scope(), patch("time.time", side_effect=lambda: wall[0]):
            for _ in range(5):
                run(lambda: "ok")
            for _ in range(5):
                with self.raises_code("timeout"):
                    run(failed)
            wall[0] += 29
            with self.assertRaises(GatewayError) as caught:
                run(failed)
            self.assertEqual(caught.exception.code, "circuit_open")
            self.assertEqual(caught.exception.retry_after, 1)
            self.assertEqual(failed.call_count, 5)
            self.assertTrue(run(lambda: True, model="B"))
            self.assertTrue(run(lambda: True, operation="summarize"))
            wall[0] += 1
            probing, release = Event(), Event()

            def unsuccessful_probe():
                probing.set()
                release.wait(3)
                raise TimeoutError

            with ContextExecutor(1) as pool:
                probe = pool.submit(run, unsuccessful_probe)
                try:
                    self.assertTrue(probing.wait(2))
                    with self.raises_code("circuit_open"):
                        run(failed)
                finally:
                    release.set()
                with self.raises_code("timeout"):
                    probe.result(1)
            with self.raises_code("circuit_open"):
                run(failed)
            wall[0] += 30
            self.assertEqual(run(lambda: "recovered"), "recovered")
            self.assertTrue(run(lambda: True))
            transitions = [e["status"] for e in self.details()["events"] if e["event"] == "circuit"]
            self.assertEqual(transitions, ["open", "half_open", "open", "half_open", "closed"])
            self.assertEqual(dashboard(self.root)["circuits_opened"], 2)

    def test_persistent_timeouts_open_circuit_and_old_samples_expire(self):
        wall = [time.time()]
        failed = Mock(side_effect=TimeoutError)
        with self.scope(), patch("time.time", side_effect=lambda: wall[0]):
            for _ in range(9):
                with self.raises_code("timeout"):
                    call("model", "provider", "chat", failed, attempts=1)
            wall[0] += 61
            for _ in range(10):
                with self.raises_code("timeout"):
                    call("model", "provider", "chat", failed, attempts=1)
            with self.raises_code("circuit_open"):
                call("model", "provider", "chat", failed, attempts=1)
            self.assertEqual(failed.call_count, 19)

    def test_concurrent_budget_reservation_then_reconciliation(self):
        executing, release = Event(), Event()

        def hold():
            executing.set()
            return release.wait(3)

        with self.scope(max_cost=1), ContextExecutor(1) as pool:
            job = pool.submit(call, "model", "provider", "chat", hold, estimated_cost=.9,
                              measure=lambda _: Charge(12, .1))
            try:
                self.assertTrue(executing.wait(2))
                with self.raises_code("budget"):
                    call("model", "provider", "chat", lambda: self.fail("overspend"), estimated_cost=.2)
            finally:
                release.set()
            self.assertTrue(job.result(1))
            call("model", "provider", "chat", lambda: 1, estimated_cost=.2)
        with self.scope(max_cost=1):
            failed = Mock(side_effect=requests.Timeout)
            with self.raises_code("budget"):
                call("model", "provider", "chat", failed, estimated_cost=.5)
            self.assertEqual(failed.call_count, 1)
            detail = self.details()
            self.assertEqual((detail["tokens"], detail["cost"], detail["attempts"]), (12, .8, 3))


class MutationTests(RuntimeCase):
    def test_durable_receipt_recovers_after_crash_before_commit_marker(self):
        script = """
import os,sys
from research_core.runtime import receipts
from research_core.runtime.reliability import call,execution_scope
save = receipts.atomic_json
def crash(path, data):
    save(path, data)
    os._exit(36)
receipts.atomic_json = crash
with execution_scope(sys.argv[1],"task","alice","study","write"):
    call("image","provider","generate",lambda:"persisted",write_key="fig")
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.root)], cwd=ROOT, timeout=12)
        self.assertEqual(result.returncode, 36)
        details = self.details()
        self.assertFalse(details["pending_writes"])
        self.assertIn("recovered", [e["status"] for e in details["events"]])
        self.assertEqual(recover_local_writes(self.root, "task", "alice", "study"), 0)
        create = Mock(return_value="duplicate")
        with self.scope():
            self.assertEqual(call("image", "provider", "generate", create, write_key="fig"), "persisted")
            path, = (self.root / ".service" / "receipts").rglob("*.json")
            path.write_text('{"result":"altered"}')
            with self.raises_code("uncertain_write"):
                call("image", "provider", "generate", create, write_key="fig")
        create.assert_not_called()

    def test_valid_receipt_of_live_worker_is_never_overrideable(self):
        from research_core.common.file_utils import atomic_json
        stored, release = Event(), Event()

        def pause_after_persist(path, data):
            atomic_json(path, data)
            stored.set()
            release.wait(3)

        with self.scope(), patch("research_core.runtime.receipts.atomic_json", pause_after_persist), ContextExecutor(1) as pool:
            future = pool.submit(call, "image", "provider", "generate", lambda: "live", write_key="fig")
            try:
                self.assertTrue(stored.wait(2))
                self.assertEqual(recover_local_writes(self.root, "task", "alice", "study"), 0)
                receipt = self.details()["pending_writes"][0]["receipt"]
                with self.raises_code("forbidden"):
                    resolve_write(self.root, "task", "alice", "study", receipt, not_executed=True)
            finally:
                release.set()
            self.assertEqual(future.result(1), "live")
            self.assertFalse(self.details()["pending_writes"])

    def test_timeout_lookup_replay_and_ambiguous_outcome(self):
        write = Mock(side_effect=requests.Timeout)
        lookup = Mock(return_value={"url": "private-result"})
        with self.scope(version="same-version"):
            for _ in range(2):
                self.assertEqual(call("image", "provider", "generate", write, write_key="fig-A",
                                      lookup=lookup), {"url": "private-result"})
            write.assert_called_once()
            lookup.assert_called_once()
            for _ in range(2):
                with self.raises_code("uncertain_write"):
                    call("image", "provider", "generate", write, write_key="fig-B")
            self.assertEqual(write.call_count, 2)
            receipt, = self.details()["pending_writes"]
            with self.raises_code("forbidden"):
                resolve_write(self.root, "task", "bob", "study", receipt["receipt"], not_executed=True)
            resolve_write(self.root, "task", "alice", "study", receipt["receipt"], result="found")
            self.assertEqual(call("image", "provider", "generate", write, write_key="fig-B"), "found")
            self.assertEqual(write.call_count, 2)
            self.assertFalse(self.details()["pending_writes"])
        self.assertNotIn(b"private-result", (self.root / ".service" / "runtime.db").read_bytes())

    def test_process_killed_after_dispatch_requires_reconciliation(self):
        script = """
import os,sys
from research_core.runtime.reliability import call,execution_scope
with execution_scope(sys.argv[1],"task","alice","study","write"):
    call("image","provider","generate",lambda: os._exit(35),write_key="fig")
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.root)], cwd=ROOT, timeout=12)
        self.assertEqual(result.returncode, 35)
        create = Mock(return_value="ok")
        with self.scope():
            with self.raises_code("uncertain_write"):
                call("image", "provider", "generate", create, write_key="fig")
            create.assert_not_called()
            receipt = self.details()["pending_writes"][0]["receipt"]
            resolve_write(self.root, "task", "alice", "study", receipt, not_executed=True)
            self.assertEqual(call("image", "provider", "generate", create, write_key="fig"), "ok")
            create.assert_called_once()


if __name__ == "__main__":
    unittest.main()
