"""Read one root's index: folder trees, contents, largest files, percentiles and file types.

Every question takes a ``basis``: ``size`` (the logical length, what the
cloud stores) or ``disk`` (the bytes allocated on this PC), and an optional
``ext`` that narrows it to one file type. Subtree questions are range scans
over the pre-order folder ids (see ``src/scan/scanner.py``).
"""

from __future__ import annotations

import bisect
import math
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from src.files import runtime_files
from src.files.winfs import ONLINE_ONLY_ATTRS
from src.search.folder_match import edits, fold, name_words, unpack_ids

BASES = ("size", "disk")
# What deleting frees is the space on disk, not the length: a sparse or compressed file is far smaller than its length.
DEFAULT_BASIS = "disk"
NO_EXT = ""

# Caps on what one response carries; a folder with 100,000 subfolders
# still answers fast and the page stays light on a phone.
MAX_CHILDREN = 300
MAX_CONTENTS = 200
MAX_TYPES = 60

# Values per ``IN (...)``, well under SQLite's bound-parameter limit.
_SQL_CHUNK = 900
# Near words kept per query word, the shortest first; each widens the folders a near match reads.
MAX_NEAR = 40
# Folder words read for one query word's word-start range; past it the word is too common to look up by name.
MAX_PREFIX_WORDS = 2000
# Folders one query word's words may name before it is checked against paths instead: each one costs a subtree lookup.
MAX_NAMED = 20_000
# Folder words held in memory for the similar and closest tiers; a larger index ranks over the first ones only.
MAX_VOCABULARY = 1_000_000
# Above every character, so ``word < prefix + _PAST_PREFIX`` ends a prefix's key range.
_PAST_PREFIX = "\U0010ffff"
# SQLite's largest row id, above any a scan writes.
_PAST_ROWS = 2**63 - 1

# The largest files can be read off the size index, which covers the whole root: fast when the folder holds
# much of it, far slower than reading the folder's own files when it does not. So it is tried only for a
# folder with this share of the root's files, and the walk is capped, since a big share can still hold few
# big files; a walk that ends short falls back to the folder's own files.
SIZE_INDEX_LIST_SHARE = 0.1
# Files walked for a list of at most MAX_CONTENTS rows: tens of milliseconds wasted when it falls short.
SIZE_INDEX_LIST_WALK = 5_000
# A percentile asks for so many rows that only a folder holding nearly the whole root gains.
SIZE_INDEX_PERCENTILE_SHARE = 0.9
# A percentile's cap, as a multiple of the rows it asks for.
SIZE_INDEX_PERCENTILE_WALK = 2


def column(basis: str) -> str:
    """The files/folders column a basis sorts and sums by."""
    if basis not in BASES:
        raise ValueError("basis must be size or disk")
    return "alloc" if basis == "disk" else "size"


def open_index(path: Path) -> sqlite3.Connection:
    """A read-only connection; an index file never changes once written."""
    conn = runtime_files.connect_read_only(path, immutable=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def share(part: int, whole: int) -> float:
    return round(part * 100.0 / whole, 3) if whole else 0.0


class Index:
    """Queries over one open index connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._types: dict[tuple[int, str], dict[str, Any]] = {}
        self._knows_hidden: Optional[bool] = None
        self._stores_types: Optional[bool] = None
        self._folds_accents: Optional[bool] = None
        self._root_path: Optional[str] = None
        self._vocabulary: Optional[dict[int, list[str]]] = None

    def knows_hidden(self) -> bool:
        """Whether this index marks hidden items (one written before the ``hidden`` column does not)."""
        if self._knows_hidden is None:
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(folders)").fetchall()}
            self._knows_hidden = "hidden" in cols
        return self._knows_hidden

    def _visible(self, show_hidden: bool, alias: str = "") -> str:
        """The clause that leaves hidden rows out; empty when they show or the index can't tell."""
        return "" if show_hidden or not self.knows_hidden() else " AND " + alias + "hidden = 0"

    # ------------------------------------------------------------- folders

    def folder(self, fid: int) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM folders WHERE id = ?", (fid,)).fetchone()
        if row is None:
            raise KeyError("no such folder")
        return row

    def path(self, fid: int) -> list[dict[str, Any]]:
        """The folder's ancestors from the root down, itself last."""
        out = []
        cur: Optional[int] = fid
        while cur is not None:
            row = self.conn.execute("SELECT id, parent, name FROM folders WHERE id = ?", (cur,)).fetchone()
            if row is None:
                break
            out.append({"id": row["id"], "name": row["name"]})
            cur = row["parent"]
        return out[::-1]

    def totals(self, fid: int, ext: Optional[str]) -> dict[str, int]:
        """Size, on-disk, file, folder and online-only totals of a folder's subtree."""
        f = self.folder(fid)
        if ext is None:
            return {k: int(f[k]) for k in ("size", "alloc", "files", "folders", "online_files", "online_size", "errors")}
        row = self.conn.execute(
            "SELECT COALESCE(SUM(size),0) s, COALESCE(SUM(alloc),0) a, COALESCE(SUM(files),0) n, "
            "COALESCE(SUM(online_files),0) o, COALESCE(SUM(online_size),0) os, COUNT(DISTINCT folder_id) d "
            "FROM folder_ext WHERE ext = ? AND folder_id BETWEEN ? AND ?",
            (ext, f["lo"], f["hi"]),
        ).fetchone()
        return {"size": row["s"], "alloc": row["a"], "files": row["n"], "folders": row["d"],
                "online_files": row["o"], "online_size": row["os"], "errors": int(f["errors"])}

    def node(self, row: sqlite3.Row, ext: Optional[str], extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        t = extra if extra is not None else self.totals(int(row["id"]), ext)
        return {"id": row["id"], "name": row["name"], "size": t["size"], "disk": t["alloc"], "files": t["files"],
                "online_files": t["online_files"], "has_children": bool(t.get("has_children", row["hi"] > row["lo"])),
                "hidden": int(row["hidden"]) if "hidden" in row.keys() else 0}

    def children(self, fid: int, basis: str, ext: Optional[str], show_hidden: bool = True) -> dict[str, Any]:
        """Direct subfolders, heaviest first by ``basis``; with ``ext``, only those holding that type.

        Without ``show_hidden`` a hidden folder is left out, while every total still counts what it holds.
        """
        col = column(basis)
        if ext is None:
            rows = self.conn.execute(
                "SELECT * FROM folders WHERE parent = ?" + self._visible(show_hidden) + " ORDER BY " + col + " DESC", (fid,)
            ).fetchall()
            kids = [self.node(r, None, {**dict(r), "has_children": r["hi"] > r["lo"]}) for r in rows]
        else:
            rows = self.conn.execute(
                "SELECT f.id, f.name, f.lo, f.hi, " + ("f.hidden, " if self.knows_hidden() else "")
                + "SUM(e.size) size, SUM(e.alloc) alloc, SUM(e.files) files, "
                "SUM(e.online_files) online_files, SUM(CASE WHEN e.folder_id > f.lo THEN e.files ELSE 0 END) below "
                "FROM folders f JOIN folder_ext e ON e.ext = ? AND e.folder_id BETWEEN f.lo AND f.hi "
                "WHERE f.parent = ?" + self._visible(show_hidden, "f.") + " GROUP BY f.id ORDER BY " + col + " DESC",
                (ext, fid),
            ).fetchall()
            kids = [self.node(r, ext, {**dict(r), "has_children": r["below"] > 0}) for r in rows]
        return {"children": kids[:MAX_CHILDREN], "more": max(0, len(kids) - MAX_CHILDREN)}

    # --------------------------------------------------------------- files

    def _ext_clause(self, ext: Optional[str]) -> tuple[str, tuple[Any, ...]]:
        return (" AND ext = ?", (ext,)) if ext is not None else ("", ())

    def _file(self, r: sqlite3.Row, path: Optional[list[str]] = None) -> dict[str, Any]:
        keys = r.keys()
        out = {"name": r["name"], "ext": r["ext"], "size": r["size"], "disk": r["alloc"], "mtime": r["mtime"],
               "online": bool(r["attrs"] & ONLINE_ONLY_ATTRS), "hidden": int(r["hidden"]) if "hidden" in keys else 0}
        if "id" in keys:
            out["id"] = r["id"]
        if path is not None:
            out["path"] = path
        return out

    def _rel_path(self, folder_id: int, base_id: int, cache: dict[int, list[str]]) -> list[str]:
        """Folder names from just below ``base_id`` down to ``folder_id``."""
        if folder_id == base_id:
            return []
        if folder_id in cache:
            return cache[folder_id]
        row = self.conn.execute("SELECT parent, name FROM folders WHERE id = ?", (folder_id,)).fetchone()
        result = self._rel_path(int(row["parent"]), base_id, cache) + [row["name"]] if row and row["parent"] is not None else []
        cache[folder_id] = result
        return result

    def _first_file(self, fid: int) -> int:
        """The row id of the first file in folder ``fid`` or any folder after it; past every row when there is none.

        A scan writes files folder by folder in id order, so row ids rise with folder ids and a subtree's files
        are one range of row ids. The size indexes hold the row id but not the folder.
        """
        row = self.conn.execute(
            "SELECT rowid FROM files WHERE folder_id >= ? ORDER BY folder_id, rowid LIMIT 1", (fid,)).fetchone()
        return int(row[0]) if row else _PAST_ROWS

    def _heaviest(self, folder: sqlite3.Row, col: str, k: int, ext: Optional[str], show_hidden: bool,
                  share_needed: float, walk: int, columns: str = "rowid id, *") -> list[sqlite3.Row]:
        """The ``k`` heaviest files of the folder's subtree by ``col``.

        A folder big enough for the size index is read either way, so there equal files are ordered by row
        id to give the same rows both ways; see ``SIZE_INDEX_LIST_SHARE``. Elsewhere they stay unordered:
        ordering them makes SQLite's sort several times slower where many files are equal. Without ``*`` in
        ``columns`` the size index alone answers, sparing a read of the file's own row for each file walked.
        """
        clause, args = self._ext_clause(ext)
        shown = clause + self._visible(show_hidden)
        where = " WHERE folder_id BETWEEN ? AND ?" + shown
        bound = (folder["lo"], folder["hi"], *args)
        order = " ORDER BY " + col + " DESC"
        if ext is None and int(folder["files"]) >= share_needed * int(self.folder(0)["files"]):
            # security-exempt: col is from column(), columns and clauses are this class's own constants; values are bound
            rows = self.conn.execute(
                "SELECT * FROM (SELECT rowid id, " + columns.removeprefix("rowid id, ") + " FROM files INDEXED BY files_"
                + col + order + ", rowid DESC LIMIT ?) WHERE id >= ? AND id < ?" + shown + order + ", id DESC LIMIT ?",
                (walk, self._first_file(int(folder["lo"])), self._first_file(int(folder["hi"]) + 1), *args, k),
            ).fetchall()
            if len(rows) == k:
                return rows
            order += ", rowid DESC"
        return self.conn.execute("SELECT " + columns + " FROM files" + where + order + " LIMIT ?", (*bound, k)).fetchall()

    def largest(self, fid: int, n: int, basis: str, ext: Optional[str], show_hidden: bool = True) -> list[dict[str, Any]]:
        """The ``n`` largest files anywhere under the folder, each with its path below it."""
        f = self.folder(fid)
        rows = self._heaviest(f, column(basis), n, ext, show_hidden, SIZE_INDEX_LIST_SHARE, SIZE_INDEX_LIST_WALK)
        cache: dict[int, list[str]] = {}
        return [self._file(r, self._rel_path(int(r["folder_id"]), fid, cache)) for r in rows]

    def contents(self, fid: int, basis: str, ext: Optional[str], show_hidden: bool = True) -> dict[str, Any]:
        """The folder's own subfolders and files together, biggest first, and how many of them are hidden."""
        col = column(basis)
        clause, args = self._ext_clause(ext)
        shown = clause + self._visible(show_hidden)
        kids = self.children(fid, basis, ext, show_hidden)["children"]
        files = self.conn.execute(
            "SELECT rowid id, * FROM files WHERE folder_id = ?" + shown + " ORDER BY " + col + " DESC LIMIT ?",
            (fid, *args, MAX_CONTENTS),
        ).fetchall()
        items = [{"kind": "folder", **k} for k in kids] + [{"kind": "file", **self._file(r)} for r in files]
        key = "disk" if basis == "disk" else "size"
        items.sort(key=lambda it: it[key], reverse=True)
        # security-exempt: the appended clauses are this class's own constants; the folder id and ext are bound
        direct = self.conn.execute(
            "SELECT COUNT(*) FROM files WHERE folder_id = ?" + shown, (fid, *args)
        ).fetchone()[0]
        return {"items": items[:MAX_CONTENTS], "total_items": len(kids) + int(direct),
                "hidden_items": self._hidden_here(fid, ext)}

    def _hidden_here(self, fid: int, ext: Optional[str]) -> Optional[int]:
        """How many of the folder's own subfolders and files are hidden; None when the index can't tell."""
        if not self.knows_hidden():
            return None
        clause, args = self._ext_clause(ext)
        # security-exempt: clause is empty or a literal from _ext_clause; the folder id and ext are bound
        files = self.conn.execute(
            "SELECT COUNT(*) FROM files WHERE folder_id = ? AND hidden != 0" + clause, (fid, *args)
        ).fetchone()[0]
        if ext is None:
            folders = self.conn.execute(
                "SELECT COUNT(*) FROM folders WHERE parent = ? AND hidden != 0", (fid,)
            ).fetchone()[0]
        else:
            folders = self.conn.execute(
                "SELECT COUNT(DISTINCT f.id) FROM folders f JOIN folder_ext e ON e.ext = ? "
                "AND e.folder_id BETWEEN f.lo AND f.hi WHERE f.parent = ? AND f.hidden != 0",
                (ext, fid),
            ).fetchone()[0]
        return int(files) + int(folders)

    def file_row(self, file_id: int) -> sqlite3.Row:
        """One file's folder and name by its id, the ``id`` every file record carries."""
        row = self.conn.execute("SELECT folder_id, name FROM files WHERE rowid = ?", (file_id,)).fetchone()
        if row is None:
            raise KeyError("no such file")
        return row

    def file_record(self, file_id: int) -> dict[str, Any]:
        """One file's record by its id, as the listings give it, plus its ``folder_id``; ``KeyError`` when there is none."""
        row = self.conn.execute("SELECT rowid id, * FROM files WHERE rowid = ?", (file_id,)).fetchone()
        if row is None:
            raise KeyError("no such file")
        return {**self._file(row), "folder_id": int(row["folder_id"])}

    def files_by_ext(self, exts: Sequence[str], show_hidden: bool = True) -> list[dict[str, Any]]:
        """Every file whose extension is one of ``exts``, newest first, each with its ``folder_id``.

        ``folder_ext`` names the folders that hold such a file, so the walk over ``files`` skips the rest.
        """
        marks = ",".join("?" * len(exts))
        rows = self.conn.execute(
            "SELECT rowid id, * FROM files WHERE ext IN (" + marks + ") AND folder_id IN "
            "(SELECT folder_id FROM folder_ext WHERE ext IN (" + marks + "))" + self._visible(show_hidden)
            + " ORDER BY mtime DESC, name",
            (*exts, *exts),
        ).fetchall()
        return [{**self._file(r), "folder_id": int(r["folder_id"])} for r in rows]

    def percentile(self, fid: int, p: float, basis: str, ext: Optional[str]) -> dict[str, Any]:
        """How much of the folder sits in its largest ``p`` percent of files, and where those files are."""
        f = self.folder(fid)
        t = self.totals(fid, ext)
        col = column(basis)
        whole = int(t["alloc" if basis == "disk" else "size"])
        n = int(t["files"])
        if n == 0:
            return {"p": p, "files": 0, "count": 0, "bytes": 0, "whole": whole, "share": 0.0, "threshold": 0, "where": []}
        k = max(1, math.ceil(n * p / 100.0))
        rows = self._heaviest(f, col, k, ext, True, SIZE_INDEX_PERCENTILE_SHARE, SIZE_INDEX_PERCENTILE_WALK * k,
                              "rowid id, " + col)
        kids = self.conn.execute("SELECT id, name, lo FROM folders WHERE parent = ? ORDER BY lo", (fid,)).fetchall()
        starts = [self._first_file(int(c["lo"])) for c in kids]
        groups: dict[str, list[int]] = {}
        top_bytes = 0
        for r in rows:
            top_bytes += int(r[col])
            # A subfolder holding no file shares its start with the next one, which bisect_right picks.
            pos = bisect.bisect_right(starts, int(r["id"])) - 1
            name = kids[pos]["name"] if pos >= 0 else ""
            g = groups.setdefault(name, [0, 0])
            g[0] += 1
            g[1] += int(r[col])
        where = sorted(({"name": name, "files": g[0], "bytes": g[1]} for name, g in groups.items()),
                       key=lambda w: w["bytes"], reverse=True)[:5]
        return {"p": p, "files": n, "count": len(rows), "bytes": top_bytes, "whole": whole,
                "share": share(top_bytes, whole), "threshold": int(rows[-1][col]) if rows else 0, "where": where}

    # -------------------------------------------------------- folder search

    def searchable(self) -> bool:
        """Whether this index carries folder paths (an index from before folder search does not)."""
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'folder_paths'").fetchone() is not None

    def folds_accents(self) -> bool:
        """Whether this index stores folded paths and the name words (one written before accent folding does not)."""
        if self._folds_accents is None:
            self._folds_accents = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'folder_words'").fetchone() is not None
        return self._folds_accents

    def near_words(self, folded_word: str) -> list[str]:
        """Folder-name words one edit from ``folded_word``, or starting with such a spelling, without the word itself.

        At most ``MAX_NEAR``, the shortest first: each is a key lookup or a
        short key-range scan of ``folder_words``, never a pass over the paths.
        """
        spellings = sorted(edits(folded_word))
        found: set[str] = set()
        for start in range(0, len(spellings), _SQL_CHUNK):
            chunk = spellings[start:start + _SQL_CHUNK]
            # One statement per chunk: a key-range seek per spelling, all inside SQLite. CROSS JOIN keeps the
            # spellings outermost; left to choose, the planner may scan every word once per spelling.
            found.update(r[0] for r in self.conn.execute(
                "WITH s(v) AS (VALUES " + ",".join(["(?)"] * len(chunk)) + ") "
                "SELECT DISTINCT w.word FROM s CROSS JOIN folder_words w ON w.word >= s.v AND w.word < s.v || ?",
                (*chunk, _PAST_PREFIX)))
        return sorted((w for w in found if folded_word not in w), key=lambda w: (len(w), w))[:MAX_NEAR]

    def prefix_words(self, prefix: str, cap: int = MAX_PREFIX_WORDS) -> Optional[list[str]]:
        """The folder-name words starting with ``prefix``, a key-range seek; ``None`` when more than ``cap`` do."""
        rows = self.conn.execute("SELECT word FROM folder_words WHERE word >= ? AND word < ? LIMIT ?",
                                 (prefix, prefix + _PAST_PREFIX, cap + 1)).fetchall()
        return None if len(rows) > cap else [r[0] for r in rows]

    def root_path(self) -> str:
        """The root's own stored path, which every folder's path starts with."""
        if self._root_path is None:
            row = self.conn.execute("SELECT lpath FROM folder_paths WHERE id = 0").fetchone()
            self._root_path = row[0] if row else ""
        return self._root_path

    def root_span(self) -> tuple[int, int]:
        """The ``(lo, hi)`` id range of the whole root."""
        row = self.conn.execute("SELECT lo, hi FROM folders WHERE id = 0").fetchone()
        return (int(row[0]), int(row[1])) if row else (0, 0)

    def word_ids(self, word: str) -> list[int]:
        """The folders whose own name holds ``word``, in id order."""
        row = self.conn.execute("SELECT ids FROM folder_words WHERE word = ?", (word,)).fetchone()
        return list(unpack_ids(row[0])) if row else []

    def vocabulary(self) -> dict[int, list[str]]:
        """Every folder-name word by its length, read once per open index (at most ``MAX_VOCABULARY``)."""
        if self._vocabulary is None:
            by_length: dict[int, list[str]] = {}
            for (word,) in self.conn.execute("SELECT word FROM folder_words LIMIT ?", (MAX_VOCABULARY,)):
                by_length.setdefault(len(word), []).append(word)
            self._vocabulary = by_length
        return self._vocabulary

    def word_folders(self, words: list[str], cap: Optional[int] = None) -> Optional[set[int]]:
        """The folders whose own name holds one of ``words``; ``None`` when more than ``cap`` do."""
        named: set[int] = set()
        for start in range(0, len(words), _SQL_CHUNK):
            chunk = words[start:start + _SQL_CHUNK]
            # security-exempt: only ? marks are formatted into the SQL; every value is bound
            for (blob,) in self.conn.execute(
                    "SELECT ids FROM folder_words WHERE word IN (%s)" % ",".join("?" * len(chunk)), chunk):
                named.update(unpack_ids(blob))
            if cap is not None and len(named) > cap:
                return None
        return named

    def names_holding(self, ids: set[int], text: str) -> set[int]:
        """Which of ``ids`` hold ``text`` in their own folded name, one key lookup each."""
        ordered = sorted(ids)
        out: set[int] = set()
        for start in range(0, len(ordered), _SQL_CHUNK):
            chunk = ordered[start:start + _SQL_CHUNK]
            # security-exempt: only ? marks are formatted into the SQL; every value is bound
            rows = self.conn.execute(
                "SELECT id, lpath FROM folder_paths WHERE id IN (%s)" % ",".join("?" * len(chunk)), chunk)
            out.update(int(fid) for fid, path in rows if text in path.rpartition("/")[2])
        return out

    def subtrees(self, named: set[int]) -> list[tuple[int, int]]:
        """The subtrees of the ``named`` folders as merged ``(lo, hi)`` id ranges."""
        ids = sorted(named)
        spans: list[tuple[int, int]] = []
        for start in range(0, len(ids), _SQL_CHUNK):
            batch = ids[start:start + _SQL_CHUNK]
            # security-exempt: only ? marks are formatted into the SQL; every value is bound
            rows = self.conn.execute(
                "SELECT lo, hi FROM folders WHERE id IN (%s) ORDER BY lo" % ",".join("?" * len(batch)), batch)
            for lo, hi in rows:
                if spans and lo <= spans[-1][1]:
                    spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
                else:
                    spans.append((lo, hi))
        return spans

    def word_spans(self, words: list[str], cap: Optional[int] = None) -> Optional[tuple[set[int], list[tuple[int, int]]]]:
        """The folders whose own name holds one of ``words``, and their subtrees as merged ``(lo, hi)`` id ranges.

        ``None`` when the words name more than ``cap`` folders, before any subtree is looked up.
        """
        named = self.word_folders(words, cap)
        return None if named is None else (named, self.subtrees(named))

    def paths_in(self, spans: list[tuple[int, int]]) -> Iterator[tuple[int, str]]:
        """``(id, path)`` of every folder in the ``(lo, hi)`` ranges, in id order, read a batch of ranges at a time as asked."""
        step = _SQL_CHUNK // 2
        for start in range(0, len(spans), step):
            chunk = spans[start:start + step]
            # The spans are sorted and disjoint and CROSS JOIN keeps them outermost, so rows come in id order.
            yield from ((int(r[0]), r[1]) for r in self.conn.execute(
                "WITH s(lo, hi) AS (VALUES " + ",".join(["(?, ?)"] * len(chunk)) + ") "
                "SELECT p.id, p.lpath FROM s CROSS JOIN folder_paths p ON p.id BETWEEN s.lo AND s.hi",
                [v for span in chunk for v in span]))

    def match_folders(self, groups: list[list[str]], cap: int, skip_spans: Sequence[tuple[int, int]] = (),
                      only_spans: Sequence[tuple[int, int]] = ()) -> tuple[list[tuple[int, str]], bool]:
        """``(id, path)`` of folders whose path holds one spelling of every group, and whether ``cap`` cut them.

        Each group is one query word's stored spellings (already search-keyed).
        A folder's id is the low end of its subtree's id range, so each
        ``(lo, hi)`` in ``skip_spans`` leaves out one folder and everything below it,
        and ``only_spans``, when given, keeps just those subtrees (an id-range read, not a pass over every path).
        """
        if not groups:
            return [], False
        where = ["(" + " OR ".join(["instr(lpath, ?) > 0"] * len(g)) + ")" for g in groups]
        where += ["id NOT BETWEEN ? AND ?"] * len(skip_spans)
        if only_spans:
            where.append("(" + " OR ".join(["id BETWEEN ? AND ?"] * len(only_spans)) + ")")
        rows = self.conn.execute(
            "SELECT id, lpath FROM folder_paths WHERE " + " AND ".join(where) + " LIMIT ?",
            (*(v for g in groups for v in g), *(v for span in skip_spans for v in span),
             *(v for span in only_spans for v in span), cap + 1),
        ).fetchall()
        return [(int(r[0]), r[1]) for r in rows[:cap]], len(rows) > cap

    def people_folders(self) -> list[tuple[int, int, int, int]]:
        """``(lo, hi, id, people)`` of every folder of people that no other one contains, by ``lo``."""
        rows = self.conn.execute(
            "SELECT f.lo, f.hi, f.id, p.people FROM folder_people p JOIN folders f ON f.id = p.id ORDER BY f.lo"
        ).fetchall()
        top: list[tuple[int, int, int, int]] = []
        for r in rows:
            if not top or int(r[0]) > top[-1][1]:
                top.append((int(r[0]), int(r[1]), int(r[2]), int(r[3])))
        return top

    def folder_rows(self, ids: list[int]) -> list[sqlite3.Row]:
        if not ids:
            return []
        # security-exempt: only ? marks are formatted into the SQL; every value is bound
        return self.conn.execute(
            "SELECT id, name, depth, size, alloc, files, online_files FROM folders WHERE id IN (%s)" % ",".join("?" * len(ids)),
            ids,
        ).fetchall()

    def find_folder(self, names: list[str]) -> Optional[int]:
        """The id of the folder ``names`` leads to from the root, matched case-insensitively."""
        cur = 0
        for name in names:
            row = self.conn.execute(
                "SELECT id FROM folders WHERE parent = ? AND name = ? COLLATE NOCASE", (cur, name)
            ).fetchone()
            if row is None:
                return None
            cur = int(row[0])
        return cur

    def volume(self) -> str:
        """The volume this index's file IDs belong to; empty when it has none that last (an older index, or not NTFS)."""
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'volume'").fetchone()
        return str(row[0]) if row else ""

    def scanned_at(self) -> float:
        """When the scan that wrote this index ended, in Unix time."""
        return float(self.conn.execute("SELECT value FROM meta WHERE key = 'scanned_at'").fetchone()[0])

    def subfolders(self, fid: int) -> list[tuple[int, str]]:
        """``(id, name)`` of every folder directly in ``fid``, by name."""
        return [(int(r[0]), r[1]) for r in self.conn.execute("SELECT id, name FROM folders WHERE parent = ? ORDER BY name", (fid,))]

    def folders_by_file_id(self, file_id: int) -> list[int]:
        """The folders listed with that file ID: one, or two when the folder moved while the scan walked."""
        return [int(r[0]) for r in self.conn.execute("SELECT id FROM folders WHERE file_id = ? ORDER BY id", (file_id,))]

    def folders_named(self, name: str, span: tuple[int, int], cap: int = MAX_NAMED) -> tuple[list[tuple[int, str]], bool]:
        """``(id, folded path)`` of the folders in ``span`` called ``name`` (case and accents aside), and whether ``cap`` cut them."""
        folded = fold(name)
        words = name_words(folded)
        if not words or not self.folds_accents():
            return [], False
        ordered = sorted(set.intersection(*({i for i in self.word_ids(w) if span[0] <= i <= span[1]} for w in words)))
        out: list[tuple[int, str]] = []
        for start in range(0, min(len(ordered), cap), _SQL_CHUNK):
            chunk = ordered[start:min(start + _SQL_CHUNK, cap)]
            # security-exempt: only ? marks are formatted into the SQL; every value is bound
            rows = self.conn.execute(
                "SELECT id, lpath FROM folder_paths WHERE id IN (%s)" % ",".join("?" * len(chunk)), chunk)
            out += [(int(r[0]), r[1]) for r in rows if r[1].rpartition("/")[2] == folded]
        return out, len(ordered) > cap

    def subtree_span(self, names: list[str]) -> Optional[tuple[int, int]]:
        """The ``(lo, hi)`` id range of the folder ``names`` leads to and everything below it, or ``None`` when it isn't indexed."""
        fid = self.find_folder(names)
        if fid is None:
            return None
        row = self.folder(fid)
        return int(row["lo"]), int(row["hi"])

    def find_by_names(self, names: list[str]) -> tuple[Optional[int], Optional[dict[str, Any]]]:
        """The folder holding the file ``names`` spells and that file; each None when the scan doesn't have it.

        No names at all is the root folder itself, with no file.
        """
        folder = self.find_folder(names[:-1])
        found = self.find_file(folder, names[-1]) if folder is not None and names else None
        return folder, found

    def find_file(self, folder_id: int, name: str) -> Optional[dict[str, Any]]:
        """One file's id, indexed size and cloud state, by its folder and name."""
        row = self.conn.execute(
            "SELECT rowid id, * FROM files WHERE folder_id = ? AND name = ? COLLATE NOCASE", (folder_id, name)
        ).fetchone()
        return self._file(row) if row is not None else None

    def files_named(self, name: str, size: int) -> list[dict[str, Any]]:
        """Every file called ``name`` (any case) of exactly ``size`` bytes, each with its ``folder_id``."""
        rows = self.conn.execute(
            "SELECT rowid id, * FROM files WHERE size = ? AND name = ? COLLATE NOCASE", (size, name)
        ).fetchall()
        return [{**self._file(r), "folder_id": int(r["folder_id"])} for r in rows]

    def files_called(self, name: str) -> list[dict[str, Any]]:
        """Every file called ``name`` (any case), whatever its size, each with its ``folder_id``."""
        rows = self.conn.execute("SELECT rowid id, * FROM files WHERE name = ? COLLATE NOCASE", (name,)).fetchall()
        return [{**self._file(r), "folder_id": int(r["folder_id"])} for r in rows]

    def doc_folders(self, exts: Sequence[str]) -> list[tuple[int, int]]:
        """``(folder id, newest modified time)`` of every folder holding a file of one of ``exts``, newest first."""
        # security-exempt: only ? marks are formatted into the SQL; every value is bound
        rows = self.conn.execute(
            "SELECT folder_id, MAX(mtime) m FROM files WHERE ext IN (%s) GROUP BY folder_id ORDER BY m DESC, folder_id"
            % ",".join("?" * len(exts)), list(exts)).fetchall()
        return [(int(r["folder_id"]), int(r["m"])) for r in rows]

    def folders_without(self, exts: Sequence[str], limit: int) -> list[int]:
        """The ids, in scan order, of up to ``limit`` folders that hold no file of ``exts``."""
        # security-exempt: only ? marks are formatted into the SQL; every value is bound
        rows = self.conn.execute(
            "SELECT id FROM folders WHERE id NOT IN (SELECT DISTINCT folder_id FROM files WHERE ext IN (%s)) ORDER BY id LIMIT ?"
            % ",".join("?" * len(exts)), [*exts, limit]).fetchall()
        return [int(r["id"]) for r in rows]

    def types(self, fid: int, basis: str) -> dict[str, Any]:
        """Bytes, file count and share per extension under the folder, heaviest first."""
        key = (fid, basis)
        if key not in self._types:
            self._types[key] = self._types_uncached(fid, basis)
        return self._types[key]

    def stores_types(self) -> bool:
        """Whether this index holds the root's type totals (one written before ``type_totals`` does not)."""
        if self._stores_types is None:
            self._stores_types = self.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'type_totals'").fetchone() is not None
        return self._stores_types

    def _types_uncached(self, fid: int, basis: str) -> dict[str, Any]:
        f = self.folder(fid)
        col = column(basis)
        if fid == 0 and self.stores_types():
            # security-exempt: col is from column()
            rows = self.conn.execute("SELECT * FROM type_totals ORDER BY " + col + " DESC, ext").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT ext, SUM(size) size, SUM(alloc) alloc, SUM(files) files FROM folder_ext "
                "WHERE folder_id BETWEEN ? AND ? GROUP BY ext ORDER BY SUM(" + col + ") DESC, ext",
                (f["lo"], f["hi"]),
            ).fetchall()
        whole = sum(int(r[col]) for r in rows)
        out = [{"ext": r["ext"], "size": r["size"], "disk": r["alloc"], "files": r["files"],
                "share": share(int(r[col]), whole)} for r in rows[:MAX_TYPES]]
        return {"types": out, "count": len(rows), "whole": whole}


class ManyNames:
    """The ids :meth:`Index.find_by_names` would give, for very many items at once: each folder's names are read once.

    One folder can hold very many of the items asked for, and a lookup by name reads all of it each time.
    Ids are as first read: one removed since is still answered, so the caller asks whether its row is there.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._folders: dict[int, dict[str, int]] = {}
        self._files: dict[int, dict[str, int]] = {}

    def _held(self, cache: dict[int, dict[str, int]], sql: str, fid: int) -> dict[str, int]:
        if fid not in cache:
            cache[fid] = {str(row[1]).casefold(): int(row[0]) for row in self.conn.execute(sql, (fid,))}
        return cache[fid]

    def folder(self, names: list[str]) -> Optional[int]:
        """The id of the folder ``names`` leads to from the root, any case; None when there is none."""
        current: Optional[int] = 0
        for name in names:
            current = self._held(self._folders, "SELECT id, name FROM folders WHERE parent = ?", current).get(name.casefold())
            if current is None:
                return None
        return current

    def file(self, names: list[str]) -> tuple[Optional[int], Optional[int]]:
        """``(folder id, file id)`` of the file ``names`` spells; each None when the index doesn't have it."""
        above, name = names[:-1], names[-1]
        folder = self.folder(above)
        if folder is None:
            return None, None
        return folder, self._held(self._files, "SELECT rowid, name FROM files WHERE folder_id = ?", folder).get(name.casefold())


class IndexPool:
    """One open :class:`Index` per index file, shared by every request.

    An index file never changes once written, so a connection can stay open
    and its cached answers never go stale. Queries on one index run one at a
    time under its lock (a sqlite connection is not safe to share between
    threads concurrently). When a root's current index moves on, the old one
    is closed so the next prune can delete its file.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[str, tuple[Index, threading.Lock]] = {}

    def get(self, path: Path) -> tuple[Index, threading.Lock]:
        with self._lock:
            entry = self._open.get(path.name)
            if entry is None:
                entry = (Index(open_index(path)), threading.Lock())
                self._open[path.name] = entry
            return entry

    def retire(self, keep: set[str]) -> None:
        """Close every open index whose file name is not in ``keep``."""
        with self._lock:
            for name in [n for n in self._open if n not in keep]:
                index, lock = self._open.pop(name)
                with lock:
                    index.conn.close()

    def close_all(self) -> None:
        self.retire(set())
