import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import pool
from sqlalchemy.engine import create_engine

from alembic import context
from app.core.config import get_settings
from app.core.database import Base
from app.models import attempt as _attempt  # noqa: F401
from app.models import code_use as _code_use  # noqa: F401
from app.models import course as _course  # noqa: F401
from app.models import enrollment as _enrollment  # noqa: F401
from app.models import enrollment_code as _enrollment_code  # noqa: F401
from app.models import exam as _exam  # noqa: F401
from app.models import lesson as _lesson  # noqa: F401
from app.models import lesson_attachment as _lesson_attachment  # noqa: F401
from app.models import llm_key as _llm_key  # noqa: F401
from app.models import question as _question  # noqa: F401
from app.models import teacher_invite as _teacher_invite  # noqa: F401
from app.models import user as _user  # noqa: F401

settings = get_settings()
# Sync driver for migrations (asyncpg is async-only): postgres -> psycopg,
# sqlite -> pysqlite. psycopg[binary] ships its own libpq, no system deps.
# Ticket 25: the helper also moves asyncpg's `ssl=` back to psycopg's
# `sslmode=` (Heroku SSL), so app and migrations cannot disagree.
SYNC_URL = settings.sync_database_url()

config = context.config
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(url=SYNC_URL, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(SYNC_URL, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
