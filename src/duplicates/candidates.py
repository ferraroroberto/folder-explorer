"""The files that could be duplicates, from the indexes alone: identical size, large enough, outside every exclusion.

Nothing on disk is read here. ``check.py`` asks the same exclusions again of a
fresh listing before a file's bytes are read and before it is moved. The
exclusions are Reclaimable's, plus installed programs, dot-folders and hidden
or system items: a duplicate there belongs to something that expects it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Optional

from src.files import winfs
from src.reclaim import find, rules
from src.scan.index import Index
from src.settings.roots import Root


def path_key(parts: list[str] | tuple[str, ...]) -> str:
    """How one file is named in the hash store and compared by path: its names from the drive down, case-folded."""
    return "\\".join(parts).casefold()


@dataclass(frozen=True)
class Candidate:
    """One indexed file another file has the exact size of."""

    root: Root
    item_id: int
    parts: tuple[str, ...]  # the full path, from the drive down
    size: int
    alloc: int
    mtime: int
    held: Optional[str] = None  # why it is never moved, when it may only be read and kept

    @property
    def key(self) -> str:
        return path_key(self.parts)


def excluded_by_name(parts: list[str], protected: list[list[str]]) -> bool:
    """Whether the file's path alone rules it out; ``parts`` runs from the drive down to the file."""
    if rules.never_within(parts) or rules.never_offered(parts, protected):
        return True
    return any(p.casefold() in rules.INSTALLED_UNDER or p.startswith(".") for p in parts[1:-1])


class _Root:
    """One root's index, answering what each of its folders rules out."""

    def __init__(self, root: Root, index: Index) -> None:
        self.index = index
        self.tree = find.Tree(root, index)
        self._locked: dict[int, bool] = {}

    def locked(self, fid: int) -> bool:
        """Whether the folder itself holds a lock file: something is using what is in it."""
        if fid not in self._locked:
            self._locked[fid] = any(rules.is_lock_file(row[0]) for row in
                                    self.tree.conn.execute("SELECT name FROM files WHERE folder_id = ?", (fid,)))
        return self._locked[fid]

    def candidate(self, row: Any, protected: list[list[str]], onedrive: list[str]) -> Optional[Candidate]:
        attrs = int(row["attrs"])
        hidden = row["hidden"] if self.index.knows_hidden() else winfs.is_hidden(attrs)
        if hidden or winfs.is_online_only(attrs):
            return None
        fid = int(row["folder_id"])
        folder = self.tree.folder(fid)
        parts = folder.parts + (row["name"],)
        if folder.dead or excluded_by_name(list(parts), protected) or self.tree.in_worktree(fid) or self.locked(fid):
            return None
        root = self.tree.root
        synced = bool(attrs & rules.CLOUD_ATTRS) or root.kind == "synced" or rules.in_onedrive(list(parts), onedrive)
        return Candidate(root, int(row["id"]), parts, int(row["size"]), int(row["alloc"]), int(row["mtime"]),
                         rules.IN_ONEDRIVE if synced else None)


def collect(sources: list[tuple[Root, Index]], min_bytes: int, onedrive: list[str],
            protected: Optional[list[list[str]]] = None) -> dict[int, list[Candidate]]:
    """``size -> files`` for every size of ``min_bytes`` or more that two or more readable paths have.

    A path two roots reach is one file here; a synced root's view of it wins, so it keeps its OneDrive reason.
    """
    protected = rules.protected_folders() if protected is None else protected
    held: list[tuple[_Root, list[Any]]] = []
    seen_sizes: Counter[int] = Counter()
    for root, index in sorted(sources, key=lambda s: s[0].kind != "synced"):
        rows = index.conn.execute("SELECT rowid AS id, * FROM files WHERE size >= ?", (min_bytes,)).fetchall()
        seen_sizes.update(int(r["size"]) for r in rows)
        held.append((_Root(root, index), rows))
    by_size: dict[int, dict[str, Candidate]] = {}
    for reader, rows in held:
        for row in rows:
            if seen_sizes[int(row["size"])] < 2:
                continue
            found = reader.candidate(row, protected, onedrive)
            if found is not None:
                by_size.setdefault(found.size, {}).setdefault(found.key, found)
    return {size: list(files.values()) for size, files in by_size.items() if len(files) > 1}
