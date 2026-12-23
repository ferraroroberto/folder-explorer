"""Where a folder is now, from the path a caller stored for it: found, moved, candidates or gone.

``moved`` is only ever said of a folder proven to be the same one: a scan saw
its file ID leave the old path, an index lists that ID elsewhere, and the disk
confirms it there now. Anything short of that, such as a folder of the right
name or a path two different folders have had, is a candidate for a person to
pick from. The disk is asked about single folders by path (their own metadata,
no file and no listing), because the index is as old as the last scan.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Optional

from src.files import winfs
from src.scan import folder_moves
from src.scan.folder_moves import Departure
from src.scan.index import Index
from src.search.folder_match import fold, name_words
from src.search.folder_search import full_path
from src.settings.roots import Root, innermost_root, names_below, normalize

FOUND, MOVED, CANDIDATES, GONE = "found", "moved", "candidates", "gone"

# Why a candidate is offered, best first: a folder that was once at this path; the same name; a sibling whose
# name holds every word of the old one.
BY_ID, BY_NAME, BY_WORDS = "moved", "name", "words"

MAX_CANDIDATES = 10
# Same-named folders checked on the disk for one answer; the list is ranked first, so only the tail goes unchecked.
MAX_CHECKED = 50

# Deleting in File Explorer moves a folder here with its file ID; it is deleted all the same.
_RECYCLE_BIN = "$recycle.bin"


class OutsideRoots(Exception):
    """No configured root holds the path, so nothing can be said about it."""


@dataclass
class Resolved:
    """The answer for one path; ``path`` is set for ``found`` and ``moved``, ``nearest_existing`` for the other two."""

    answer: str
    path: Optional[str] = None
    moved_at: Optional[float] = None
    candidates: list[dict[str, str]] = field(default_factory=list)
    truncated: bool = False
    nearest_existing: Optional[str] = None


def root_for(path: str, roots: Sequence[Root]) -> Root:
    """The root that answers for ``path``; ``OutsideRoots`` when none does.

    A network path is looked at only when a root is one: resolving it would contact the server it names.
    """
    remote = path.replace("/", "\\").startswith("\\\\")
    if not os.path.isabs(path) or (remote and not any(r.path.startswith("\\\\") for r in roots)):
        raise OutsideRoots(path)
    root = innermost_root(path, list(roots))
    if root is None:
        raise OutsideRoots(path)
    return root


def inside(path: str, roots: Sequence[Root]) -> bool:
    """Whether some root of ``roots`` holds ``path``."""
    try:
        root_for(path, roots)
    except OutsideRoots:
        return False
    return True


def _binned(path: str) -> bool:
    return _RECYCLE_BIN in path.casefold().split(os.sep)


@dataclass
class _Trail:
    """Where the folder IDs lead for a missing path."""

    # Where the path would be now: the folder itself when ``proven``, else only where to look for it.
    path: str
    left_at: float = 0.0
    proven: bool = False
    # Existing folders the path may have become, when a deleted folder or a second one makes it a guess.
    options: list[str] = field(default_factory=list)


class _Resolver:
    """One lookup over the open indexes of the roots with a finished scan."""

    def __init__(self, entries: Sequence[tuple[Root, Index]]) -> None:
        self.entries = entries

    def _entry(self, path: str) -> tuple[Root, Index, list[str]]:
        """The scanned root that holds ``path``, its index, and the names from it down to ``path``."""
        root = root_for(path, [r for r, _ in self.entries])
        index = next(ix for r, ix in self.entries if r is root)
        return root, index, names_below(os.path.realpath(path), os.path.realpath(root.path))

    def _place(self, root: Root, index: Index, fid: int) -> str:
        return full_path(root, [p["name"] for p in index.path(fid)][1:])

    def _locate(self, folder: Departure) -> Optional[str]:
        """The path that folder has now, as an index lists it and the disk confirms; ``None`` when neither does."""
        for root, index in self.entries:
            if index.volume() != folder.volume:
                continue
            for fid in index.folders_by_file_id(folder.file_id):
                path = self._place(root, index, fid)
                if not _binned(path) and winfs.folder_id(path) == (folder.volume, folder.file_id):
                    return path
        return None

    def _with_listed(self, left: list[Departure], path: str) -> list[Departure]:
        """``left`` and the folder the last scan listed at ``path``, which the disk no longer has: it left after that scan."""
        _, index, names = self._entry(path)
        fid = index.find_folder(names) if index.volume() else None
        if fid is None:
            return left
        listed = Departure(index.volume(), int(index.folder(fid)["file_id"]), index.scanned_at())
        known = any((d.volume, d.file_id) == (listed.volume, listed.file_id) for d in left)
        return left if known else [listed, *left]

    def _below(self, place: str, folder: tuple[str, int], names: list[str]) -> _Trail:
        """Follow ``names`` down from the folder now at ``place``, by ID wherever one of them left its parent."""
        left_at = 0.0
        for depth, name in enumerate(names):
            child = os.path.join(place, name)
            here = winfs.folder_id(child)
            left = folder_moves.left_folder(*folder, name)
            if here is not None and all((d.volume, d.file_id) == here for d in left):
                place, folder = child, here
                continue
            if here is None:
                left = self._with_listed(left, child)
            found = [(d, now) for d in left if (now := self._locate(d)) is not None]
            if here is not None or len(left) != 1 or not found:
                rest = names[depth + 1:]
                options = [t.path for d, now in found if (t := self._below(now, (d.volume, d.file_id), rest)).proven]
                return _Trail(os.path.join(child, *rest), options=options)
            departure, place = found[0]
            folder, left_at = (departure.volume, departure.file_id), max(left_at, departure.left_at)
        return _Trail(place, left_at, True)

    def _follow(self, path: str) -> _Trail:
        """Follow a missing ``path`` from the deepest part of it that a scan saw leave."""
        root, _, names = self._entry(path)
        base = normalize(root.path)
        options: list[str] = []
        proven = True
        for depth in range(len(names), 0, -1):
            part = full_path(root, names[:depth])
            left = folder_moves.left_path(folder_moves.path_key(base, names[:depth]))
            # A path in use again has had two folders, and nothing says which one the caller meant.
            in_use = winfs.folder_id(part) is not None
            if not in_use:
                left = self._with_listed(left, part)
            trails = [(d, self._below(now, (d.volume, d.file_id), names[depth:]))
                      for d in left if (now := self._locate(d)) is not None]
            if len(left) == 1 and trails and not in_use:
                departure, trail = trails[0]
                return _Trail(trail.path, max(trail.left_at, departure.left_at), proven and trail.proven, options + trail.options)
            if left:
                options += [p for _, t in trails for p in ([t.path] if t.proven else t.options)]
                # This part is deleted or can't be told apart: a move of a folder above it only says where to look.
                proven = False
        return _Trail(path, options=options)

    def _nearest(self, path: str) -> str:
        """The deepest existing folder on the way to ``path``."""
        while winfs.folder_id(path) is None:
            above = os.path.dirname(path)
            if above == path:
                raise FileNotFoundError("the drive is not there now")
            path = above
        return path

    def _by_name(self, path: str, nearest: str) -> tuple[list[tuple[str, str]], bool]:
        """``(path, why)`` of the folders under ``nearest`` that ``path`` may have become, best first, and whether some were cut."""
        root, index, here = self._entry(nearest)
        fid = index.find_folder(here)
        if fid is None:
            return [], False
        missing = [fold(n) for n in os.path.relpath(path, nearest).split(os.sep)]
        top = index.folder(fid)
        named, cut = index.folders_named(missing[-1], (int(top["lo"]) + 1, int(top["hi"])))
        above = len(here) + index.root_path().rstrip("/").count("/")

        def rank(row: tuple[int, str]) -> tuple[int, int, str]:
            """Most of the missing path's other names kept first, then the closest to ``nearest``."""
            parts = row[1].split("/")[above + 1:]
            return -sum(1 for n in missing[:-1] if n in parts[:-1]), len(parts), row[1]

        ids = [(i, BY_NAME) for i, _ in sorted((r for r in named if _RECYCLE_BIN not in r[1].split("/")), key=rank)]
        words = name_words(missing[-1])
        if len(missing) == 1 and words:
            ids += [(i, BY_WORDS) for i, name in index.subfolders(fid)
                    if fold(name) != missing[-1] and words <= name_words(fold(name))]
        found = [(place, why) for i, why in ids[:MAX_CHECKED]
                 if winfs.folder_id(place := self._place(root, index, i)) is not None]
        return found, cut or len(ids) > MAX_CHECKED

    def resolve(self, path: str) -> Resolved:
        root, _, names = self._entry(path)
        if winfs.folder_id(root.path) is None:
            raise FileNotFoundError("the root %s is not there now" % root.name)
        if winfs.folder_id(path) is not None:
            return Resolved(FOUND, full_path(root, names))
        trail = self._follow(full_path(root, names))
        if trail.proven:
            return Resolved(MOVED, trail.path, trail.left_at)
        nearest = self._nearest(os.path.dirname(trail.path))
        named, cut = self._by_name(trail.path, nearest)
        offered: dict[str, dict[str, str]] = {}
        for place, why in [(o, BY_ID) for o in trail.options] + named:
            offered.setdefault(os.path.normcase(place), {"path": place, "name": os.path.basename(place), "match": why})
        listed = list(offered.values())
        return Resolved(CANDIDATES if listed else GONE, candidates=listed[:MAX_CANDIDATES],
                        truncated=cut or len(listed) > MAX_CANDIDATES, nearest_existing=nearest)


def resolve(path: str, entries: Sequence[tuple[Root, Index]]) -> Resolved:
    """Where the folder a caller knows as ``path`` is now.

    ``entries`` are the roots with a finished scan and their open indexes. ``OutsideRoots`` when none of them
    holds the path; ``OSError`` when the disk could not say (a missing drive, access denied), never ``gone``.
    """
    return _Resolver(entries).resolve(path)
