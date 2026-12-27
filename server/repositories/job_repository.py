"""Durable jobs, checkpoints and ordered public events, all in the same schema."""
import json
from contextlib import contextmanager
from time import time
from uuid import uuid4

from pymysql.err import IntegrityError

from research_core.common.hash_utils import scope_digest as digest
from research_core.runtime.runtime_store import bind_database
from research_core.workflow.checkpoint import Checkpoint
from research_core.workflow.executor import Superseded
from research_core.workflow.state import initial_state
from server.repositories.library_repository import MySQLLibrary
from server.repositories.memory_repository import MySQLMemory
from server.repositories.mysql_repository import dumps, many, one, transaction
from server.repositories.redis_repository import RedisSessions, SearchCache
from server.repositories.runtime_repository import journal


class Conflict(ValueError):
    pass


class NotFound(LookupError):
    pass


ACTIVE = {"queued", "running"}
RESUMABLE = {"draft", "paused", "failed"}
LEASE = 45


def emit(db, job_id, kind, **data):
    db.execute("INSERT INTO paper_events(job_id,kind,payload,created_at) VALUES(%s,%s,%s,%s)",
               (job_id, kind, dumps(data), time()))


def state_for(scope, task):
    row = one("SELECT * FROM paper_tasks WHERE scope=%s AND task_id=%s", (scope, task))
    if not row:
        raise NotFound(task)
    return row


def current(row):
    state = json.loads(row["state_json"])
    return {"task_id": row["task_id"], "provider": row["provider"], "status": row["status"],
            "generation": row["generation"], "epoch": state["epoch"],
            "waiting": row["waiting"], "plan_version": row["plan_version"],
            "reason": state.get("reason", ""), "budget": state["budget"], "gaps": state["gaps"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "nodes": {k: {field: v[field] for field in ("status", "agent", "attempts", "skills") if field in v}
                      for k, v in state["nodes"].items()}}


def new_job(project, task, inputs, provider, request_hash):
    stores = project.stores
    cp = stores.checkpoint(project.root, *project.owner.values(), task)
    initial = initial_state(cp, inputs, project.settings)
    job_id, created = uuid4().hex, time()
    try:
        with transaction() as db:
            db.execute("""INSERT INTO paper_tasks
              (job_id,scope,task_id,request_hash,provider,status,plan_version,state_json,
               created_at,updated_at,next_send)
              VALUES(%s,%s,%s,%s,%s,'queued',1,%s,%s,%s,%s)""",
                       (job_id, stores.scope, task, request_hash, provider,
                        dumps(initial), created, created, created))
            emit(db, job_id, "status", status="queued", generation=1)
    except IntegrityError as exc:
        if exc.args[0] != 1062:
            raise
        row = state_for(stores.scope, task)
        if row["request_hash"] != request_hash:
            raise Conflict("同一任务标识已用于不同请求。") from None
        return current(row), False
    return current(state_for(stores.scope, task)), True


def _enqueue(db, row, *, recovered=False):
    db.execute("""UPDATE paper_tasks SET status='queued', generation=generation+1,waiting=NULL,
                  crashes=IF(%s,crashes,0),
                  lease_owner=NULL,lease_until=NULL,next_send=%s,updated_at=%s WHERE job_id=%s""",
               (recovered, time(), time(), row["job_id"]))
    emit(db, row["job_id"], "status", status="queued", generation=row["generation"]+1)


def resume(scope, task, version, expected_epoch=None):
    with transaction() as db:
        row = locked(db, scope, task)
        if expected_epoch is not None and json.loads(row["state_json"])["epoch"] != expected_epoch:
            raise Conflict("任务状态已变化。")
        if row["status"] not in RESUMABLE or row["plan_version"] != version:
            raise Conflict("请刷新任务状态和计划版本。待审批任务须先通过审批。")
        _enqueue(db, row)


def locked(db, scope, task):
    db.execute("SELECT * FROM paper_tasks WHERE scope=%s AND task_id=%s FOR UPDATE", (scope, task))
    row = db.fetchone()
    if not row:
        raise NotFound(task)
    return row


class Stores:
    def __init__(self, root, user, project, *, lease=None):
        bind_database(root, journal, search_cache=SearchCache)
        self.scope = digest(user, project)
        self.lease = lease
        self.action = None
        self.expected_epoch = None
        self.memory = MySQLMemory(root, user, project)
        self.library = MySQLLibrary(user, project)
        self.sessions = RedisSessions(user, project)

    def register(self, user, project):
        with transaction() as db:
            db.execute("INSERT IGNORE INTO paper_scopes(scope,user_id,project_id) VALUES(%s,%s,%s)",
                       (self.scope, user, project))

    def checkpoint(self, root, user, project, task_id):
        if digest(user, project) != self.scope:
            raise ValueError("项目身份不一致。")
        return JobCheckpoint(root, user, project, task_id, self)

    def tasks(self):
        return list(many("""SELECT task_id,provider,status,plan_version,waiting,created_at,updated_at
                            FROM paper_tasks WHERE scope=%s ORDER BY created_at DESC LIMIT 200""",
                         (self.scope,)))


class JobCheckpoint(Checkpoint):
    """File volume for artifacts/locks, MySQL row lock for state and fencing."""
    def __init__(self, root, user, project, task_id, stores):
        super().__init__(root, user, project, task_id)
        self.stores = stores

    def exists(self):
        return bool(one("SELECT 1 FROM paper_tasks WHERE scope=%s AND task_id=%s",
                        (self.stores.scope, self.task_id)))

    def read(self):
        return json.loads(state_for(self.stores.scope, self.task_id)["state_json"])

    def read_epoch(self):
        row = one("SELECT run_epoch,lease_owner FROM paper_tasks WHERE scope=%s AND task_id=%s",
                  (self.stores.scope, self.task_id))
        if not row or (self.stores.lease and self.stores.lease != row["lease_owner"]):
            raise Superseded()
        return row["run_epoch"]

    @contextmanager
    def transaction(self):
        with transaction() as db:
            row = locked(db, self.stores.scope, self.task_id)
            if self.stores.lease and self.stores.lease != row["lease_owner"]:
                raise Superseded()
            action = self.stores.action
            if action:
                _permit(action, row["status"])
            state = json.loads(row["state_json"])
            if action and self.stores.expected_epoch is not None and self.stores.expected_epoch != state["epoch"]:
                raise Conflict("任务状态已变化。")
            offset = len(state["events"])
            yield state
            # Replaying old checkpoints is not forward progress after a worker crash.
            progressed = False
            for event in state["events"][offset:]:
                if event["event"] == "node_completed" and event.get("status") in {
                    "completed", "cached", "manual", "skipped"
                }:
                    progressed = True
                if event["event"] == "workflow_status":
                    continue
                payload = {key: event[key] for key in ("event", "node", "agent", "action", "round", "at")
                           if key in event}
                if "status" in event:
                    payload["node_status"] = event["status"]
                emit(db, row["job_id"], "node", **payload)
                if (event["event"] in ("node_completed", "node_reused")
                        and event["node"].split(":")[0] in {"write", "revise"}):
                    section = event["node"].split(":")[-1]
                    text = state["results"]["write"][section]["text"]
                    emit(db, row["job_id"], "section", section=section, preview=text[:500])
            # SSE replays the durable paper_events journal, not this diagnostic tail.
            del state["events"][:-100]
            status = state["status"]
            running = status == "running"
            db.execute("""UPDATE paper_tasks SET state_json=%s,status=%s,plan_version=%s,crashes=IF(%s,0,crashes),
                    waiting=%s,updated_at=%s,lease_owner=%s,lease_until=%s,next_send=NULL WHERE job_id=%s""",
                       (dumps(state), status, state["plan_version"], progressed, state["waiting"], time(),
                        row["lease_owner"] if running else None, time()+LEASE if running else None, row["job_id"]))
            if action == "approve":
                _enqueue(db, row)
            elif row["status"] != status:
                if status in {"completed", "draft"}:
                    from research_core.services.project_service import delivery
                    emit(db, row["job_id"], "result", files=sorted(delivery(state)["files"]),
                         sections=list(state["results"].get("write", {})))
                emit(db, row["job_id"], "status", status=status, generation=row["generation"],
                     plan_version=state["plan_version"], waiting=state["waiting"])


def _permit(action, status):
    if action in {"approve", "reject"} and status != "waiting":
        raise Conflict("任务当前不在审批点。")
    if action == "pause" and status not in ACTIVE:
        raise Conflict("仅运行中或排队中的任务可以暂停。")
    if action == "edit" and status in ACTIVE | {"cancelled", "expired"}:
        raise Conflict("请先暂停活动任务再修改。")
    if action == "cancel" and status in {"completed", "expired", "cancelled"}:
        raise Conflict("任务已结束。")


def take_due():
    """Reserve durable outbox records. A missed publication is retried after its lease."""
    with transaction() as db:
        db.execute("""SELECT job_id,generation FROM paper_tasks
          WHERE status='queued' AND next_send<=%s ORDER BY next_send LIMIT 32 FOR UPDATE SKIP LOCKED""",
                   (time(),))
        jobs = list(db.fetchall())
        for row in jobs:
            row["reservation"] = time() + 20
            db.execute("UPDATE paper_tasks SET next_send=%s WHERE job_id=%s", (row["reservation"], row["job_id"]))
        return jobs


def retry_publication(item):
    """Shorten only our own reservation. A delayed failure cannot undo a newer claim."""
    with transaction() as db:
        db.execute("""UPDATE paper_tasks SET next_send=LEAST(next_send,%s)
                      WHERE job_id=%s AND generation=%s AND status='queued' AND next_send=%s""",
                   (time() + 2, item["job_id"], item["generation"], item["reservation"]))


def claim(job_id, generation, owner):
    with transaction() as db:
        db.execute("""UPDATE paper_tasks SET status='running',lease_owner=%s,lease_until=%s,
            updated_at=%s,next_send=NULL WHERE job_id=%s AND generation=%s AND status='queued'""",
                   (owner, time()+LEASE, time(), job_id, generation))
        if db.rowcount != 1:
            return None
        emit(db, job_id, "status", status="running", generation=generation)
        db.execute("""SELECT t.task_id,t.provider,t.scope,p.user_id,p.project_id FROM paper_tasks t
                      JOIN paper_scopes p ON t.scope=p.scope WHERE t.job_id=%s""", (job_id,))
        return db.fetchone()


def heartbeat(job_id, owner):
    with transaction() as db:
        db.execute("UPDATE paper_tasks SET lease_until=%s WHERE job_id=%s AND lease_owner=%s",
                   (time()+LEASE, job_id, owner))
        return db.rowcount == 1


def operation_event(job_id, owner, node, kind, operation, attempt, status):
    with transaction() as db:
        db.execute("SELECT lease_owner FROM paper_tasks WHERE job_id=%s FOR UPDATE", (job_id,))
        row = db.fetchone()
        if row and owner == row["lease_owner"]:
            event = "tool" if kind == "tool" else "call"
            emit(db, job_id, event, node=node, kind_name=kind, operation=operation,
                 attempt=attempt, call_status=status)


def _stop(db, row, reason):
    state = json.loads(row["state_json"])
    state.update(status="paused", reason=reason, epoch=state["epoch"]+1, waiting=None)
    db.execute("""UPDATE paper_tasks SET status='paused',waiting=NULL,state_json=%s,updated_at=%s,
                  lease_owner=NULL,lease_until=NULL,next_send=NULL WHERE job_id=%s""",
               (dumps(state), time(), row["job_id"]))
    emit(db, row["job_id"], "status", status="paused", reason=reason, generation=row["generation"])


def release_failed(job_id, owner, reason):
    with transaction() as db:
        db.execute("SELECT * FROM paper_tasks WHERE job_id=%s AND lease_owner=%s FOR UPDATE", (job_id, owner))
        row = db.fetchone()
        if row:
            _stop(db, row, reason)


def recover_stale():
    with transaction() as db:
        db.execute("""SELECT * FROM paper_tasks WHERE status='running' AND lease_until < %s
                      LIMIT 8 FOR UPDATE SKIP LOCKED""", (time(),))
        for row in db.fetchall():
            if row["crashes"] >= 2:
                _stop(db, row, "工作进程连续中断，请检查回执后手动恢复。")
                continue
            state = json.loads(row["state_json"])
            state.update(status="paused", epoch=state["epoch"]+1, reason="工作进程失联，正在重新调度。")
            db.execute("UPDATE paper_tasks SET crashes=crashes+1,state_json=%s WHERE job_id=%s",
                       (dumps(state), row["job_id"]))
            emit(db, row["job_id"], "recovery", generation=row["generation"])
            _enqueue(db, row, recovered=True)


def event_batch(scope, task_id, after):
    with transaction() as cur:
        cur.execute("SELECT status,job_id FROM paper_tasks WHERE scope=%s AND task_id=%s", (scope, task_id))
        task = cur.fetchone()
        if not task:
            raise NotFound(task_id)
        cur.execute("""SELECT id,kind,payload FROM paper_events WHERE job_id=%s AND id>%s
                    ORDER BY id LIMIT 100""", (task["job_id"], after))
        return list(cur.fetchall()), task["status"] not in ACTIVE
