"""``python -m app.workers.orchestrator`` entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
import signal

import structlog

from app.bootstrap import build_runtime, build_worker
from app.core.logging import configure_logging
from app.settings import load_settings

logger = structlog.get_logger(__name__)


async def run() -> None:
    settings = load_settings()
    configure_logging(settings.app.log_level, json_logs=settings.app.log_json)
    runtime = await build_runtime(settings, with_checkpointer=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_stop() -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, request_stop)
    worker = build_worker(runtime)
    try:
        await logger.ainfo("worker.started", worker_id=worker.worker_id)
        await worker.run_forever(stop)
    finally:
        await runtime.aclose()
        await logger.ainfo("worker.stopped", worker_id=worker.worker_id)


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()


__all__ = ["main", "run"]
