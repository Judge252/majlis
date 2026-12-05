"""Queue seam: the API enqueues jobs, tests record them (ticket 02).

Celery's ``delay`` is synchronous (it publishes over the broker), so it runs
in a thread: a web request must never block the event loop on Redis.
"""

import asyncio
from typing import Protocol


class TranscriptionQueue(Protocol):
    async def enqueue(self, lesson_id: str, job_id: str) -> None: ...


class CeleryTranscriptionQueue:
    async def enqueue(self, lesson_id: str, job_id: str) -> None:
        from app.worker.tasks.transcription import run_transcription

        await asyncio.to_thread(run_transcription.delay, lesson_id, job_id)
