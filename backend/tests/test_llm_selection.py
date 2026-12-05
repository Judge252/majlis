"""Ticket 01: key selection at the vault seam.

Selection is least-recently-used, skips cooled-down and quota-exhausted keys,
and records every decision in the usage log. The provider and the master key
are faked; Postgres is real.
"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select, update

from app.models.llm_key import (
    LlmApiKey,
    LlmCallOutcome,
    LlmKeyDailyUsage,
    LlmProvider,
    LlmUsageLog,
)
from app.repositories.llm_key_repository import llm_key_repository
from app.services import llm_key_service
from tests.fakes import FakeProviderClient
from tests.helpers import create_llm_key, open_db_session


async def test_probe_rotates_by_least_recently_used_and_marks_every_attempt(
    client: AsyncClient,
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(secret="gsk_bbbb-2222")
    fake = FakeProviderClient()

    async with open_db_session() as db:
        first = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})
        second = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert first.ok and second.ok
    assert first.key_hint == "1111"
    assert second.key_hint == "2222"
    assert [key for _, key in fake.seen] == ["gsk_aaaa-1111", "gsk_bbbb-2222"]

    async with open_db_session() as db:
        keys = (await db.execute(select(LlmApiKey))).scalars().all()
        rows = (await db.execute(select(LlmUsageLog))).scalars().all()

    assert all(key.last_used_at is not None for key in keys)
    assert [row.outcome for row in rows] == [
        LlmCallOutcome.success,
        LlmCallOutcome.success,
    ]
    assert all(row.call_id == rows[0].call_id for row in rows[:1])


async def test_failing_key_is_cooled_down_and_the_skip_is_logged(
    client: AsyncClient,
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(secret="gsk_bbbb-2222")
    fake = FakeProviderClient(
        outcomes={"gsk_aaaa-1111": LlmCallOutcome.rate_limited}
    )

    async with open_db_session() as db:
        first = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert first.ok
    assert first.key_hint == "2222"

    async with open_db_session() as db:
        a = (
            await db.execute(
                select(LlmApiKey).where(LlmApiKey.key_hint == "1111")
            )
        ).scalar_one()
        assert a.cooldown_until is not None
        assert a.cooldown_until > datetime.now(UTC)

    healthy = FakeProviderClient()
    async with open_db_session() as db:
        second = await llm_key_service.probe(db, LlmProvider.groq, {"groq": healthy})

    assert second.ok
    assert second.key_hint == "2222"
    assert [key for _, key in healthy.seen] == ["gsk_bbbb-2222"]

    async with open_db_session() as db:
        rows = (await db.execute(select(LlmUsageLog))).scalars().all()

    assert LlmCallOutcome.rate_limited in [row.outcome for row in rows]
    skips = [row for row in rows if row.outcome == LlmCallOutcome.skipped_cooldown]
    assert len(skips) == 1
    assert skips[0].key_id is not None
    assert skips[0].latency_ms is None
    assert skips[0].error is None


async def test_quota_exhaustion_skips_the_key_and_skips_do_not_consume_quota(
    client: AsyncClient,
) -> None:
    await create_llm_key(
        secret="gsk_aaaa-1111",
        quota=1,
        last_used_at=datetime.now(UTC) - timedelta(hours=1),
    )
    await create_llm_key(
        secret="gsk_bbbb-2222",
        last_used_at=datetime.now(UTC) - timedelta(minutes=1),
    )

    fake = FakeProviderClient()
    old = datetime.now(UTC) - timedelta(hours=2)
    async with open_db_session() as db:
        first = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})
        # Put A back at the head of the LRU queue; a skip must not refresh it.
        await db.execute(
            update(LlmApiKey).where(LlmApiKey.key_hint == "1111").values(last_used_at=old)
        )
        await db.commit()
        second = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})
        await db.execute(
            update(LlmApiKey).where(LlmApiKey.key_hint == "1111").values(last_used_at=old)
        )
        await db.commit()
        third = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert [r.key_hint for r in (first, second, third)] == ["1111", "2222", "2222"]

    async with open_db_session() as db:
        rows = (await db.execute(select(LlmUsageLog))).scalars().all()

    skips = [row for row in rows if row.outcome == LlmCallOutcome.skipped_quota]
    assert len(skips) == 2
    assert all(row.key_id is not None for row in skips)
    assert len([row for row in rows if row.outcome == LlmCallOutcome.success]) == 3


async def test_daily_quota_reservation_is_atomic(client: AsyncClient) -> None:
    """The counter, not the audit log, owns the quota decision (ticket 02).

    Two callers that both read "0 of 1 used" cannot both pass: the conditional
    upsert gives exactly one a row and the other nothing.
    """
    await create_llm_key(secret="gsk_aaaa-1111", quota=1)

    async with open_db_session() as db:
        candidates = await llm_key_repository.candidates(db, LlmProvider.groq)
        key = candidates[0][0]
        assert candidates[0][1] == 0
        assert await llm_key_repository.reserve_quota(db, key)
        await db.commit()

    async with open_db_session() as db:
        candidates = await llm_key_repository.candidates(db, LlmProvider.groq)
        assert candidates[0][1] == 1
        assert not await llm_key_repository.reserve_quota(db, candidates[0][0])
        await db.rollback()

    async with open_db_session() as db:
        usage = (await db.execute(select(LlmKeyDailyUsage))).scalars().all()
        assert len(usage) == 1
        assert usage[0].attempted == 1


async def test_disabled_key_is_never_considered(client: AsyncClient) -> None:
    await create_llm_key(secret="gsk_aaaa-1111", is_active=False)
    await create_llm_key(secret="gsk_bbbb-2222")

    fake = FakeProviderClient()
    async with open_db_session() as db:
        result = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert result.key_hint == "2222"
    assert fake.seen == [("llama-3.3-70b-versatile", "gsk_bbbb-2222")]

    async with open_db_session() as db:
        rows = (await db.execute(select(LlmUsageLog))).scalars().all()

    assert len(rows) == 1


async def test_client_error_disables_the_bad_key_until_an_admin_reviews_it(
    client: AsyncClient,
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(secret="gsk_bbbb-2222")
    fake = FakeProviderClient(
        outcomes={"gsk_aaaa-1111": LlmCallOutcome.client_error}
    )

    async with open_db_session() as db:
        result = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert result.ok and result.key_hint == "2222"

    async with open_db_session() as db:
        a = (
            await db.execute(select(LlmApiKey).where(LlmApiKey.key_hint == "1111"))
        ).scalar_one()
        assert a.is_active is False
        assert a.cooldown_until is None


async def test_network_error_cools_the_key_down(client: AsyncClient) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(secret="gsk_bbbb-2222")
    fake = FakeProviderClient(
        outcomes={"gsk_aaaa-1111": LlmCallOutcome.network_error}
    )

    async with open_db_session() as db:
        await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    async with open_db_session() as db:
        a = (
            await db.execute(select(LlmApiKey).where(LlmApiKey.key_hint == "1111"))
        ).scalar_one()
        assert a.cooldown_until is not None
        assert a.cooldown_until > datetime.now(UTC)


async def test_weight_breaks_ties_between_equally_fresh_keys(client: AsyncClient) -> None:
    await create_llm_key(secret="gsk_aaaa-1111", weight=1)
    await create_llm_key(secret="gsk_bbbb-2222", weight=3)

    fake = FakeProviderClient()
    async with open_db_session() as db:
        result = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert result.key_hint == "2222"


async def test_no_usable_key_raises_the_busy_error(client: AsyncClient) -> None:
    import pytest

    with pytest.raises(llm_key_service.LlmUnavailable) as exc:
        async with open_db_session() as db:
            await llm_key_service.probe(db, LlmProvider.groq, {"groq": FakeProviderClient()})

    assert exc.value.message == "All AI provider keys are exhausted or disabled."


async def test_each_failed_attempt_gets_its_own_last_used_timestamp(
    client: AsyncClient,
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(secret="gsk_bbbb-2222")
    await create_llm_key(secret="gsk_cccc-3333")
    fake = FakeProviderClient(
        outcomes={
            "gsk_aaaa-1111": LlmCallOutcome.rate_limited,
            "gsk_bbbb-2222": LlmCallOutcome.rate_limited,
        }
    )

    async with open_db_session() as db:
        result = await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert result.ok and result.key_hint == "3333"

    async with open_db_session() as db:
        keys = (await db.execute(select(LlmApiKey))).scalars().all()

    by_hint = {key.key_hint: key for key in keys}
    first, second = by_hint["1111"], by_hint["2222"]
    assert first.last_used_at is not None and second.last_used_at is not None
    assert first.cooldown_until is not None and second.cooldown_until is not None
    assert first.last_used_at < second.last_used_at
    assert first.cooldown_until < second.cooldown_until


async def test_probe_uses_the_configured_max_token_budget(client: AsyncClient) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    fake = FakeProviderClient()

    async with open_db_session() as db:
        await llm_key_service.probe(db, LlmProvider.groq, {"groq": fake})

    assert fake.ops[0].max_tokens == 8


async def test_model_and_provider_are_data_not_code(client: AsyncClient) -> None:
    await create_llm_key(
        secret="gemini_secret1234",
        provider=LlmProvider.gemini,
        model="a-model-added-without-a-deploy",
    )
    fake = FakeProviderClient()

    async with open_db_session() as db:
        result = await llm_key_service.probe(db, LlmProvider.gemini, {"gemini": fake})

    assert result.ok
    assert fake.seen == [("a-model-added-without-a-deploy", "gemini_secret1234")]
