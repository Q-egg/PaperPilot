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
