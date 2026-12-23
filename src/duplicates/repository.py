"""What Duplicates keeps in ``state.sqlite3``: each hashed file's hashes, and the history of its runs.

A hash holds only while the file's size and modified time are the ones it was
taken at, so an unchanged file is never read twice.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Optional

from src.scan import store


@dataclass(frozen=True)
class Hashes:
    size: int
    mtime: int
    identity: str
    links: int
    partial: str
    full: Optional[str] = None

    def current(self, size: int, mtime: int) -> bool:
        return self.size == size and self.mtime == mtime


def all_hashes() -> dict[str, Hashes]:
    """Every stored hash by case-folded path."""
    with store.connect() as conn:
        rows = conn.execute("SELECT * FROM file_hashes").fetchall()
    return {r["path_key"]: Hashes(r["size"], r["mtime"], r["identity"], r["links"], r["partial"], r["full"]) for r in rows}


def remember(path_key: str, hashes: Hashes) -> None:
    with store.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO file_hashes (path_key, size, mtime, identity, links, partial, full) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (path_key, hashes.size, hashes.mtime, hashes.identity, hashes.links, hashes.partial, hashes.full))


def forget(path_keys: list[str]) -> None:
    """Drop hashes a fresh read disagreed with, so the next run reads those files again."""
    with store.connect() as conn:
        conn.executemany("DELETE FROM file_hashes WHERE path_key = ?", [(key,) for key in path_keys])


def begin_run(trigger: str) -> int:
    with store.connect() as conn:
        cur = conn.execute("INSERT INTO duplicate_runs (trigger, status, started_at) VALUES (?, ?, ?)",
                           (trigger, store.STATUS_RUNNING, time.time()))
        return int(cur.lastrowid or 0)


def update_run(run_id: int, counts: dict[str, int]) -> None:
    """Store a running run's counts so far; only a run still ``running`` is touched."""
    with store.connect() as conn:
        conn.execute("UPDATE duplicate_runs SET counts = ? WHERE id = ? AND status = ?",
                     (json.dumps(counts), run_id, store.STATUS_RUNNING))


def finish_run(run_id: int, status: str, counts: dict[str, int], message: str) -> None:
    with store.connect() as conn:
        conn.execute("UPDATE duplicate_runs SET status = ?, finished_at = ?, counts = ?, message = ? WHERE id = ?",
                     (status, time.time(), json.dumps(counts), message, run_id))


def settle_runs() -> int:
    """Mark runs a dead process left ``running`` as interrupted; call only while holding the duplicates lock."""
    with store.connect() as conn:
        return conn.execute("UPDATE duplicate_runs SET status = ?, finished_at = ?, message = ? WHERE status = ?",
                            (store.STATUS_INTERRUPTED, time.time(), "the run stopped before it finished",
                             store.STATUS_RUNNING)).rowcount


def runs(limit: int = 1) -> list[dict[str, Any]]:
    """The newest runs first, each with its counts decoded."""
    with store.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM duplicate_runs ORDER BY id DESC LIMIT ?", (limit,))]
    for r in rows:
        r["counts"] = json.loads(r["counts"]) if r["counts"] else {}
    return rows


def finished_at() -> Optional[float]:
    """When the newest run that finished ``ok`` did; None before the first."""
    with store.connect() as conn:
        row = conn.execute("SELECT MAX(finished_at) FROM duplicate_runs WHERE status = ?", (store.STATUS_OK,)).fetchone()
    return None if row[0] is None else float(row[0])
