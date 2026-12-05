"""Ticket 02: caption reads, WebVTT rendering, gating and teacher edits.

Postgres holds the segments; Redis is only a versioned cache whose invalidation
must be immediate on an edit. Every test uses the in-memory cache/queue fakes
installed by the client fixture — no network anywhere in this module.
"""

import uuid

from httpx import AsyncClient
from sqlalchemy import select, update

from app.models.lesson import Lesson
from app.models.user import Role
from tests.helpers import (
    create_user_in_db,
    enroll_approved,
    login,
    open_db_session,
    seed_captions_in_db,
)

SEGMENTS = [(0, 1500, "أول"), (2000, 3500, "ثاني")]


async def _course_and_lesson(client: AsyncClient, email: str = "cap-t@x.com"):
    await create_user_in_db(email, "password123", role=Role.teacher)
    tokens = await login(client, email, "password123")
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
    return headers, course["id"], lesson["id"]


async def _status(client: AsyncClient, path: str, headers: dict) -> int:
    return (await client.get(path, headers=headers)).status_code


async def _seed(lesson_id: str, segments=SEGMENTS, **kwargs) -> None:
    await seed_captions_in_db(lesson_id, segments, **kwargs)


async def _lesson_row(lesson_id: str) -> Lesson:
    async with open_db_session() as db:
        return (
            await db.execute(select(Lesson).where(Lesson.id == uuid.UUID(lesson_id)))
        ).scalars().one()


async def _version(lesson_id: str) -> int:
    return (await _lesson_row(lesson_id)).captions_version


async def _voice(lesson_id: str) -> str:
    return (await _lesson_row(lesson_id)).transcript_voice


async def test_caption_reads_and_vtt_are_gated_by_enrollment(client: AsyncClient):
    headers, course_id, lesson_id = await _course_and_lesson(client)
    await _seed(lesson_id)

    # Writer preview: no enrollment needed.
    mine = await client.get(f"/api/v1/lessons/{lesson_id}/captions", headers=headers)
    assert mine.status_code == 200, mine.text
    assert [(row["start_ms"], row["text"]) for row in mine.json()["segments"]] == [
        (0, "أول"),
        (2000, "ثاني"),
    ]
    assert mine.json()["status"] == "ready"

    await create_user_in_db("cap-a@x.com", "password123", role=Role.admin)
    admin = await login(client, "cap-a@x.com", "password123")
    ah = {"Authorization": f"Bearer {admin['access_token']}"}
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions", ah) == 200

    # Another teacher is not the owner: no preview.
    await create_user_in_db("cap-x@x.com", "password123", role=Role.teacher)
    other = await login(client, "cap-x@x.com", "password123")
    oh = {"Authorization": f"Bearer {other['access_token']}"}
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions", oh) == 403
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions.vtt", oh) == 403

    await create_user_in_db("cap-s@x.com", "password123", role=Role.student)
    student = await login(client, "cap-s@x.com", "password123")
    sh = {"Authorization": f"Bearer {student['access_token']}"}
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions", sh) == 403

    code = (
        await client.post(f"/api/v1/courses/{course_id}/codes", json={}, headers=headers)
    ).json()
    join = (
        await client.post(
            "/api/v1/enrollments/join",
            json={"code": code["code"], "display_name": "S"},
            headers=sh,
        )
    ).json()
    # Pending enrollment is still outside the gate.
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions", sh) == 403

    assert (
        await client.post(f"/api/v1/enrollments/{join['id']}/approve", headers=headers)
    ).status_code == 200
    approved = await client.get(f"/api/v1/lessons/{lesson_id}/captions", headers=sh)
    assert approved.status_code == 200, approved.text
    assert len(approved.json()["segments"]) == 2

    vtt = await client.get(f"/api/v1/lessons/{lesson_id}/captions.vtt", headers=sh)
    assert vtt.status_code == 200, vtt.text
    assert vtt.headers["content-type"].startswith("text/vtt")
    assert vtt.text.startswith("WEBVTT\n")
    assert "00:00:00.000 --> 00:00:01.500" in vtt.text
    assert "00:00:02.000 --> 00:00:03.500" in vtt.text
    assert "أول" in vtt.text and "ثاني" in vtt.text

    assert (
        await client.post(f"/api/v1/enrollments/{join['id']}/block", headers=headers)
    ).status_code == 200
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions", sh) == 403


async def test_pending_transcription_has_an_empty_vtt(client: AsyncClient):
    headers, _, lesson_id = await _course_and_lesson(client)
    await _seed(lesson_id, [], status="pending")
    vtt = await client.get(f"/api/v1/lessons/{lesson_id}/captions.vtt", headers=headers)
    assert vtt.status_code == 200, vtt.text
    assert vtt.text == "WEBVTT\n"
    body = (
        await client.get(f"/api/v1/lessons/{lesson_id}/captions", headers=headers)
    ).json()
    assert body["status"] == "pending" and body["segments"] == []


async def test_edit_rebuilds_voice_and_invalidates_versioned_cache(
    client: AsyncClient, fake_captions_cache
):
    headers, course_id, lesson_id = await _course_and_lesson(client)
    await _seed(lesson_id)
    await create_user_in_db("cap-s2@x.com", "password123", role=Role.student)
    student = await login(client, "cap-s2@x.com", "password123")
    sh = {"Authorization": f"Bearer {student['access_token']}"}
    await enroll_approved(client, headers, course_id, sh)

    # Prime both cache entries at version 1.
    await client.get(f"/api/v1/lessons/{lesson_id}/captions", headers=sh)
    await client.get(f"/api/v1/lessons/{lesson_id}/captions.vtt", headers=sh)
    assert any(f":{lesson_id}:1:json" in key for key in fake_captions_cache.data)
    assert any(f":{lesson_id}:1:vtt" in key for key in fake_captions_cache.data)

    edited = await client.put(
        f"/api/v1/lessons/{lesson_id}/captions",
        json={"segments": [{"start_ms": 500, "end_ms": 900, "text": "معدّل"}]},
        headers=headers,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["segments"] == [
        {"start_ms": 500, "end_ms": 900, "text": "معدّل"}
    ]
    assert await _version(lesson_id) == 2
    assert await _voice(lesson_id) == "معدّل"
    # Old versioned keys are gone; correctness never depends on DEL working.
    assert not any(f":{lesson_id}:1:" in key for key in fake_captions_cache.data)

    seen = await client.get(f"/api/v1/lessons/{lesson_id}/captions", headers=sh)
    assert [row["text"] for row in seen.json()["segments"]] == ["معدّل"]
    vtt = await client.get(f"/api/v1/lessons/{lesson_id}/captions.vtt", headers=sh)
    assert "معدّل" in vtt.text

    # A failed DEL cannot stale the read: the version in the key changes.
    fake_captions_cache.data.clear()
    assert await _status(client, f"/api/v1/lessons/{lesson_id}/captions", sh) == 200


async def test_edit_validates_segments_and_requires_writer_and_ready(client: AsyncClient):
    headers, _, lesson_id = await _course_and_lesson(client)
    await _seed(lesson_id)

    bad = [
        [
            {"start_ms": 0, "end_ms": 1000, "text": "أ"},
            {"start_ms": 500, "end_ms": 900, "text": "ب"},
        ],
        [{"start_ms": 1000, "end_ms": 500, "text": "أ"}],
        [{"start_ms": 0, "end_ms": 1000, "text": "   "}],
    ]
    for segments in bad:
        r = await client.put(
            f"/api/v1/lessons/{lesson_id}/captions", json={"segments": segments}, headers=headers
        )
        assert r.status_code in (400, 422), r.text

    await create_user_in_db("cap-s3@x.com", "password123", role=Role.student)
    student = await login(client, "cap-s3@x.com", "password123")
    sh = {"Authorization": f"Bearer {student['access_token']}"}
    denied = await client.put(
        f"/api/v1/lessons/{lesson_id}/captions",
        json={"segments": [{"start_ms": 0, "end_ms": 100, "text": "أ"}]},
        headers=sh,
    )
    assert denied.status_code == 403, denied.text

    async with open_db_session() as db:
        await db.execute(
            update(Lesson)
            .where(Lesson.id == uuid.UUID(lesson_id))
            .values(transcription_status="pending")
        )
        await db.commit()
    not_ready = await client.put(
        f"/api/v1/lessons/{lesson_id}/captions",
        json={"segments": [{"start_ms": 0, "end_ms": 100, "text": "أ"}]},
        headers=headers,
    )
    assert not_ready.status_code == 409, not_ready.text


async def test_cache_failure_falls_back_to_postgres(client: AsyncClient, fake_captions_cache):
    headers, _, lesson_id = await _course_and_lesson(client)
    await _seed(lesson_id)

    def boom(*_args, **_kwargs):
        raise RuntimeError("redis down")

    fake_captions_cache.get = boom  # type: ignore[method-assign]
    fake_captions_cache.set = boom  # type: ignore[method-assign]
    r = await client.get(f"/api/v1/lessons/{lesson_id}/captions", headers=headers)
    assert r.status_code == 200, r.text
    assert [row["text"] for row in r.json()["segments"]] == ["أول", "ثاني"]
