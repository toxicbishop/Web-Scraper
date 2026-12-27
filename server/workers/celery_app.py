"""Shared Celery configuration for workers and the scheduler."""
import os

from celery import Celery
from dotenv import load_dotenv

load_dotenv()

from workers import limits

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CELERY_ALWAYS_EAGER = os.getenv("CELERY_ALWAYS_EAGER", "false").lower() in ("true", "1", "yes")

app = Celery(
    "scraper",
    broker=REDIS_URL,
    backend="cache+memory://" if CELERY_ALWAYS_EAGER else REDIS_URL,
)

app.conf.update(
    task_always_eager=CELERY_ALWAYS_EAGER,
    task_eager_propagates=False,
    # SQL owns job state. Subscribing to a Redis result before publishing
    # would block the API on a second retry loop during a broker outage.
    task_ignore_result=True,
    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 3, "max_retries": 1},
    task_publish_retry_policy={"max_retries": 1, "interval_start": 0.2},
    redbeat_redis_options={"socket_connect_timeout": 2, "socket_timeout": 3},
    beat_max_loop_interval=5,
    redbeat_lock_timeout=30,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=limits.CONCURRENCY,
    worker_max_tasks_per_child=limits.TASKS_PER_CHILD,
    worker_max_memory_per_child=limits.MEMORY_KIB,
    task_soft_time_limit=limits.SOFT_SECONDS,
    task_time_limit=limits.HARD_SECONDS,
    worker_send_task_events=True,
    beat_schedule={"recover-and-reconcile": {
        "task": "workers.tasks.maintain_reliability", "schedule": 30.0,
    }},
    # RedBeat: Redis-backed dynamic schedule store. Entries can be added/removed
    # at runtime (via scheduler/manager.py) without restarting the beat process —
    # that's what makes this "dynamic" rather than a static celeryconfig schedule.
    redbeat_redis_url=REDIS_URL,
    beat_scheduler="redbeat.RedBeatScheduler",
    redbeat_key_prefix="scraper:redbeat:",
)
