"""Ticket 02: recording -> transcript + caption segments at the worker seam.

The provider, the chunker's ffmpeg runner and the storage client are faked;
Postgres is real and every test opens its own session, so the job-id guard,
quota counter and cleanup are exercised against the same schema as production.
"""

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.llm.providers import ProviderOp, ProviderResult, ProviderSegment
from app.core.transcription_errors import AudioChunkTooLarge
from app.models.lesson import CaptionSegment, Lesson, TranscriptionStatus
from app.models.llm_key import LlmApiKey, LlmPurpose, LlmUsageLog
from app.models.user import Role, User
from app.repositories.llm_key_repository import llm_key_repository
from app.services.audio_chunks import (
    CHUNK_BITRATE,
    build_ffmpeg_args,
    segment_seconds,
    split_audio,
)
from app.services.storage import confirm_upload
from app.services.transcription import process_transcription, sweep_stale_work_dirs
from tests.fakes import FakeProviderClient
from tests.helpers import (
    create_llm_key,
    create_user_in_db,
    login,
    open_db_session,
    seed_captions_in_db,
)

AUDIO = b"ID3 fake audio"


async def _uploaded_lesson(
    client: AsyncClient,
    fake_storage,
    fake_queue,
    *,
    email: str = "tr@x.com",
    title: str = "L",
):
    """Create a lesson and confirm an upload; returns (headers, id, job_id)."""
    from app.models.user import Role

    await create_user_in_db(email, "password123", role=Role.teacher)
    tokens = await login(client, email, "password123")
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    course = (
        await client.post("/api/v1/courses", json={"title": "Book"}, headers=headers)
    ).json()
    lesson = (
        await client.post(
            f"/api/v1/courses/{course['id']}/lessons", json={"title": title}, headers=headers
        )
    ).json()
    upload = (
        await client.post(
            f"/api/v1/lessons/{lesson['id']}/upload-url",
            json={"content_type": "audio/mpeg"},
            headers=headers,
        )
    ).json()
    fake_storage.put_object(upload["object_key"], size=len(AUDIO), data=AUDIO)
    confirm = await client.post(
        f"/api/v1/lessons/{lesson['id']}/confirm",
        json={"object_key": upload["object_key"]},
        headers=headers,
    )
    assert confirm.status_code == 200, confirm.text
    assert len(fake_queue.jobs) == 1
    lesson_id, job_id = fake_queue.jobs[-1]
    return headers, lesson_id, job_id


def _chunk_runner(sizes: list[int]):
    async def run(args: list[str]) -> None:
        out = Path(args[-1]).parent
        for index, size in enumerate(sizes):
            (out / f"chunk-{index:05d}.mp3").write_bytes(b"x" * size)

    return run


def _provider(*, corrected: list[str], raw: list[str] | None = None) -> FakeProviderClient:
    """Transcribe returns one segment per chunk; correction returns valid JSON."""

    def handler(op: ProviderOp, _key: str) -> ProviderResult:
        if op.kind == "transcribe":
            index = int(Path(op.audio_path or "0").stem.split("-")[-1])
            text = (raw or ["نص خام"])[min(index, len(raw or ["نص خام"]) - 1)]
            return ProviderResult(
                text=text,
                segments=(ProviderSegment(0.0, 1.5, text),),
                duration=1.5,
            )
        payload = json.loads(op.text[op.text.rindex("{") :])
        count = len(payload["segments"])
        return ProviderResult(text=json.dumps({"segments": corrected * count}))

    return FakeProviderClient(handler=handler)


def _id(value: str) -> uuid.UUID:
    return uuid.UUID(value)


async def _lesson_row(lesson_id: str) -> Lesson:
    async with open_db_session() as db:
        return (
            await db.execute(select(Lesson).where(Lesson.id == _id(lesson_id)))
        ).scalars().one()


async def _captions(lesson_id: str) -> list[CaptionSegment]:
    async with open_db_session() as db:
        result = await db.execute(
            select(CaptionSegment)
            .where(CaptionSegment.lesson_id == _id(lesson_id))
            .order_by(CaptionSegment.position)
        )
        return list(result.scalars().all())


# --- confirm / retry API ----------------------------------------------------


async def test_confirm_enqueues_exactly_one_job(client, fake_storage, fake_queue):
    headers, lesson_id, first_job = await _uploaded_lesson(
        client, fake_storage, fake_queue
    )
    assert fake_queue.jobs[0] == (lesson_id, first_job)

    upload = (
        await client.post(
            f"/api/v1/lessons/{lesson_id}/upload-url",
            json={"content_type": "audio/mpeg"},
            headers=headers,
        )
    ).json()
    # Repeating confirm for the same object is a no-op, not a second job.
    again = await client.post(
        f"/api/v1/lessons/{lesson_id}/confirm",
        json={"object_key": upload["object_key"]},
        headers=headers,
    )
    assert again.status_code == 200, again.text
    assert len(fake_queue.jobs) == 1
    assert again.json()["transcription_status"] == "processing"

    # A different object replaces the old transcript and starts a new job.
    await seed_captions_in_db(lesson_id, [(0, 1000, "قديم")])
    second = (
        await client.post(
            f"/api/v1/lessons/{lesson_id}/upload-url",
            json={"content_type": "audio/mp4", "file_ext": ".m4a"},
            headers=headers,
        )
    ).json()
    fake_storage.put_object(second["object_key"], size=len(AUDIO), data=AUDIO)
    replaced = await client.post(
        f"/api/v1/lessons/{lesson_id}/confirm",
        json={"object_key": second["object_key"]},
        headers=headers,
    )
    assert replaced.status_code == 200, replaced.text
    assert len(fake_queue.jobs) == 2
    assert replaced.json()["transcription_status"] == "processing"
    assert replaced.json()["transcript_voice"] == ""
    assert replaced.json()["captions_version"] == 2
    assert await _captions(lesson_id) == []


async def test_retry_requires_a_failed_job_and_requeues(
    client, fake_storage, fake_queue
):
    headers, lesson_id, _ = await _uploaded_lesson(client, fake_storage, fake_queue)

    running = await client.post(
        f"/api/v1/lessons/{lesson_id}/transcription/retry", headers=headers
    )
    assert running.status_code == 409, running.text

    async with open_db_session() as db:
        await db.execute(
            update(Lesson)
            .where(Lesson.id == _id(lesson_id))
            .values(
                transcription_status=TranscriptionStatus.failed,
                transcription_error="transcription_failed",
            )
        )
        await db.commit()

    retried = await client.post(
        f"/api/v1/lessons/{lesson_id}/transcription/retry", headers=headers
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["transcription_status"] == "processing"
    assert len(fake_queue.jobs) == 2
    assert fake_queue.jobs[-1][0] == lesson_id

    async with open_db_session() as db:
        await db.execute(
            update(Lesson)
            .where(Lesson.id == _id(lesson_id))
            .values(transcription_status=TranscriptionStatus.ready)
        )
        await db.commit()
    done = await client.post(
        f"/api/v1/lessons/{lesson_id}/transcription/retry", headers=headers
    )
    assert done.status_code == 409, done.text

    async with open_db_session() as db:
        await db.execute(
            update(Lesson)
            .where(Lesson.id == _id(lesson_id))
            .values(transcription_status=TranscriptionStatus.pending, audio_key=None)
        )
        await db.commit()
    no_audio = await client.post(
        f"/api/v1/lessons/{lesson_id}/transcription/retry", headers=headers
    )
    assert no_audio.status_code == 409, no_audio.text


# --- worker: success, correction, failure ----------------------------------


async def test_worker_stores_raw_and_corrected_and_bumps_version(
    client, fake_storage, fake_queue, monkeypatch
):
    monkeypatch.setenv("TRANSCRIBE_CHUNK_BYTES", "20000")
    await create_llm_key(secret="gsk_aaaa-1111")
    headers, lesson_id, job_id = await _uploaded_lesson(
        client, fake_storage, fake_queue
    )
    provider = _provider(corrected=["مصحح"], raw=["نص خام"])

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=job_id,
            storage=fake_storage,
            clients={"groq": provider},
            chunk_runner=_chunk_runner([10, 10]),
        )

    lesson = await _lesson_row(lesson_id)
    assert lesson.transcription_status == TranscriptionStatus.ready
    assert lesson.transcription_error is None
    assert lesson.transcript_raw == "نص خام\nنص خام"
    assert lesson.transcript_voice == "مصحح مصحح"
    assert lesson.captions_version == 2  # confirm bumped to 1, success to 2

    rows = await _captions(lesson_id)
    # Second chunk offset follows the configured segment duration (2s here),
    # never the provider's per-chunk clock.
    assert [(row.start_ms, row.end_ms, row.text) for row in rows] == [
        (0, 1500, "مصحح"),
        (2000, 3500, "مصحح"),
    ]

    async with open_db_session() as db:
        usage = (await db.execute(select(LlmUsageLog))).scalars().all()
    assert {row.purpose for row in usage} == {
        LlmPurpose.transcription,
        LlmPurpose.correction,
    }
    models = {row.purpose: row.model for row in usage}
    assert models[LlmPurpose.transcription] == get_settings().TRANSCRIBE_MODEL
    assert models[LlmPurpose.correction] == "llama-3.3-70b-versatile"


async def test_worker_keeps_raw_text_when_correction_has_no_quota(
    client, fake_storage, fake_queue
):
    # One key with quota 1: transcription consumes it, correction cannot call.
    await create_llm_key(secret="gsk_aaaa-1111", quota=1)
    _, lesson_id, job_id = await _uploaded_lesson(client, fake_storage, fake_queue)

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=job_id,
            storage=fake_storage,
            clients={"groq": _provider(corrected=["مصحح"], raw=["نص خام"])},
            chunk_runner=_chunk_runner([10]),
        )

    lesson = await _lesson_row(lesson_id)
    assert lesson.transcription_status == TranscriptionStatus.ready
    assert lesson.transcript_voice == "نص خام"


async def test_worker_quota_exhausted_is_a_specific_failure(
    client, fake_storage, fake_queue
):
    await create_llm_key(secret="gsk_aaaa-1111", quota=1)
    _, lesson_id, job_id = await _uploaded_lesson(client, fake_storage, fake_queue)
    async with open_db_session() as db:
        key = (await db.execute(select(LlmApiKey))).scalars().one()
        assert await llm_key_repository.reserve_quota(db, key)
        await db.commit()

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=job_id,
            storage=fake_storage,
            clients={"groq": _provider(corrected=["مصحح"])},
            chunk_runner=_chunk_runner([10]),
        )

    lesson = await _lesson_row(lesson_id)
    assert lesson.transcription_status == TranscriptionStatus.failed
    assert lesson.transcription_error == "transcription_quota_exceeded"
    assert await _captions(lesson_id) == []


async def test_worker_cleans_up_and_reports_oversize_chunks(
    client, fake_storage, fake_queue, monkeypatch, tmp_path
):
    monkeypatch.setenv("TRANSCRIBE_CHUNK_BYTES", "1000")
    await create_llm_key(secret="gsk_aaaa-1111")
    _, lesson_id, job_id = await _uploaded_lesson(client, fake_storage, fake_queue)

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=job_id,
            storage=fake_storage,
            clients={"groq": _provider(corrected=["مصحح"])},
            work_root=tmp_path,
            chunk_runner=_chunk_runner([2_000]),
        )

    lesson = await _lesson_row(lesson_id)
    assert lesson.transcription_status == TranscriptionStatus.failed
    assert lesson.transcription_error == "audio_chunk_too_large"
    assert list(tmp_path.iterdir()) == []


async def test_worker_cleans_up_on_success(
    client, fake_storage, fake_queue, tmp_path
):
    await create_llm_key(secret="gsk_aaaa-1111")
    _, lesson_id, job_id = await _uploaded_lesson(client, fake_storage, fake_queue)

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=job_id,
            storage=fake_storage,
            clients={"groq": _provider(corrected=["مصحح"])},
            work_root=tmp_path,
            chunk_runner=_chunk_runner([10]),
        )

    assert (await _lesson_row(lesson_id)).transcription_status == TranscriptionStatus.ready
    assert list(tmp_path.iterdir()) == []


async def test_worker_ignores_a_superseded_job(client, fake_storage, fake_queue):
    await create_llm_key(secret="gsk_aaaa-1111")
    headers, lesson_id, old_job = await _uploaded_lesson(
        client, fake_storage, fake_queue
    )
    replacement = (
        await client.post(
            f"/api/v1/lessons/{lesson_id}/upload-url",
            json={"content_type": "audio/mp4", "file_ext": ".m4a"},
            headers=headers,
        )
    ).json()
    fake_storage.put_object(replacement["object_key"], size=len(AUDIO), data=AUDIO)
    await client.post(
        f"/api/v1/lessons/{lesson_id}/confirm",
        json={"object_key": replacement["object_key"]},
        headers=headers,
    )

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=old_job,
            storage=fake_storage,
            clients={"groq": _provider(corrected=["قديم"])},
            chunk_runner=_chunk_runner([10]),
        )

    lesson = await _lesson_row(lesson_id)
    assert lesson.transcription_status == TranscriptionStatus.processing
    assert lesson.transcript_raw == ""
    assert await _captions(lesson_id) == []


async def test_enqueue_failure_keeps_the_upload_and_marks_the_job_failed(
    client, fake_storage, fake_queue
):
    headers, lesson_id, _ = await _uploaded_lesson(client, fake_storage, fake_queue)
    from app.api import dependencies as deps

    app = client._transport.app  # type: ignore[union-attr]

    class BrokenQueue:
        async def enqueue(self, lesson_id: str, job_id: str) -> None:
            raise RuntimeError("broker is down")

    app.dependency_overrides[deps.get_transcription_queue] = lambda: BrokenQueue()
    try:
        upload = (
            await client.post(
                f"/api/v1/lessons/{lesson_id}/upload-url",
                json={"content_type": "audio/mp4", "file_ext": ".m4a"},
                headers=headers,
            )
        ).json()
        fake_storage.put_object(upload["object_key"], size=len(AUDIO), data=AUDIO)
        confirm = await client.post(
            f"/api/v1/lessons/{lesson_id}/confirm",
            json={"object_key": upload["object_key"]},
            headers=headers,
        )
    finally:
        app.dependency_overrides[deps.get_transcription_queue] = lambda: fake_queue

    assert confirm.status_code == 200, confirm.text
    body = confirm.json()
    # The bytes are stored and the lesson is playable; only the job failed.
    assert body["status"] == "ready"
    assert body["transcription_status"] == "failed"
    assert body["transcription_error"] == "transcription_failed"


def test_celery_registers_the_transcription_task():
    from app.worker.celery_app import celery_app

    assert "transcription.run" in celery_app.tasks
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_prefetch_multiplier == 1


# --- chunking and startup sweep -------------------------------------------


def test_chunk_duration_follows_the_configured_byte_cap():
    # 20MB at 64kbps with the 0.95 safety factor: 20*1024*1024*8/64000*0.95.
    assert segment_seconds(20 * 1024 * 1024) == 2490
    assert segment_seconds(1_000) == 1


async def test_split_audio_rejects_an_oversize_chunk(tmp_path):
    source = tmp_path / "source.mp3"
    source.write_bytes(AUDIO)
    out = tmp_path / "out"
    out.mkdir()

    with pytest.raises(AudioChunkTooLarge, match="chunk-00000.mp3"):
        await split_audio(
            source,
            out,
            chunk_bytes=1_000,
            runner=_chunk_runner([2_000]),
        )


async def test_split_audio_offsets_come_from_measured_chunk_durations(tmp_path):
    """Offsets are cumulative measured durations, not index * planned window:
    the muxer cuts on frame boundaries, so planned windows would drift."""
    source = tmp_path / "source.mp3"
    source.write_bytes(AUDIO)
    out = tmp_path / "out"
    out.mkdir()
    durations = {"chunk-00000.mp3": 10.25, "chunk-00001.mp3": 9.75, "chunk-00002.mp3": 5.0}

    async def probe(path: Path) -> float:
        return durations[path.name]

    chunks = await split_audio(
        source,
        out,
        chunk_bytes=20_000,
        runner=_chunk_runner([10, 10, 10]),
        duration_probe=probe,
    )

    assert [chunk.start_seconds for chunk in chunks] == [0.0, 10.25, 20.0]
    assert [chunk.duration_seconds for chunk in chunks] == [10.25, 9.75, 5.0]

    # The encoder bitrate is derived from the same constant as the byte-cap
    # math, so the two cannot drift apart.
    args = build_ffmpeg_args(source, out, 60, "ffmpeg")
    assert args[args.index("-b:a") + 1] == f"{CHUNK_BITRATE // 1000}k"


async def test_worker_falls_back_to_raw_when_correction_output_is_malformed(
    client, fake_storage, fake_queue
):
    """Correction is best-effort even for unusable output: Whisper succeeded,
    so a non-JSON correction response keeps the raw transcript instead of
    failing the whole job and storing nothing."""
    await create_llm_key(secret="gsk_aaaa-1111")
    _, lesson_id, job_id = await _uploaded_lesson(client, fake_storage, fake_queue)

    def handler(op: ProviderOp, _key: str) -> ProviderResult:
        if op.kind == "transcribe":
            return ProviderResult(
                text="نص خام",
                segments=(ProviderSegment(0.0, 1.5, "نص خام"),),
                duration=1.5,
            )
        return ProviderResult(text="this is not json")

    async with open_db_session() as db:
        await process_transcription(
            db,
            lesson_id=lesson_id,
            job_id=job_id,
            storage=fake_storage,
            clients={"groq": FakeProviderClient(handler=handler)},
            chunk_runner=_chunk_runner([10]),
        )

    lesson = await _lesson_row(lesson_id)
    assert lesson.transcription_status == TranscriptionStatus.ready
    assert lesson.transcript_raw == "نص خام"
    assert lesson.transcript_voice == "نص خام"
    assert [row.text for row in await _captions(lesson_id)] == ["نص خام"]


async def test_concurrent_confirm_enqueues_exactly_one_job(
    client, fake_storage, fake_queue
):
    """Two racing confirms for the same object serialize on the lesson row:
    exactly one job is enqueued even though both requests race."""
    user_id = await create_user_in_db(
        "tr-race@x.com", "password123", role=Role.teacher
    )
    tokens = await login(client, "tr-race@x.com", "password123")
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    course = (
        await client.post("/api/v1/courses", json={"title": "Book"}, headers=headers)
    ).json()
    lesson = (
        await client.post(
            f"/api/v1/courses/{course['id']}/lessons",
            json={"title": "L"},
            headers=headers,
        )
    ).json()
    key = f"courses/{course['id']}/lessons/{lesson['id']}/audio.mp3"
    fake_storage.put_object(key, size=len(AUDIO), data=AUDIO)
    actor = User(id=uuid.UUID(user_id), email="tr-race@x.com", role=Role.teacher)

    async def confirm_once():
        async with open_db_session() as db:
            return await confirm_upload(
                db, actor, lesson["id"], key, fake_storage, fake_queue
            )

    first, second = await asyncio.gather(confirm_once(), confirm_once())

    assert len(fake_queue.jobs) == 1
    assert fake_queue.jobs[0][0] == lesson["id"]
    assert str(first.transcription_job_id) == fake_queue.jobs[0][1]
    assert str(second.transcription_job_id) == fake_queue.jobs[0][1]


def test_startup_sweep_removes_only_stale_directories(tmp_path):
    import os
    import time

    stale = tmp_path / "old"
    fresh = tmp_path / "new"
    stale.mkdir()
    fresh.mkdir()
    old = time.time() - 48 * 60 * 60
    os.utime(stale, (old, old))

    sweep_stale_work_dirs(tmp_path, max_age_sec=24 * 60 * 60)

    assert not stale.exists()
    assert fresh.exists()
