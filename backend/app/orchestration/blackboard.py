"""Append-only shared blackboard projection, redaction boundary, and persistence helper."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from app.core.clock import Clock
from app.core.ids import new_id
from app.core.redaction_hooks import RedactionBoundary, RedactionContext, RedactionHookPipeline
from app.domain.enums import BlackboardEntryType
from app.domain.models import BlackboardEntry
from app.domain.ports import BlackboardRepository


def build_blackboard_entry(
    *,
    tenant_id: str,
    incident_id: str,
    run_id: str,
    author_role: str,
    entry_type: BlackboardEntryType,
    content: str,
    clock: Clock,
    task_id: str | None = None,
    structured_data: dict[str, Any] | None = None,
    evidence_ids: Sequence[str] = (),
    supersedes_id: str | None = None,
    redaction_hooks: RedactionHookPipeline | None = None,
) -> BlackboardEntry:
    """Create an immutable, redacted blackboard entry."""
    safe_content = content
    safe_data = dict(structured_data or {})
    if redaction_hooks is not None:
        ctx = RedactionContext(
            boundary=RedactionBoundary.BEFORE_BLACKBOARD_APPEND,
            tenant_id=tenant_id,
            role=author_role,
            source=task_id or author_role,
        )
        safe_content = str(
            redaction_hooks.apply(RedactionBoundary.BEFORE_BLACKBOARD_APPEND, safe_content, context=ctx)
        )
        safe_data = dict(
            redaction_hooks.apply(RedactionBoundary.BEFORE_BLACKBOARD_APPEND, safe_data, context=ctx)
        )
    return BlackboardEntry(
        id=new_id("bb"),
        tenant_id=tenant_id,
        incident_id=incident_id,
        run_id=run_id,
        task_id=task_id,
        author_role=author_role,
        type=entry_type,
        content=safe_content[:1200],
        structured_data=safe_data,
        evidence_ids=list(dict.fromkeys(evidence_ids)),
        supersedes_id=supersedes_id,
        created_at=clock.now(),
    )


async def persist_blackboard_entries(
    repository: BlackboardRepository | None,
    entries: Sequence[BlackboardEntry],
) -> None:
    if repository is None or not entries:
        return
    await repository.append_many(entries)


def project_blackboard_view(
    entries: Iterable[dict[str, Any] | BlackboardEntry],
    *,
    task_id: str | None = None,
    include_superseded: bool = False,
    max_entries: int = 30,
) -> list[dict[str, Any]]:
    """Project a compact, role/task-scoped view of the append-only blackboard.

    - Superseded entries are folded out by default so models focus on active findings
      while retaining auditability in storage.
    - Conflict and validation entries are always preserved for supervisor/repair visibility.
    - When ``task_id`` is provided, entries are scoped to that subtask plus global
      supervisor/conflict/validation entries so experts are not flooded by sibling details.
    """
    normalized: list[dict[str, Any]] = [
        item.model_dump(mode="json") if isinstance(item, BlackboardEntry) else dict(item)
        for item in entries
    ]
    superseded_ids = {
        str(item["supersedes_id"])
        for item in normalized
        if item.get("supersedes_id")
    }
    projected: list[dict[str, Any]] = []
    for item in normalized:
        entry_id = str(item.get("id", ""))
        if not include_superseded and entry_id in superseded_ids:
            continue
        entry_type = str(item.get("type", ""))
        if (
            task_id is not None
            and entry_type
            not in {
                BlackboardEntryType.CONFLICT.value,
                BlackboardEntryType.OPEN_QUESTION.value,
                BlackboardEntryType.VALIDATION_DECISION.value,
                BlackboardEntryType.HYPOTHESIS.value,
            }
            and item.get("task_id") not in (None, task_id)
        ):
            continue
        projected.append(item)
    if len(projected) > max_entries:
        return projected[-max_entries:]
    return projected


def format_blackboard_markdown(
    entries: Iterable[dict[str, Any] | BlackboardEntry],
    *,
    task_id: str | None = None,
    max_entries: int = 30,
) -> str:
    view = project_blackboard_view(entries, task_id=task_id, max_entries=max_entries)
    if not view:
        return "（黑板暂无条目）"
    lines: list[str] = []
    for item in view:
        ev_refs = ", ".join(item.get("evidence_ids", [])) or "无"
        task_label = f" task={item['task_id']}" if item.get("task_id") else ""
        supersedes = f" supersedes={item['supersedes_id']}" if item.get("supersedes_id") else ""
        lines.append(
            f"- [{item.get('type')} | {item.get('author_role')}{task_label}{supersedes}] "
            f"{item.get('content')} (证据: {ev_refs})"
        )
    return "\n".join(lines)


__all__ = [
    "build_blackboard_entry",
    "format_blackboard_markdown",
    "persist_blackboard_entries",
    "project_blackboard_view",
]
