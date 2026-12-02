import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm_key import (
    ATTEMPTED_OUTCOMES,
    LlmApiKey,
    LlmProvider,
    LlmUsageLog,
)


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

        One indexed query: quota is counted from the usage log (attempted
        outcomes only), so there is no counter to drift out of sync. The UTC
        day boundary is explicit, not the database session's timezone.
        """
        utc_midnight = func.date_trunc(
            "day", func.now().op("AT TIME ZONE")("UTC")
        ).op("AT TIME ZONE")("UTC")
        attempted_today = func.count(LlmUsageLog.id).filter(
            LlmUsageLog.outcome.in_(tuple(ATTEMPTED_OUTCOMES)),
            LlmUsageLog.created_at >= utc_midnight,
        )
        stmt = (
            select(LlmApiKey, attempted_today)
            .where(LlmApiKey.provider == provider, LlmApiKey.is_active.is_(True))
            .outerjoin(LlmUsageLog, LlmUsageLog.key_id == LlmApiKey.id)
            .group_by(LlmApiKey.id)
            .order_by(
                LlmApiKey.last_used_at.asc().nullsfirst(),
                LlmApiKey.weight.desc(),
                LlmApiKey.created_at.asc(),
            )
        )
        result = await db.execute(stmt)
        return [(row[0], int(row[1])) for row in result.all()]


llm_key_repository = LlmKeyRepository()
