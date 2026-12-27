"""Persistence boundary for immutable, validated reports."""

from __future__ import annotations

from app.domain.models import DiagnosisReport
from app.domain.ports import ReportRepository


class ReportService:
    def __init__(self, reports: ReportRepository) -> None:
        self._reports = reports

    async def publish(self, report: DiagnosisReport) -> tuple[DiagnosisReport, bool]:
        return await self._reports.insert_if_absent(report)


__all__ = ["ReportService"]
