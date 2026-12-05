import enum
import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LlmProvider(enum.StrEnum):
    """Generation and embedding providers reachable through the vault (ADR-0006)."""

    groq = "groq"
    openrouter = "openrouter"
    gemini = "gemini"


class LlmPurpose(enum.StrEnum):
    """Why an AI call was made. Fixed vocabulary, so a native PG enum."""

    test = "test"
    generation = "generation"
    embedding = "embedding"
    transcription = "transcription"
    correction = "correction"


class LlmCallOutcome(enum.StrEnum):
    """Result of one provider attempt, or why a key was not attempted."""

    success = "success"
    rate_limited = "rate_limited"
    provider_error = "provider_error"
    client_error = "client_error"
    network_error = "network_error"
    skipped_cooldown = "skipped_cooldown"
    skipped_quota = "skipped_quota"


#: Outcomes that consumed a provider call — the only ones that count against quota.
ATTEMPTED_OUTCOMES = frozenset(
    {
        LlmCallOutcome.success,
        LlmCallOutcome.rate_limited,
        LlmCallOutcome.provider_error,
        LlmCallOutcome.client_error,
        LlmCallOutcome.network_error,
    }
)


class LlmApiKey(Base):
    """One provider credential. The secret is Fernet ciphertext; only the
    last four plaintext characters are kept for display."""

    __tablename__ = "llm_api_keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[LlmProvider] = mapped_column(
        SQLEnum(LlmProvider, name="llm_provider", native_enum=True, validate_strings=True),
        index=True,
    )
    model: Mapped[str] = mapped_column(String(120))
    encrypted_key: Mapped[str] = mapped_column(Text)
    key_hint: Mapped[str] = mapped_column(String(4))
    weight: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Max attempted calls per UTC day; NULL means unlimited.
    quota: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        CheckConstraint("weight >= 1", name="ck_llm_api_keys_weight"),
        CheckConstraint("quota IS NULL OR quota > 0", name="ck_llm_api_keys_quota"),
        Index("ix_llm_api_keys_provider_active", "provider", "is_active"),
    )


class LlmKeyDailyUsage(Base):
    """Atomic per-UTC-day attempted-call counter (ticket 02).

    The usage log remains the audit trail, but quota checks cannot count it
    without racing: two concurrent callers would both read the same count and
    both pass. A single conditional upsert on this row serializes them.
    """

    __tablename__ = "llm_key_daily_usage"

    key_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("llm_api_keys.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    attempted: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    __table_args__ = (
        CheckConstraint("attempted >= 0", name="ck_llm_key_daily_usage_attempted"),
    )


class LlmUsageLog(Base):
    """One row per attempt and per skip; `call_id` groups a logical call."""

    __tablename__ = "llm_usage_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    call_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("llm_api_keys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    provider: Mapped[LlmProvider] = mapped_column(
        SQLEnum(LlmProvider, name="llm_provider", native_enum=True, validate_strings=True)
    )
    model: Mapped[str] = mapped_column(String(120))
    purpose: Mapped[LlmPurpose] = mapped_column(
        SQLEnum(LlmPurpose, name="llm_purpose", native_enum=True, validate_strings=True)
    )
    outcome: Mapped[LlmCallOutcome] = mapped_column(
        SQLEnum(LlmCallOutcome, name="llm_call_outcome", native_enum=True, validate_strings=True),
        index=True,
    )
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (Index("ix_llm_usage_log_key_created", "key_id", "created_at"),)


# Pagination reads newest first; a plain index cannot serve DESC efficiently.
Index("ix_llm_usage_log_created_desc", LlmUsageLog.created_at.desc())
