"""The move map: which folder used to be at a path that a later scan no longer finds it at.

Each finished scan is compared with the root's previous index by file ID, the
volume's own number for a folder, which a rename or a move on the volume keeps.
A folder that left its path is recorded as ``old path -> file ID``, not as
``old path -> new path``: the current indexes say where that ID is now, so a
folder moved ten times still needs one lookup and no chain to follow.

Only the folder that itself moved is recorded, never the thousands below it: a
path inside a moved folder resolves through that folder's row
(``src/scan/folder_resolve.py``). A row also names the folder it was in by ID,
so it is still found once that one has moved too. A deleted folder is recorded too, so a new
folder of the same name elsewhere is never taken for it.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from src.scan import store
from src.scan.index import Index, open_index
from src.settings.roots import Root, normalize

logger = logging.getLogger(__name__)

# A departed folder no scan lists any more is kept this long, so one night's unreadable parent, or a folder
# waiting in the Recycle Bin, loses nothing; past it only the deleted ones are dropped, so the map stays small.
KEEP_UNLISTED_S = 30 * 86_400.0

# The new index is ``main``, the previous one ``prev``; ``po`` and ``pn`` are the parents. CROSS JOIN keeps the
# previous folders outermost, in id order, with one key lookup each in the rest.
_MOVED_SQL = """
SELECT o.id, o.name, n.name, po.file_id = pn.file_id
FROM prev.folders o
CROSS JOIN prev.folders po ON po.id = o.parent
CROSS JOIN main.folders n ON n.file_id = o.file_id
CROSS JOIN main.folders pn ON pn.id = n.parent
WHERE o.file_id != 0 AND (po.file_id != pn.file_id OR o.name != n.name)
"""
# Gone from this root, while its parent is still listed and holds no folder of that name: a deleted folder
# below a deleted one adds nothing, and one replaced in place still answers at its path.
_GONE_SQL = """
SELECT o.id
FROM prev.folders o
CROSS JOIN prev.folders po ON po.id = o.parent
CROSS JOIN main.folders here ON here.file_id = po.file_id
WHERE o.file_id != 0
  AND NOT EXISTS (SELECT 1 FROM main.folders n WHERE n.file_id = o.file_id)
  AND NOT EXISTS (SELECT 1 FROM main.folders s WHERE s.parent = here.id AND s.name = o.name COLLATE NOCASE)
"""


@dataclass(frozen=True)
class Departure:
    """One folder that left a path, and when the scan that noticed ran."""

    volume: str
    file_id: int
    left_at: float


def path_key(base: str, names: list[str]) -> str:
    """How a departed folder's path is compared: ``base`` as ``roots.normalize`` spells it, then ``names`` in one case."""
    return os.sep.join([base.rstrip("\\/"), *(os.path.normcase(n) for n in names)])


def _departed(conn: sqlite3.Connection) -> Iterator[int]:
    """The ids, in the previous index, of the folders that left their path."""
    for fid, old, new, same_parent in conn.execute(_MOVED_SQL):
        # A name that only changed case still answers at its old path.
        if not same_parent or os.path.normcase(old) != os.path.normcase(new):
            yield int(fid)
    for (fid,) in conn.execute(_GONE_SQL):
        yield int(fid)


def _compare(root: Root, previous: Path, current: Path) -> int:
    """Record what left its path between two indexes of ``root``; returns how many folders did."""
    with closing(open_index(previous)) as before, closing(open_index(current)) as now:
        old, new = Index(before), Index(now)
        volume = new.volume()
        if not volume or old.volume() != volume:
            logger.info("ℹ️ root %s: no folder IDs to compare with the previous scan", root.key)
            return 0
        now.execute("ATTACH DATABASE ? AS prev", (previous.as_uri() + "?mode=ro&immutable=1",))
        at, base = time.time(), normalize(root.path)
        rows = []
        for fid in set(_departed(now)):
            folder = old.folder(fid)
            rows.append((path_key(base, [p["name"] for p in old.path(fid)][1:]), volume, folder["file_id"],
                         old.folder(folder["parent"])["file_id"], os.path.normcase(folder["name"]), at, at))
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO folder_departures (path_key, volume, file_id, parent_id, name_key, left_at, listed_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (path_key, volume, file_id) DO UPDATE SET parent_id = excluded.parent_id, "
            "left_at = excluded.left_at, listed_at = excluded.listed_at",
            rows)
    return len(rows)


def record(root: Root, previous: Path, current: Path) -> None:
    """Compare a root's new index with its previous one. A failure is logged and never fails the scan."""
    t0 = time.monotonic()
    try:
        count = _compare(root, previous, current)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("⚠️ root %s: the folders that moved since the previous scan could not be recorded: %s", root.key, exc)
        return
    logger.info("ℹ️ root %s: %d folders left their path since the previous scan (compared in %.1f s)",
                root.key, count, time.monotonic() - t0)


def forget_gone(indexes: list[Path]) -> None:
    """Drop the departed folders that none of the current ``indexes`` has listed for ``KEEP_UNLISTED_S``."""
    now = time.time()
    try:
        with store.connect() as conn:
            wanted = [(str(r[0]), int(r[1])) for r in conn.execute("SELECT DISTINCT volume, file_id FROM folder_departures")]
        listed: set[tuple[str, int]] = set()
        for path in indexes:
            with closing(open_index(path)) as handle:
                index = Index(handle)
                volume = index.volume()
                listed.update((v, i) for v, i in wanted if v == volume and index.folders_by_file_id(i))
        with store.connect() as conn:
            conn.executemany("UPDATE folder_departures SET listed_at = ? WHERE volume = ? AND file_id = ?",
                             [(now, v, i) for v, i in listed])
            dropped = conn.execute("DELETE FROM folder_departures WHERE listed_at < ?", (now - KEEP_UNLISTED_S,)).rowcount
    except (OSError, sqlite3.Error) as exc:
        logger.warning("⚠️ the move map could not be tidied: %s", exc)
        return
    logger.info("ℹ️ move map: %d departed folders still listed, %d not, %d rows dropped",
                len(listed), len(wanted) - len(listed), dropped)


def _read(where: str, values: tuple[object, ...]) -> list[Departure]:
    with store.connect() as conn:
        # security-exempt: where is one of the two constants below; every value is bound
        rows = conn.execute("SELECT volume, file_id, left_at FROM folder_departures WHERE " + where + " ORDER BY left_at DESC",
                            values).fetchall()
    return [Departure(str(r[0]), int(r[1]), float(r[2])) for r in rows]


def left_path(key: str) -> list[Departure]:
    """The folders that left the path ``key`` (:func:`path_key`), the latest first."""
    return _read("path_key = ?", (key,))


def left_folder(volume: str, parent_id: int, name: str) -> list[Departure]:
    """The folders called ``name`` that left the folder ``parent_id``, wherever that one was then, the latest first."""
    return _read("volume = ? AND parent_id = ? AND name_key = ?", (volume, parent_id, os.path.normcase(name)))
