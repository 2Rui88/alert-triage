"""Liveness and dependency-aware readiness probes without sensitive details."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}
    mongo_ok = False
    redis_ok = False
    mongo = getattr(request.app.state, "mongo_connection", None)
    redis_connection = getattr(request.app.state, "redis_connection", None)
    if mongo is not None:
        try:
            mongo_ok = bool(await mongo.ping())
        except Exception:  # noqa: BLE001 - readiness reports dependency state, never details
            mongo_ok = False
    checks["mongodb"] = "ok" if mongo_ok else "unavailable"
    if redis_connection is not None:
        try:
            redis_ok = bool(await redis_connection.ping())
        except Exception:  # noqa: BLE001
            redis_ok = False
    checks["redis"] = "ok" if redis_ok else "degraded"
    status = "ok" if mongo_ok and redis_ok else ("degraded" if mongo_ok else "unavailable")
    return JSONResponse(
        status_code=200 if mongo_ok else 503,
        content={
            "status": status,
            "checks": checks,
            "environment": request.app.state.settings.app.environment,
        },
    )
