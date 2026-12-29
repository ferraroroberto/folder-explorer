"""The scan history and the current index of each root, in the runtime-data folder.

``state.sqlite3`` holds one row per scan: its root, trigger, live counters
while it runs, and the totals and index file once it finishes. Each finished
scan writes its own index file (``index/<root>-<scan id>.sqlite3``); the
root's current index is the newest scan that finished ``ok``. A failed or
interrupted scan therefore never replaces a good index, and a browser
reading the previous index is never pulled out from under. A Reclaimable move
points the same scan at a corrected copy (:func:`replace_index`).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from src.runtime_data import runtime_data_dir
from src.scan.run_state import RunState

logger = logging.getLogger(__name__)

APP = "folder-explorer"

# The local view and tap log, beside the scan history.
USAGE_DB = "usage.sqlite3"

# The texts a row's ``status`` column holds: the run state's own vocabulary, spelled once in src/scan/run_state.py.
STATUS_RUNNING = RunState.RUNNING.value
STATUS_OK = RunState.OK.value
STATUS_FAILED = RunState.FAILED.value
STATUS_INTERRUPTED = RunState.INTERRUPTED.value

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY,
    root_key TEXT NOT NULL,
    root_path TEXT NOT NULL,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    folders INTEGER NOT NULL DEFAULT 0,
    files INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    alloc INTEGER NOT NULL DEFAULT 0,
    online_files INTEGER NOT NULL DEFAULT 0,
    online_size INTEGER NOT NULL DEFAULT 0,
    skipped_links INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    index_file TEXT,
    message TEXT
);
CREATE INDEX IF NOT EXISTS scans_root ON scans(root_key, id);
CREATE TABLE IF NOT EXISTS folder_departures (
    path_key TEXT NOT NULL,
    volume TEXT NOT NULL,
    file_id INTEGER NOT NULL,
    parent_id INTEGER NOT NULL,
    name_key TEXT NOT NULL,
    left_at REAL NOT NULL,
    listed_at REAL NOT NULL,
    PRIMARY KEY (path_key, volume, file_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS folder_departures_parent ON folder_departures(volume, parent_id, name_key);
CREATE INDEX IF NOT EXISTS folder_departures_folder ON folder_departures(file_id, volume);
CREATE TABLE IF NOT EXISTS email_runs (
    id INTEGER PRIMARY KEY,
    trigger TEXT NOT NULL,
    scope TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    counts TEXT,
    message TEXT
);
CREATE TABLE IF NOT EXISTS saved_searches (
    id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL,
    name TEXT NOT NULL,
    query TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (mode, query)
);
CREATE TABLE IF NOT EXISTS found_docs (
    id INTEGER PRIMARY KEY,
    root_key TEXT NOT NULL,
    scan_id INTEGER NOT NULL,
    folder_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    UNIQUE (root_key, scan_id, folder_id, name)
);
CREATE TABLE IF NOT EXISTS recent_docs (
    root_key TEXT NOT NULL,
    rel TEXT NOT NULL,
    opened_at REAL NOT NULL,
    PRIMARY KEY (root_key, rel)
);
CREATE TABLE IF NOT EXISTS shortlist (
    id INTEGER PRIMARY KEY,
    root_key TEXT NOT NULL,
    rel TEXT NOT NULL,
    size INTEGER NOT NULL,
    alloc INTEGER NOT NULL,
    added_at REAL NOT NULL,
    UNIQUE (root_key, rel)
);
CREATE TABLE IF NOT EXISTS filed_mails (
    id INTEGER PRIMARY KEY,
    filed_at REAL NOT NULL,
    day TEXT NOT NULL,
    path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    message_id TEXT NOT NULL,
    subject TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS filed_mails_day ON filed_mails(day, filed_at);
CREATE INDEX IF NOT EXISTS filed_mails_path ON filed_mails(path_key);
CREATE TABLE IF NOT EXISTS filed_since (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_hashes (
    path_key TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    identity TEXT NOT NULL,
    links INTEGER NOT NULL,
    partial TEXT NOT NULL,
    full TEXT
);
CREATE TABLE IF NOT EXISTS duplicate_runs (
    id INTEGER PRIMARY KEY,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    counts TEXT,
    message TEXT
);
"""

# Recent documents kept; the sidebar shows fewer, so one that left the scan still leaves a full list.
RECENT_KEEP = 20

# Files the cleanup shortlist holds at most: a review list, not a second index.
SHORTLIST_MAX = 200

SEARCH_MODES = ("emails", "folders")

_COUNTERS = ("folders", "files", "size", "alloc", "online_files", "online_size", "skipped_links", "errors")

# A Settings read reuses the last sum of the index files while the index folder is unchanged and the sum is
# younger than this, so opening Settings lists no folder; a live scan grows its file without touching the
# folder, which is what the age bounds.
INDEX_BYTES_MAX_AGE_S = 60.0
# index folder -> (its modified time in ns, when the sum was taken, the sum).
_index_bytes_seen: dict[str, tuple[int, float, int]] = {}


def data_dir() -> Path:
    """The app's runtime-data folder, created on first use."""
    return runtime_data_dir(APP, create=True)


def index_dir() -> Path:
    path = data_dir() / "index"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _sum_index_files(folder: Path) -> int:
    total = 0
    for path in folder.glob("*.sqlite3"):
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def index_bytes(clock: Callable[[], float] = time.monotonic) -> int:
    """The scan indexes' total size, summed again only when the index folder changed or the last sum aged out."""
    folder = index_dir()
    try:
        stamp = folder.stat().st_mtime_ns
    except OSError:
        return 0
    now = clock()
    seen = _index_bytes_seen.get(str(folder))
    if seen is not None and seen[0] == stamp and now - seen[1] < INDEX_BYTES_MAX_AGE_S:
        return seen[2]
    total = _sum_index_files(folder)
    _index_bytes_seen[str(folder)] = (stamp, now, total)
    return total


def index_name(root_key: str, scan_id: int) -> str:
    """The index file one scan of one root writes."""
    return "%s-%d.sqlite3" % (root_key, scan_id)


def state_path() -> Path:
    return data_dir() / "state.sqlite3"


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """One short-lived connection to the state database."""
    conn = sqlite3.connect(str(state_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def begin_scan(root_key: str, root_path: str, trigger: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO scans (root_key, root_path, trigger, status, started_at) VALUES (?, ?, ?, ?, ?)",
            (root_key, root_path, trigger, STATUS_RUNNING, time.time()),
        )
        return int(cur.lastrowid or 0)


def update_progress(scan_id: int, counters: dict[str, int]) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE scans SET " + ", ".join(c + " = ?" for c in _COUNTERS) + " WHERE id = ?",
            [int(counters.get(c, 0)) for c in _COUNTERS] + [scan_id],
        )


def finish_scan(scan_id: int, status: str, counters: dict[str, int], index_file: Optional[str], message: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE scans SET status = ?, finished_at = ?, index_file = ?, message = ?, "
            + ", ".join(c + " = ?" for c in _COUNTERS) + " WHERE id = ?",
            [status, time.time(), index_file, message] + [int(counters.get(c, 0)) for c in _COUNTERS] + [scan_id],
        )


def replace_index(scan_id: int, index_file: str, gone: dict[str, int]) -> None:
    """Point a finished scan at its corrected index and take what left it off the scan's totals.

    The scan's id and times stay: no scan ran, so the schedule and "Scanned ... ago" are unchanged.
    """
    columns = [c for c in _COUNTERS if c in gone]
    with connect() as conn:
        conn.execute("UPDATE scans SET index_file = ?, " + ", ".join(c + " = MAX(" + c + " - ?, 0)" for c in columns) + " WHERE id = ?",
                     [index_file] + [int(gone[c]) for c in columns] + [scan_id])


def settle_interrupted() -> int:
    """Mark scans left ``running`` by a process that died as ``interrupted``.

    Only call while holding the scan lock: then no scan can really be running.
    """
    with connect() as conn:
        cur = conn.execute(
            "UPDATE scans SET status = ?, finished_at = ?, message = ? WHERE status = ?",
            (STATUS_INTERRUPTED, time.time(), "the scan stopped before it finished", STATUS_RUNNING),
        )
        return cur.rowcount


def _row(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
    return dict(row) if row is not None else None


def latest_scan(root_key: str) -> Optional[dict[str, Any]]:
    with connect() as conn:
        return _row(conn.execute("SELECT * FROM scans WHERE root_key = ? ORDER BY id DESC LIMIT 1", (root_key,)).fetchone())


def newest_scan() -> Optional[dict[str, Any]]:
    """The most recent scan of any root, whatever its status."""
    with connect() as conn:
        return _row(conn.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 1").fetchone())


def current_index(root_key: str) -> Optional[dict[str, Any]]:
    """The newest scan of ``root_key`` that finished ``ok`` and whose index file exists."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM scans WHERE root_key = ? AND status = ? AND index_file IS NOT NULL ORDER BY id DESC LIMIT 3",
            (root_key, STATUS_OK),
        ).fetchall()
    for row in rows:
        if (index_dir() / row["index_file"]).exists():
            return dict(row)
    return None


def last_started() -> Optional[float]:
    """When the most recent scan of any root started, or ``None`` before the first."""
    with connect() as conn:
        row = conn.execute("SELECT MAX(started_at) AS t FROM scans").fetchone()
    return float(row["t"]) if row and row["t"] is not None else None


def running_scans() -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM scans WHERE status = ? ORDER BY id", (STATUS_RUNNING,))]


def prune_indexes(keep_per_root: int = 1) -> list[str]:
    """Delete index files older than each root's current one; returns the names removed.

    A file a reader still has open cannot be deleted on Windows; it stays and
    goes on the next prune. A running scan's file is kept too: the scan puts
    its finished index in place a moment before it records it.
    """
    with connect() as conn:
        keep = {
            r["index_file"]
            for r in conn.execute(
                "SELECT index_file FROM scans s WHERE status = ? AND index_file IS NOT NULL AND id IN "
                "(SELECT id FROM scans t WHERE t.root_key = s.root_key AND t.status = ? ORDER BY id DESC LIMIT ?)",
                (STATUS_OK, STATUS_OK, keep_per_root),
            )
        }
        keep |= {index_name(r["root_key"], int(r["id"]))
                 for r in conn.execute("SELECT id, root_key FROM scans WHERE status = ?", (STATUS_RUNNING,))}
    removed = []
    for path in index_dir().glob("*.sqlite3"):
        if path.name in keep:
            continue
        try:
            path.unlink()
            removed.append(path.name)
            logger.info("ℹ️ pruned a replaced index: %s", path.name)
        except OSError as exc:
            logger.info("ℹ️ old index still in use, kept for the next prune: %s (%s)", path.name, exc)
    return removed


def saved_searches() -> list[dict[str, Any]]:
    """Every saved search, oldest first; the query text keeps its relative dates as typed."""
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT id, mode, name, query FROM saved_searches ORDER BY id")]


def save_search(mode: str, name: str, query: str) -> dict[str, Any]:
    """Save ``query`` under ``name``; saving the same query again renames it."""
    if mode not in SEARCH_MODES:
        raise ValueError("mode must be emails or folders")
    name, query = name.strip(), query.strip()
    if not query:
        raise ValueError("a saved search needs a query")
    with connect() as conn:
        conn.execute(
            "INSERT INTO saved_searches (mode, name, query, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (mode, query) DO UPDATE SET name = excluded.name",
            (mode, name or query, query, time.time()),
        )
        row = conn.execute("SELECT id, mode, name, query FROM saved_searches WHERE mode = ? AND query = ?", (mode, query)).fetchone()
    return dict(row)


def delete_search(search_id: int) -> bool:
    with connect() as conn:
        return conn.execute("DELETE FROM saved_searches WHERE id = ?", (search_id,)).rowcount > 0


def remember_found(root_key: str, scan_id: int, folder_id: int, name: str) -> int:
    """The lasting number of a Markdown file a scan missed, found in its scanned folder; the same file keeps its number."""
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO found_docs (root_key, scan_id, folder_id, name) VALUES (?, ?, ?, ?)",
                     (root_key, scan_id, folder_id, name))
    number = found_number(root_key, scan_id, folder_id, name)
    if number is None:
        raise RuntimeError("a found file was not recorded")
    return number


def found_doc(root_key: str, scan_id: int, number: int) -> Optional[tuple[int, str]]:
    """The scanned folder and the name a found file's number stands for, or None."""
    with connect() as conn:
        row = conn.execute("SELECT folder_id, name FROM found_docs WHERE id = ? AND root_key = ? AND scan_id = ?",
                           (number, root_key, scan_id)).fetchone()
    return (int(row["folder_id"]), str(row["name"])) if row else None


def found_number(root_key: str, scan_id: int, folder_id: int, name: str) -> Optional[int]:
    """The number a file found in this scan already has, or None."""
    with connect() as conn:
        row = conn.execute("SELECT id FROM found_docs WHERE root_key = ? AND scan_id = ? AND folder_id = ? AND name = ?",
                           (root_key, scan_id, folder_id, name)).fetchone()
    return int(row["id"]) if row else None


def touch_recent(root_key: str, rel: list[str]) -> None:
    """Mark the document at ``rel`` (names below its root) opened now, keeping the newest ``RECENT_KEEP``."""
    with connect() as conn:
        conn.execute("INSERT INTO recent_docs (root_key, rel, opened_at) VALUES (?, ?, ?) "
                     "ON CONFLICT (root_key, rel) DO UPDATE SET opened_at = excluded.opened_at",
                     (root_key, json.dumps(rel), time.time()))
        conn.execute("DELETE FROM recent_docs WHERE rowid NOT IN "
                     "(SELECT rowid FROM recent_docs ORDER BY opened_at DESC LIMIT ?)", (RECENT_KEEP,))


def recent_docs() -> list[tuple[str, list[str]]]:
    """``(root key, names below the root)`` of the documents opened last, newest first."""
    with connect() as conn:
        rows = conn.execute("SELECT root_key, rel FROM recent_docs ORDER BY opened_at DESC").fetchall()
    return [(str(r["root_key"]), list(json.loads(r["rel"]))) for r in rows]


def shortlist_add(root_key: str, rel: list[str], size: int, alloc: int) -> None:
    """Keep the file at ``rel`` (names below its root) on the cleanup shortlist; marking it again keeps its place."""
    with connect() as conn:
        known = conn.execute("SELECT 1 FROM shortlist WHERE root_key = ? AND rel = ?", (root_key, json.dumps(rel))).fetchone()
        if known is not None:
            return
        if conn.execute("SELECT COUNT(*) FROM shortlist").fetchone()[0] >= SHORTLIST_MAX:
            raise ValueError("the shortlist holds %d files: remove some first" % SHORTLIST_MAX)
        conn.execute("INSERT INTO shortlist (root_key, rel, size, alloc, added_at) VALUES (?, ?, ?, ?, ?)",
                     (root_key, json.dumps(rel), size, alloc, time.time()))


def shortlist_remove(entry_id: int) -> bool:
    with connect() as conn:
        return conn.execute("DELETE FROM shortlist WHERE id = ?", (entry_id,)).rowcount > 0


def shortlist() -> list[dict[str, Any]]:
    """Every shortlisted file, newest first: its id, root key, names below the root and the sizes it had when marked."""
    with connect() as conn:
        rows = conn.execute("SELECT id, root_key, rel, size, alloc, added_at FROM shortlist ORDER BY added_at DESC, id DESC").fetchall()
    return [{**dict(r), "rel": list(json.loads(r["rel"]))} for r in rows]


def begin_email_run(trigger: str, scope: str) -> int:
    with connect() as conn:
        cur = conn.execute("INSERT INTO email_runs (trigger, scope, status, started_at) VALUES (?, ?, ?, ?)",
                           (trigger, scope, STATUS_RUNNING, time.time()))
        return int(cur.lastrowid or 0)


def update_email_run_counts(run_id: int, counts: dict[str, int]) -> None:
    """Store a running email run's counts so far; only a run still ``running`` is touched."""
    with connect() as conn:
        conn.execute("UPDATE email_runs SET counts = ? WHERE id = ? AND status = ?",
                     (json.dumps(counts), run_id, STATUS_RUNNING))


def finish_email_run(run_id: int, status: str, counts: dict[str, int], message: str = "") -> None:
    with connect() as conn:
        conn.execute("UPDATE email_runs SET status = ?, finished_at = ?, counts = ?, message = ? WHERE id = ?",
                     (status, time.time(), json.dumps(counts), message, run_id))


def settle_email_runs() -> int:
    """Mark email runs a dead process left ``running`` as interrupted; call only while holding the email lock."""
    with connect() as conn:
        return conn.execute("UPDATE email_runs SET status = ?, finished_at = ?, message = ? WHERE status = ?",
                            (STATUS_INTERRUPTED, time.time(), "the run stopped before it finished", STATUS_RUNNING)).rowcount


def email_history() -> tuple[int, int]:
    """How many email runs are recorded and how many of them finished ``ok``."""
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(status = ?), 0) AS ok FROM email_runs", (STATUS_OK,)).fetchone()
    return int(row["n"]), int(row["ok"])


def last_full_email_run() -> Optional[dict[str, Any]]:
    """The newest email run over every email folder that finished ``ok``: how far the index is known to be complete."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM email_runs WHERE scope = 'all' AND status = ? ORDER BY id DESC LIMIT 1",
                           (STATUS_OK,)).fetchone()
    return None if row is None else {**dict(row), "counts": json.loads(row["counts"]) if row["counts"] else {}}


def email_runs(limit: int = 10) -> list[dict[str, Any]]:
    """The newest email runs first, each with its counts decoded."""
    with connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM email_runs ORDER BY id DESC LIMIT ?", (limit,))]
    for r in rows:
        r["counts"] = json.loads(r["counts"]) if r["counts"] else {}
    return rows
