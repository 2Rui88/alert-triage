"""MongoDB connection lifecycle."""

from __future__ import annotations

from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.settings import Settings


class MongoConnection:
    """Owns the async MongoDB client and database handle."""

    def __init__(
        self,
        client: AsyncIOMotorClient[Any],
        db: AsyncIOMotorDatabase[Any],
    ) -> None:
        self.client = client
        self.db = db
        self._closed = False

    @classmethod
    def from_settings(cls, settings: Settings) -> MongoConnection:
        client: AsyncIOMotorClient[Any] = AsyncIOMotorClient(
            settings.mongo.uri,
            tz_aware=True,
            serverSelectionTimeoutMS=settings.mongo.server_selection_timeout_ms,
            connectTimeoutMS=settings.mongo.connect_timeout_ms,
            uuidRepresentation="standard",
        )
        return cls(client, client[settings.mongo.database])

    async def ping(self) -> bool:
        await self.client.admin.command("ping")
        return True

    async def close(self) -> None:
        if not self._closed:
            self.client.close()
            self._closed = True
