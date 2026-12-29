"""The opt-in full-body word index (``email.full_body``), beside the ``emails`` table of either mail index.

``body_fts`` is a contentless FTS5 table: it holds which words a mail has, under the mail's
row id, and no readable copy of the text. ``body_rows`` names the mails it covers, so a
lookup can say how many it could only search by their first characters. A row that is
deleted, or whose file or mail changed, loses its words through the triggers here; a
deleted word leaves the file only after ``optimize``.
"""

from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)

# The most text of one mail indexed: far past anything a person writes, so one huge log mail can't swell the index.
BODY_CHARS = 200_000
# The oldest SQLite whose contentless FTS5 table can delete a row.
_MIN_SQLITE = (3, 43, 0)

_FORGET = "DELETE FROM body_fts WHERE rowid = old.id; DELETE FROM body_rows WHERE id = old.id;"
_DDL = """
CREATE TABLE IF NOT EXISTS body_rows (id INTEGER PRIMARY KEY);
CREATE VIRTUAL TABLE IF NOT EXISTS body_fts USING fts5(
    body, content = '', contentless_delete = 1, tokenize = 'unicode61 remove_diacritics 1'
);
CREATE TRIGGER IF NOT EXISTS emails_body_ad AFTER DELETE ON emails BEGIN %s END;
CREATE TRIGGER IF NOT EXISTS emails_body_au AFTER UPDATE OF file_mtime ON emails
WHEN old.file_mtime <> new.file_mtime BEGIN %s END;
""" % (_FORGET, _FORGET)
_DROP = """
DROP TRIGGER IF EXISTS emails_body_ad;
DROP TRIGGER IF EXISTS emails_body_au;
DROP TABLE IF EXISTS body_fts;
DROP TABLE IF EXISTS body_rows;
"""


def present(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'body_rows'").fetchone() is not None


def prepare(conn: sqlite3.Connection, wanted: bool) -> bool:
    """Make the writer's index match the setting: create the word index, or drop it. Returns whether it is kept."""
    if wanted and sqlite3.sqlite_version_info < _MIN_SQLITE:
        logger.warning("⚠️ email.full_body needs SQLite 3.43 or newer, this Python has %s; bodies are not indexed",
                       sqlite3.sqlite_version)
        wanted = False
    if wanted:
        conn.executescript(_DDL)
    elif present(conn):
        conn.executescript(_DROP)
        logger.info("ℹ️ full-body index removed")
    conn.commit()
    return wanted


def indexed(conn: sqlite3.Connection) -> set[int]:
    """The row ids whose whole body is indexed."""
    return {int(r[0]) for r in conn.execute("SELECT id FROM body_rows")}


def put(conn: sqlite3.Connection, row_id: int, text: str) -> None:
    """Index one mail's body, replacing what it had."""
    conn.execute("DELETE FROM body_fts WHERE rowid = ?", (row_id,))
    conn.execute("INSERT INTO body_fts (rowid, body) VALUES (?, ?)", (row_id, text[:BODY_CHARS]))
    conn.execute("INSERT OR IGNORE INTO body_rows (id) VALUES (?)", (row_id,))


def scrub(conn: sqlite3.Connection) -> None:
    """Rewrite the word index without the words of removed mails."""
    conn.execute("INSERT INTO body_fts (body_fts) VALUES ('optimize')")


def missing(conn: sqlite3.Connection) -> int:
    """The mails a lookup can only search by their stored first characters."""
    total = int(conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0])
    if not present(conn):
        return total
    return total - int(conn.execute("SELECT COUNT(*) FROM body_rows").fetchone()[0])
