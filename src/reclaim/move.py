"""One request to move listed matches: check each again, move what passes, correct the indexes.

The scan lock is held throughout, so no scan reads a folder mid-move or
publishes an index while this one corrects it. The caller resolves every item
from root, scan id and item id; no path comes from the page.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Optional

from src import roots as roots_mod
from src import scan_runner, store
from src.reclaim import index_patch, recycle, rules, verify
from src.roots import Root

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Item:
    """One listed match as a move names it."""

    rule: str
    root: str
    scan_id: int
    kind: str
    id: int

    def key(self) -> list[object]:
        return [self.rule, self.root, self.scan_id, self.kind, self.id]


Mover = Callable[[list[str]], list[dict[str, str]]]


def _correct(roots: list[Root], moved: list[tuple[str, str]]) -> list[str]:
    """Take the moved ``(path, kind)`` items out of every root's index that holds them; the roots that could not be."""
    stale = []
    for root in roots:
        scan = store.current_index(root.key)
        removals = [(roots_mod.names_below(path, root.path), kind) for path, kind in moved if roots_mod.is_under(path, root.path)]
        if scan is None or not removals:
            continue
        try:
            index_patch.patch(scan, removals)
        except Exception as exc:  # noqa: BLE001 -- the move happened; a failed correction is reported, not raised
            logger.warning("⚠️ reclaim: the index of root %s could not be corrected: %s", root.key, exc, exc_info=True)
            stale.append(root.name)
    return stale


def run(items: list[Item], paths: list[Optional[str]], roots: list[Root], onedrive: list[str], *,
        now: Optional[float] = None, mover: Optional[Mover] = None) -> dict[str, object]:
    """Move ``items`` (each with its path, None when it no longer resolves); raises ``ScanBusy`` while a scan runs.

    Returns ``{results: [{status, reason}], stale_roots}``, the results in the items' order.
    """
    now = time.time() if now is None else now
    mover = recycle.move if mover is None else mover
    synced = {r.key for r in roots if r.kind == "synced"}
    results: list[dict[str, str]] = [{"status": recycle.REFUSED, "reason": verify.GONE} for _ in items]
    guard = scan_runner.lock()
    guard.acquire()
    try:
        passed: list[int] = []
        listings = verify.Listings()
        for i, (item, path) in enumerate(zip(items, paths)):
            if path is None:
                continue
            try:
                if item.root in synced:
                    raise verify.Refused(rules.IN_ONEDRIVE)
                verify.check(item.rule, path, item.kind, now, onedrive, listings=listings)
            except verify.Refused as exc:
                results[i] = {"status": recycle.REFUSED, "reason": str(exc)}
                continue
            passed.append(i)
        outcomes = mover([str(paths[i]) for i in passed])
        for i, outcome in zip(passed, outcomes):
            results[i] = outcome
        moved = [(str(paths[i]), items[i].kind) for i in passed if results[i]["status"] == recycle.MOVED]
        stale = _correct(roots, moved) if moved else []
    finally:
        guard.release()
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    logger.info("ℹ️ reclaim: move request of %d item(s): %s", len(items), ", ".join("%s %d" % kv for kv in sorted(counts.items())))
    return {"results": results, "stale_roots": stale}
