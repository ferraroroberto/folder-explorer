"""Take moved items out of a scan index, so every view's totals are right without a rescan.

An index never changes once written (open readers rely on it), so a corrected
copy is written beside it and the scan's row is pointed at the copy. The scan id
and every id in it stay: a removed subtree leaves a gap in the id range, which
range queries pass over. The copy is never vacuumed, which would renumber files.

One folder can hold very many of the items moved, and one search word very many
folders, so each folder is read once for names and each word rewritten once.
"""

from __future__ import annotations

import bisect
import logging
import shutil
import sqlite3
from array import array
from pathlib import Path
from typing import Any, Optional

from src import atomic_write, runtime_files, store, winfs
from src.folder_match import IDS_TYPE, fold, name_words, unpack_ids
from src.scanner import PERSON_FOLDER_RE
from src.scanner import extension as ext_of

logger = logging.getLogger(__name__)

# The totals a scan row and a folder row share.
_TOTALS = ("size", "alloc", "files", "online_files", "online_size")


def _ancestors(conn: sqlite3.Connection, fid: Optional[int]) -> list[int]:
    out = []
    while fid is not None:
        out.append(fid)
        fid = conn.execute("SELECT parent FROM folders WHERE id = ?", (fid,)).fetchone()[0]
    return out


def _subtract(conn: sqlite3.Connection, ids: list[int], delta: dict[str, int]) -> None:
    columns = list(delta)
    conn.executemany("UPDATE folders SET " + ", ".join(c + " = " + c + " - ?" for c in columns) + " WHERE id = ?",
                     [[delta[c] for c in columns] + [fid] for fid in ids])


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone() is not None


class _Patch:
    """The removals applied to one writable copy."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._folders: dict[int, dict[str, int]] = {}
        self._files: dict[int, dict[str, int]] = {}
        self._ranges: list[tuple[int, int]] = []
        self._words: set[str] = set()
        self.gone = {c: 0 for c in (*_TOTALS, "folders")}

    def _find_folder(self, names: list[str]) -> Optional[int]:
        current = 0
        for name in names:
            if current not in self._folders:
                found = self.conn.execute("SELECT id, name FROM folders WHERE parent = ?", (current,))
                self._folders[current] = {row[1].casefold(): row[0] for row in found}
            # A folder removed since this read stays listed here; ``remove`` asks whether its row is still there.
            child = self._folders[current].get(name.casefold())
            if child is None:
                return None
            current = child
        return current

    def remove(self, names: list[str], kind: str) -> bool:
        """Take the folder or file ``names`` spells below the root out; False when this index does not hold it."""
        if kind == "folder":
            fid = self._find_folder(names)
            if not fid or self.conn.execute("SELECT 1 FROM folders WHERE id = ?", (fid,)).fetchone() is None:
                return False
            self._remove_folder(fid)
            return True
        folder = self._find_folder(names[:-1]) if len(names) > 1 else 0
        return folder is not None and self._remove_file(folder, names[-1])

    def _count(self, delta: dict[str, int], folders: int) -> None:
        for key, value in delta.items():
            self.gone[key] += value
        self.gone["folders"] += folders

    def _remove_folder(self, fid: int) -> None:
        """Delete folder ``fid`` and everything below it, and take its totals off every folder above."""
        conn = self.conn
        row = conn.execute("SELECT parent, name, hi, folders, errors, " + ", ".join(_TOTALS) + " FROM folders WHERE id = ?",
                           (fid,)).fetchone()
        hi = row["hi"]
        above = _ancestors(conn, row["parent"])
        delta = {c: int(row[c]) for c in _TOTALS}
        names = [r[0] for r in conn.execute("SELECT name FROM folders WHERE id BETWEEN ? AND ?", (fid, hi))]
        for name in names:
            self._words |= name_words(fold(name))
        self._ranges.append((fid, hi))
        for table, column in (("files", "folder_id"), ("folder_ext", "folder_id"), ("folders", "id")):
            conn.execute("DELETE FROM " + table + " WHERE " + column + " BETWEEN ? AND ?", (fid, hi))
        for table in ("folder_paths", "folder_people"):
            if _has_table(conn, table):
                conn.execute("DELETE FROM " + table + " WHERE id BETWEEN ? AND ?", (fid, hi))
        if _has_table(conn, "folder_people") and PERSON_FOLDER_RE.match(row["name"]):
            conn.execute("UPDATE folder_people SET people = people - 1 WHERE id = ?", (row["parent"],))
            conn.execute("DELETE FROM folder_people WHERE id = ? AND people <= 0", (row["parent"],))
        _subtract(conn, above, {**delta, "folders": int(row["folders"]) + 1, "errors": int(row["errors"])})
        for parent in above:
            # The range ends at the last folder still in it: that is what says whether it has any below.
            end = conn.execute("SELECT hi FROM folders WHERE id = ?", (parent,)).fetchone()[0]
            last = conn.execute("SELECT MAX(id) FROM folders WHERE id BETWEEN ? AND ?", (parent, end)).fetchone()[0]
            conn.execute("UPDATE folders SET hi = ? WHERE id = ?", (last, parent))
        self._count(delta, len(names))

    def _remove_file(self, folder: int, name: str) -> bool:
        conn = self.conn
        if folder not in self._files:
            found = conn.execute("SELECT rowid, name FROM files WHERE folder_id = ?", (folder,))
            self._files[folder] = {row[1].casefold(): row[0] for row in found}
        rowid = self._files[folder].pop(name.casefold(), None)
        row = None if rowid is None else conn.execute("SELECT * FROM files WHERE rowid = ?", (rowid,)).fetchone()
        if row is None:
            return False
        online = winfs.is_online_only(row["attrs"])
        delta = {"size": int(row["size"]), "alloc": int(row["alloc"]), "files": 1, "online_files": int(online),
                 "online_size": int(row["size"]) if online else 0}
        conn.execute("DELETE FROM files WHERE rowid = ?", (rowid,))
        columns = list(delta)
        conn.execute("UPDATE folder_ext SET " + ", ".join(c + " = " + c + " - ?" for c in columns) + " WHERE folder_id = ? AND ext = ?",
                     [delta[c] for c in columns] + [folder, ext_of(row["name"])])
        conn.execute("DELETE FROM folder_ext WHERE folder_id = ? AND ext = ? AND files <= 0", (folder, ext_of(row["name"])))
        _subtract(conn, _ancestors(conn, folder), delta)
        self._count(delta, 0)
        return True

    def forget_words(self) -> None:
        """Take the removed folders out of the folder-search words, once all of them are known."""
        if not self._ranges or not _has_table(self.conn, "folder_words"):
            return
        ranges = sorted(self._ranges)
        starts = [lo for lo, _ in ranges]

        def removed(fid: int) -> bool:
            at = bisect.bisect_right(starts, fid) - 1
            return at >= 0 and fid <= ranges[at][1]

        for word in self._words:
            row = self.conn.execute("SELECT ids FROM folder_words WHERE word = ?", (word,)).fetchone()
            if row is None:
                continue
            left = array(IDS_TYPE, (i for i in unpack_ids(row[0]) if not removed(i)))
            if left:
                self.conn.execute("UPDATE folder_words SET ids = ? WHERE word = ?", (left.tobytes(), word))
            else:
                self.conn.execute("DELETE FROM folder_words WHERE word = ?", (word,))


def _next_name(current: str) -> str:
    """``c-12.sqlite3`` becomes ``c-12.r1.sqlite3``, then ``c-12.r2.sqlite3``."""
    stem = current[: -len(".sqlite3")]
    base, dot, number = stem.rpartition(".r")
    if dot and number.isdigit():
        return "%s.r%d.sqlite3" % (base, int(number) + 1)
    return stem + ".r1.sqlite3"


def patch(scan: dict[str, Any], removals: list[tuple[list[str], str]]) -> bool:
    """Write the corrected copy of ``scan``'s index without ``removals`` (``(names below the root, kind)``).

    Returns whether anything was in it to take out. The caller holds the scan lock.
    """
    source: Path = store.index_dir() / scan["index_file"]
    name = _next_name(scan["index_file"])
    part = store.index_dir() / (name + ".part")
    shutil.copyfile(source, part)
    conn = runtime_files.connect(part)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        work = _Patch(conn)
        found = sum(work.remove(names, kind) for names, kind in removals if names)
        work.forget_words()
        conn.commit()
    except BaseException:
        conn.close()
        part.unlink(missing_ok=True)
        raise
    conn.close()
    if not found:
        part.unlink(missing_ok=True)
        return False
    atomic_write.swap_in(part, store.index_dir() / name)
    store.replace_index(int(scan["id"]), name, work.gone)
    logger.info("✅ reclaim: scan %d now reads %s (%d files, %d bytes on disk fewer)", scan["id"], name, work.gone["files"],
                work.gone["alloc"])
    return True
