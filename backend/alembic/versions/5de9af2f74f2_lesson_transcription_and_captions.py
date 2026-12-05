"""lesson transcription and captions

Revision ID: 5de9af2f74f2
Revises: 77568c28e0bb
Create Date: 2026-12-02 16:02:49.933122

Reviewed autogenerate candidate (standing workflow):
- Tables/columns/CHECKs/indexes kept as generated.
- The two native PG ENUMs are created explicitly with checkfirst=True and
  every column uses create_type=False, so autogenerate's inline ENUM in
  add_column cannot race a second CREATE TYPE. Downgrade drops both types
  after the columns so no orphaned types remain.
- ``llm_key_daily_usage`` is backfilled from today's ``llm_usage_log`` rows so
  the switch from counting the log to the atomic counter does not silently
  hand every key a fresh quota mid-day. Only attempted outcomes count; skips
  never consumed quota.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "5de9af2f74f2"
down_revision = "77568c28e0bb"
branch_labels = None
depends_on = None

transcription_status = postgresql.ENUM(
    "pending", "processing", "ready", "failed",
    name="transcription_status", create_type=False,
)
transcription_error_code = postgresql.ENUM(
    "failed", "quota_exceeded", "chunk_too_large",
    name="transcription_error_code", create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()
    transcription_status.create(bind, checkfirst=True)
    transcription_error_code.create(bind, checkfirst=True)

    op.create_table(
        "llm_key_daily_usage",
        sa.Column("key_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("attempted", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint("attempted >= 0", name="ck_llm_key_daily_usage_attempted"),
        sa.ForeignKeyConstraint(["key_id"], ["llm_api_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("key_id", "day"),
    )
    op.create_table(
        "caption_segments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("lesson_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("end_ms", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "start_ms >= 0 AND end_ms > start_ms", name="ck_caption_segments_time"
        ),
        sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "lesson_id", "position", name="uq_caption_segments_lesson_position"
        ),
    )
    op.create_index(
        op.f("ix_caption_segments_lesson_id"),
        "caption_segments",
        ["lesson_id"],
        unique=False,
    )
    op.add_column(
        "lessons",
        sa.Column("transcript_raw", sa.Text(), server_default="", nullable=False),
    )
    op.add_column(
        "lessons",
        sa.Column(
            "transcription_status",
            transcription_status,
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "lessons",
        sa.Column("transcription_error", transcription_error_code, nullable=True),
    )
    op.add_column(
        "lessons", sa.Column("transcription_job_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "lessons",
        sa.Column("captions_version", sa.Integer(), server_default="0", nullable=False),
    )

    # Carry today's attempted calls over from the audit log. `success`,
    # `rate_limited`, `provider_error`, `client_error` and `network_error`
    # consumed a quota slot; skipped_* rows did not.
    op.execute(
        sa.text(
            """
            INSERT INTO llm_key_daily_usage (key_id, day, attempted)
            SELECT key_id, (created_at AT TIME ZONE 'UTC')::date, count(*)
            FROM llm_usage_log
            WHERE key_id IS NOT NULL
              AND (created_at AT TIME ZONE 'UTC')::date
                  = (now() AT TIME ZONE 'UTC')::date
              AND outcome IN (
                  'success', 'rate_limited', 'provider_error',
                  'client_error', 'network_error'
              )
            GROUP BY key_id, (created_at AT TIME ZONE 'UTC')::date
            """
        )
    )


def downgrade() -> None:
    op.drop_column("lessons", "captions_version")
    op.drop_column("lessons", "transcription_job_id")
    op.drop_column("lessons", "transcription_error")
    op.drop_column("lessons", "transcription_status")
    op.drop_column("lessons", "transcript_raw")
    op.drop_index(op.f("ix_caption_segments_lesson_id"), table_name="caption_segments")
    op.drop_table("caption_segments")
    op.drop_table("llm_key_daily_usage")

    bind = op.get_bind()
    transcription_error_code.drop(bind, checkfirst=True)
    transcription_status.drop(bind, checkfirst=True)
