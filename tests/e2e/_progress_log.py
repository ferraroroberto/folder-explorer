"""Per-test timings and reds of the gate's browser run, kept where removing a worktree cannot take them.

``scripts/verify-before-ship.ps1`` loads this with ``-p`` and names a log in the primary checkout in
``FOLDER_EXPLORER_E2E_PROGRESS_LOG``; without the variable nothing is written. The format is the one
fleet-config's ``/e2e-audit`` parses (``.fleet.toml`` ``[e2e] progress_log``). A run is held in memory
and appended when the session ends, under a named mutex so gates ending together keep each other's
runs, and the newest ``KEPT_RUNS`` stay. A killed run records nothing.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from pathlib import Path

import pytest

from app.tray.single_instance import cross_process_lock
from src.files.atomic_write import atomic_write_text

PROGRESS_ENV = "FOLDER_EXPLORER_E2E_PROGRESS_LOG"
RUN_HEADER = "verify-before-ship run started"
KEPT_RUNS = 20
EXCERPT_LINES = 40  # the tail of a traceback, where the failing line and its error sit
_MUTEX = "Local\\folder-explorer-e2e-progress-log"

logger = logging.getLogger(__name__)
_started = datetime.now()
_lines: list[str] = []
_seconds: dict[str, float] = {}


def _note(text: str) -> None:
    now = datetime.now()
    _lines.append(f"[{now:%H:%M:%S} +{(now - _started).total_seconds():7.1f}s] {text}")


def _worker(report: pytest.TestReport) -> str:
    """`` [gw2]`` for a report the xdist controller received, which marks the run as a parallel one."""
    gateway = getattr(getattr(report, "node", None), "gateway", None)
    return f" [{gateway.id}]" if gateway else ""


def publish(log: Path, run: str) -> None:
    """Append one run to ``log`` and drop all but the newest ``KEPT_RUNS``."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with cross_process_lock(_MUTEX) as held:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(run)
        if not held:  # another gate may be writing: trimming now could drop its run
            return
        text = log.read_text(encoding="utf-8", errors="replace")
        runs = [chunk for chunk in re.split(rf"(?m)^(?={RUN_HEADER} )", text) if chunk.strip()]
        if len(runs) > KEPT_RUNS:
            atomic_write_text(log, "".join(runs[-KEPT_RUNS:]))


def pytest_sessionstart() -> None:
    global _started
    _started = datetime.now()
    _lines.clear()
    _seconds.clear()


def pytest_runtest_logstart(nodeid: str) -> None:
    _note(f"START {nodeid}")


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    _seconds[report.nodeid] = _seconds.get(report.nodeid, 0.0) + report.duration
    if report.failed:
        _note(f"FAILED ({report.when}) {report.nodeid}{_worker(report)}")
        _lines.extend(f"    | {line}" for line in report.longreprtext.splitlines()[-EXCERPT_LINES:])
    elif report.skipped:
        _note(f"SKIPPED ({report.when}) {report.nodeid}{_worker(report)}")
    if report.when == "teardown":
        _note(f"DONE  {report.nodeid} ({_seconds.pop(report.nodeid):.1f}s){_worker(report)}")


def pytest_sessionfinish(exitstatus: int) -> None:
    target = os.environ.get(PROGRESS_ENV)
    # Under xdist the controller receives every worker's reports, so it alone writes.
    # A session in which no test started is not a browser run and takes no slot.
    if not target or not _lines or os.environ.get("PYTEST_XDIST_WORKER"):
        return
    _note(f"pytest session finished (exit status {int(exitstatus)})")
    try:
        publish(Path(target), "\n".join([f"{RUN_HEADER} {_started:%Y-%m-%d %H:%M:%S}", *_lines]) + "\n")
    except OSError as error:  # a record, not a check: it never fails the run
        logger.warning("⚠️ e2e timing not recorded: %s", error)
