"""Session persistence adapters.

``MongoSessionRepository`` is the production adapter. It accepts either an
``AsyncIOMotorDatabase`` (collection ``sessions`` is selected automatically) or an
``AsyncIOMotorCollection``. Only the SHA-256 token hash is persisted; the raw bearer token
never reaches MongoDB.

The collection needs two indexes (also created by migration ``0001_initial_indexes``):
``ux_sessions_token_hash`` (unique) and ``ttl_sessions_expires_at`` (TTL on expires_at).
``ensure_indexes`` / ``ensure_session_indexes`` are idempotent and use the same names as the
migration, so bootstrap may call them safely even after migrations ran.

``InMemorySessionRepository`` is a small single-process double for unit tests and local
experiments only. It has no TTL reaper; ``AuthService`` still enforces ``expires_at`` on
every read.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from app.core.clock import ensure_utc
from app.domain.models import Session

SESSIONS_COLLECTION = "sessions"
SESSION_TOKEN_INDEX_NAME = "ux_sessions_token_hash"
SESSION_TTL_INDEX_NAME = "ttl_sessions_expires_at"


def _resolve_collection(source: Any) -> Any:
    """Return an async collection from either a database-like or collection-like object."""

    get_collection = getattr(source, "get_collection", None)
    if callable(get_collection):
        return get_collection(SESSIONS_COLLECTION)
    if hasattr(source, "list_collection_names"):
        return source[SESSIONS_COLLECTION]
    return source


async def ensure_session_indexes(collection_or_database: Any) -> None:
    """Idempotently create the session indexes (same names/options as the migration)."""

    collection = _resolve_collection(collection_or_database)
    await collection.create_index("token_hash", unique=True, name=SESSION_TOKEN_INDEX_NAME)
    await collection.create_index("expires_at", expireAfterSeconds=0, name=SESSION_TTL_INDEX_NAME)


def _to_document(session: Session) -> dict[str, Any]:
    document = session.model_dump(mode="python")
    document["_id"] = document.pop("id")
    return document


def _to_session(document: Mapping[str, Any] | None) -> Session | None:
    if document is None:
        return None
    data = dict(document)
    data["id"] = data.pop("_id")
    # Motor may return naive datetimes depending on the client's tz_aware setting.
    # Normalise to UTC-aware so expiry comparisons never raise TypeError.
    for field in ("created_at", "updated_at", "expires_at", "last_seen_at"):
        value = data.get(field)
        if isinstance(value, datetime):
            data[field] = ensure_utc(value)
    return Session.model_validate(data)


class MongoSessionRepository:
    """MongoDB-backed implementation of ``app.domain.ports.SessionRepository``."""

    def __init__(self, collection_or_database: Any) -> None:
        self._collection = _resolve_collection(collection_or_database)

    @property
    def collection(self) -> Any:
        return self._collection

    async def ensure_indexes(self) -> None:
        """Create the session indexes; safe to call repeatedly / alongside migrations."""

        await ensure_session_indexes(self._collection)

    async def create(self, session: Session) -> Session:
        await self._collection.insert_one(_to_document(session))
        return session

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        document = await self._collection.find_one({"token_hash": token_hash})
        return _to_session(document)

    async def update_last_seen(self, session_id: str, *, now: datetime) -> None:
        observed_at = ensure_utc(now)
        await self._collection.update_one(
            {"_id": session_id},
            {"$set": {"last_seen_at": observed_at, "updated_at": observed_at}},
        )

    async def delete_by_token_hash(self, token_hash: str) -> bool:
        result = await self._collection.delete_one({"token_hash": token_hash})
        return result.deleted_count == 1


class InMemorySessionRepository:
    """Test/local double for ``SessionRepository``. Not for production use."""

    def __init__(self) -> None:
        self._by_token_hash: dict[str, Session] = {}
        self._by_id: dict[str, str] = {}

    async def create(self, session: Session) -> Session:
        if session.token_hash in self._by_token_hash:
            raise ValueError("duplicate session token hash")
        stored = session.model_copy(deep=True)
        self._by_token_hash[session.token_hash] = stored
        self._by_id[session.id] = session.token_hash
        return stored.model_copy(deep=True)

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        stored = self._by_token_hash.get(token_hash)
        return stored.model_copy(deep=True) if stored is not None else None

    async def update_last_seen(self, session_id: str, *, now: datetime) -> None:
        token_hash = self._by_id.get(session_id)
        if token_hash is None:
            return
        current = self._by_token_hash[token_hash]
        observed_at = ensure_utc(now)
        self._by_token_hash[token_hash] = current.model_copy(
            update={"last_seen_at": observed_at, "updated_at": observed_at}
        )

    async def delete_by_token_hash(self, token_hash: str) -> bool:
        removed = self._by_token_hash.pop(token_hash, None)
        if removed is None:
            return False
        self._by_id.pop(removed.id, None)
        return True


__all__ = [
    "InMemorySessionRepository",
    "MongoSessionRepository",
    "SESSIONS_COLLECTION",
    "SESSION_TOKEN_INDEX_NAME",
    "SESSION_TTL_INDEX_NAME",
    "ensure_session_indexes",
]
