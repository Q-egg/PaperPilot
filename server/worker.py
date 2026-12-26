"""Celery carries opaque job references. Authoritative inputs stay in MySQL."""
import asyncio
from contextlib import contextmanager
from functools import partial
import logging
from threading import Event, Thread
from uuid import uuid4

from celery import Celery
from orchestra.execution import Superseded
from orchestra.reliability import GatewayError, observe_calls

from .config import settings
from . import jobs
from .projects import open_project

log = logging.getLogger(__name__)
celery = Celery("paper", broker=settings().broker)
celery.conf.update(
    task_default_queue="paper", task_ignore_result=True, accept_content=["json"],
    task_serializer="json", task_acks_late=True, task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1, broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 7200, "socket_timeout": 4,
                              "socket_connect_timeout": 3, "max_retries": 1},
)


@contextmanager
def _lease(job_id, owner):
    done = Event()
    def pulse():
        while not done.wait(jobs.LEASE / 3):
            try:
                if not jobs.heartbeat(job_id, owner):
                    break
            except Exception as exc:
                log.warning("Heartbeat delayed (%s)", type(exc).__name__)
    thread = Thread(target=pulse, daemon=True)
    thread.start()
    try:
        with observe_calls(partial(jobs.operation_event, job_id, owner)):
            yield
    finally:
        done.set()
        thread.join(timeout=2)


@celery.task(name="paper.run")
def run_task(job_id, generation):
    owner = uuid4().hex
    row = jobs.claim(job_id, generation, owner)
    if not row:
        return
    try:
        with _lease(job_id, owner):
            if row["provider"] == "live" and not settings().live:
                raise GatewayError("forbidden")
            project = open_project(row["user_id"], row["project_id"], provider=row["provider"], lease=owner)
            asyncio.run(project.run(row["task_id"]))
    except Superseded:
        return
    except GatewayError as exc:
        jobs.release_failed(job_id, owner, str(exc))
    except Exception as exc:
        log.warning("Worker stopped (%s) job=%s", type(exc).__name__, job_id)
        jobs.release_failed(job_id, owner, "执行中断，请检查运行记录和外部依赖后续跑。")


def relay():
    jobs.recover_stale()
    for item in jobs.take_due():
        run_task.apply_async(args=(item["job_id"], item["generation"]), retry=False)
