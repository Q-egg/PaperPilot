"""Local contract and adapter regression tests. Do not connect to a live database or LLM."""
import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from research_core.manuscript import compose
from research_core.rag.citation_verifier import _supports, claims
from research_core.rag.hybrid_retriever import HybridIndex
from research_core.rag.reranker import fuse
from research_core.rag.vector_retriever import language_samples
from research_core.runtime.reliability import GatewayError
from server import app as web
from server import config
from server.api import access_api, task_api
from server.repositories import job_repository as jobs
from server.repositories.library_repository import MySQLLibrary, VectorUnavailable
from server.repositories.runtime_repository import Journal, Row
from server.schemas import requests as models
from server.services import task_service as tasks


class WebContract(unittest.TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.dict(os.environ, {
            "PAPER_API_TOKEN":"a"*40, "PAPER_REDIS_PASSWORD":"ephemeral", "PAPER_DB_PASSWORD":"ephemeral",
            "PAPER_ALLOW_LIVE":"0","PAPER_EXTRA_USERS":json.dumps({"verification":"b"*40})}))
        config.settings.cache_clear()
        self.addCleanup(config.settings.cache_clear)
        self.enterContext(patch.object(web.app.state, "tokens", config.tokens(), create=True))
        # The HTTP client drives only the ASGI handlers, not startup, database migrations or workers.
        self.client = TestClient(web.app)
        self.addCleanup(self.client.close)
        self.header = {"Authorization":"Bearer "+"a"*40, "X-Project":"alpha"}

    def test_health_route_does_not_echo_credentials(self):
        self.assertEqual(self.client.get("/health/live").json(), {"status":"ok"})
        r = self.client.get("/api/me", headers=self.header)
        self.assertEqual(r.json(), {"user":"local","project":"alpha","allow_live":False})
        self.assertNotIn("a"*40,r.text)
        self.assertNotIn("ephemeral",repr(config.settings()))

    def test_read_only_requests_skip_workflow_and_return_canonical_instruction(self):
        turn = {"intent": "paper", "original": "中文摘要", "prompt": "写一篇论文"}
        with patch.object(access_api, "open_project", side_effect=AssertionError("unexpected graph")), \
             patch.object(access_api, "open_stores") as factory:
            stores = factory.return_value
            stores.sessions.read.return_value = (5, [turn])
            stores.tasks.return_value = []
            stores.library.catalog.return_value = []
            stores.memory.list.return_value = []
            for path in ("tasks", "knowledge", "memory"):
                self.assertEqual(self.client.get("/api/"+path, headers=self.header).status_code, 200)
            data = self.client.get("/api/sessions/one", headers=self.header).json()
            self.assertEqual(data["version"], 5)
            self.assertEqual(data["instruction"], "写一篇论文\n用户原始要求（冲突时以此为准）\n中文摘要")

    def test_submission_revalidates_preview_after_reading_project_versions(self):
        request = models.Task(thread="one", version=5, confirm_cost=True)
        with patch.object(tasks, "open_project") as factory, patch.object(tasks, "require_provider"), \
             patch.object(jobs, "state_for", side_effect=jobs.NotFound), patch.object(jobs, "new_job") as create:
            p = factory.return_value
            p.owner = {"user": "local", "project": "demo"}
            a = p.assistant.return_value
            a.latest.return_value = {"intent": "paper", "memory_version": "original"}
            p.inputs.return_value = {"memory_version": "updated"}
            with self.assertRaisesRegex(ValueError, "记忆"):
                tasks.submit("local", "demo", request)
            a.latest.assert_called_once_with(5)
            create.assert_not_called()

    def test_identity_not_taken_from_caller(self):
        for route in ("/api/tasks", "/api/memory", "/api/sessions/a", "/api/dashboard", "/api/knowledge"):
            self.assertEqual(self.client.get(route).status_code,401,route)
        r=self.client.get("/api/me",headers={**self.header,"X-User":"verification","X-Project":"%E8%AF%BE%E9%A2%98"})
        self.assertEqual(r.json()["user"],"local")
        self.assertEqual(r.json()["project"],"课题")
        self.assertEqual(self.client.get("/api/me",headers={**self.header,"X-Project":"../outside"}).status_code,422)

    def test_validation_errors_do_not_echo_private_material(self):
        r=self.client.post("/api/tasks",headers=self.header,
                           json={"goal":"private research","task_id":"../relative","state":{"raw":"private research"}})
        self.assertEqual(r.status_code,422)
        self.assertNotIn("private research",r.text)

    def test_model_and_test_principal_require_authorization(self):
        r=self.client.post("/api/chat",headers=self.header,json={"thread":"abc","text":"test","use_model":True})
        self.assertEqual(r.status_code,403)
        with patch.dict(os.environ, PAPER_ALLOW_LIVE="1"):
            config.settings.cache_clear()
            h={"Authorization":"Bearer "+"b"*40}
            self.assertEqual(self.client.post("/api/tasks",headers=h, json={
                "provider":"live","confirm_cost":True,"goal":"test"}).status_code,403)

    def test_no_unknown_tools_or_file_paths(self):
        for data in ({"tools":["arbitrary"]},{"figures":[{"asset":"../../a.png"}]},
                     {"max_rounds":100},{"approvals":["manual"]},{"task_id":"unsafe/path"}):
            self.assertEqual(self.client.post("/api/tasks",headers=self.header,json=data).status_code,422)

    def test_reject_bad_pdf_or_overlarge_json(self):
        bad=self.client.post("/api/knowledge/upload",headers=self.header,files={"file":("bad.pdf",b"wrong")},
                             data={"doc_id":"bad"})
        self.assertEqual(bad.status_code,422)
        big=self.client.post("/api/chat",headers={**self.header,"Content-Length":"5000000"},json={})
        self.assertEqual(big.status_code,413)

    def test_sse_cursor_skips_seen_events_and_emits_terminal_state(self):
        chunk=[{"id":7,"kind":"tool","payload":'{"operation":"lookup"}'},
               {"id":10,"kind":"status","payload":'{"status":"completed"}'}]
        with patch.object(task_api,"event_batch",return_value=(chunk,True)) as batch:
            response=self.client.get("/api/tasks/sample/stream",headers={**self.header,"Last-Event-ID":"6"})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["x-accel-buffering"],"no")
            self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
            self.assertLess(response.text.index("id: 7"),response.text.index("id: 10"))
            self.assertEqual(batch.call_args.args[-1],6)
        self.assertEqual(self.client.get("/api/tasks/sample/stream",headers={**self.header,"Last-Event-ID":"-1"}).status_code,422)

    def test_error_responses_and_conflicts(self):
        with patch.object(tasks, "submit", side_effect=jobs.Conflict("duplicate")):
            r=self.client.post("/api/tasks",headers=self.header,json={"provider":"demo"})
            self.assertEqual(r.status_code,409)
        with patch.object(jobs,"state_for",side_effect=jobs.NotFound("other")):
            self.assertEqual(self.client.get("/api/tasks/absent",headers=self.header).status_code,404)

    def test_preview_must_register_mysql_scope_even_on_empty_project(self):
        with patch.object(access_api,"open_project") as factory:
            factory.return_value.assistant.return_value.preview.return_value={"intent":"clarify"}
            r=self.client.post("/api/chat",headers=self.header,json={"text":"help","thread":"test"})
            self.assertEqual(r.json()["intent"],"clarify")
            self.assertTrue(factory.call_args.kwargs["register"])

    def test_synthetic_jobs_never_enable_online_search(self):
        for values in ({"online_search":True},{"thread":"foo","version":2}):
            with self.assertRaises(ValueError):
                tasks.submit("unit","test",models.Task(provider="demo",**values))

    def test_conflicting_api_tokens_rejected(self):
        with patch.dict(os.environ, PAPER_EXTRA_USERS=json.dumps({"other":"a"*40})):
            with self.assertRaises(ValueError):
                config.tokens()

    def _ticket(self):
        self.sessions = {}
        self.store = MagicMock()
        self.store.set.side_effect = lambda key, value, ex: self.sessions.update({key: value})
        self.store.getdel.side_effect = lambda key: self.sessions.pop(key, None)
        self.store.get.side_effect = self.sessions.get
        self.store.delete.side_effect = lambda key: self.sessions.pop(key, None)
        self.enterContext(patch.object(access_api, "redis_sessions", return_value=self.store))
        self.browser = {"X-PaperPilot-Client": "workbench", "Origin": "http://testserver"}
        return self.client.post("/api/access", headers=self.header).json()

    def test_one_time_ticket(self):
        grant = self._ticket()
        first = self.client.post("/api/connect", json=grant)
        self.assertTrue(first.json()["token"].startswith("session-"))
        self.assertNotIn("set-cookie", first.headers)
        self.assertNotIn(self.header["Authorization"], first.text)
        self.assertEqual(self.client.post("/api/connect", json=grant).status_code, 401)

    def test_workbench_reuses_session_until_logout(self):
        ticket = self._ticket()
        response = self.client.post("/api/connect", json=ticket, headers=self.browser)
        self.assertEqual(response.json(), {"connected": True})
        cookie = response.headers["set-cookie"].lower()
        for flag in ("httponly", "samesite=strict", "path=/api", "max-age=14400"):
            self.assertIn(flag, cookie)
        self.assertEqual(self.store.set.call_args.kwargs["ex"], 4 * 3600)
        self.assertEqual(self.client.post("/api/connect", json=ticket, headers=self.browser).status_code, 401)
        for project in ("default", "study"):
            me = self.client.get("/api/me", headers={**self.browser, "X-Project": project})
            self.assertEqual(me.json(), {"user": "local", "project": project, "allow_live": False})
        self.assertEqual(self.client.post("/api/access", headers=self.browser).status_code, 403)
        logout = self.client.delete("/api/access", headers=self.browser)
        self.assertEqual(logout.status_code, 200)
        self.assertIn("max-age=0", logout.headers["set-cookie"].lower())
        self.assertFalse(self.sessions)
        self.assertEqual(self.client.get("/api/me", headers=self.browser).status_code, 401)

    def test_workbench_cookie_requires_explicit_same_origin_request(self):
        ticket = self._ticket()
        foreign = {**self.browser, "Origin": "http://other.test"}
        self.assertEqual(self.client.post("/api/connect", json=ticket, headers=foreign).status_code, 403)
        self.assertEqual(self.client.post("/api/connect", json=ticket, headers=self.browser).status_code, 200)
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        self.assertEqual(self.client.get("/api/me", headers=foreign).status_code, 403)
        cross = {**self.browser, "Sec-Fetch-Site": "cross-site"}
        self.assertEqual(self.client.delete("/api/access", headers=cross).status_code, 403)
        self.assertEqual(self.client.get("/api/me", headers=self.browser).status_code, 200)

    def test_workbench_expiry_and_explicit_credentials(self):
        ticket = self._ticket()
        self.client.post("/api/connect", json=ticket, headers=self.browser)
        invalid = {**self.browser, "Authorization": "Bearer invalid"}
        self.assertEqual(self.client.get("/api/me", headers=invalid).status_code, 401)
        other = {**self.browser, "Authorization": "Bearer " + "b" * 40}
        self.assertEqual(self.client.get("/api/me", headers=other).json()["user"], "verification")
        self.sessions.clear()
        self.assertEqual(self.client.get("/api/me", headers=self.browser).status_code, 401)


class StorageTests(unittest.TestCase):
    def test_relay_isolates_broker_and_reschedule_errors(self):
        with patch.dict(os.environ, PAPER_DB_PASSWORD="test", PAPER_REDIS_PASSWORD="test"):
            config.settings.cache_clear()
            self.addCleanup(config.settings.cache_clear)
            from server.workers import task_worker

        batch = [dict(job_id=str(i), generation=2, reservation=30) for i in range(32)]
        with patch.object(jobs, "recover_stale"), patch.object(jobs, "take_due", return_value=batch), \
             patch.object(task_worker.run_task, "apply_async", side_effect=[OSError()] + [None] * 31) as send, \
             patch.object(jobs, "retry_publication", side_effect=OSError()) as retry, \
             self.assertLogs(task_worker.log, level="WARNING"):
            task_worker.relay()
        retry.assert_called_once_with(batch[0])
        self.assertEqual(send.call_count, 32)
        self.assertEqual(send.call_args.kwargs["args"], ("31", 2))

    def test_poll_uses_only_epoch_and_lease_and_stops_superseded_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            cp = jobs.JobCheckpoint(Path(tmp), "u", "p", "t", SimpleNamespace(scope="s", lease="mine"))
            with patch.object(jobs, "one", return_value={"run_epoch": 9, "lease_owner": "mine"}) as fetch:
                self.assertEqual(cp.read_epoch(), 9)
                self.assertNotIn("state_json", fetch.call_args.args[0])
                self.assertNotIn("*", fetch.call_args.args[0])
                fetch.return_value = {"run_epoch": 9, "lease_owner": "next"}
                with self.assertRaises(jobs.Superseded):
                    cp.read_epoch()

    def test_only_new_successful_work_clears_worker_crash_streak(self):
        with tempfile.TemporaryDirectory() as tmp:
            cp = jobs.JobCheckpoint(Path(tmp), "u", "p", "t", SimpleNamespace(
                scope="s", lease="mine", action=None))
            state = dict(status="running", waiting=None, plan_version=1, events=[])
            row = dict(job_id="job", lease_owner="mine", state_json=json.dumps(state), status="running")
            with patch.object(jobs, "transaction") as tx, patch.object(jobs, "locked", return_value=row):
                db = tx.return_value.__enter__.return_value
                for event, status, progress in (("node_reused", "completed", False),
                                               ("node_completed", "degraded", False),
                                               ("node_completed", "completed", True)):
                    with cp.transaction() as data:
                        data["events"].append(dict(event=event, node="outline", status=status))
                    self.assertEqual(db.execute.call_args.args[1][3], progress)

    def test_dense_loads_only_current_candidates_and_never_builds_lexical_index(self):
        lib = MySQLLibrary("unit", "dense")
        row = dict(self.sample()[0], metadata_json='{"title":"Citrus"}')
        with patch("server.repositories.library_repository.one", return_value={"n": 1}), \
             patch("server.repositories.library_repository._samples", return_value=()), \
             patch("server.repositories.library_repository.many", return_value=[row]) as fetch, \
             patch("server.repositories.library_repository.call", return_value=[("gone", .98), ("old", .9)]), \
             patch.object(lib, "_load", side_effect=AssertionError("full corpus load")):
            result = lib.retrieve("citrus", mode="dense")
        self.assertEqual([r["doc_id"] for r in result["hits"]], ["a"])
        self.assertIn("evidence_id IN", fetch.call_args.args[0])
        self.assertEqual(fetch.call_args.args[1], (lib.scope, "gone", "old"))

    def test_lexical_snapshot_shared_only_for_same_scope_and_document_version(self):
        first = MySQLLibrary("scope-test", "one")
        peer = MySQLLibrary("scope-test", "one")
        other = MySQLLibrary("scope-test", "other")
        with patch("server.repositories.library_repository.transaction") as tx:
            db = tx.return_value.__enter__.return_value
            def metadata(v):
                return [{"doc_id": "a", "metadata_json": json.dumps({"version": v, "title": "Study"})}]
            db.fetchall.side_effect = [metadata("1"), [], metadata("1"), metadata("1"), [], metadata("2"), []]
            old = first._load()
            self.assertIs(peer._load(), old)
            self.assertIsNot(other._load(), old)
            self.assertIsNot(first._load(), old)
        self.assertEqual(db.fetchall.call_count, 7)

    def sample(self):
        return [{"doc_id":"a","version":"a1","evidence_id":"old","text":"Citrus root",
                 "title":"Citrus","page":1,"section":"Results","ordinal":0},
                {"doc_id":"b","version":"b1","evidence_id":"two","text":"Rainfall",
                 "title":"Weather","page":1,"section":"Results","ordinal":0}]

    def test_hybrid_rejects_vectors_not_in_sql_snapshot(self):
        docs=self.sample()
        dense=[("unregistered",.99),("old",.7)]
        for mode in ("dense","hybrid"):
            hits=fuse([],dense,docs,mode)
            self.assertEqual([x["doc_id"] for x in hits],["a"])

    def test_no_cross_document_duplication(self):
        lib=MySQLLibrary("unit","scope")
        rows=self.sample()
        with patch.object(lib,"_load",return_value=({}, {}, object())), \
             patch.object(lib,"_rank",return_value=([rows[0],rows[0],rows[1]], "hybrid")):
            self.assertEqual([h["doc_id"] for h in lib.retrieve("x",2)["hits"]],["a","b"])

    def test_dense_fallback_is_visible_and_does_not_swallow_cancel(self):
        lib=MySQLLibrary("unit","scope")
        index=HybridIndex(self.sample())
        with patch("server.repositories.library_repository.call",side_effect=ConnectionError()):
            rows,mode=lib._rank(index,"Citrus","hybrid")
            self.assertEqual(mode,"lexical")
            self.assertEqual(rows[0]["doc_id"],"a")
            with self.assertRaises(VectorUnavailable):
                lib._rank(index,"Citrus","dense")
        with patch("server.repositories.library_repository.call",side_effect=GatewayError("cancelled")):
            with self.assertRaises(GatewayError):
                lib._rank(index,"Citrus","hybrid")

    def test_language_offsets_need_multiple_distinct_documents(self):
        a,b=self.sample()
        self.assertFalse(language_samples([dict(a,text="中文")]*9+[b]*9))
        corpus=[dict(a,text="中文",doc_id="c"+str(i),evidence_id="c"+str(i)) for i in range(4)]
        corpus.extend(dict(b,doc_id="e"+str(i),evidence_id="e"+str(i)) for i in range(4))
        self.assertEqual(len(language_samples(corpus)),8)

    def test_broker_url_encodes_password_and_no_embedded_secret_in_repr(self):
        with patch.dict(os.environ,PAPER_DB_PASSWORD="private-db",PAPER_REDIS_PASSWORD="p:#/x"):
            config.settings.cache_clear()
            cfg=config.settings()
            self.assertIn("p%3A%23%2Fx",cfg.broker)
            self.assertNotIn("private-db",repr(cfg))
            config.settings.cache_clear()

    def test_integer_and_name_journal_lookup(self):
        row=Row(("count","duration"),(Decimal(3),Decimal("3.45")))
        self.assertEqual(row[0],3)
        self.assertEqual(row["duration"],3.45)
        self.assertEqual(dict(row),{"count":3,"duration":3.45})

    def test_journal_binds_values_and_keeps_aliases(self):
        cursor=MagicMock()
        cursor.description=None
        with patch("server.repositories.runtime_repository._process",return_value=12):
            j=Journal(cursor)
            j.execute("SELECT COUNT(*) AS attempts FROM events WHERE trace=?",("writes?",))
        self.assertEqual(cursor.execute.call_args.args,
                         ("SELECT COUNT(*) AS attempts FROM rt_events WHERE trace=%s",("writes?",)))

    def test_api_state_guards(self):
        for decision, status in (("pause","completed"),("cancel","expired"),("approve","running"),
                                 ("edit","queued"),("reject","draft")):
            with self.assertRaises(jobs.Conflict):
                jobs._permit(decision,status)
        jobs._permit("pause","queued")
        jobs._permit("approve","waiting")

    def test_artifact_scope_and_digest(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder).resolve()
            p=SimpleNamespace(root=base,owner=dict(user="owner",project="p"),
              stores=SimpleNamespace(checkpoint=lambda *args:SimpleNamespace(directory=base)))
            state={"task_id":"alpha","nodes":{},"results":{}}
            path=base/"wrong.pdf"
            path.write_bytes(b"%PDF-1.0\n")
            row=dict(status="completed",task_id="alpha",state_json=json.dumps(state))
            with patch("server.services.task_service.delivery",return_value={"files":{"pdf":str(path)}}):
                with self.assertRaises(jobs.NotFound):
                    tasks.download(p,row,"pdf")
            (base/"artifacts").mkdir()
            path=path.rename(base/"artifacts"/"out.pdf")
            with patch("server.services.task_service.delivery",return_value={"files":{"pdf":str(path)}}):
                with self.assertRaises(jobs.Conflict):
                    tasks.download(p,row,"pdf")


class QuotationTests(unittest.TestCase):
    def test_quoted_evidence_without_extra_claim(self):
        reference="Sparse routing activates selected experts."
        for text in ['"Sparse routing activates selected experts '+r'\cite{RouterStudy}."',
                     r'“Sparse routing activates selected experts” \cite{RouterStudy}.']:
            self.assertTrue(_supports(next(claims({"related":text}))["claim"],reference))
        for text in ['"Sparse routing improves efficiency."','Never "Sparse routing activates selected experts."']:
            self.assertFalse(_supports(text,reference))

    def test_percent_escape_and_existing_escape_in_compiled_source(self):
        data={"outline":{"title":"Example"},"plot":{"figures":[]},"search":{},
              "write":{"abstract":{"text":r"Score 91% vs 82\%. Remaining words."}}}
        body=compose(data,{"template":"cvpr2025","language":"en","goal":"test"},draft=True)
        self.assertIn(r"Score 91\% vs 82\%. Remaining words.",body)
