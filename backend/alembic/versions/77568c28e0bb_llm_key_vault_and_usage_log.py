"""llm key vault and usage log

Revision ID: 77568c28e0bb
Revises: b6419a8ca65a
Create Date: 2026-11-29 21:12:11.073309

Reviewed autogenerate candidate (standing workflow):
- llm_api_keys + llm_usage_log, CHECKs and indexes: kept as generated.
- The three native PG ENUMs are shared between tables (llm_provider) and are
  created explicitly once with checkfirst=True, with create_type=False on
  every column, so no second CREATE TYPE is issued. Downgrade drops them
  explicitly after the tables so no orphaned types remain.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "77568c28e0bb"
down_revision = "b6419a8ca65a"
branch_labels = None
depends_on = None

llm_provider = postgresql.ENUM(
    "groq", "openrouter", "gemini", name="llm_provider", create_type=False
)
llm_purpose = postgresql.ENUM(
    "test", "generation", "embedding", "transcription", "correction",
    name="llm_purpose", create_type=False,
)
llm_call_outcome = postgresql.ENUM(
    "success", "rate_limited", "provider_error", "client_error", "network_error",
    "skipped_cooldown", "skipped_quota", name="llm_call_outcome", create_type=False,
)


def upgrade() -> None:
    bind = op.get_bind()
    llm_provider.create(bind, checkfirst=True)
    llm_purpose.create(bind, checkfirst=True)
    llm_call_outcome.create(bind, checkfirst=True)

    op.create_table(
        "llm_api_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", llm_provider, nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("encrypted_key", sa.Text(), nullable=False),
        sa.Column("key_hint", sa.String(length=4), nullable=False),
        sa.Column("weight", sa.Integer(), server_default="1", nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("quota", sa.Integer(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("quota IS NULL OR quota > 0", name="ck_llm_api_keys_quota"),
        sa.CheckConstraint("weight >= 1", name="ck_llm_api_keys_weight"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_llm_api_keys_provider"), "llm_api_keys", ["provider"], unique=False)
    op.create_index(
        "ix_llm_api_keys_provider_active", "llm_api_keys", ["provider", "is_active"], unique=False
    )
    op.create_table(
        "llm_usage_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("call_id", sa.Uuid(), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=True),
        sa.Column("provider", llm_provider, nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("purpose", llm_purpose, nullable=False),
        sa.Column("outcome", llm_call_outcome, nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["key_id"], ["llm_api_keys.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_llm_usage_log_call_id"), "llm_usage_log", ["call_id"], unique=False)
    op.create_index(
        "ix_llm_usage_log_created_desc",
        "llm_usage_log",
        [sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_llm_usage_log_key_created", "llm_usage_log", ["key_id", "created_at"], unique=False
    )
    op.create_index(op.f("ix_llm_usage_log_key_id"), "llm_usage_log", ["key_id"], unique=False)
    op.create_index(op.f("ix_llm_usage_log_outcome"), "llm_usage_log", ["outcome"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_llm_usage_log_outcome"), table_name="llm_usage_log")
    op.drop_index(op.f("ix_llm_usage_log_key_id"), table_name="llm_usage_log")
    op.drop_index("ix_llm_usage_log_key_created", table_name="llm_usage_log")
    op.drop_index("ix_llm_usage_log_created_desc", table_name="llm_usage_log")
    op.drop_index(op.f("ix_llm_usage_log_call_id"), table_name="llm_usage_log")
    op.drop_table("llm_usage_log")
    op.drop_index("ix_llm_api_keys_provider_active", table_name="llm_api_keys")
    op.drop_index(op.f("ix_llm_api_keys_provider"), table_name="llm_api_keys")
    op.drop_table("llm_api_keys")
    bind = op.get_bind()
    llm_call_outcome.drop(bind, checkfirst=True)
    llm_purpose.drop(bind, checkfirst=True)
    llm_provider.drop(bind, checkfirst=True)
