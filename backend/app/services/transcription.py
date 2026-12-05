"""Recording -> transcript (voice) + caption segments (ticket 02, ADR-0016).

The worker boundary is this service: it receives the same injected seams the
API uses (db, storage, provider clients) so tests can run the whole pipeline
without Redis, Celery, R2 or a provider network call.

Only corrected text reaches ``transcript_voice`` and the caption rows; the
raw Whisper output is kept in ``transcript_raw`` for audit. A failed job never
touches media readiness: the recording stays playable.
"""

import json
import logging
import shutil
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.llm.providers import (
    ProviderClient,
    ProviderOp,
    ProviderSegment,
    UnsupportedOperation,
)
from app.core.storage_client import StorageClient
from app.core.transcription_errors import (
    AudioChunkTooLarge,
    AudioSplitError,
    TranscriptionOutputError,
)
from app.models.lesson import (
    CaptionSegment,
    Lesson,
    TranscriptionErrorCode,
    TranscriptionStatus,
)
from app.models.llm_key import LlmProvider, LlmPurpose
from app.services.audio_chunks import DurationProbe, Runner, split_audio
from app.services.llm_key_service import (
    LlmCallFailed,
    LlmKeyError,
    LlmUnavailable,
    call_with_key,
)

logger = logging.getLogger(__name__)

_CORRECTION_INSTRUCTIONS = (
    "أنت مدقق تفريغ صوتي للعربية. أمامك قائمة مقاطع نصية مرقمة بالترتيب. "
    "صحّح أخطاء التحويل الصوتي الواضحة فقط (كلمات مقطوعة، همزات، تشابه حروف)، "
    "وحافظ على المعنى واللهجة وعدد المقاطع وترتيبها. لا تضف أو تحذف أو تدمج أي مقطع، "
    "ولا تكتب شرحًا. أعد JSON فقط بالشكل: {\"segments\": [\"نص المقطع الأول\", ...]}."
)


@dataclass(frozen=True)
class _Caption:
    start_ms: int
    end_ms: int
    text: str


def _uid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


async def _claim(db: AsyncSession, lesson_id: uuid.UUID, job_id: str) -> Lesson | None:
    lesson = (
        await db.execute(select(Lesson).where(Lesson.id == lesson_id))
    ).scalars().first()
    if lesson is None:
        return None
    if lesson.transcription_status != TranscriptionStatus.processing:
        return None
    if lesson.transcription_job_id is None:
        return None
    if str(lesson.transcription_job_id) != job_id:
        return None
    if not lesson.audio_key:
        return None
    return lesson


def _caption_rows(
    segments: list[ProviderSegment],
    offset_seconds: float,
    *,
    fallback_duration: int,
    raw_text: str,
) -> list[_Caption]:
    rows: list[_Caption] = []
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        start = max(0.0, segment.start + offset_seconds)
        end = segment.end + offset_seconds
        if end <= start:
            continue
        rows.append(
            _Caption(
                start_ms=int(round(start * 1000)),
                end_ms=int(round(end * 1000)),
                text=text,
            )
        )
    if not rows and raw_text.strip():
        # Provider returned text without timings: one cue for the chunk.
        start_ms = int(round(offset_seconds * 1000))
        rows.append(
            _Caption(
                start_ms=start_ms,
                end_ms=start_ms + max(1, fallback_duration * 1000),
                text=raw_text.strip(),
            )
        )
    rows.sort(key=lambda row: (row.start_ms, row.end_ms))
    return rows


def _strip_fence(value: str) -> str:
    text = value.strip()
    if not text.startswith("```"):
        return text
    lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
    return "\n".join(lines).strip()


def _parse_correction(value: str | None, expected: int) -> list[str]:
    """Validate the correction model's JSON: same count, same order, non-empty."""
    if not value:
        raise TranscriptionOutputError("empty correction output")
    try:
        data = json.loads(_strip_fence(value))
    except ValueError as exc:
        raise TranscriptionOutputError("correction output is not JSON") from exc
    if not isinstance(data, dict):
        raise TranscriptionOutputError("correction output is not an object")
    items = data.get("segments")
    if not isinstance(items, list) or len(items) != expected:
        raise TranscriptionOutputError("correction output count mismatch")
    corrected: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise TranscriptionOutputError("correction output has an empty segment")
        corrected.append(item.strip())
    return corrected


def _correction_prompt(texts: list[str]) -> str:
    payload = json.dumps({"segments": texts}, ensure_ascii=False)
    return f"{_CORRECTION_INSTRUCTIONS}\n\n{payload}"


async def _correct(
    db: AsyncSession,
    clients: Mapping[str, ProviderClient],
    texts: list[str],
) -> list[str]:
    """Best-effort correction: a provider outage keeps the raw transcript."""
    settings = get_settings()
    corrected: list[str] = []
    for index in range(0, len(texts), settings.CORRECTION_BATCH_SIZE):
        batch = texts[index : index + settings.CORRECTION_BATCH_SIZE]
        prompt = _correction_prompt(batch)
        try:
            call = await call_with_key(
                db,
                LlmProvider.groq,
                clients,
                purpose=LlmPurpose.correction,
                build_op=lambda key, prompt=prompt: ProviderOp(
                    kind="chat",
                    model=key.model,
                    text=prompt,
                    max_tokens=settings.CORRECTION_MAX_TOKENS,
                    timeout_sec=settings.CORRECTION_HTTP_TIMEOUT_SEC,
                    json_mode=True,
                    temperature=0.0,
                ),
            )
            corrected.extend(_parse_correction(call.result.text, len(batch)))
        except (LlmKeyError, UnsupportedOperation, TranscriptionOutputError) as exc:
            # Best-effort includes unusable model output: Whisper succeeded, so
            # a malformed correction must not discard the whole transcript.
            logger.warning("Correction pass unavailable; keeping raw text: %s", exc)
            corrected.extend(batch)
    return corrected


async def _mark_failed(
    db: AsyncSession,
    lesson_id: uuid.UUID,
    job_id: str,
    code: TranscriptionErrorCode,
) -> None:
    try:
        await db.rollback()
        lesson = (
            await db.execute(
                select(Lesson).where(Lesson.id == lesson_id).with_for_update()
            )
        ).scalars().first()
        if lesson is None:
            return
        if (
            lesson.transcription_status != TranscriptionStatus.processing
            or str(lesson.transcription_job_id) != job_id
        ):
            # A retry or replacement superseded this job: never overwrite it.
            return
        lesson.transcription_status = TranscriptionStatus.failed
        lesson.transcription_error = code
        await db.commit()
    except Exception:
        logger.exception("Could not persist transcription failure for lesson %s", lesson_id)


async def _finalize(
    db: AsyncSession,
    lesson_id: uuid.UUID,
    job_id: str,
    *,
    raw_text: str,
    captions: list[_Caption],
) -> bool:
    lesson = (
        await db.execute(
            select(Lesson).where(Lesson.id == lesson_id).with_for_update()
        )
    ).scalars().first()
    if lesson is None:
        return False
    if (
        lesson.transcription_status != TranscriptionStatus.processing
        or str(lesson.transcription_job_id) != job_id
    ):
        return False

    await db.execute(delete(CaptionSegment).where(CaptionSegment.lesson_id == lesson.id))
    for position, row in enumerate(captions):
        db.add(
            CaptionSegment(
                lesson_id=lesson.id,
                position=position,
                start_ms=row.start_ms,
                end_ms=row.end_ms,
                text=row.text,
            )
        )
    lesson.transcript_raw = raw_text
    lesson.transcript_voice = " ".join(row.text for row in captions)
    lesson.transcription_status = TranscriptionStatus.ready
    lesson.transcription_error = None
    # New caption content: the Redis cache key changes with the version.
    lesson.captions_version += 1
    await db.commit()
    return True


async def process_transcription(
    db: AsyncSession,
    *,
    lesson_id: str,
    job_id: str,
    storage: StorageClient,
    clients: Mapping[str, ProviderClient],
    work_root: Path | None = None,
    chunk_runner: Runner | None = None,
    chunk_duration_probe: DurationProbe | None = None,
) -> None:
    """Run one claimed job. Expected failures are persisted, never raised."""
    settings = get_settings()
    lesson_uid = _uid(lesson_id)
    if lesson_uid is None:
        return

    lesson = await _claim(db, lesson_uid, job_id)
    if lesson is None or not lesson.audio_key:
        return

    root = work_root or Path(settings.TRANSCRIBE_TMP_DIR)
    root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(dir=root, prefix=f"{lesson_uid}-"))
    failure: TranscriptionErrorCode | None = None
    try:
        suffix = Path(lesson.audio_key).suffix or ".bin"
        source = work_dir / f"source{suffix}"
        await storage.download_to_file(lesson.audio_key, source)
        chunks = await split_audio(
            source,
            work_dir,
            chunk_bytes=settings.TRANSCRIBE_CHUNK_BYTES,
            safety=settings.TRANSCRIBE_CHUNK_SAFETY,
            ffmpeg_bin=settings.FFMPEG_BIN,
            runner=chunk_runner,
            ffprobe_bin=settings.FFPROBE_BIN,
            duration_probe=chunk_duration_probe,
        )

        provider = LlmProvider(settings.TRANSCRIBE_PROVIDER)
        raw_parts: list[str] = []
        captions: list[_Caption] = []
        for chunk in chunks:
            call = await call_with_key(
                db,
                provider,
                clients,
                purpose=LlmPurpose.transcription,
                build_op=lambda key, chunk=chunk: ProviderOp(
                    kind="transcribe",
                    model=settings.TRANSCRIBE_MODEL,
                    audio_path=str(chunk.path),
                    language=settings.TRANSCRIBE_LANGUAGE,
                    timeout_sec=settings.TRANSCRIBE_HTTP_TIMEOUT_SEC,
                ),
            )
            result = call.result
            if result.text and result.text.strip():
                raw_parts.append(result.text.strip())
            fallback = (
                int(round(result.duration))
                if result.duration and result.duration > 0
                else max(1, _chunk_length(chunks, chunk.start_seconds))
            )
            captions.extend(
                _caption_rows(
                    list(result.segments),
                    float(chunk.start_seconds),
                    fallback_duration=fallback,
                    raw_text=result.text or "",
                )
            )

        raw_text = "\n".join(raw_parts).strip()
        texts = [caption.text for caption in captions]
        corrected = await _correct(db, clients, texts) if texts else []
        corrected_captions = [
            _Caption(start_ms=caption.start_ms, end_ms=caption.end_ms, text=text)
            for caption, text in zip(captions, corrected, strict=True)
        ]
        await _finalize(
            db,
            lesson_uid,
            job_id,
            raw_text=raw_text,
            captions=corrected_captions,
        )
    except AudioChunkTooLarge:
        logger.exception("Transcription chunk exceeds the configured upload cap")
        failure = TranscriptionErrorCode.chunk_too_large
    except LlmUnavailable:
        logger.exception("No transcription key is available")
        failure = TranscriptionErrorCode.quota_exceeded
    except (LlmCallFailed, AudioSplitError, TranscriptionOutputError):
        logger.exception("Transcription job failed for lesson %s", lesson_uid)
        failure = TranscriptionErrorCode.failed
    except Exception:
        logger.exception("Unexpected transcription failure for lesson %s", lesson_uid)
        failure = TranscriptionErrorCode.failed
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    if failure is not None:
        await _mark_failed(db, lesson_uid, job_id, failure)


def _chunk_length(chunks: list, start_seconds: float) -> int:
    """Chunk length when the provider omits duration (best effort)."""
    for index, chunk in enumerate(chunks):
        if chunk.start_seconds == start_seconds:
            if chunk.duration_seconds:
                return max(1, int(round(chunk.duration_seconds)))
            if index + 1 < len(chunks):
                return max(1, int(round(chunks[index + 1].start_seconds - chunk.start_seconds)))
            return 1
    return 1


def sweep_stale_work_dirs(root: Path | None = None, max_age_sec: int = 24 * 60 * 60) -> None:
    """Remove temp directories left behind by SIGKILL.

    ``max_age_sec=0`` removes every existing directory (worker startup, when
    no job of this process can be running); the default age bound is the
    per-task backstop while other jobs may still be active.
    """
    import time

    base = root or Path(get_settings().TRANSCRIBE_TMP_DIR)
    if not base.exists():
        return
    cutoff = time.time() - max_age_sec
    for entry in base.iterdir():
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            logger.warning("Could not inspect stale transcription dir %s", entry)
