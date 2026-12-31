"""The "Find duplicates" run: hash the candidates in two steps, under its own lock, recorded in the history.

Step 1 reads the two ends of every candidate; step 2 reads in full only the
files whose size and ends agree with another file's. Each hash is stored as it
is taken, so a run that is interrupted loses nothing, and a file with an
unchanged size and modified time is not opened again. It runs in its own
windowless process (``python -m app.cli duplicates run``), never in the server.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, ContextManager, Optional

from src.duplicates import candidates, check, hasher, repository
from src.duplicates.candidates import Candidate
from src.failures import failure_text
from src.files import winfs
from src.reclaim import verify
from src.scan import store
from src.scan.run_state import Derived, derive_run_state
from src.scan.scan_lock import ScanLock, probe_lock
from src.search.folder_search import open_scanned
from src.settings import config
from src.settings.roots import onedrive_folders, resolve_roots
from src.windows.child import start_child

logger = logging.getLogger(__name__)

MB = 1024 * 1024
# The fewest seconds between two progress writes, so a fast run is not one write per file.
PROGRESS_EVERY_S = 1.0

Opener = Callable[..., ContextManager[hasher.OpenFile]]


@dataclass
class Counts:
    """One run's progress and outcome; ``phase`` is 1 while the ends are read and 2 during the full reads."""

    phase: int = 1
    files: int = 0
    done_files: int = 0
    total_bytes: int = 0
    done_bytes: int = 0
    read_files: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    groups: int = 0

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


class _Run:
    def __init__(self, onedrive: list[str], lister: verify.Lister, opener: Opener,
                 on_progress: Callable[[dict[str, int]], None]) -> None:
        self.onedrive = onedrive
        self.lister = lister
        self.opener = opener
        self.on_progress = on_progress
        self.counts = Counts()
        self.known = repository.all_hashes()
        self.opened: set[str] = set()
        self._reported = 0.0

    def report(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._reported >= PROGRESS_EVERY_S:
            self._reported = now
            self.on_progress(self.counts.as_dict())

    def _still_there(self, c: Candidate, listings: verify.Listings) -> str:
        """The path of a candidate a fresh listing shows as the scan saw it; raises :class:`verify.Refused`."""
        path = verify.join(list(c.parts))
        entry = check.listed(path, listings, self.onedrive, may_be_synced=True)
        if entry.size != c.size or entry.mtime != c.mtime:
            raise verify.Refused("it changed since the scan")
        return path

    def _store(self, c: Candidate, hashes: repository.Hashes) -> None:
        repository.remember(c.key, hashes)
        self.known[c.key] = hashes
        if c.key not in self.opened:
            self.opened.add(c.key)
            self.counts.read_files += 1

    def ends(self, c: Candidate, listings: verify.Listings) -> Optional[repository.Hashes]:
        """The file's stored hashes, or its two ends read now; None when it is left out."""
        try:
            path = self._still_there(c, listings)
        except verify.Refused:
            self.counts.skipped += 1
            return None
        held = self.known.get(c.key)
        if held is not None and held.current(c.size, c.mtime):
            self.counts.unchanged += 1
            return held
        try:
            with self.opener(path) as f:
                if f.size != c.size:
                    raise verify.Refused(hasher.CHANGED)
                found = repository.Hashes(c.size, c.mtime, f.identity, f.links, f.partial())
        except verify.Refused as exc:
            self.counts.failed += 1
            logger.info("ℹ️ duplicates: a file was left out: %s", exc)
            return None
        self._store(c, found)
        return found

    def whole(self, c: Candidate, hashes: repository.Hashes) -> None:
        """Read the file in full and keep that hash."""
        before = self.counts.done_bytes

        def heard(n: int) -> None:
            self.counts.done_bytes += n
            self.report()

        try:
            listings = verify.Listings(self.lister)
            with self.opener(self._still_there(c, listings)) as f:
                if f.size != c.size:
                    raise verify.Refused(hasher.CHANGED)
                full = f.full(heard)
                identity, links = f.identity, f.links
            # Written to during the read: the hash may be of no version of the file, so it is not kept.
            self._still_there(c, verify.Listings(self.lister))
        except verify.Refused as exc:
            self.counts.failed += 1
            logger.info("ℹ️ duplicates: a file was left out of the full read: %s", exc)
        else:
            self._store(c, replace(hashes, full=full, identity=identity, links=links))
        self.counts.done_bytes = before + c.size

    def run(self, by_size: dict[int, list[Candidate]]) -> Counts:
        self.counts.files = sum(len(files) for files in by_size.values())
        self.report(force=True)
        listings = verify.Listings(self.lister)
        alike: list[list[tuple[Candidate, repository.Hashes]]] = []
        for size in sorted(by_size, reverse=True):
            ends: dict[str, list[tuple[Candidate, repository.Hashes]]] = {}
            for c in by_size[size]:
                found = self.ends(c, listings)
                if found is not None:
                    ends.setdefault(found.partial, []).append((c, found))
                self.counts.done_files += 1
                self.report()
            # One file under two names is one copy: there is nothing to compare it with.
            alike.extend(same for same in ends.values() if len({h.identity for _, h in same}) > 1)
        wanted = [(c, h) for same in alike for c, h in same if h.full is None]
        self.counts.phase = 2
        self.counts.total_bytes = sum(c.size for c, _ in wanted)
        self.report(force=True)
        for c, hashes in wanted:
            self.whole(c, hashes)
            self.report()
        self.counts.groups = _group_count(alike, self.known)
        return self.counts


def _group_count(alike: list[list[tuple[Candidate, repository.Hashes]]], known: dict[str, repository.Hashes]) -> int:
    total = 0
    for same in alike:
        copies: dict[str, set[str]] = {}
        for c, _ in same:
            hashes = known.get(c.key)
            if hashes is not None and hashes.full and hashes.current(c.size, c.mtime):
                copies.setdefault(hashes.full, set()).add(hashes.identity)
        total += sum(1 for identities in copies.values() if len(identities) > 1)
    return total


NO_FINISHED_SCAN = "no root has a finished scan"


class _NoFinishedScan(RuntimeError):
    """There is nothing to compare yet: the one failure the page words itself."""


def lock() -> ScanLock:
    return ScanLock(store.data_dir() / "duplicates.lock")


def summary(counts: dict[str, int]) -> str:
    """The one-line outcome the history, the log and the Scans tab share."""
    groups = counts.get("groups", 0)
    text = "%d group%s of identical files; %d read, %d unchanged" % (
        groups, "" if groups == 1 else "s", counts.get("read_files", 0), counts.get("unchanged", 0))
    if counts.get("skipped"):
        text += ", %d left out" % counts["skipped"]
    if counts.get("failed"):
        text += ", %d could not be read" % counts["failed"]
    return text


def run(trigger: str = "cli", *, lister: verify.Lister = winfs.list_dir, opener: Optional[Opener] = None) -> dict[str, Any]:
    """One run over every root's current index; raises ``ScanBusy`` while another run holds the lock."""
    cfg = config.load()
    guard = lock()
    guard.acquire()
    try:
        repository.settle_runs()
        run_id = repository.begin_run(trigger)
        started = time.monotonic()
        try:
            onedrive = onedrive_folders()
            with open_scanned(resolve_roots(cfg["roots"])) as sources:
                if not sources:
                    raise _NoFinishedScan()
                by_size = candidates.collect(sources, cfg["duplicates"]["min_mb"] * MB, onedrive)
            work = _Run(onedrive, lister, opener or hasher.opened, lambda c: _publish(run_id, c))
            counts = work.run(by_size).as_dict()
        except Exception as exc:  # noqa: BLE001 -- a failed run is recorded and reported, never left "running"
            reason = NO_FINISHED_SCAN if isinstance(exc, _NoFinishedScan) else failure_text(exc)
            repository.finish_run(run_id, store.STATUS_FAILED, {}, reason)
            logger.warning("⚠️ duplicates run %d failed: %s", run_id, exc, exc_info=True)
            return {"id": run_id, "status": store.STATUS_FAILED, "message": reason, "counts": {}}
        text = summary(counts)
        repository.finish_run(run_id, store.STATUS_OK, counts, text)
        logger.info("✅ duplicates run %d: %s in %.1f s", run_id, text, time.monotonic() - started)
        return {"id": run_id, "status": store.STATUS_OK, "message": text, "counts": counts}
    finally:
        guard.release()


def _publish(run_id: int, counts: dict[str, int]) -> None:
    """Store the run's counts so far, for the Scans tab; a failed write never stops the run."""
    try:
        repository.update_run(run_id, counts)
    except Exception as exc:  # noqa: BLE001 -- progress is only for display
        logger.warning("⚠️ duplicates run %d: progress not stored: %s", run_id, exc)


def spawn(trigger: str) -> "subprocess.Popen[bytes]":
    """Start ``python -m app.cli duplicates run`` in its own windowless process, logging to ``duplicates.log``."""
    cmd = [sys.executable, "-m", "app.cli", "duplicates", "run", "--trigger", trigger]
    with open(store.data_dir() / "duplicates.log", "ab") as log:
        return start_child(cmd, log)


def activity() -> Derived:
    """The run state now: the newest run row read against the lock."""
    held = probe_lock(lock().path)
    [newest] = repository.runs(1) or [None]
    return derive_run_state(newest["status"] if newest else None, newest["message"] if newest else None, held, any_run=True)


def status() -> dict[str, Any]:
    """What the Scans tab shows: the run state, the newest run and when one last finished."""
    now = activity()
    [newest] = repository.runs(1) or [None]
    return {**now.as_dict(), "running": now.running, "attention": now.attention, "last": newest,
            "finished_at": repository.finished_at()}
