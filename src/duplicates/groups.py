"""The groups the view shows: the current index's candidates whose stored full hashes agree. No file is opened.

A hash counts only while the index still gives the size and modified time it was
taken at, so a group shrinks as soon as a scan or a move changes a copy, with
no new run.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Optional

from src.duplicates import candidates, repository
from src.duplicates.candidates import Candidate
from src.scan.index import Index
from src.settings.roots import Root

# Groups listed, the largest reclaim first; the totals still count every group.
MAX_GROUPS = 100
# Copies listed per group, and the most one move names.
MAX_COPIES = 200

HARD_LINKED = "Windows holds this file under more than one name (a hard link), so moving it would free no space"


@dataclass(frozen=True)
class Copy:
    file: Candidate
    blocked: Optional[str]  # why it is never moved; None when it may be


@dataclass(frozen=True)
class Group:
    size: int
    copies: tuple[Copy, ...]

    @property
    def reclaim(self) -> int:
        """The bytes on disk freed by keeping the best copy: one that cannot move, else the smallest that can."""
        movable = [c.file.alloc for c in self.copies if c.blocked is None]
        if not movable:
            return 0
        return sum(movable) - (0 if len(movable) < len(self.copies) else min(movable))


def find(sources: list[tuple[Root, Index]], min_bytes: int, onedrive: list[str],
         protected: Optional[list[list[str]]] = None) -> list[Group]:
    """Every group of two or more different files with the same bytes, the largest reclaim first."""
    by_size = candidates.collect(sources, min_bytes, onedrive, protected)
    known = repository.all_hashes() if by_size else {}
    out = []
    for size, files in by_size.items():
        by_hash: dict[str, dict[str, Copy]] = {}
        for file in files:
            hashes = known.get(file.key)
            if hashes is None or not hashes.full or not hashes.current(file.size, file.mtime):
                continue
            blocked = file.held or (HARD_LINKED if hashes.links > 1 else None)
            # By identity: one file reached by two names is one copy, listed under the first.
            by_hash.setdefault(hashes.full, {}).setdefault(hashes.identity, Copy(file, blocked))
        out.extend(Group(size, tuple(sorted(copies.values(), key=lambda c: c.file.key)))
                   for copies in by_hash.values() if len(copies) > 1)
    out.sort(key=lambda g: (-g.reclaim, -g.size, g.copies[0].file.key))
    return out


def _shown(copy: Copy) -> dict[str, Any]:
    above = copy.file.parts[:-1]
    return {"root": copy.file.root.key, "root_name": copy.file.root.name, "id": copy.file.item_id, "name": copy.file.parts[-1],
            "where": os.sep.join(above) + (os.sep if len(above) == 1 else ""), "disk": copy.file.alloc,
            "movable": copy.blocked is None, "reason": copy.blocked or ""}


def listing(groups: list[Group]) -> dict[str, Any]:
    return {"groups": [{"size": g.size, "reclaim": g.reclaim, "count": len(g.copies),
                        "copies": [_shown(c) for c in g.copies[:MAX_COPIES]]} for g in groups[:MAX_GROUPS]],
            "total": len(groups), "more": max(0, len(groups) - MAX_GROUPS), "reclaim": sum(g.reclaim for g in groups)}
