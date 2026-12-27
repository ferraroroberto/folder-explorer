"""One request to move listed matches: check each again, move what passes, correct the indexes.

The scan lock is held throughout, so no scan reads a folder mid-move or
publishes an index while this one corrects it. The caller resolves every item
from root, scan id and item id; no path comes from the page.
"""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Callable, ContextManager, Optional

from src.reclaim import index_patch, recycle, rules, verify
from src.scan import scan_runner, store
from src.settings import roots as roots_mod
from src.settings.roots import Root

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Item:
    """One listed match as a move names it."""

    rule: str
    root: str
    scan_id: int
    kind: str
    id: int
    onedrive: bool = False  # the user confirmed moving it although it is in OneDrive

    def key(self) -> list[object]:
        return [self.rule, self.root, self.scan_id, self.kind, self.id, self.onedrive]


Mover = Callable[[list[str]], list[dict[str, str]]]
# Asked of item ``i`` at its path just before the move; raises ``verify.Refused`` to keep it where it is.
Check = Callable[[int, str], None]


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


def run_checked(paths: list[Optional[str]], kinds: list[str], roots: list[Root], checking: Callable[[], ContextManager[Check]],
                mover: Optional[Mover] = None) -> dict[str, object]:
    """Under the scan lock: check each item, move what passes, correct the indexes; raises ``ScanBusy`` while a scan runs.

    The one way to the Recycle Bin. ``checking`` is entered once the lock is held and left after the move, so what it
    holds open stays held while the items move. A path of None no longer resolves.
    Returns ``{results: [{status, reason}], stale_roots}``, the results in the items' order.
    """
    mover = recycle.move if mover is None else mover
    results: list[dict[str, str]] = [{"status": recycle.REFUSED, "reason": verify.GONE} for _ in paths]
    guard = scan_runner.lock()
    guard.acquire()
    try:
        passed: list[int] = []
        with checking() as check:
            for i, path in enumerate(paths):
                if path is None:
                    continue
                try:
                    check(i, path)
                except verify.Refused as exc:
                    results[i] = {"status": recycle.REFUSED, "reason": str(exc)}
                    continue
                passed.append(i)
            outcomes = mover([str(paths[i]) for i in passed])
        for i, outcome in zip(passed, outcomes):
            results[i] = outcome
        moved = [(str(paths[i]), kinds[i]) for i in passed if results[i]["status"] == recycle.MOVED]
        stale = _correct(roots, moved) if moved else []
    finally:
        guard.release()
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    logger.info("ℹ️ reclaim: move request of %d item(s): %s", len(paths), ", ".join("%s %d" % kv for kv in sorted(counts.items())))
    return {"results": results, "stale_roots": stale}


# Refusals of the fresh check or of the bin guard that can pass once something else is done.
_CLEARS = (verify.UNCHECKED, recycle.TOO_BIG)


def offers(result: dict[str, str]) -> dict[str, bool]:
    """What the page may offer for a result that did not move: ``retry``, or ``onedrive`` (the confirmed override).

    A move that is not confirmed is never offered again, and what Windows would delete for good stays refused.
    """
    status, reason = result["status"], result["reason"]
    return {"retry": status == recycle.FAILED or (status == recycle.REFUSED and reason in _CLEARS),
            "onedrive": status == recycle.REFUSED and reason == rules.IN_ONEDRIVE}


def run(items: list[Item], paths: list[Optional[str]], roots: list[Root], onedrive: list[str], *,
        now: Optional[float] = None, mover: Optional[Mover] = None) -> dict[str, object]:
    """Move Reclaimable's ``items`` (each with its path), each checked again against its rule: see :func:`run_checked`."""
    now = time.time() if now is None else now
    synced = {r.key for r in roots if r.kind == "synced"}
    listings = verify.Listings()

    def check(i: int, path: str) -> None:
        item = items[i]
        if item.root in synced and not item.onedrive:
            raise verify.Refused(rules.IN_ONEDRIVE)
        verify.check(item.rule, path, item.kind, now, onedrive, listings=listings, onedrive_ok=item.onedrive)

    return run_checked(paths, [item.kind for item in items], roots, lambda: nullcontext(check), mover)
