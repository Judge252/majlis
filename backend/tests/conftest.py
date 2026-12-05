import os
import sys
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.rate_limit import reset_memory_limits
from app.main import create_app
from tests.fakes import FakeCaptionsCache, FakeStorage, FakeTranscriptionQueue

# Standing decision: tests run against Postgres (same version as prod),
# never SQLite — SQLite hides ENUM/Uuid/TZ/JSONB-class bugs.
TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://majlis:majlis@localhost:5432/majlis_test",
)


async def flush_rate_limits() -> None:
    """Isolate rate-limit counters between tests.

    Counts persist in real Redis across runs (60s TTL); the memory
    fallback reset alone is not enough, otherwise tests flake with 429.
    Only touches the ephemeral `rl:*` counter keys.
    """
    reset_memory_limits()
    try:
        from app.core.rate_limit import get_redis

        r = get_redis()
        keys = await r.keys("rl:*")  # type: ignore[misc]
        if keys:
            await r.delete(*keys)  # type: ignore[misc]
    except Exception:
        pass


@pytest.fixture(autouse=True)
def llm_master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A throwaway Fernet master key per test; no real secret is needed."""
    from cryptography.fernet import Fernet

    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", Fernet.generate_key().decode())


@pytest_asyncio.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[AsyncClient]:
    await flush_rate_limits()
    engine = create_async_engine(TEST_DATABASE_URL, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():  # type: ignore[no-untyped-def]
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = create_app()

    # Lifespan would try real DB; tables already created above.
    @asynccontextmanager
    async def noop_lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield

    app.router.lifespan_context = noop_lifespan
    app.dependency_overrides[get_db] = override_get_db

    # Ticket 02 seams: the API must never publish to a real broker or touch
    # real Redis in tests. Both fakes are inert and inspectable per test.
    from app.api import dependencies as deps

    queue = FakeTranscriptionQueue()
    captions_cache = FakeCaptionsCache()

    def override_queue() -> FakeTranscriptionQueue:
        return queue

    def override_captions_cache() -> FakeCaptionsCache:
        return captions_cache

    app.dependency_overrides[deps.get_transcription_queue] = override_queue
    app.dependency_overrides[deps.get_captions_cache] = override_captions_cache
    app.state.test_queue = queue  # type: ignore[attr-defined]
    app.state.test_captions_cache = captions_cache  # type: ignore[attr-defined]

    # Fake SMTP at seam boundary: capture instead of network.
    import app.core.mail as mail_module
    import app.services.auth_service as auth_service

    sent: list[dict] = []

    def fake_send(to: str, subject: str, body: str) -> None:
        sent.append({"to": to, "subject": subject, "body": body})

    # Fake SMTP at seam boundary: capture instead of network.
    monkeypatch.setattr(mail_module, "send_email", fake_send)
    # auth_service imported `mail` module object, so patching attribute works.
    assert auth_service.mail.send_email is fake_send
    app.state.test_outbox = sent  # type: ignore[attr-defined]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    await flush_rate_limits()
    await engine.dispose()


@pytest_asyncio.fixture
async def fake_queue(client) -> FakeTranscriptionQueue:
    """The recording queue installed for every test by the client fixture."""
    return client._transport.app.state.test_queue  # type: ignore[union-attr]


@pytest_asyncio.fixture
async def fake_captions_cache(client) -> FakeCaptionsCache:
    """The in-memory caption cache installed for every test."""
    return client._transport.app.state.test_captions_cache  # type: ignore[union-attr]


@pytest_asyncio.fixture
async def fake_storage(client) -> AsyncGenerator[FakeStorage]:
    """Shared in-memory StorageClient seam fake with per-test isolation:
    installed before the test, removed after, so overrides and stored
    objects never leak across tests."""
    from app.api import dependencies as deps

    fake = FakeStorage()

    async def override_storage():  # type: ignore[no-untyped-def]
        yield fake

    app = client._transport.app  # type: ignore[union-attr]
    app.dependency_overrides[deps.get_storage_client] = override_storage
    try:
        yield fake
    finally:
        app.dependency_overrides.pop(deps.get_storage_client, None)
