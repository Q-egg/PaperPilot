"""Celery carries opaque job references. Authoritative inputs stay in MySQL."""
import asyncio
import logging
from contextlib import contextmanager
from functools import partial
from threading import Event, Thread
from uuid import uuid4

from research_core.runtime.reliability import GatewayError, observe_calls
from research_core.workflow.executor import Superseded
from server.config import settings
from server.repositories import job_repository as jobs
from server.services.project_factory import open_project
from server.workers.celery_app import celery

log = logging.getLogger(__name__)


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
        try:
            run_task.apply_async(args=(item["job_id"], item["generation"]), retry=False)
        except Exception as exc:
            log.warning("Publish failed (%s) job=%s", type(exc).__name__, item["job_id"])
            try:
                jobs.retry_publication(item)
            except Exception as retry_error:
                # The original reservation will still expire if the database is unavailable.
                log.warning("Publish reschedule deferred (%s)", type(retry_error).__name__)
