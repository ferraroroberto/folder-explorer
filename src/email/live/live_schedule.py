"""The web app's minute timer for the live mail index: one short child process per pass.

Outlook is only ever called from a child (``python -m app.cli email live``), killed past
``PASS_TIMEOUT_S``, so a dialog in Outlook stalls a child and never the server. A pass
waits while an archive or Inbox call runs, since Outlook answers one caller at a time.
"""

from __future__ import annotations

import logging
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Optional

from src.email.live import live_index, live_pass
from src.settings import config
from src.windows import child

logger = logging.getLogger(__name__)

# One pass a minute keeps an arrival or a departure well inside the two minutes the index promises.
EVERY_S = 60.0
# The wait before looking again while another Outlook call runs.
BUSY_RETRY_S = 5.0
# The first pass leaves the app's own start alone.
FIRST_S = 5.0
# A pass reads for READ_BUDGET_S at most; well past that, Outlook is not answering.
PASS_TIMEOUT_S = 60.0


class LiveSchedule:
    """Runs a pass every minute while the live index is on, and empties the index once it is switched off."""

    def __init__(self, outlook_busy: Callable[[], bool]) -> None:
        self._outlook_busy = outlook_busy
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last: Optional[str] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="folder-explorer-live-mail", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        wait = FIRST_S
        while not self._stop.wait(wait):
            try:
                wait = self.tick()
            except Exception:  # noqa: BLE001 -- one bad tick must not end the timer
                logger.exception("❌ live mail: the pass could not be started")
                wait = EVERY_S

    def _note(self, outcome: str) -> None:
        """Log an outcome when it changes, not once a minute."""
        if outcome != self._last:
            logger.info("ℹ️ live mail: %s", outcome)
            self._last = outcome

    def tick(self) -> float:
        """Run one pass if it is due here; returns the seconds until the next look."""
        cfg = config.load()
        off = live_pass.off_reason(cfg)
        if off is not None:
            if off != self._last:
                self._clear_if_switched_off(off)
            self._note(off)
            return EVERY_S
        if self._outlook_busy():
            return BUSY_RETRY_S
        try:
            proc = child.run_child([sys.executable, "-m", "app.cli", "email", "live"], PASS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self._note("no answer from Outlook within %.0f s; the pass was stopped" % PASS_TIMEOUT_S)
            return EVERY_S
        self._note("passes are running" if proc.returncode == 0 else "the pass exited %d" % proc.returncode)
        return EVERY_S

    @staticmethod
    def _clear_if_switched_off(reason: str) -> None:
        """Switched off by the owner, the index would keep mail that has since left; an instance without Outlook keeps it."""
        path = live_index.live_path()
        if reason == live_pass.process.OFF_REASON or not path.is_file():
            return
        try:
            logger.info("ℹ️ live mail: switched off, %d mail(s) removed from the index", live_index.clear(path))
        except sqlite3.Error as exc:
            logger.warning("⚠️ live mail: the index could not be emptied: %s", exc)
