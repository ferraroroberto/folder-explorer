"""The live mail index: ``live_mail.sqlite3``, one row per mail in an Inbox or Sent Items folder now.

It is a file of its own because every reader of ``emails.sqlite3`` takes a row for a
``.msg`` on disk (Show all, renumber, "already filed?", the folder suggester). The tables are
the same, so the same search runs over it. A row's ``file_path`` is a key, not a path:
``outlook:<mailbox>/<folder>/<entry id>``; its ``folder_path`` is ``<mailbox>/<folder>``.

A row lives as long as its mail stays in the folder. Text is deleted for real, not only
unlinked (``secure_delete``, in the word index too), since the row held somebody's mail.

``live_folders`` records, per folder, the last look (``checked_at``) and the last complete
listing (``listed_at``): a folder Outlook would not list keeps its rows and says it is not fresh.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from src.email.index import bodies
from src.email.index.schema import open_writer
from src.files import runtime_files
from src.scan import store

LIVE_NAME = "live_mail.sqlite3"

# Older than this, a folder's last complete listing no longer answers "what is there now".
FRESH_S = 120.0

OK, FAILED, OUTLOOK_OFF = "ok", "failed", "outlook-off"

_DDL = """
CREATE TABLE IF NOT EXISTS live_folders (
    folder_path TEXT PRIMARY KEY,
    checked_at REAL NOT NULL,
    listed_at REAL,
    state TEXT NOT NULL,
    reason TEXT,
    pending INTEGER NOT NULL DEFAULT 0
);
"""

_COLUMNS = ("file_path", "folder_path", "filename", "file_mtime", "size", "subject", "sender", "recipients", "to_addrs",
            "cc_addrs", "date_sent", "body_preview", "flag_status", "message_id", "attachment_names", "has_attachments")


def live_path() -> Path:
    """The live mail index, in the runtime-data folder."""
    return store.data_dir() / LIVE_NAME


def folder_key(mailbox: str, folder: str) -> str:
    return mailbox + "/" + folder


def mail_key(folder_path: str, entry_id: str) -> str:
    return "outlook:" + folder_path + "/" + entry_id


class LiveIndex:
    """The one writer's view of the live mail index."""

    def __init__(self, path: Path, full_body: bool = False) -> None:
        self.conn = open_writer(path)
        self.conn.execute("PRAGMA secure_delete = ON")
        self.conn.execute("INSERT INTO emails_fts(emails_fts, rank) VALUES ('secure-delete', 1)")
        self.conn.executescript(_DDL)
        self.full_body = bodies.prepare(self.conn, full_body)
        # Set when a mail's indexed words were replaced, so they are cleared out of the file too.
        self._replaced = False

    def close(self) -> None:
        self.conn.close()

    def known(self, folder_path: str) -> dict[str, float]:
        """Each stored mail of a folder with the change stamp it was read at."""
        return {r["file_path"]: float(r["file_mtime"]) for r in self.conn.execute(
            "SELECT file_path, file_mtime FROM emails WHERE folder_path = ?", (folder_path,))}

    def bodied(self, folder_path: str) -> set[str]:
        """The stored mails of a folder whose whole body is indexed."""
        return {r[0] for r in self.conn.execute(
            "SELECT file_path FROM emails WHERE folder_path = ? AND id IN (SELECT id FROM body_rows)", (folder_path,))}

    def write(self, folder_path: str, key: str, modified: float, facts: dict[str, Any]) -> None:
        row = {**facts, "file_path": key, "folder_path": folder_path, "filename": "", "file_mtime": modified}
        self.conn.execute(
            "INSERT INTO emails (%s) VALUES (%s) ON CONFLICT(file_path) DO UPDATE SET %s, indexed_at = datetime('now')" % (
                ", ".join(_COLUMNS), ", ".join("?" * len(_COLUMNS)),
                ", ".join("%s = excluded.%s" % (c, c) for c in _COLUMNS[1:])),
            [row.get(c) for c in _COLUMNS])
        if self.full_body:
            row_id = self.conn.execute("SELECT id FROM emails WHERE file_path = ?", (key,)).fetchone()[0]
            bodies.put(self.conn, row_id, facts.get("body_text") or "")
            self._replaced = True

    def drop(self, keys: list[str]) -> None:
        self.conn.executemany("DELETE FROM emails WHERE file_path = ?", [(k,) for k in keys])

    def keep_only(self, folder_paths: list[str]) -> int:
        """Drop everything of a mailbox no longer set up; returns the mails dropped."""
        gone = [r[0] for r in self.conn.execute("SELECT folder_path FROM live_folders UNION SELECT folder_path FROM emails")
                if r[0] not in folder_paths]
        dropped = 0
        for folder_path in gone:
            dropped += self.conn.execute("DELETE FROM emails WHERE folder_path = ?", (folder_path,)).rowcount
            self.conn.execute("DELETE FROM live_folders WHERE folder_path = ?", (folder_path,))
        return dropped

    def record(self, folder_path: str, state: str, reason: Optional[str], pending: Optional[int], now: float) -> None:
        """Note one look at a folder; only an ``ok`` one moves ``listed_at`` and the count still to read."""
        listed = now if state == OK else None
        self.conn.execute(
            "INSERT INTO live_folders (folder_path, checked_at, listed_at, state, reason, pending) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(folder_path) DO UPDATE SET checked_at = excluded.checked_at, state = excluded.state, "
            "reason = excluded.reason, listed_at = COALESCE(excluded.listed_at, listed_at), "
            "pending = CASE WHEN excluded.listed_at IS NULL THEN pending ELSE excluded.pending END",
            (folder_path, now, listed, state, reason, pending or 0))

    def settle(self, dropped: int) -> None:
        """Commit, and after a removal empty the write-ahead log, which still holds the pages as they were."""
        if self.full_body and (dropped or self._replaced):
            bodies.scrub(self.conn)
        self.conn.commit()
        if dropped or self._replaced:
            self._replaced = False
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def clear(path: Path) -> int:
    """Drop every live mail, for an index that was switched off; returns the mails dropped."""
    index = LiveIndex(path)
    try:
        dropped = index.keep_only([])
        index.settle(dropped)
        return dropped
    finally:
        index.close()


@dataclass(frozen=True)
class Freshness:
    """How well the live index answers for now: each folder's last look, and the oldest complete listing of them all."""

    folders: list[dict[str, Any]]
    fresh: bool
    as_of: Optional[str]
    # Mails listed but not read yet (a first fill, or one Outlook would not hand over).
    pending: int

    @property
    def listed(self) -> bool:
        """Whether any folder was ever listed: before that an empty answer means nothing."""
        return any(f["as_of"] for f in self.folders)


def _iso(moment: Optional[float]) -> Optional[str]:
    return None if moment is None else datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


def freshness(path: Path, now: Optional[float] = None) -> Freshness:
    """Read the folders' state; an index no pass has written yet has no folders."""
    if not path.is_file():
        return Freshness([], False, None, 0)
    at = time.time() if now is None else now
    conn = runtime_files.connect_read_only(path, timeout=10)
    try:
        rows = conn.execute("SELECT folder_path, listed_at, state, reason, pending FROM live_folders "
                            "ORDER BY folder_path").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        rows = []
    finally:
        conn.close()
    folders = []
    for folder_path, listed_at, state, reason, pending in rows:
        mailbox, _, folder = folder_path.rpartition("/")
        folders.append({"mailbox": mailbox, "folder": folder, "state": state, "reason": reason, "as_of": _iso(listed_at),
                        "fresh": listed_at is not None and 0 <= at - listed_at <= FRESH_S, "pending": int(pending)})
    listed = [r[1] for r in rows]
    oldest = _iso(min(listed)) if listed and None not in listed else None
    return Freshness(folders, bool(folders) and all(f["fresh"] for f in folders), oldest, sum(f["pending"] for f in folders))
