"""Permission-aware cache and bounded in-memory/Redis adapters."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.hashing import sha256_json, sha256_text
from app.domain.models import PrincipalSnapshot
from app.domain.ports import CachePort
from app.domain.tooling import ToolCallContext
from app.tools.registry import ToolSpec


@dataclass(frozen=True)
class CachedToolResult:
    payload: dict[str, Any]
    observed_at: datetime
    fresh_until: datetime
    stored_at: datetime


class InMemoryCache:
    """Process-local development/test cache; never stores authoritative state."""

    def __init__(self) -> None:
        self._values: dict[str, tuple[str, float | None]] = {}
        self._counters: dict[str, tuple[int, float]] = {}

    async def get(self, key: str) -> str | None:
        item = self._values.get(key)
        if item is None:
            return None
        value, expires = item
        if expires is not None and expires <= time.monotonic():
            self._values.pop(key, None)
            return None
        return value

    async def set(self, key: str, value: str, *, ttl_seconds: int) -> None:
        self._values[key] = (value, time.monotonic() + max(1, ttl_seconds))

    async def delete(self, key: str) -> None:
        self._values.pop(key, None)

    async def increment_window(self, key: str, *, window_seconds: int) -> int | None:
        now = time.monotonic()
        count, expires = self._counters.get(key, (0, now + window_seconds))
        if expires <= now:
            count, expires = 0, now + window_seconds
        count += 1
        self._counters[key] = (count, expires)
        return count


class RedisCache:
    def __init__(self, client: Any, *, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    async def get(self, key: str) -> str | None:
        return await self._client.get(self._key(key))

    async def set(self, key: str, value: str, *, ttl_seconds: int) -> None:
        await self._client.set(self._key(key), value, ex=max(1, ttl_seconds))

    async def delete(self, key: str) -> None:
        await self._client.delete(self._key(key))

    async def increment_window(self, key: str, *, window_seconds: int) -> int | None:
        full_key = self._key(key)
        value = int(await self._client.incr(full_key))
        if value == 1:
            await self._client.expire(full_key, max(1, window_seconds))
        return value


class ToolResultCache:
    def __init__(self, store: CachePort, *, prefix: str, stale_grace_seconds: int) -> None:
        self._store = store
        self._prefix = prefix
        self._stale_grace = stale_grace_seconds

    def key(self, context: ToolCallContext, spec: ToolSpec) -> str:
        actor = context.actor
        scope = {
            "roles": sorted(actor.roles),
            "permissions": sorted(actor.permissions),
            "allowed_services": sorted(actor.allowed_services)
            if actor.allowed_services is not None
            else None,
        }
        material = {
            "tenant": context.tenant_id,
            "scope": sha256_json(scope),
            "tool": spec.name,
            "version": spec.version,
            "arguments": context.arguments,
        }
        return f"{self._prefix}:{sha256_json(material)}"

    async def get(self, key: str, *, now: datetime) -> CachedToolResult | None:
        try:
            raw = await self._store.get(key)
        except Exception:
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return CachedToolResult(
                payload=data["payload"],
                observed_at=datetime.fromisoformat(data["observed_at"].replace("Z", "+00:00")),
                fresh_until=datetime.fromisoformat(data["fresh_until"].replace("Z", "+00:00")),
                stored_at=datetime.fromisoformat(data["stored_at"].replace("Z", "+00:00")),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None

    async def set(
        self,
        key: str,
        payload: dict[str, Any],
        *,
        observed_at: datetime,
        now: datetime,
        ttl_seconds: int,
    ) -> None:
        document = {
            "payload": payload,
            "observed_at": observed_at.astimezone(UTC).isoformat(),
            "fresh_until": (
                now.astimezone(UTC) + __import__("datetime").timedelta(seconds=ttl_seconds)
            ).isoformat(),
            "stored_at": now.astimezone(UTC).isoformat(),
        }
        try:
            await self._store.set(
                key,
                json.dumps(document, ensure_ascii=False, separators=(",", ":")),
                ttl_seconds=ttl_seconds + self._stale_grace,
            )
        except Exception:
            # Cache failure never turns a successful read into a failed investigation.
            return


def permission_scope_hash(actor: PrincipalSnapshot) -> str:
    return sha256_text(
        sha256_json(
            {
                "permissions": sorted(actor.permissions),
                "services": actor.allowed_services,
            }
        )
    )


__all__ = [
    "CachedToolResult",
    "InMemoryCache",
    "RedisCache",
    "ToolResultCache",
    "permission_scope_hash",
]
