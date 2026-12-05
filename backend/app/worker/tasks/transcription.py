"""Celery entrypoint for one transcription job.

Each task builds and disposes its own async engine and S3 client inside its
own event loop. Reusing the web process's global engine across ``asyncio.run``
calls would bind pooled connections to a dead loop.
"""

import asyncio
import logging

import aioboto3
from celery.signals import worker_ready
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import get_settings
from app.core.database import build_engine
from app.core.llm.providers import build_provider_clients
from app.core.storage_client import Aioboto3StorageClient, build_s3_client_kwargs
from app.services.transcription import process_transcription, sweep_stale_work_dirs
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


@worker_ready.connect
def _sweep_temp_dirs_at_startup(**_kwargs: object) -> None:
    """Remove every leftover temp dir before this process takes a task.

    A SIGKILLed worker cannot run its ``finally`` cleanup, so its downloaded
    source and chunks would otherwise remain. At startup no job of *this*
    process is running, and the deployment runs one worker process per
    filesystem (compose service, Heroku dyno), so any directory already
    present belongs to a dead job. This assumes that one-process-per-
    filesystem topology; do not point two bare-metal workers at one root.
    """
    sweep_stale_work_dirs(max_age_sec=0)


@celery_app.task(name="transcription.run", bind=True, max_retries=0)
def run_transcription(self, lesson_id: str, job_id: str) -> None:
    asyncio.run(_run(lesson_id, job_id))


async def _run(lesson_id: str, job_id: str) -> None:
    settings = get_settings()
    sweep_stale_work_dirs()
    engine = build_engine()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    session = aioboto3.Session()
    try:
        async with factory() as db:
            async with session.client("s3", **build_s3_client_kwargs()) as s3:  # type: ignore[misc]
                storage = Aioboto3StorageClient(s3, settings.S3_BUCKET)
                await process_transcription(
                    db,
                    lesson_id=lesson_id,
                    job_id=job_id,
                    storage=storage,
                    clients=build_provider_clients(),
                )
    finally:
        await engine.dispose()
