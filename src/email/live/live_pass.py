"""One pass over the live Inbox and Sent Items: drop what left, then read what arrived, newest first.

A pass is cheap when nothing changed: one listing per folder, no mail opened. Drops come
first and cost no read. Reads stop at ``READ_BUDGET_S``, so the first fill of a big Sent
folder spreads over many passes, and the newest mail of any folder is always read before it.

It attaches to a running Outlook and never starts one. A folder that would not list keeps
its rows and records why: only a complete listing proves a mail left. Nothing logged or
recorded here carries mail text: counts, folder keys and error types only.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol

from src.email.archiver.archive_settings import BODY_PREVIEW_LENGTH
from src.email.index.mailboxes import Mailbox, load_mailbox_registry
from src.email.live import live_index
from src.email.live.live_index import LiveIndex, folder_key, mail_key
from src.outlook import process
from src.outlook.live import FOLDERS, LiveRef, attached_sources
from src.scan import store
from src.scan.scan_lock import ScanLock
from src.settings import features
from src.windows.com_apartment import com_apartment

logger = logging.getLogger(__name__)

# Seconds of one pass spent reading mails: about a sixth of the minute between passes, so a first fill stays in the background.
READ_BUDGET_S = 10.0
COMMIT_EVERY = 50

OUTLOOK_NOT_RUNNING = "Outlook isn't running on this PC"
OFF_SETTING = "the live mail index is switched off (email.live)"
NO_FOLDERS = "no email folders are set (email.roots)"


class Source(Protocol):
    """One mailbox's live folders, as ``src.outlook.live.LiveSource`` reads them."""

    def listing(self, folder: str) -> list[LiveRef]: ...

    def read(self, entry_id: str, preview_chars: int) -> dict[str, Any]: ...


@dataclass
class PassCounts:
    """One pass's outcome, in counts."""

    listed: int = 0
    read: int = 0
    dropped: int = 0
    failed: int = 0
    pending: int = 0
    folders_failed: int = 0

    def line(self) -> str:
        return "%d listed, %d read, %d dropped, %d unreadable, %d still to read, %d folder(s) not listed" % (
            self.listed, self.read, self.dropped, self.failed, self.pending, self.folders_failed)


@dataclass(frozen=True)
class _Todo:
    received: float
    folder_path: str
    key: str
    ref: LiveRef
    source: Source


def off_reason(cfg: dict[str, Any]) -> Optional[str]:
    """Why this PC keeps no live mail index, or ``None`` when it does."""
    if not features.enabled(cfg, "email"):
        return features.OFF_SENTENCE
    if not cfg["email"]["live"]:
        return OFF_SETTING
    if not cfg["email"]["roots"]:
        return NO_FOLDERS
    return process.OFF_REASON if process.outlook_off() else None


def lock() -> ScanLock:
    return ScanLock(store.data_dir() / "live-mail.lock")


class LivePass:
    """One pass over an open live index."""

    def __init__(self, index: LiveIndex, open_source: Callable[[Mailbox], Source], budget_s: float = READ_BUDGET_S,
                 clock: Callable[[], float] = time.monotonic, now: Callable[[], float] = time.time) -> None:
        self.index = index
        self.open_source = open_source
        self.budget_s = budget_s
        self.clock = clock
        self.now = now
        self.counts = PassCounts()

    def _look(self, mailbox: Mailbox, folder: str, source: Source) -> Optional[list[_Todo]]:
        """List one folder, drop what left it and return what needs a read; ``None`` when it would not list."""
        folder_path = folder_key(mailbox.alias, folder)
        try:
            refs = {mail_key(folder_path, r.entry_id): r for r in source.listing(folder)}
        except Exception as exc:  # noqa: BLE001 -- one folder's failure is recorded and the others still run
            # The type only: an Outlook error's text can name the mailbox.
            reason = "Outlook could not list this folder (%s)" % type(exc).__name__
            self.index.record(folder_path, live_index.FAILED, reason, None, self.now())
            self.counts.folders_failed += 1
            logger.warning("⚠️ live mail: %s: %s", folder_path, reason)
            return None
        known = self.index.known(folder_path)
        gone = [k for k in known if k not in refs]
        self.index.drop(gone)
        self.counts.dropped += len(gone)
        self.counts.listed += len(refs)
        bodied = self.index.bodied(folder_path) if self.index.full_body else None
        return [_Todo(r.received, folder_path, k, r, source) for k, r in refs.items()
                if known.get(k) != r.modified or (bodied is not None and k not in bodied)]

    def _read(self, todo: list[_Todo]) -> dict[str, int]:
        """Read the newest mails first until the budget ends; returns how many each folder still lacks."""
        left: dict[str, int] = {}
        started = self.clock()
        for n, mail in enumerate(sorted(todo, key=lambda t: t.received, reverse=True)):
            if self.clock() - started >= self.budget_s:
                left[mail.folder_path] = left.get(mail.folder_path, 0) + 1
                continue
            try:
                facts = mail.source.read(mail.ref.entry_id, BODY_PREVIEW_LENGTH)
            except Exception as exc:  # noqa: BLE001 -- the mail may have just left; the next pass looks again
                self.counts.failed += 1
                left[mail.folder_path] = left.get(mail.folder_path, 0) + 1
                logger.info("ℹ️ live mail: one mail in %s not read (%s)", mail.folder_path, type(exc).__name__)
                continue
            self.index.write(mail.folder_path, mail.key, mail.ref.modified, facts)
            self.counts.read += 1
            if n % COMMIT_EVERY == COMMIT_EVERY - 1:
                self.index.conn.commit()
        return left

    def run(self, mailboxes: list[Mailbox]) -> PassCounts:
        self.counts.dropped += self.index.keep_only([folder_key(m.alias, f) for m in mailboxes for f in FOLDERS])
        todo: list[_Todo] = []
        looked: dict[str, float] = {}
        for mailbox in mailboxes:
            source = self.open_source(mailbox)
            for folder in FOLDERS:
                at = self.now()
                found = self._look(mailbox, folder, source)
                if found is not None:
                    looked[folder_key(mailbox.alias, folder)] = at
                    todo += found
        # What left is gone for every reader before the slower reads start.
        self.index.settle(self.counts.dropped)
        left = self._read(todo)
        self.counts.pending = sum(left.values())
        for folder_path, at in looked.items():
            self.index.record(folder_path, live_index.OK, None, left.get(folder_path, 0), at)
        self.index.settle(0)
        return self.counts


def _outlook_off(index: LiveIndex, mailboxes: list[Mailbox]) -> None:
    for mailbox in mailboxes:
        for folder in FOLDERS:
            index.record(folder_key(mailbox.alias, folder), live_index.OUTLOOK_OFF, OUTLOOK_NOT_RUNNING, None, time.time())
    index.settle(0)


def run(path: Optional[Path] = None, full_body: bool = False) -> Optional[PassCounts]:
    """One pass over every mailbox; ``None`` when Outlook isn't running. Raises ``ScanBusy`` while another pass runs."""
    started = time.monotonic()
    with lock():
        mailboxes = list(load_mailbox_registry().mailboxes.values())
        index = LiveIndex(path or live_index.live_path(), full_body)
        try:
            with com_apartment():
                app = process.get_active_application()
                if app is None:
                    _outlook_off(index, mailboxes)
                    logger.info("ℹ️ live mail: %s; nothing read", OUTLOOK_NOT_RUNNING)
                    return None
                counts = LivePass(index, attached_sources(app.GetNamespace("MAPI"))).run(mailboxes)
        finally:
            index.close()
    logger.info("✅ live mail: %s in %.1f s", counts.line(), time.monotonic() - started)
    return counts
