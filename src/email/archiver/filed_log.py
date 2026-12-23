"""The filing log: which mails were filed on which day, behind ``GET /api/v1/mail/filed`` (docs/service-api.md).

Its rows live in ``state.sqlite3``, apart from the email index, which can be
another app's read-only file and whose rows the email stage rewrites. A row is
written when a ``.msg`` is saved, follows the file through a rename and goes
when ``revert`` deletes it.

Nothing here may fail a filing, a revert or a rename that already happened, so
a write that fails is noted in ``filed-gaps.jsonl`` beside the database and the
days it left in doubt then read as an error, never as a shorter list.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from src.files import runtime_files
from src.scan import store

logger = logging.getLogger(__name__)

GAPS_FILE = "filed-gaps.jsonl"

# What the note of a failed write names.
_RECORD, _REMOVE, _MOVE = "record", "remove", "move"


class FiledLogError(RuntimeError):
    """The log cannot answer for these days; the message says why, in plain text."""


@dataclass(frozen=True)
class Listing:
    """One page of the mails filed between two days, and how many there are in all."""

    since: str
    total: int
    mails: list[dict[str, Any]]


def gaps_path() -> Path:
    return store.data_dir() / GAPS_FILE


def _key(path: str) -> str:
    """One spelling per file: Windows hands the same path back with other case, slashes or a junction in it."""
    return os.path.normcase(os.path.realpath(path))


def _day(when: float) -> str:
    return datetime.fromtimestamp(when).date().isoformat()


def _since(conn: sqlite3.Connection) -> str:
    """The first fully recorded day, set once: the day after the log's first use, whose earlier hours it missed."""
    conn.execute("INSERT OR IGNORE INTO filed_since (id, day) VALUES (1, ?)",
                 ((date.today() + timedelta(days=1)).isoformat(),))
    return str(conn.execute("SELECT day FROM filed_since WHERE id = 1").fetchone()["day"])


def start() -> None:
    """Set ``since`` as the app starts, so a day with nothing filed counts from then, not from the first filing."""
    try:
        with store.connect() as conn:
            since = _since(conn)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("⚠️ filing log: not opened at start (%s: %s)", type(exc).__name__, exc)
        return
    logger.info("ℹ️ filing log: complete from %s", since)


def _note_gap(what: str, day: str) -> None:
    """Keep which days a failed write left in doubt.

    A filing that was not recorded is missing from its own day. A row that was not removed or moved
    can belong to any day up to this one, so it has no first day.
    """
    gap = {"what": what, "first": day if what == _RECORD else None, "last": day}
    try:
        with runtime_files.open_file(gaps_path(), "ab") as handle:
            handle.write((json.dumps(gap) + "\n").encode("utf-8"))
    except OSError as exc:
        logger.error("❌ filing log: the failed %s of %s could not even be noted (%s: %s)",
                     what, day, type(exc).__name__, exc)


def record(path: str, message_id: str, subject: str) -> None:
    """Log the ``.msg`` just saved; ``path`` and ``message_id`` are kept spelled as the caller reports them."""
    now = time.time()
    try:
        with store.connect() as conn:
            _since(conn)
            conn.execute("INSERT INTO filed_mails (filed_at, day, path, path_key, message_id, subject) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (now, _day(now), path, _key(path), message_id, subject))
    except Exception as exc:  # the mail is already filed, so no failure here may reach the caller
        logger.warning("⚠️ filing log: %s was filed but not logged (%s: %s)", os.path.basename(path),
                       type(exc).__name__, exc)
        _note_gap(_RECORD, _day(now))
        return
    logger.info("ℹ️ filing log: %s logged", os.path.basename(path))


def _row_of(conn: sqlite3.Connection, path: str) -> Optional[sqlite3.Row]:
    """The row of the file now at ``path``: the newest, as an older one there described a file since gone."""
    return conn.execute("SELECT id, path FROM filed_mails WHERE path_key = ? ORDER BY filed_at DESC, id DESC LIMIT 1",
                        (_key(path),)).fetchone()


def forget(path: str) -> None:
    """Drop the row of a ``.msg`` a revert removed."""
    try:
        with store.connect() as conn:
            row = _row_of(conn, path)
            if row is not None:
                conn.execute("DELETE FROM filed_mails WHERE id = ?", (row["id"],))
    except Exception as exc:  # the file is already gone, so the revert goes on
        logger.warning("⚠️ filing log: %s was removed but is still logged (%s: %s)", os.path.basename(path),
                       type(exc).__name__, exc)
        _note_gap(_REMOVE, date.today().isoformat())


def move(renames: Iterable[tuple[str, str]]) -> None:
    """Follow renames within a folder, ``(old path, new path)``; the folder keeps the spelling it was logged with.

    Every row is found before any is written: a renumber hands one file the name another just left.
    """
    renames = list(renames)
    if not renames:
        return
    try:
        with store.connect() as conn:
            found = [(row, new) for old, new in renames if (row := _row_of(conn, old)) is not None]
            for row, new in found:
                path = os.path.join(os.path.dirname(row["path"]), os.path.basename(new))
                conn.execute("UPDATE filed_mails SET path = ?, path_key = ? WHERE id = ?",
                             (path, _key(new), row["id"]))
    except Exception as exc:  # the files are already renamed, so the caller goes on
        logger.warning("⚠️ filing log: %d rename(s) were not followed (%s: %s)", len(renames),
                       type(exc).__name__, exc)
        _note_gap(_MOVE, date.today().isoformat())


def _check_gaps(first: str, last: str) -> None:
    """Raise when a failed write left any day from ``first`` to ``last`` in doubt."""
    try:
        text = gaps_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        raise FiledLogError("the notes of failed writes could not be read: %s" % exc) from exc
    for line in text.splitlines():
        try:
            gap = json.loads(line)
            what, gap_first, gap_last = gap["what"], gap["first"], str(gap["last"])
        except (ValueError, KeyError, TypeError) as exc:
            raise FiledLogError("the notes of failed writes (%s) are damaged" % GAPS_FILE) from exc
        if first <= gap_last and (gap_first is None or last >= gap_first):
            raise FiledLogError("a %s of %s could not be written to the filing log, so these days may be wrong "
                                "(%s)" % (what, gap_last, GAPS_FILE))


def since() -> Optional[str]:
    """``since`` for an answer that carries no list; ``None`` when the log cannot be read."""
    try:
        with store.connect() as conn:
            return _since(conn)
    except (OSError, sqlite3.Error):
        return None


def filed_between(first: date, last: date, offset: int, limit: int) -> Listing:
    """The mails filed from ``first`` to ``last``, local days, both inclusive, oldest filing first.

    Raises ``FiledLogError`` when the log cannot be read or a failed write left one of those days in doubt.
    """
    days = (first.isoformat(), last.isoformat())
    _check_gaps(*days)
    try:
        with store.connect() as conn:
            complete_from = _since(conn)
            total = conn.execute("SELECT COUNT(*) FROM filed_mails WHERE day BETWEEN ? AND ?", days).fetchone()[0]
            rows = conn.execute("SELECT filed_at, path, message_id, subject FROM filed_mails "
                                "WHERE day BETWEEN ? AND ? ORDER BY filed_at, id LIMIT ? OFFSET ?",
                                (*days, limit, offset)).fetchall()
    except (OSError, sqlite3.Error) as exc:
        raise FiledLogError("the filing log could not be read: %s" % exc) from exc
    mails = [{"path": r["path"], "filename": os.path.basename(r["path"]), "folder": os.path.dirname(r["path"]),
              "message_id": r["message_id"], "subject": r["subject"],
              "filed_at": datetime.fromtimestamp(r["filed_at"]).astimezone().isoformat(timespec="seconds")}
             for r in rows]
    return Listing(complete_from, int(total), mails)
