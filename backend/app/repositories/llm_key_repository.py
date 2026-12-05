import uuid
from datetime import UTC, datetime

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm_key import LlmApiKey, LlmKeyDailyUsage, LlmProvider


class LlmKeyRepository:
    async def get_by_id(self, db: AsyncSession, key_id: str) -> LlmApiKey | None:
        try:
            uid = uuid.UUID(key_id)
        except ValueError:
            return None
        result = await db.execute(select(LlmApiKey).where(LlmApiKey.id == uid))
        return result.scalars().first()

    async def list_all(self, db: AsyncSession) -> list[LlmApiKey]:
        result = await db.execute(select(LlmApiKey).order_by(LlmApiKey.created_at))
        return list(result.scalars().all())

    async def create(self, db: AsyncSession, key: LlmApiKey) -> LlmApiKey:
        db.add(key)
        await db.flush()
        await db.refresh(key)
        return key

    async def delete(self, db: AsyncSession, key: LlmApiKey) -> None:
        await db.delete(key)
        await db.flush()

    async def candidates(
        self, db: AsyncSession, provider: LlmProvider
    ) -> list[tuple[LlmApiKey, int]]:
        """Active keys in LRU order, each with today's attempted-call count.

        The count comes from the atomic daily counter (ticket 02), not the
        usage log: the log is an audit trail and cannot enforce a quota
        without racing two concurrent callers.
        """
        today = datetime.now(UTC).date()
        attempted_today = func.coalesce(LlmKeyDailyUsage.attempted, 0)
        stmt = (
            select(LlmApiKey, attempted_today)
            .outerjoin(
                LlmKeyDailyUsage,
                and_(
                    LlmKeyDailyUsage.key_id == LlmApiKey.id,
                    LlmKeyDailyUsage.day == today,
                ),
            )
            .where(LlmApiKey.provider == provider, LlmApiKey.is_active.is_(True))
            .order_by(
                LlmApiKey.last_used_at.asc().nullsfirst(),
                LlmApiKey.weight.desc(),
                LlmApiKey.created_at.asc(),
            )
        )
        result = await db.execute(stmt)
        return [(row[0], int(row[1])) for row in result.all()]

    async def reserve_quota(self, db: AsyncSession, key: LlmApiKey) -> bool:
        """Atomically claim one attempted call for today.

        A single conditional upsert is the whole concurrency story: the row
        lock serializes competing callers, and the ``WHERE attempted < quota``
        predicate makes the loser get no row instead of an overshoot. Returns
        False when the quota is already exhausted.
        """
        day = datetime.now(UTC).date()
        stmt = pg_insert(LlmKeyDailyUsage).values(
            key_id=key.id, day=day, attempted=1
        )
        update = {"attempted": LlmKeyDailyUsage.attempted + 1}
        if key.quota is None:
            stmt = stmt.on_conflict_do_update(
                index_elements=[LlmKeyDailyUsage.key_id, LlmKeyDailyUsage.day],
                set_=update,
            )
        else:
            stmt = stmt.on_conflict_do_update(
                index_elements=[LlmKeyDailyUsage.key_id, LlmKeyDailyUsage.day],
                set_=update,
                where=LlmKeyDailyUsage.attempted < key.quota,
            )
        result = await db.execute(stmt.returning(LlmKeyDailyUsage.attempted))
        return result.scalar_one_or_none() is not None


llm_key_repository = LlmKeyRepository()
