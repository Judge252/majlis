from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.llm_key import LlmProvider, LlmUsageLog


class LlmUsageRepository:
    def add(self, db: AsyncSession, entry: LlmUsageLog) -> None:
        db.add(entry)

    async def list_recent(
        self,
        db: AsyncSession,
        *,
        limit: int,
        offset: int,
        provider: LlmProvider | None = None,
    ) -> list[LlmUsageLog]:
        stmt = select(LlmUsageLog)
        if provider is not None:
            stmt = stmt.where(LlmUsageLog.provider == provider)
        stmt = stmt.order_by(LlmUsageLog.created_at.desc(), LlmUsageLog.id.desc())
        stmt = stmt.limit(limit).offset(offset)
        result = await db.execute(stmt)
        return list(result.scalars().all())


llm_usage_repository = LlmUsageRepository()
