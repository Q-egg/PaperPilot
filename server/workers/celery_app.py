"""Broker and serialized job configuration shared by relay and workers."""

from celery import Celery

from server.config import settings

celery = Celery("paper", broker=settings().broker)
celery.conf.update(
    task_default_queue="paper",
    task_ignore_result=True,
    accept_content=["json"],
    task_serializer="json",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={
        "visibility_timeout": 7200,
        "socket_timeout": 4,
        "socket_connect_timeout": 3,
        "max_retries": 1,
    },
)
