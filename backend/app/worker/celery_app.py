"""Celery application (ticket 02, ADR-0016/0017).

ADR-0017 names the Heroku Key-Value Store as both broker and result backend,
so both use REDIS_URL (including its SSL policy). The durable result of a job
still lives in Postgres (lesson status + caption rows); Celery's result entry
is only the task envelope. ``acks_late`` + a prefetch of one keeps a killed
worker from silently losing a job; the job-id guard makes a redelivery harmless.
"""

import ssl

from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "majlis", broker=settings.REDIS_URL, backend=settings.REDIS_URL
)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    enable_utc=True,
    timezone="UTC",
)

if settings.REDIS_URL.startswith("rediss://"):
    # Heroku Key-Value Store uses a self-signed certificate; redis-py and
    # kombu must agree with the app's REDIS_SSL_CERT_REQS policy.
    verify = settings.REDIS_SSL_CERT_REQS != "none"
    ssl_settings = {
        "ssl_cert_reqs": ssl.CERT_REQUIRED if verify else ssl.CERT_NONE,
        "ssl_check_hostname": verify,
    }
    celery_app.conf.broker_use_ssl = ssl_settings
    celery_app.conf.backend_use_ssl = ssl_settings

# Explicit registration: autodiscover_tasks would look for
# ``app.worker.tasks.tasks`` and silently register nothing. Import at the very
# end so the task module can import this configured app without a cycle.
from app.worker.tasks import transcription as _transcription  # noqa: E402,F401
