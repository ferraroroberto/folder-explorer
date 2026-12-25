"""Keeping one copy: only proven twins reach the mover, the kept file is held meanwhile, and a group keeps a copy."""

from __future__ import annotations

from typing import Any, Callable, Optional

import pytest

from src.duplicates import groups, hasher, move, repository
from src.files import winfs
from src.reclaim import move as reclaim_move
from src.reclaim import recycle, rules, verify
from tests.duplicates.conftest import found, names
from tests.duplicates.invented import CLOUD, DRIVE, ONEDRIVE, ONLINE, A, B, Files, drive
from tests.unit.reclaim.invented import full

Run = Callable[..., dict[str, Any]]
ONE, TWO, THREE = "Media/one/clip.mov", "Media/two/clip copy.mov", "Media/three/clip.mov"


class Mover:
    """What reached the Recycle Bin, and which files were held at that moment."""

    def __init__(self, d: Files) -> None:
        self.d = d
        self.paths: list[str] = []
        self.held: set[str] = set()

    def __call__(self, paths: list[str]) -> list[dict[str, str]]:
        self.paths = paths
        self.held = set(self.d.held)
        return [{"status": recycle.MOVED, "reason": ""} for _ in paths]


@pytest.fixture()
def three(run: Run) -> Files:
    """A scanned and compared drive with three identical copies."""
    d = drive({THREE: A})
    run(d)
    d.opens.clear()
    return d


def _move(d: Files, keep: Optional[str], others: list[str], mover: Mover) -> dict[str, Any]:
    refs = [move.Ref("q", 1, i) for i in range(len(others))]
    return move.run(None if keep is None else full(keep), refs, [full(p) for p in others], [DRIVE], ONEDRIVE,
                    mover=mover, lister=d.list_dir, opener=d.opener)


def _reasons(done: dict[str, Any]) -> list[str]:
    return [r["reason"] for r in done["results"]]


def test_the_twins_move_while_the_kept_copy_is_held_and_leave_the_index(three: Files) -> None:
    mover = Mover(three)
    done = _move(three, ONE, [TWO, THREE], mover)
    assert [r["status"] for r in done["results"]] == [recycle.MOVED, recycle.MOVED]
    assert mover.paths == [full(TWO), full(THREE)]
    assert mover.held == {full(ONE).casefold()} and three.held == set()
    # Every one of them was read again, the kept one first.
    assert three.opens == [full(ONE), full(TWO), full(THREE)]
    assert found() == []


@pytest.mark.parametrize("break_it,reason", [
    (lambda d: d.remove(ONE), verify.GONE),
    (lambda d: d.busy.add(full(ONE).casefold()), hasher.IN_USE),
    (lambda d: d.put(ONE, A, attrs=ONLINE), rules.ONLINE_ONLY),
    (lambda d: d.put(ONE, A, attrs=winfs.FILE_ATTRIBUTE_HIDDEN), "it is hidden or a system item, or inside one"),
])
def test_nothing_moves_when_the_kept_copy_cannot_be_confirmed(three: Files, break_it: Callable[[Files], Any], reason: str) -> None:
    break_it(three)
    mover = Mover(three)
    done = _move(three, ONE, [TWO, THREE], mover)
    assert mover.paths == []
    assert _reasons(done) == [move.KEEPER + reason] * 2


def test_a_kept_copy_that_no_longer_resolves_moves_nothing(three: Files) -> None:
    mover = Mover(three)
    done = _move(three, None, [TWO], mover)
    assert mover.paths == [] and _reasons(done) == [move.KEEPER + verify.GONE]


def test_a_copy_whose_bytes_changed_stays_even_with_the_same_size_and_time(three: Files) -> None:
    three.contents[full(TWO).casefold()] = B
    mover = Mover(three)
    done = _move(three, ONE, [TWO, THREE], mover)
    assert mover.paths == [full(THREE)]
    assert _reasons(done) == [move.DIFFERENT, ""]
    # The stored hash was wrong, so the next run reads both again.
    assert full(TWO).casefold() not in repository.all_hashes()


def test_a_kept_copy_whose_bytes_changed_moves_nothing(three: Files) -> None:
    three.contents[full(ONE).casefold()] = B
    mover = Mover(three)
    done = _move(three, ONE, [TWO, THREE], mover)
    assert mover.paths == [] and _reasons(done) == [move.DIFFERENT] * 2


def test_the_kept_file_never_moves_under_any_name(three: Files) -> None:
    three.alias(TWO, of=ONE)
    mover = Mover(three)
    done = _move(three, ONE, [ONE, "MEDIA/One/CLIP.mov", TWO], mover)
    assert mover.paths == [] and _reasons(done) == [move.IS_KEPT] * 3


def test_a_group_cannot_lose_its_last_copy(three: Files) -> None:
    """Keep one and move the rest, then ask to keep a moved one and move the survivor: the survivor stays."""
    _move(three, ONE, [TWO, THREE], Mover(three))
    for path in (TWO, THREE):
        three.remove(path)
    mover = Mover(three)
    done = _move(three, TWO, [ONE], mover)
    assert mover.paths == [] and _reasons(done) == [move.KEEPER + verify.GONE]


@pytest.mark.parametrize("change,reason", [
    (lambda d: d.links.update({full(TWO).casefold(): 2}), groups.HARD_LINKED),
    (lambda d: d.put(TWO, A, attrs=ONLINE), rules.ONLINE_ONLY),
    (lambda d: d.put(TWO, A, attrs=winfs.FILE_ATTRIBUTE_PINNED), rules.IN_ONEDRIVE),
    (lambda d: d.file("Media/two/index.lock", 0), verify.EXCLUDED),
    (lambda d: d.file("Media/two/.git", 40), verify.EXCLUDED),
    (lambda d: d.busy.add(full(TWO).casefold()), hasher.IN_USE),
])
def test_a_copy_that_is_not_safe_now_stays(three: Files, change: Callable[[Files], Any], reason: str) -> None:
    change(three)
    mover = Mover(three)
    done = _move(three, ONE, [TWO, THREE], mover)
    assert mover.paths == [full(THREE)] and _reasons(done) == [reason, ""]


def test_a_onedrive_copy_can_be_kept_and_never_moves(run: Run) -> None:
    d = drive({CLOUD + "/clip.mov": A})
    run(d)
    assert names(found()[0]) == [ONE, TWO, CLOUD + "/clip.mov"]
    mover = Mover(d)
    done = _move(d, ONE, [CLOUD + "/clip.mov"], mover)
    assert mover.paths == [] and _reasons(done) == [rules.IN_ONEDRIVE]
    done = _move(d, CLOUD + "/clip.mov", [ONE, TWO], mover)
    assert mover.paths == [full(ONE), full(TWO)] and mover.held == {full(CLOUD + "/clip.mov").casefold()}


def test_the_mover_is_reclaimables_own(three: Files, monkeypatch: pytest.MonkeyPatch) -> None:
    """No mover given: the move goes through the Recycle Bin module, behind its guards."""
    asked: list[list[str]] = []
    monkeypatch.setattr(recycle, "move", lambda paths: asked.append(paths) or [{"status": recycle.MOVED, "reason": ""}])
    move.run(full(ONE), [move.Ref("q", 1, 1)], [full(TWO)], [DRIVE], ONEDRIVE, lister=three.list_dir, opener=three.opener)
    assert asked == [[full(TWO)]]
    assert reclaim_move.recycle is recycle
