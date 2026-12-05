"""Caption cache seam (ticket 02).

Postgres is the source of truth. Redis holds the rendered JSON/WebVTT only;
the key includes ``lessons.captions_version`` so a teacher edit, a new upload
or a finished job makes every old key unreachable immediately. A best-effort
``DEL`` is only housekeeping — the TTL is the fallback, never correctness.
"""

from typing import Protocol

from redis import asyncio as aioredis

from app.core.rate_limit import get_redis


class CaptionsCache(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, ttl: int) -> None: ...

    async def delete(self, key: str) -> None: ...


class RedisCaptionsCache:
    def __init__(self, redis: aioredis.Redis | None = None) -> None:
        self._redis = redis

    @property
    def redis(self) -> aioredis.Redis:
        return self._redis or get_redis()

    async def get(self, key: str) -> str | None:
        value = await self.redis.get(key)
        return value if isinstance(value, str) else None

    async def set(self, key: str, value: str, ttl: int) -> None:
        await self.redis.set(key, value, ex=ttl)

    async def delete(self, key: str) -> None:
        await self.redis.delete(key)


def json_key(lesson_id: str, version: int) -> str:
    return f"mj:captions:v1:{lesson_id}:{version}:json"


def vtt_key(lesson_id: str, version: int) -> str:
    return f"mj:captions:v1:{lesson_id}:{version}:vtt"
