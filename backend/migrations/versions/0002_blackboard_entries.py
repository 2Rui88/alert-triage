"""Phase 2 indexes for append-only multi-agent blackboard entries."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

VERSION = "0002_blackboard_entries"
DESCRIPTION = "Create Phase 2 blackboard_entries query indexes"


async def upgrade(db: Any) -> None:
    collection = db.blackboard_entries
    await collection.create_index(
        [("tenant_id", 1), ("run_id", 1), ("created_at", 1)],
        name="ix_blackboard_tenant_run_created",
    )
    await collection.create_index(
        [("tenant_id", 1), ("incident_id", 1), ("created_at", 1)],
        name="ix_blackboard_tenant_incident_created",
    )


async def downgrade(db: Any) -> None:
    collection = db.blackboard_entries
    for index_name in ("ix_blackboard_tenant_run_created", "ix_blackboard_tenant_incident_created"):
        with suppress(Exception):
            await collection.drop_index(index_name)
