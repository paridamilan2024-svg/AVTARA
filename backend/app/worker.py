"""Standalone AVTARA workflow worker process for durable queue polling and execution."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time

from . import workflow_planner

log = logging.getLogger("avtara.worker")


def run_worker(
    *,
    poll_interval_seconds: float = 2.0,
    stale_seconds: int = 300,
    max_cycles: int | None = None,
) -> None:
    """Poll for queued and interrupted in-progress workflow plans and execute them."""
    stop_event = threading.Event()

    def _handle_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_stop)
        except Exception:
            pass

    cycles = 0
    log.info("AVTARA standalone workflow worker started (poll=%.1fs, stale=%ds)", poll_interval_seconds, stale_seconds)
    while not stop_event.is_set():
        try:
            submitted = workflow_planner.recover_and_run_queued_plans(stale_seconds=stale_seconds)
            if submitted:
                log.info("Recovered/submitted %d workflow plan(s)", submitted)
        except Exception:
            log.exception("Worker poll cycle failed")
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        stop_event.wait(max(0.1, poll_interval_seconds))
    log.info("AVTARA standalone workflow worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    interval = float(os.getenv("AVTARA_WORKER_POLL_SECONDS", "2.0"))
    stale = int(os.getenv("AVTARA_WORKER_STALE_SECONDS", "300"))
    run_worker(poll_interval_seconds=interval, stale_seconds=stale)
