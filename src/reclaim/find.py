"""Every rule's matches in the roots' current indexes: from the index alone, nothing on disk is read.

A match inside a matched folder counts once, in the outer one. A match the
exclusions rule out is not listed at all; one that cannot be moved for another
reason (OneDrive, online-only files) is listed with that reason.

A whole drive holds millions of folders, so each folder is resolved once, a
branch nothing is offered from is dropped before any check, and a temp folder's
children are read in one grouped query.
"""

from __future__ import annotations

import bisect
import os
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Optional

from src.files import winfs
from src.reclaim import rules
from src.scan.index import Index
from src.scan.scanner import extension
from src.settings.roots import Root

# Rows listed per rule, heaviest first; the totals still count every match, and a move names only listed rows.
MAX_MATCHES = 200

_FOLDER_COLS = "id, parent, name, lo, hi, size, alloc, files, online_files, errors"
# Over a set of files: one that excludes their folder, one only a synced folder holds, and the newest write.
_MARKS = ("COALESCE(MAX(name LIKE '%.lock' OR name LIKE 'singleton%' OR name = '.git' COLLATE NOCASE), 0), "
          "COALESCE(MAX((attrs & " + str(rules.CLOUD_ATTRS) + ") != 0), 0), COALESCE(MAX(mtime), 0)")
_DEAD = rules.FORBIDDEN_FOLDERS | {"$recycle.bin", "system volume information"}


@dataclass(frozen=True)
class Match:
    """One folder or file a rule matched."""

    rule: str
    root: Root
    kind: str  # "folder" or "file"
    item_id: int
    parts: tuple[str, ...]  # the full path, from the drive down
    size: int
    alloc: int
    files: int
    blocked: Optional[str] = None

    @property
    def key(self) -> tuple[str, ...]:
        return tuple(p.casefold() for p in self.parts)

    @property
    def movable(self) -> bool:
        return self.blocked is None and rules.BY_KEY[self.rule].action != rules.REPORT


@dataclass(frozen=True)
class _Folder:
    """What is known about one folder from itself and those above it."""

    parts: tuple[str, ...]
    parent: Optional[int]
    dead: bool  # it, or a folder above, is one nothing is offered from


@dataclass
class _Below:
    """What everything under one folder holds: whether it is excluded, holds cloud files, and its newest write."""

    excluded: bool = False
    cloud: bool = False
    newest: int = 0


class Tree:
    """The lookups one index answers while its candidates are checked."""

    def __init__(self, root: Root, index: Index) -> None:
        self.root = root
        self.conn = index.conn
        self.head = tuple(rules.split(root.path))
        self._folders: dict[int, _Folder] = {}
        self._marked: dict[int, bool] = {}

    @cached_property
    def candidates(self) -> list[Any]:
        """Every folder whose name a rule can start from: one pass over the folders serves every rule."""
        names = sorted(rules.CANDIDATE_NAMES)
        # security-exempt: only the constant column list and ? marks are built into the SQL; the names are bound
        return self.conn.execute(
            "SELECT " + _FOLDER_COLS + " FROM folders WHERE name COLLATE NOCASE IN (%s)" % ",".join("?" * len(names)), names).fetchall()

    def row(self, fid: int) -> Any:
        # security-exempt: _FOLDER_COLS is this module's constant column list; the id is bound
        return self.conn.execute("SELECT " + _FOLDER_COLS + " FROM folders WHERE id = ?", (fid,)).fetchone()

    def folder(self, fid: int) -> _Folder:
        known = self._folders.get(fid)
        if known is not None:
            return known
        parent, name = self.conn.execute("SELECT parent, name FROM folders WHERE id = ?", (fid,)).fetchone()
        if parent is None:
            found = _Folder(self.head, None, bool({p.casefold() for p in self.head} & _DEAD))
        else:
            above = self.folder(parent)
            found = _Folder(above.parts + (name,), parent, above.dead or name.casefold() in _DEAD)
        self._folders[fid] = found
        return found

    def in_worktree(self, fid: Optional[int]) -> bool:
        """Whether ``fid`` or a folder above it holds a ``.git`` file."""
        if fid is None:
            return False
        known = self._marked.get(fid)
        if known is None:
            own = self.conn.execute(
                "SELECT 1 FROM files WHERE folder_id = ? AND name = '.git' COLLATE NOCASE", (fid,)).fetchone() is not None
            known = self._marked[fid] = own or self.in_worktree(self.folder(fid).parent)
        return known

    def holds(self, fid: int, names: frozenset[str]) -> bool:
        """Whether the folder itself holds a file called one of ``names``."""
        found = self.conn.execute("SELECT name FROM files WHERE folder_id = ?", (fid,))
        return any(row[0].casefold() in names for row in found)

    def children(self, fid: int) -> list[Any]:
        # security-exempt: _FOLDER_COLS is this module's constant column list; the id is bound
        return self.conn.execute("SELECT " + _FOLDER_COLS + " FROM folders WHERE parent = ? ORDER BY lo", (fid,)).fetchall()

    def files(self, fid: int) -> list[Any]:
        return self.conn.execute("SELECT rowid AS id, * FROM files WHERE folder_id = ?", (fid,)).fetchall()

    def _forbidden_in(self, lo: int, hi: int) -> list[int]:
        names = sorted(rules.FORBIDDEN_FOLDERS)
        # security-exempt: only ? marks are formatted into the SQL; every value is bound
        return [r[0] for r in self.conn.execute(
            "SELECT id FROM folders WHERE id BETWEEN ? AND ? AND name COLLATE NOCASE IN (%s)" % ",".join("?" * len(names)),
            (lo, hi, *names))]

    def below(self, row: Any) -> _Below:
        excluded, cloud, newest = self.conn.execute(
            "SELECT " + _MARKS + " FROM files WHERE folder_id BETWEEN ? AND ?", (row["lo"], row["hi"])).fetchone()
        return _Below(bool(excluded) or bool(self._forbidden_in(row["lo"], row["hi"])), bool(cloud), int(newest))

    def below_each(self, row: Any, children: list[Any]) -> list[_Below]:
        """:meth:`below` for every direct child of ``row`` at once (``children`` in ``lo`` order)."""
        out = [_Below() for _ in children]
        starts = [c["lo"] for c in children]

        def child_of(fid: int) -> Optional[_Below]:
            at = bisect.bisect_right(starts, fid) - 1
            return out[at] if at >= 0 and fid <= children[at]["hi"] else None

        for fid, excluded, cloud, newest in self.conn.execute(
                "SELECT folder_id, " + _MARKS + " FROM files WHERE folder_id BETWEEN ? AND ? GROUP BY folder_id",
                (row["lo"], row["hi"])):
            held = child_of(fid)
            if held is not None:
                held.excluded, held.cloud = held.excluded or bool(excluded), held.cloud or bool(cloud)
                held.newest = max(held.newest, int(newest))
        for fid in self._forbidden_in(row["lo"], row["hi"]):
            held = child_of(fid)
            if held is not None:
                held.excluded = True
        return out


@dataclass(frozen=True)
class _Candidate:
    rule: str
    kind: str
    parts: tuple[str, ...]
    row: Any  # the folder row, or the file row for a file
    parent: int
    below: Optional[_Below] = None  # already read, for a temp folder's own children


class _Search:
    """One root's candidates, then the checks each must pass."""

    def __init__(self, tree: Tree, now: float, protected: list[list[str]], onedrive: list[str]) -> None:
        self.tree = tree
        self.now = now
        self.protected = protected
        self.onedrive = onedrive
        self.found: list[_Candidate] = []

    def folder(self, rule: str, row: Any, parts: tuple[str, ...], below: Optional[_Below] = None) -> None:
        self.found.append(_Candidate(rule, "folder", parts, row, row["parent"], below))

    def file(self, rule: str, row: Any, folder_parts: tuple[str, ...]) -> None:
        self.found.append(_Candidate(rule, "file", folder_parts + (row["name"],), row, row["folder_id"]))

    def collect(self) -> None:
        for row in self.tree.candidates:
            if row["parent"] is None:
                continue
            here = self.tree.folder(row["id"])
            if not here.dead:
                self._by_name(row, here.parts)
        # A root that is itself a temp, Downloads or browsers folder has no row above to match by name.
        if not self.tree.folder(0).dead:
            self._holder(self.tree.row(0), self.tree.head)
        self._dumps()

    def _by_name(self, row: Any, parts: tuple[str, ...]) -> None:
        rule = rules.folder_rule(parts)
        if rule is not None:
            needed = rules.BESIDE.get(rule)
            if needed is None or self.tree.holds(row["parent"], needed):
                self.folder(rule, row, parts)
        self._holder(row, parts)

    def _holder(self, row: Any, parts: tuple[str, ...]) -> None:
        """The matches *inside* a temp, Downloads or Playwright folder."""
        name = parts[-1].casefold() if parts else ""
        if name == "temp" and rules.is_temp_folder(parts):
            self._temp(row, parts)
        elif name == "downloads" and rules.is_downloads_folder(parts):
            self._downloads(row, parts)
        elif name == "ms-playwright":
            children = self.tree.children(row["id"])
            siblings = [c["name"] for c in children]
            for child in children:
                if rules.superseded(child["name"], siblings):
                    self.folder(rules.OLD_PLAYWRIGHT, child, parts + (child["name"],))

    def _temp(self, row: Any, parts: tuple[str, ...]) -> None:
        children = self.tree.children(row["id"])
        for child, below in zip(children, self.tree.below_each(row, children)):
            if rules.older_than(below.newest, rules.TEMP_AGE_DAYS, self.now):
                self.folder(rules.TEMP_AND_DUMPS, child, parts + (child["name"],), below)
        for item in self.tree.files(row["id"]):
            if rules.older_than(item["mtime"], rules.TEMP_AGE_DAYS, self.now):
                self.file(rules.TEMP_AND_DUMPS, item, parts)

    def _downloads(self, row: Any, parts: tuple[str, ...]) -> None:
        for item in self.tree.files(row["id"]):
            if extension(item["name"]) in rules.DOWNLOAD_EXTS and rules.older_than(item["mtime"], rules.DOWNLOAD_AGE_DAYS, self.now):
                self.file(rules.OLD_DOWNLOADS, item, parts)

    def _dumps(self) -> None:
        rows = self.tree.conn.execute(
            "SELECT rowid AS id, * FROM files WHERE folder_id IN (SELECT folder_id FROM folder_ext WHERE ext = ?) AND ext = ?",
            (rules.DUMP_EXT, rules.DUMP_EXT)).fetchall()
        for item in rows:
            here = self.tree.folder(item["folder_id"])
            if not here.dead:
                self.file(rules.TEMP_AND_DUMPS, item, here.parts)

    # ------------------------------------------------------------- the checks

    def matches(self) -> list[Match]:
        """The candidates that pass, an inner one dropped when an outer matched folder already holds it."""
        taken: set[tuple[str, ...]] = set()
        out: list[Match] = []
        for c in sorted(self.found, key=lambda c: (len(c.parts), c.kind != "folder")):
            key = tuple(p.casefold() for p in c.parts)
            if any(key[:n] in taken for n in range(2, len(key) + 1)):
                continue
            match = self._checked(c)
            if match is not None:
                taken.add(key)
                out.append(match)
        return out

    def _checked(self, c: _Candidate) -> Optional[Match]:
        """The match ``c`` becomes, or None when an exclusion rules it out or it holds nothing."""
        row = c.row
        if c.kind == "folder" and not row["files"]:
            return None
        if rules.never_offered(c.parts, self.protected) or self.tree.in_worktree(c.parent):
            return None
        if c.kind == "folder":
            below = c.below or self.tree.below(row)
            if below.excluded:
                return None
            cloud, online, files = below.cloud, row["online_files"] > 0, int(row["files"])
        else:
            if rules.is_lock_file(row["name"]) or rules.is_worktree_mark(row["name"]):
                return None
            cloud, online, files = bool(row["attrs"] & rules.CLOUD_ATTRS), winfs.is_online_only(row["attrs"]), 1
        return Match(c.rule, self.tree.root, c.kind, int(row["id"]), c.parts, int(row["size"]), int(row["alloc"]), files,
                     self._blocked(c, online, cloud))

    def _blocked(self, c: _Candidate, online: bool, cloud: bool) -> Optional[str]:
        if online:
            return rules.ONLINE_ONLY
        if cloud or self.tree.root.kind == "synced" or rules.in_onedrive(c.parts, self.onedrive):
            return rules.IN_ONEDRIVE
        if c.kind == "folder" and c.row["errors"]:
            return rules.UNLISTED
        return None


def _recycle_bins(tree: Tree) -> list[Match]:
    return [Match(rules.RECYCLE_BIN, tree.root, "folder", int(r["id"]), tree.folder(r["id"]).parts, int(r["size"]), int(r["alloc"]),
                  int(r["files"])) for r in tree.candidates if r["name"].casefold() == "$recycle.bin" and r["files"]]


def _model_files(tree: Tree) -> list[tuple[tuple[str, int], tuple[str, ...], Match]]:
    """``((name, size), cache folder, match)`` of every weight-sized model file in a model cache."""
    exts = sorted(rules.MODEL_EXTS)
    ends = {place[-1] for place in rules.MODEL_CACHE_PLACES}
    out = []
    for row in tree.candidates:
        if row["name"].casefold() not in ends:
            continue
        parts = tree.folder(row["id"]).parts
        if not rules.is_model_cache(parts):
            continue
        # security-exempt: only ? marks are formatted into the SQL; every value is bound
        found = tree.conn.execute(
            "SELECT rowid AS id, * FROM files WHERE folder_id BETWEEN ? AND ? AND size >= ? AND ext IN (%s)" % ",".join("?" * len(exts)),
            (row["lo"], row["hi"], rules.MODEL_MIN_BYTES, *exts)).fetchall()
        cache = tuple(p.casefold() for p in parts)
        for item in found:
            match = Match(rules.MODEL_COPIES, tree.root, "file", int(item["id"]),
                          tree.folder(item["folder_id"]).parts + (item["name"],), int(item["size"]), int(item["alloc"]), 1)
            out.append(((item["name"].casefold(), int(item["size"])), cache, match))
    return out


def find(sources: list[tuple[Root, Index]], now: float, onedrive: list[str],
         protected: Optional[list[list[str]]] = None) -> list[Match]:
    """Every match in every root's index, each path once, though two roots may reach it."""
    protected = rules.protected_folders() if protected is None else protected
    seen: set[tuple[str, tuple[str, ...]]] = set()
    out: list[Match] = []
    models: dict[tuple[str, ...], tuple[tuple[str, int], tuple[str, ...], Match]] = {}
    # A synced root first, so a OneDrive file two roots reach is listed with its cloud reason.
    for root, index in sorted(sources, key=lambda s: s[0].kind != "synced"):
        tree = Tree(root, index)
        search = _Search(tree, now, protected, onedrive)
        search.collect()
        for match in search.matches() + _recycle_bins(tree):
            if (match.rule, match.key) not in seen:
                seen.add((match.rule, match.key))
                out.append(match)
        for entry in _model_files(tree):
            models.setdefault(entry[2].key, entry)
    caches: dict[tuple[str, int], set[tuple[str, ...]]] = {}
    for twin, cache, _ in models.values():
        caches.setdefault(twin, set()).add(cache)
    out.extend(match for twin, _, match in models.values() if len(caches[twin]) > 1)
    return out


def _shown(match: Match) -> dict[str, Any]:
    above = match.parts[:-1]
    return {"rule": match.rule, "root": match.root.key, "root_name": match.root.name, "kind": match.kind, "id": match.item_id,
            "name": match.parts[-1], "where": os.sep.join(above) + (os.sep if len(above) == 1 else ""),
            "size": match.size, "disk": match.alloc, "files": match.files, "movable": match.movable, "reason": match.blocked or "",
            # Held only for being in OneDrive: the page may offer the confirmed override.
            "onedrive": match.blocked == rules.IN_ONEDRIVE and rules.BY_KEY[match.rule].action != rules.REPORT}


def listing(matches: list[Match]) -> dict[str, Any]:
    """The matches by rule, in the table's order, heaviest first, with each rule's totals."""
    out = []
    for rule in rules.RULES:
        mine = sorted((m for m in matches if m.rule == rule.key), key=lambda m: (-m.alloc, -m.size, m.key))
        if not mine:
            continue
        out.append({"key": rule.key, "title": rule.title, "why": rule.why, "action": rule.action, "risk": rule.risk, "count": len(mine),
                    "disk": sum(m.alloc for m in mine), "more": max(0, len(mine) - MAX_MATCHES),
                    "matches": [_shown(m) for m in mine[:MAX_MATCHES]]})
    movable = [m for m in matches if m.movable]
    return {"rules": out, "movable_count": len(movable), "movable_disk": sum(m.alloc for m in movable)}
