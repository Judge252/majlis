"""Caption reads, WebVTT rendering, teacher edits and cache invalidation."""

import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.captions_cache import CaptionsCache, json_key, vtt_key
from app.core.config import get_settings
from app.models.lesson import CaptionSegment, Lesson, TranscriptionStatus
from app.models.user import User
from app.schemas.captions import CaptionSegmentIn, CaptionsOut
from app.services.storage import load_authorized

logger = logging.getLogger(__name__)


class CaptionsError(Exception):
    def __init__(self, message: str):
        self.message = message


class CaptionsNotReady(CaptionsError):
    pass


def _timestamp(ms: int) -> str:
    hours, rest = divmod(max(0, ms), 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _cue_text(text: str) -> str:
    # A cue cannot contain a blank line or the "-->" separator.
    return " ".join(text.split()).replace("-->", "—>")


def format_vtt(rows: list[CaptionSegment]) -> str:
    lines = ["WEBVTT", ""]
    for row in rows:
        lines.append(f"{_timestamp(row.start_ms)} --> {_timestamp(row.end_ms)}")
        lines.append(_cue_text(row.text))
        lines.append("")
    return "\n".join(lines)


def _payload(lesson: Lesson, rows: list[CaptionSegment]) -> CaptionsOut:
    return CaptionsOut(
        status=str(lesson.transcription_status),
        segments=[
            {"start_ms": row.start_ms, "end_ms": row.end_ms, "text": row.text}
            for row in rows
        ],
    )


async def _rows(db: AsyncSession, lesson_id) -> list[CaptionSegment]:  # type: ignore[no-untyped-def]
    result = await db.execute(
        select(CaptionSegment)
        .where(CaptionSegment.lesson_id == lesson_id)
        .order_by(CaptionSegment.position)
    )
    return list(result.scalars().all())


async def _cache_get(cache: CaptionsCache, key: str) -> str | None:
    try:
        return await cache.get(key)
    except Exception:
        logger.warning("Caption cache read failed; falling back to Postgres.")
        return None


async def _cache_set(cache: CaptionsCache, key: str, value: str) -> None:
    try:
        await cache.set(key, value, get_settings().CAPTIONS_CACHE_TTL_SEC)
    except Exception:
        logger.warning("Caption cache write failed; Postgres remains the source of truth.")


async def _cache_delete(cache: CaptionsCache, lesson_id: str, version: int) -> None:
    for key in (json_key(lesson_id, version), vtt_key(lesson_id, version)):
        try:
            await cache.delete(key)
        except Exception:
            logger.warning("Caption cache delete failed; the versioned key expires by TTL.")


async def get_captions_json(
    db: AsyncSession,
    actor: User,
    lesson_id: str,
    cache: CaptionsCache,
) -> CaptionsOut:
    lesson, _course = await load_authorized(db, actor, lesson_id, need_write=False)
    key = json_key(str(lesson.id), lesson.captions_version)
    cached = await _cache_get(cache, key)
    if cached is not None:
        return CaptionsOut.model_validate_json(cached)
    rows = await _rows(db, lesson.id)
    payload = _payload(lesson, rows)
    if lesson.transcription_status == TranscriptionStatus.ready:
        await _cache_set(cache, key, payload.model_dump_json())
    return payload


async def get_captions_vtt(
    db: AsyncSession,
    actor: User,
    lesson_id: str,
    cache: CaptionsCache,
) -> str:
    lesson, _course = await load_authorized(db, actor, lesson_id, need_write=False)
    if lesson.transcription_status != TranscriptionStatus.ready:
        return "WEBVTT\n"
    key = vtt_key(str(lesson.id), lesson.captions_version)
    cached = await _cache_get(cache, key)
    if cached is not None:
        return cached
    rows = await _rows(db, lesson.id)
    rendered = format_vtt(rows)
    await _cache_set(cache, key, rendered)
    return rendered


def _validate(segments: list[CaptionSegmentIn]) -> list[tuple[int, int, str]]:
    previous_end = -1
    cleaned: list[tuple[int, int, str]] = []
    for segment in segments:
        text = segment.text.strip()
        if not text:
            raise CaptionsError("Caption text must not be blank.")
        if segment.end_ms <= segment.start_ms:
            raise CaptionsError("Caption start must be before end.")
        if segment.start_ms < previous_end:
            raise CaptionsError("Caption segments must be ordered and must not overlap.")
        previous_end = segment.end_ms
        cleaned.append((segment.start_ms, segment.end_ms, text))
    return cleaned


async def edit_captions(
    db: AsyncSession,
    actor: User,
    lesson_id: str,
    segments: list[CaptionSegmentIn],
    cache: CaptionsCache,
) -> CaptionsOut:
    lesson, _course = await load_authorized(db, actor, lesson_id, need_write=True)
    if lesson.transcription_status != TranscriptionStatus.ready:
        raise CaptionsNotReady("Captions are not ready to edit.")
    cleaned = _validate(segments)
    old_version = lesson.captions_version

    await db.execute(delete(CaptionSegment).where(CaptionSegment.lesson_id == lesson.id))
    for position, (start_ms, end_ms, text) in enumerate(cleaned):
        db.add(
            CaptionSegment(
                lesson_id=lesson.id,
                position=position,
                start_ms=start_ms,
                end_ms=end_ms,
                text=text,
            )
        )
    lesson.transcript_voice = " ".join(text for _, _, text in cleaned)
    lesson.captions_version = old_version + 1
    await db.commit()
    await db.refresh(lesson)
    await _cache_delete(cache, str(lesson.id), old_version)
    return _payload(lesson, await _rows(db, lesson.id))
