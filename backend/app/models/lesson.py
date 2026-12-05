import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LessonMediaType(enum.StrEnum):
    """Generic media kind (ADR-0001). V1 accepts audio only; the column stays
    generic so video needs no migration in V2."""

    audio = "audio"


class LessonStatus(enum.StrEnum):
    """Processing state. CRUD keeps lessons pending; ticket 05 (storage)
    owns the pending -> processing -> ready transitions."""

    pending = "pending"
    processing = "processing"
    ready = "ready"


class TranscriptionStatus(enum.StrEnum):
    """Background transcription state, separate from media readiness.

    Media (``Lesson.status``) can be ready and playable while transcription is
    still running or has failed: a provider outage must never hide the audio.
    """

    pending = "pending"
    processing = "processing"
    ready = "ready"
    failed = "failed"


class TranscriptionErrorCode(enum.StrEnum):
    """Specific, user-facing failure reasons (Arabic lives in the frontend)."""

    failed = "transcription_failed"
    quota_exceeded = "transcription_quota_exceeded"
    chunk_too_large = "audio_chunk_too_large"


class Lesson(Base):
    """Lesson = one recording session درس. Belongs to exactly one course."""

    __tablename__ = "lessons"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("courses.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    lesson_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pages_from: Mapped[int | None] = mapped_column(nullable=True)
    pages_to: Mapped[int | None] = mapped_column(nullable=True)
    audio_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_type: Mapped[LessonMediaType] = mapped_column(
        SQLEnum(LessonMediaType, name="lesson_media_type", native_enum=True, validate_strings=True),
        default=LessonMediaType.audio,
        server_default="audio",
    )
    transcript_voice: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Raw Whisper output is kept for audit; only the corrected transcript is
    # exposed to students and used for captions/RAG.
    transcript_raw: Mapped[str] = mapped_column(Text, default="", server_default="")
    transcript_book: Mapped[str] = mapped_column(Text, default="", server_default="")
    transcription_status: Mapped[TranscriptionStatus] = mapped_column(
        SQLEnum(
            TranscriptionStatus,
            name="transcription_status",
            native_enum=True,
            validate_strings=True,
        ),
        default=TranscriptionStatus.pending,
        server_default="pending",
    )
    transcription_error: Mapped[TranscriptionErrorCode | None] = mapped_column(
        SQLEnum(
            TranscriptionErrorCode,
            name="transcription_error_code",
            native_enum=True,
            validate_strings=True,
        ),
        nullable=True,
    )
    # Exactly-one-job token: a worker may only write results while this id
    # still matches the job it was enqueued for.
    transcription_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # Bumped on every caption-visible change (new audio, job success, teacher
    # edit) so Redis keys are invalidated without a scan/delete race.
    captions_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[LessonStatus] = mapped_column(
        SQLEnum(LessonStatus, name="lesson_status", native_enum=True, validate_strings=True),
        default=LessonStatus.pending,
        server_default="pending",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        # pages range is the structure (no chapters): from <= to when both set.
        CheckConstraint(
            "pages_from IS NULL OR pages_to IS NULL OR pages_from <= pages_to",
            name="ck_lessons_pages_range",
        ),
    )


class CaptionSegment(Base):
    """Timed caption line. Postgres is the source of truth; WebVTT is a view."""

    __tablename__ = "caption_segments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lessons.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("lesson_id", "position", name="uq_caption_segments_lesson_position"),
        CheckConstraint(
            "start_ms >= 0 AND end_ms > start_ms",
            name="ck_caption_segments_time",
        ),
    )
