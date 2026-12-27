"""Redis connection lifecycle and a tiny health adapter.

Redis is never the source of truth for alerts, approvals, workflow state or evidence.
"""

from __future__ import annotations

from typing import Any

from redis.asyncio import Redis

from app.settings import Settings


class RedisConnection:
    def __init__(self, client: Redis[Any]) -> None:
        self.client = client
        self._closed = False

    @classmethod
    def from_settings(cls, settings: Settings) -> RedisConnection:
        client: Redis[Any] = Redis.from_url(
            settings.redis.url,
            socket_timeout=settings.redis.socket_timeout_seconds,
            socket_connect_timeout=settings.redis.socket_timeout_seconds,
            decode_responses=True,
        )
        return cls(client)

    async def ping(self) -> bool:
        return bool(await self.client.ping())

    async def close(self) -> None:
        if not self._closed:
            await self.client.aclose()
            self._closed = True
