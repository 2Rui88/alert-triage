"""Initial indexes required for Phase 0/1 correctness.

Unique indexes are safety invariants, not optional query tuning:
- alerts: duplicate webhook delivery cannot create a second alert row
- incidents: at most one active incident per tenant/source/fingerprint
- workflow_runs: at most one run per dedupe key
- reports: at most one report per run
- notifications: at most one outbox row per dedupe key
- sessions: opaque token hashes are unique and expire automatically
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

VERSION = "0001_initial_indexes"
DESCRIPTION = "Create Phase 0/1 collections, unique constraints and query indexes"

INDEX_DEFINITIONS: dict[str, list[tuple[str, list[tuple[str, int]], dict[str, Any]]]] = {
    "alerts": [
        ("ux_alerts_tenant_alert_key", [("tenant_id", 1), ("alert_key", 1)], {"unique": True}),
        ("ix_alerts_tenant_incident", [("tenant_id", 1), ("incident_id", 1)], {}),
        (
            "ix_alerts_tenant_source_fingerprint",
            [("tenant_id", 1), ("source", 1), ("fingerprint", 1), ("status", 1)],
            {},
        ),
        ("ix_alerts_created_at", [("created_at", -1)], {}),
    ],
    "alert_payloads": [
        ("ux_alert_payloads_tenant_alert", [("tenant_id", 1), ("alert_id", 1)], {"unique": True}),
    ],
    "incidents": [
        (
            "ux_incidents_active_key",
            [("active_incident_key", 1)],
            {
                "unique": True,
                "partialFilterExpression": {"active_incident_key": {"$type": "string"}},
            },
        ),
        ("ux_incidents_tenant_number", [("tenant_id", 1), ("incident_number", 1)], {"unique": True}),
        ("ix_incidents_tenant_created", [("tenant_id", 1), ("created_at", -1)], {}),
        ("ix_incidents_tenant_status", [("tenant_id", 1), ("status", 1)], {}),
        (
            "ix_incidents_tenant_service_created",
            [("tenant_id", 1), ("service", 1), ("created_at", -1)],
            {},
        ),
    ],
    "workflow_runs": [
        (
            "ux_workflow_runs_tenant_dedupe",
            [("tenant_id", 1), ("dedupe_key", 1)],
            {"unique": True},
        ),
        ("ix_workflow_runs_claimable", [("status", 1), ("available_at", 1), ("created_at", 1)], {}),
        ("ix_workflow_runs_tenant_incident", [("tenant_id", 1), ("incident_id", 1)], {}),
        ("ix_workflow_runs_lease", [("status", 1), ("lease_expires_at", 1)], {}),
    ],
    "evidence": [
        ("ix_evidence_tenant_run", [("tenant_id", 1), ("run_id", 1), ("created_at", 1)], {}),
        (
            "ix_evidence_tenant_incident",
            [("tenant_id", 1), ("incident_id", 1), ("created_at", 1)],
            {},
        ),
        ("ix_evidence_invocation", [("tenant_id", 1), ("tool_invocation_id", 1)], {}),
    ],
    "tool_invocations": [
        (
            "ix_tool_invocations_tenant_run",
            [("tenant_id", 1), ("run_id", 1), ("created_at", 1)],
            {},
        ),
        (
            "ix_tool_invocations_tenant_incident",
            [("tenant_id", 1), ("incident_id", 1), ("created_at", 1)],
            {},
        ),
    ],
    "reports": [
        ("ux_reports_tenant_run", [("tenant_id", 1), ("run_id", 1)], {"unique": True}),
        (
            "ix_reports_tenant_incident",
            [("tenant_id", 1), ("incident_id", 1), ("created_at", -1)],
            {},
        ),
    ],
    "feedback": [
        (
            "ix_feedback_tenant_incident",
            [("tenant_id", 1), ("incident_id", 1), ("created_at", -1)],
            {},
        ),
    ],
    "notifications": [
        (
            "ux_notifications_tenant_dedupe",
            [("tenant_id", 1), ("dedupe_key", 1)],
            {"unique": True},
        ),
        ("ix_notifications_due", [("status", 1), ("next_attempt_at", 1)], {}),
        (
            "ix_notifications_tenant_channel",
            [("tenant_id", 1), ("channel", 1), ("created_at", -1)],
            {},
        ),
        ("ix_notifications_tenant_incident", [("tenant_id", 1), ("incident_id", 1)], {}),
        ("ix_notifications_sending_lease", [("status", 1), ("lease_expires_at", 1)], {}),
    ],
    "audit_logs": [
        (
            "ix_audit_tenant_incident_occurred",
            [("tenant_id", 1), ("incident_id", 1), ("occurred_at", 1)],
            {},
        ),
        ("ix_audit_tenant_occurred", [("tenant_id", 1), ("occurred_at", -1)], {}),
    ],
    "sessions": [
        ("ux_sessions_token_hash", [("token_hash", 1)], {"unique": True}),
        ("ttl_sessions_expires_at", [("expires_at", 1)], {"expireAfterSeconds": 0}),
    ],
}


async def upgrade(db: Any) -> None:
    for collection_name, definitions in INDEX_DEFINITIONS.items():
        collection = db[collection_name]
        for name, keys, options in definitions:
            await collection.create_index(keys, name=name, **options)


async def downgrade(db: Any) -> None:
    for collection_name, definitions in INDEX_DEFINITIONS.items():
        collection = db[collection_name]
        for name, _keys, _options in definitions:
            with suppress(Exception):
                await collection.drop_index(name)
