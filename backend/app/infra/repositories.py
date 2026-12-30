"""MongoDB repository implementations for the Phase 0/1 domain.

Repositories accept an async Motor-like database. Tests use mongomock-motor. Documents use
``_id`` as the primary key; domain models expose ``id``. Append-only collections expose
no update/delete methods.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any, TypeVar

from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from app.core.errors import ConflictError, ValidationFailedError
from app.domain.enums import AlertStatus, IncidentStatus, NotificationChannel, WorkflowStatus
from app.domain.models import (
    Alert,
    AlertPayload,
    AuditLog,
    BlackboardEntry,
    DiagnosisReport,
    Evidence,
    Feedback,
    Incident,
    Notification,
    Session,
    ToolInvocation,
    WorkflowRun,
)

ModelT = TypeVar("ModelT", bound=BaseModel)


def _normalise(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {key: _normalise(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalise(item) for item in value]
    if isinstance(value, tuple):
        return [_normalise(item) for item in value]
    return value


def _to_document(model: BaseModel) -> dict[str, Any]:
    document = _normalise(model.model_dump(mode="python"))
    document["_id"] = document.pop("id")
    return document


def _from_document(model_type: type[ModelT], document: dict[str, Any] | None) -> ModelT | None:
    if document is None:
        return None
    data = dict(document)
    data["id"] = data.pop("_id")
    return model_type.model_validate(data)


def _updates_payload(changes: Mapping[str, Any], *, now: datetime) -> dict[str, Any]:
    protected = {"id", "_id", "tenant_id", "created_at", "updated_at", "version"}
    unknown_protected = protected.intersection(changes)
    if unknown_protected:
        raise ValueError(
            "Repository update cannot change protected fields: " + ", ".join(sorted(unknown_protected))
        )
    payload = {key: _normalise(value) for key, value in changes.items()}
    payload["updated_at"] = now
    return payload


def _encode_cursor(created_at: datetime, incident_id: str) -> str:
    raw = f"{created_at.astimezone(UTC).isoformat()}|{incident_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        timestamp, incident_id = raw.rsplit("|", 1)
        parsed = datetime.fromisoformat(timestamp)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        if not incident_id:
            raise ValueError("empty id")
        return parsed.astimezone(UTC), incident_id
    except Exception as exc:
        raise ValidationFailedError("Invalid pagination cursor") from exc


class MongoAlertRepository:
    def __init__(self, db: Any) -> None:
        self._alerts = db.alerts
        self._payloads = db.alert_payloads

    async def upsert_alert(self, alert: Alert, payload: AlertPayload) -> tuple[Alert, bool]:
        try:
            await self._alerts.insert_one(_to_document(alert))
            try:
                await self._payloads.insert_one(_to_document(payload))
            except Exception:
                await self._alerts.delete_one({"_id": alert.id})
                raise
            return alert, True
        except DuplicateKeyError:
            existing = await self.get_by_key(alert.tenant_id, alert.alert_key)
            if existing is None:
                raise
            updates: dict[str, Any] = {
                "last_received_at": alert.last_received_at,
                "updated_at": alert.updated_at,
            }
            if alert.status != existing.status:
                updates["status"] = alert.status.value
                if alert.status == AlertStatus.RESOLVED:
                    updates["resolved_at"] = alert.resolved_at or alert.updated_at
                elif alert.status == AlertStatus.FIRING:
                    updates["resolved_at"] = None
            result = await self._alerts.find_one_and_update(
                {"_id": existing.id},
                {"$set": _normalise(updates)},
                return_document=True,
            )
            stored = _from_document(Alert, result) or existing
            return stored, False

    async def get_by_id(self, tenant_id: str, alert_id: str) -> Alert | None:
        return _from_document(Alert, await self._alerts.find_one({"_id": alert_id, "tenant_id": tenant_id}))

    async def get_by_key(self, tenant_id: str, alert_key: str) -> Alert | None:
        return _from_document(
            Alert,
            await self._alerts.find_one({"tenant_id": tenant_id, "alert_key": alert_key}),
        )

    async def attach_to_incident(
        self, tenant_id: str, alert_id: str, incident_id: str, now: datetime
    ) -> Alert | None:
        document = await self._alerts.find_one_and_update(
            {"_id": alert_id, "tenant_id": tenant_id},
            {"$set": {"incident_id": incident_id, "updated_at": now}},
            return_document=True,
        )
        return _from_document(Alert, document)

    async def list_by_incident(self, tenant_id: str, incident_id: str) -> list[Alert]:
        cursor = self._alerts.find({"tenant_id": tenant_id, "incident_id": incident_id}).sort("created_at", 1)
        return [alert for doc in await cursor.to_list(length=None) if (alert := _from_document(Alert, doc))]

    async def count_firing_by_incident(self, tenant_id: str, incident_id: str) -> int:
        return int(
            await self._alerts.count_documents(
                {
                    "tenant_id": tenant_id,
                    "incident_id": incident_id,
                    "status": AlertStatus.FIRING.value,
                }
            )
        )

    async def get_payload(self, tenant_id: str, payload_id: str) -> AlertPayload | None:
        return _from_document(
            AlertPayload,
            await self._payloads.find_one({"_id": payload_id, "tenant_id": tenant_id}),
        )


class MongoIncidentRepository:
    def __init__(self, db: Any) -> None:
        self._incidents = db.incidents

    async def create_if_active_absent(self, incident: Incident) -> tuple[Incident, bool]:
        key = incident.active_incident_key
        if key is None:
            raise ValueError("active incident creation requires active_incident_key")
        try:
            await self._incidents.insert_one(_to_document(incident))
            return incident, True
        except DuplicateKeyError:
            existing = await self.find_active_by_key(incident.tenant_id, key)
            if existing is None:
                raise
            return existing, False

    async def insert(self, incident: Incident) -> Incident:
        try:
            await self._incidents.insert_one(_to_document(incident))
        except DuplicateKeyError as exc:
            raise ConflictError("Incident conflicts with an existing unique key") from exc
        return incident

    async def get_by_id(self, tenant_id: str, incident_id: str) -> Incident | None:
        return _from_document(
            Incident,
            await self._incidents.find_one({"_id": incident_id, "tenant_id": tenant_id}),
        )

    async def find_active_by_key(self, tenant_id: str, active_incident_key: str) -> Incident | None:
        return _from_document(
            Incident,
            await self._incidents.find_one(
                {"tenant_id": tenant_id, "active_incident_key": active_incident_key}
            ),
        )

    async def add_alert(
        self,
        tenant_id: str,
        incident_id: str,
        alert_id: str,
        alert_status: str,
        now: datetime,
    ) -> Incident | None:
        fields: dict[str, Any] = {
            "last_seen_at": now,
            "updated_at": now,
        }
        if alert_status == AlertStatus.FIRING.value:
            fields["alert_state"] = AlertStatus.FIRING.value
        document = await self._incidents.find_one_and_update(
            {
                "_id": incident_id,
                "tenant_id": tenant_id,
                "alert_ids": {"$ne": alert_id},
            },
            {
                "$addToSet": {"alert_ids": alert_id},
                "$inc": {"alert_count": 1, "version": 1},
                "$set": fields,
            },
            return_document=True,
        )
        if document is not None:
            if document.get("primary_alert_id") is None:
                updated = await self._incidents.find_one_and_update(
                    {
                        "_id": incident_id,
                        "tenant_id": tenant_id,
                        "$or": [
                            {"primary_alert_id": None},
                            {"primary_alert_id": {"$exists": False}},
                        ],
                    },
                    {"$set": {"primary_alert_id": alert_id}},
                    return_document=True,
                )
                if updated is not None:
                    document = updated
            return _from_document(Incident, document)
        return await self.get_by_id(tenant_id, incident_id)

    async def mark_all_alerts_resolved(
        self, tenant_id: str, incident_id: str, now: datetime
    ) -> Incident | None:
        document = await self._incidents.find_one_and_update(
            {"_id": incident_id, "tenant_id": tenant_id},
            {
                "$set": {
                    "alert_state": AlertStatus.RESOLVED.value,
                    "last_alert_resolved_at": now,
                    "active_incident_key": None,
                    "updated_at": now,
                },
                "$inc": {"version": 1},
            },
            return_document=True,
        )
        return _from_document(Incident, document)

    async def update(
        self,
        tenant_id: str,
        incident_id: str,
        *,
        expected_version: int,
        changes: Mapping[str, Any],
        now: datetime,
    ) -> Incident | None:
        payload = _updates_payload(changes, now=now)
        document = await self._incidents.find_one_and_update(
            {"_id": incident_id, "tenant_id": tenant_id, "version": expected_version},
            {"$set": payload, "$inc": {"version": 1}},
            return_document=True,
        )
        return _from_document(Incident, document)

    async def list_for_tenant(
        self,
        tenant_id: str,
        *,
        allowed_services: Sequence[str] | None,
        limit: int,
        cursor: str | None = None,
        status: str | None = None,
        service: str | None = None,
        environment: str | None = None,
        severity: str | None = None,
    ) -> tuple[list[Incident], str | None]:
        query: dict[str, Any] = {"tenant_id": tenant_id}
        if allowed_services is not None:
            query["service"] = {"$in": list(allowed_services)}
        if status:
            query["status"] = _normalise(status)
        if service:
            if allowed_services is not None and service not in allowed_services:
                return [], None
            query["service"] = service
        if environment:
            query["environment"] = environment
        if severity:
            query["severity"] = severity
        if cursor:
            cursor_time, cursor_id = _decode_cursor(cursor)
            query["$or"] = [
                {"created_at": {"$lt": cursor_time}},
                {"created_at": cursor_time, "_id": {"$lt": cursor_id}},
            ]
        cursor_obj = self._incidents.find(query).sort([("created_at", -1), ("_id", -1)]).limit(limit + 1)
        documents = await cursor_obj.to_list(length=limit + 1)
        has_more = len(documents) > limit
        page = documents[:limit]
        items = [incident for doc in page if (incident := _from_document(Incident, doc))]
        next_cursor: str | None = None
        if has_more and items:
            last = items[-1]
            next_cursor = _encode_cursor(last.created_at, last.id)
        return items, next_cursor

    async def list_all_for_tenant(self, tenant_id: str) -> list[Incident]:
        documents = (
            await self._incidents.find({"tenant_id": tenant_id})
            .sort([("created_at", -1), ("_id", -1)])
            .to_list(length=None)
        )
        return [incident for doc in documents if (incident := _from_document(Incident, doc))]


class MongoWorkflowRunRepository:
    def __init__(self, db: Any) -> None:
        self._runs = db.workflow_runs

    async def create_if_absent(self, run: WorkflowRun) -> tuple[WorkflowRun, bool]:
        try:
            await self._runs.insert_one(_to_document(run))
            return run, True
        except DuplicateKeyError:
            existing = await self.get_by_dedupe_key(run.tenant_id, run.dedupe_key)
            if existing is None:
                raise
            return existing, False

    async def get_by_id(self, tenant_id: str, run_id: str) -> WorkflowRun | None:
        return _from_document(WorkflowRun, await self._runs.find_one({"_id": run_id, "tenant_id": tenant_id}))

    async def get_by_dedupe_key(self, tenant_id: str, dedupe_key: str) -> WorkflowRun | None:
        return _from_document(
            WorkflowRun,
            await self._runs.find_one({"tenant_id": tenant_id, "dedupe_key": dedupe_key}),
        )

    async def claim_next(
        self,
        worker_id: str,
        *,
        now: datetime,
        lease_seconds: int,
        max_attempts: int,
    ) -> WorkflowRun | None:
        lease_until = now + timedelta(seconds=lease_seconds)
        query = {
            "$and": [
                {"attempt": {"$lt": max_attempts}},
                {
                    "$or": [
                        {
                            "status": WorkflowStatus.QUEUED.value,
                            "$or": [
                                {"available_at": None},
                                {"available_at": {"$lte": now}},
                            ],
                        },
                        {
                            "status": WorkflowStatus.RUNNING.value,
                            "lease_expires_at": {"$lt": now},
                        },
                    ]
                },
            ]
        }
        document = await self._runs.find_one_and_update(
            query,
            {
                "$set": {
                    "status": WorkflowStatus.RUNNING.value,
                    "lease_owner": worker_id,
                    "lease_expires_at": lease_until,
                    "started_at": now,
                    "updated_at": now,
                },
                "$inc": {"attempt": 1, "lease_epoch": 1, "version": 1},
            },
            sort=[("available_at", 1), ("created_at", 1)],
            return_document=True,
        )
        return _from_document(WorkflowRun, document)

    async def renew_lease(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_epoch: int,
        new_expires_at: datetime,
        now: datetime,
    ) -> bool:
        result = await self._runs.update_one(
            {
                "_id": run_id,
                "lease_owner": worker_id,
                "lease_epoch": lease_epoch,
                "status": WorkflowStatus.RUNNING.value,
            },
            {
                "$set": {"lease_expires_at": new_expires_at, "updated_at": now},
                "$inc": {"version": 1},
            },
        )
        return result.modified_count == 1

    async def update_owned(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_epoch: int,
        changes: Mapping[str, Any],
        now: datetime,
    ) -> WorkflowRun | None:
        payload = _updates_payload(changes, now=now)
        document = await self._runs.find_one_and_update(
            {
                "_id": run_id,
                "lease_owner": worker_id,
                "lease_epoch": lease_epoch,
                "status": WorkflowStatus.RUNNING.value,
            },
            {"$set": payload, "$inc": {"version": 1}},
            return_document=True,
        )
        return _from_document(WorkflowRun, document)

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 50
    ) -> list[WorkflowRun]:
        documents = (
            await self._runs.find({"tenant_id": tenant_id, "incident_id": incident_id})
            .sort([("created_at", -1), ("_id", -1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [run for doc in documents if (run := _from_document(WorkflowRun, doc))]

    async def fail_exhausted(self, *, now: datetime, max_attempts: int) -> list[WorkflowRun]:
        """Fail expired/queued runs whose durable attempt budget is already consumed."""
        failed: list[WorkflowRun] = []
        while True:
            document = await self._runs.find_one_and_update(
                {
                    "attempt": {"$gte": max_attempts},
                    "$or": [
                        {"status": WorkflowStatus.QUEUED.value},
                        {
                            "status": WorkflowStatus.RUNNING.value,
                            "lease_expires_at": {"$lt": now},
                        },
                    ],
                },
                {
                    "$set": {
                        "status": WorkflowStatus.FAILED.value,
                        "stop_reason": "retry_exhausted",
                        "error_code": "WORKFLOW_RETRY_EXHAUSTED",
                        "error_message": "调查在有限重试后仍未完成",
                        "finished_at": now,
                        "lease_owner": None,
                        "lease_expires_at": None,
                        "updated_at": now,
                    },
                    "$inc": {"version": 1},
                },
                return_document=True,
            )
            if document is None:
                break
            if run := _from_document(WorkflowRun, document):
                failed.append(run)
        return failed


class MongoEvidenceRepository:
    def __init__(self, db: Any) -> None:
        self._evidence = db.evidence

    async def append(self, evidence: Evidence) -> Evidence:
        await self._evidence.insert_one(_to_document(evidence))
        return evidence

    async def get_by_id(self, tenant_id: str, evidence_id: str) -> Evidence | None:
        return _from_document(
            Evidence, await self._evidence.find_one({"_id": evidence_id, "tenant_id": tenant_id})
        )

    async def get_by_ids(self, tenant_id: str, evidence_ids: Sequence[str]) -> list[Evidence]:
        if not evidence_ids:
            return []
        documents = await self._evidence.find(
            {"tenant_id": tenant_id, "_id": {"$in": list(evidence_ids)}}
        ).to_list(length=None)
        by_id = {
            evidence.id: evidence
            for document in documents
            if (evidence := _from_document(Evidence, document))
        }
        return [by_id[evidence_id] for evidence_id in evidence_ids if evidence_id in by_id]

    async def list_by_run(self, tenant_id: str, run_id: str) -> list[Evidence]:
        documents = (
            await self._evidence.find({"tenant_id": tenant_id, "run_id": run_id})
            .sort([("created_at", 1), ("_id", 1)])
            .to_list(length=None)
        )
        return [evidence for doc in documents if (evidence := _from_document(Evidence, doc))]

    async def list_by_incident(self, tenant_id: str, incident_id: str) -> list[Evidence]:
        documents = (
            await self._evidence.find({"tenant_id": tenant_id, "incident_id": incident_id})
            .sort([("created_at", 1), ("_id", 1)])
            .to_list(length=None)
        )
        return [evidence for doc in documents if (evidence := _from_document(Evidence, doc))]


class MongoToolInvocationRepository:
    def __init__(self, db: Any) -> None:
        self._invocations = db.tool_invocations

    async def append(self, invocation: ToolInvocation) -> ToolInvocation:
        await self._invocations.insert_one(_to_document(invocation))
        return invocation

    async def list_by_run(self, tenant_id: str, run_id: str, *, limit: int = 200) -> list[ToolInvocation]:
        documents = (
            await self._invocations.find({"tenant_id": tenant_id, "run_id": run_id})
            .sort([("created_at", 1), ("_id", 1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [invocation for doc in documents if (invocation := _from_document(ToolInvocation, doc))]

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 500
    ) -> list[ToolInvocation]:
        documents = (
            await self._invocations.find({"tenant_id": tenant_id, "incident_id": incident_id})
            .sort([("created_at", 1), ("_id", 1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [invocation for doc in documents if (invocation := _from_document(ToolInvocation, doc))]


class MongoReportRepository:
    def __init__(self, db: Any) -> None:
        self._reports = db.reports

    async def insert_if_absent(self, report: DiagnosisReport) -> tuple[DiagnosisReport, bool]:
        try:
            await self._reports.insert_one(_to_document(report))
            return report, True
        except DuplicateKeyError:
            existing = await self.get_by_run_id(report.tenant_id, report.run_id)
            if existing is None:
                raise
            return existing, False

    async def get_by_id(self, tenant_id: str, report_id: str) -> DiagnosisReport | None:
        return _from_document(
            DiagnosisReport,
            await self._reports.find_one({"_id": report_id, "tenant_id": tenant_id}),
        )

    async def get_by_run_id(self, tenant_id: str, run_id: str) -> DiagnosisReport | None:
        return _from_document(
            DiagnosisReport,
            await self._reports.find_one({"tenant_id": tenant_id, "run_id": run_id}),
        )

    async def get_latest_by_incident(self, tenant_id: str, incident_id: str) -> DiagnosisReport | None:
        document = await self._reports.find_one(
            {"tenant_id": tenant_id, "incident_id": incident_id},
            sort=[("created_at", -1), ("_id", -1)],
        )
        return _from_document(DiagnosisReport, document)

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 50
    ) -> list[DiagnosisReport]:
        documents = (
            await self._reports.find({"tenant_id": tenant_id, "incident_id": incident_id})
            .sort([("created_at", -1), ("_id", -1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [report for doc in documents if (report := _from_document(DiagnosisReport, doc))]


class MongoFeedbackRepository:
    def __init__(self, db: Any) -> None:
        self._feedback = db.feedback

    async def append(self, feedback: Feedback) -> Feedback:
        await self._feedback.insert_one(_to_document(feedback))
        return feedback

    async def list_by_incident(self, tenant_id: str, incident_id: str, *, limit: int = 100) -> list[Feedback]:
        documents = (
            await self._feedback.find({"tenant_id": tenant_id, "incident_id": incident_id})
            .sort([("created_at", -1), ("_id", -1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [item for doc in documents if (item := _from_document(Feedback, doc))]


class MongoNotificationRepository:
    def __init__(self, db: Any) -> None:
        self._notifications = db.notifications

    async def create_if_absent(self, notification: Notification) -> tuple[Notification, bool]:
        try:
            await self._notifications.insert_one(_to_document(notification))
            return notification, True
        except DuplicateKeyError:
            existing = _from_document(
                Notification,
                await self._notifications.find_one(
                    {"tenant_id": notification.tenant_id, "dedupe_key": notification.dedupe_key}
                ),
            )
            if existing is None:
                raise
            return existing, False

    async def get_by_id(self, tenant_id: str, notification_id: str) -> Notification | None:
        return _from_document(
            Notification,
            await self._notifications.find_one({"_id": notification_id, "tenant_id": tenant_id}),
        )

    async def claim_due(
        self,
        *,
        now: datetime,
        lease_until: datetime,
        limit: int,
    ) -> list[Notification]:
        claimed: list[Notification] = []
        for _ in range(limit):
            document = await self._notifications.find_one_and_update(
                {
                    "$or": [
                        {
                            "status": "pending",
                            "$or": [
                                {"next_attempt_at": None},
                                {"next_attempt_at": {"$lte": now}},
                            ],
                        },
                        {"status": "sending", "lease_expires_at": {"$lt": now}},
                    ]
                },
                {
                    "$set": {
                        "status": "sending",
                        "lease_expires_at": lease_until,
                        "updated_at": now,
                    },
                    "$inc": {"attempts": 1},
                },
                sort=[("next_attempt_at", 1), ("created_at", 1)],
                return_document=True,
            )
            if document is None:
                break
            notification = _from_document(Notification, document)
            if notification is not None:
                claimed.append(notification)
        return claimed

    async def mark_sent(self, notification_id: str, *, now: datetime) -> Notification | None:
        document = await self._notifications.find_one_and_update(
            {"_id": notification_id},
            {
                "$set": {
                    "status": "sent",
                    "sent_at": now,
                    "last_error": None,
                    "lease_expires_at": None,
                    "updated_at": now,
                }
            },
            return_document=True,
        )
        return _from_document(Notification, document)

    async def mark_failed(
        self,
        notification_id: str,
        *,
        error: str,
        next_attempt_at: datetime | None,
        now: datetime,
    ) -> Notification | None:
        fields: dict[str, Any] = {
            "last_error": error[:1000],
            "lease_expires_at": None,
            "updated_at": now,
        }
        if next_attempt_at is None:
            fields["status"] = "dead_letter"
            fields["next_attempt_at"] = None
        else:
            fields["status"] = "pending"
            fields["next_attempt_at"] = next_attempt_at
        document = await self._notifications.find_one_and_update(
            {"_id": notification_id}, {"$set": fields}, return_document=True
        )
        return _from_document(Notification, document)

    async def list_recent(
        self,
        tenant_id: str,
        *,
        channel: NotificationChannel,
        limit: int,
    ) -> list[Notification]:
        documents = (
            await self._notifications.find({"tenant_id": tenant_id, "channel": channel.value})
            .sort([("created_at", -1), ("_id", -1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [notification for doc in documents if (notification := _from_document(Notification, doc))]

    async def mark_read(
        self,
        tenant_id: str,
        notification_id: str,
        *,
        user_id: str,
        now: datetime,
    ) -> Notification | None:
        document = await self._notifications.find_one_and_update(
            {"_id": notification_id, "tenant_id": tenant_id},
            {"$addToSet": {"read_by": user_id}, "$set": {"updated_at": now}},
            return_document=True,
        )
        return _from_document(Notification, document)


class MongoAuditRepository:
    def __init__(self, db: Any) -> None:
        self._audit = db.audit_logs

    async def append(self, entry: AuditLog) -> AuditLog:
        await self._audit.insert_one(_to_document(entry))
        return entry

    async def list_by_incident(self, tenant_id: str, incident_id: str, *, limit: int = 500) -> list[AuditLog]:
        documents = (
            await self._audit.find({"tenant_id": tenant_id, "incident_id": incident_id})
            .sort([("occurred_at", 1), ("_id", 1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [entry for doc in documents if (entry := _from_document(AuditLog, doc))]


class MongoSessionRepository:
    def __init__(self, db: Any) -> None:
        self._sessions = db.sessions

    async def create(self, session: Session) -> Session:
        await self._sessions.insert_one(_to_document(session))
        return session

    async def get_by_token_hash(self, token_hash: str) -> Session | None:
        return _from_document(Session, await self._sessions.find_one({"token_hash": token_hash}))

    async def update_last_seen(self, session_id: str, *, now: datetime) -> None:
        await self._sessions.update_one(
            {"_id": session_id}, {"$set": {"last_seen_at": now, "updated_at": now}}
        )

    async def delete_by_token_hash(self, token_hash: str) -> bool:
        result = await self._sessions.delete_one({"token_hash": token_hash})
        return result.deleted_count == 1


class MongoBlackboardRepository:
    def __init__(self, db: Any) -> None:
        self._entries = db.blackboard_entries

    async def append(self, entry: BlackboardEntry) -> BlackboardEntry:
        await self._entries.insert_one(_to_document(entry))
        return entry

    async def append_many(self, entries: Sequence[BlackboardEntry]) -> list[BlackboardEntry]:
        if not entries:
            return []
        await self._entries.insert_many([_to_document(entry) for entry in entries])
        return list(entries)

    async def list_by_run(
        self, tenant_id: str, run_id: str, *, limit: int = 500
    ) -> list[BlackboardEntry]:
        documents = (
            await self._entries.find({"tenant_id": tenant_id, "run_id": run_id})
            .sort([("created_at", 1), ("_id", 1)])
            .limit(limit)
            .to_list(length=limit)
        )
        return [entry for doc in documents if (entry := _from_document(BlackboardEntry, doc))]


@dataclass(slots=True)
class RepositorySet:
    alerts: MongoAlertRepository
    incidents: MongoIncidentRepository
    workflow_runs: MongoWorkflowRunRepository
    evidence: MongoEvidenceRepository
    tool_invocations: MongoToolInvocationRepository
    reports: MongoReportRepository
    feedback: MongoFeedbackRepository
    notifications: MongoNotificationRepository
    audit: MongoAuditRepository
    sessions: MongoSessionRepository
    blackboard: MongoBlackboardRepository


def build_repositories(db: Any) -> RepositorySet:
    return RepositorySet(
        alerts=MongoAlertRepository(db),
        incidents=MongoIncidentRepository(db),
        workflow_runs=MongoWorkflowRunRepository(db),
        evidence=MongoEvidenceRepository(db),
        tool_invocations=MongoToolInvocationRepository(db),
        reports=MongoReportRepository(db),
        feedback=MongoFeedbackRepository(db),
        notifications=MongoNotificationRepository(db),
        audit=MongoAuditRepository(db),
        sessions=MongoSessionRepository(db),
        blackboard=MongoBlackboardRepository(db),
    )


__all__ = [
    "MongoAlertRepository",
    "MongoAuditRepository",
    "MongoBlackboardRepository",
    "MongoEvidenceRepository",
    "MongoFeedbackRepository",
    "MongoIncidentRepository",
    "MongoNotificationRepository",
    "MongoReportRepository",
    "MongoSessionRepository",
    "MongoToolInvocationRepository",
    "MongoWorkflowRunRepository",
    "RepositorySet",
    "build_repositories",
    "IncidentStatus",
]
