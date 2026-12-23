"""Keep one copy and move the others to the Recycle Bin: each proven byte-identical to it just before.

The kept file is checked, held open so nothing can delete, rename or write it,
and read in full; only then is each other file checked, read in full and, when
its bytes are the same and it is a different file, moved. The hold lasts until
the move ends, so a group cannot lose its last copy. When the kept file cannot
be confirmed, nothing moves. The move itself is Reclaimable's (``run_checked``).
"""

from __future__ import annotations

import logging
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Iterator, Optional

from src.duplicates import check, groups, hasher, repository, stage
from src.duplicates.candidates import path_key
from src.files import winfs
from src.reclaim import move as reclaim_move
from src.reclaim import rules, verify
from src.settings.roots import Root

logger = logging.getLogger(__name__)

KEEPER = "the copy to keep could not be confirmed: "
IS_KEPT = "it is the kept file itself, under this or another name"
DIFFERENT = "its bytes are not the same as the kept copy's any more"


@dataclass(frozen=True)
class Ref:
    """One listed copy as a request names it."""

    root: str
    scan_id: int
    id: int


def _key(path: str) -> str:
    return path_key(rules.split(path))


def run(keep_path: Optional[str], others: list[Ref], paths: list[Optional[str]], roots: list[Root],
        onedrive: list[str], *, mover: Optional[reclaim_move.Mover] = None, lister: verify.Lister = winfs.list_dir,
        opener: Optional[stage.Opener] = None) -> dict[str, object]:
    """Move ``others`` (each with its path, None when it no longer resolves), keeping ``keep_path``; raises ``ScanBusy``.

    Returns ``{results: [{status, reason}], stale_roots}``, the results in the others' order.
    """
    opener = hasher.opened if opener is None else opener
    synced = {r.key for r in roots if r.kind == "synced"}

    @contextmanager
    def keeping() -> Iterator[reclaim_move.Check]:
        listings = verify.Listings(lister)
        with ExitStack() as held:
            try:
                if keep_path is None:
                    raise verify.Refused(verify.GONE)
                check.listed(keep_path, listings, onedrive, may_be_synced=True)
                kept = held.enter_context(opener(keep_path, keep=True))
                digest = kept.full()
            except verify.Refused as exc:
                reason = KEEPER + str(exc)
                logger.info("ℹ️ duplicates: nothing moved, %s", reason)

                def refuse(_i: int, _path: str) -> None:
                    raise verify.Refused(reason)

                yield refuse
                return

            def same(i: int, path: str) -> None:
                if others[i].root in synced:
                    raise verify.Refused(rules.IN_ONEDRIVE)
                if _key(path) == _key(str(keep_path)):
                    raise verify.Refused(IS_KEPT)
                check.listed(path, listings, onedrive, may_be_synced=False)
                with opener(path) as other:
                    if other.identity == kept.identity:
                        raise verify.Refused(IS_KEPT)
                    if other.links > 1:
                        raise verify.Refused(groups.HARD_LINKED)
                    if other.size != kept.size or other.full() != digest:
                        repository.forget([_key(path), _key(str(keep_path))])
                        raise verify.Refused(DIFFERENT)

            yield same

    return reclaim_move.run_checked(paths, ["file"] * len(paths), roots, keeping, mover)
