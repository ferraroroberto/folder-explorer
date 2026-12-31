"""What a run reads and what it groups: only identical bytes, nothing excluded, nothing online-only, nothing twice."""

from __future__ import annotations

from typing import Any, Callable

import pytest

from app.cli.__main__ import main as cli
from src.duplicates import candidates, groups, repository, stage
from src.files import winfs
from src.reclaim import rules
from src.scan import store
from src.scan.index import Index, open_index
from src.scan.scan_lock import ScanBusy
from tests.duplicates.conftest import found, names
from tests.duplicates.invented import (
    A_MIDDLE,
    CLOUD,
    DRIVE,
    ONEDRIVE,
    ONLINE,
    A,
    B,
    drive,
)
from tests.unit.reclaim.invented import MB, scanned

Run = Callable[..., dict[str, Any]]
PAIR = ["Media/one/clip.mov", "Media/two/clip copy.mov"]


def test_only_byte_identical_files_are_grouped(run: Run) -> None:
    d = drive()
    done = run(d)
    assert done["status"] == store.STATUS_OK
    # The same size with other bytes, and the same two ends with another middle, are both left alone.
    [group] = found()
    assert names(group) == PAIR and group.reclaim == 3 * MB
    # A size no other file has is never opened; other ends are never read in full.
    assert "Media/lone/only-of-its-size.mov" not in d.read_paths()
    assert [p[3:].replace("\\", "/") for p in d.opens].count("Media/other/same-size.mov") == 1
    assert [p[3:].replace("\\", "/") for p in d.opens].count("Media/ends/same-ends.mov") == 2
    assert done["counts"]["groups"] == 1 and done["counts"]["done_bytes"] == done["counts"]["total_bytes"] == 9 * MB


def test_an_online_only_file_is_never_read_or_listed(run: Run) -> None:
    d = drive()
    d.put("Media/cloud/clip.mov", A, attrs=ONLINE)  # the opener fails the test if it is read
    run(d)
    assert [names(g) for g in found()] == [PAIR]
    assert "Media/cloud/clip.mov" not in d.read_paths()


def test_a_file_that_went_online_only_after_the_scan_is_never_read(run: Run) -> None:
    d = drive()
    run(d)
    repository.forget([k for k in repository.all_hashes()])
    d.put("Media/two/clip copy.mov", A, attrs=ONLINE)
    done = run(d, scan=False)
    assert done["status"] == store.STATUS_OK and done["counts"]["skipped"] == 1
    assert "Media/two/clip copy.mov" not in d.read_paths()


EXCLUDED = [
    "Windows/System32/clip.mov", "Program Files/App/clip.mov", "Program Files (x86)/App/clip.mov", "ProgramData/App/clip.mov",
    "Users/sample/AppData/Roaming/App/clip.mov", "Users/sample/.cache/models/clip.mov", "Work/site/node_modules/pkg/clip.mov",
    "Work/env/Lib/site-packages/pkg/clip.mov", "Work/automation/tool/clip.mov", "Work/project/.venv/clip.mov",
    "$Recycle.Bin/S-1-5-21/clip.mov",
]


def test_the_excluded_places_are_never_read(run: Run) -> None:
    d = drive({path: A for path in EXCLUDED})
    d.put("Work/branch/media/clip.mov", A)
    d.file("Work/branch/.git", 40)  # a .git file: a linked worktree
    d.put("Work/busy/clip.mov", A)
    d.file("Work/busy/index.lock", 0)  # its own folder holds a lock file
    d.put("Work/profile/clip.mov", A)
    d.file("Work/profile/SingletonLock", 0)
    d.put("Media/hidden/clip.mov", A, attrs=winfs.FILE_ATTRIBUTE_HIDDEN)
    d.put("Media/system/clip.mov", A, attrs=winfs.FILE_ATTRIBUTE_SYSTEM)
    d.folder("Media/stash", attrs=winfs.FILE_ATTRIBUTE_HIDDEN)
    d.put("Media/stash/clip.mov", A)
    # A lock file further up does not exclude what is below it.
    d.file("Archive/yarn.lock", 10)
    d.put("Archive/deep/clip.mov", A)
    run(d)
    assert [names(g) for g in found()] == [["Archive/deep/clip.mov", *PAIR]]
    left_out = {p for p in d.read_paths() if p not in PAIR + ["Archive/deep/clip.mov", "Media/other/same-size.mov",
                                                             "Media/ends/same-ends.mov"]}
    assert left_out == set()


def test_the_index_pass_alone_leaves_them_out(dupes_config: Any) -> None:
    """The view lists from the index with no fresh listing, so the exclusions hold there on their own."""
    d = drive({path: A for path in EXCLUDED})
    d.put("Media/cloud/clip.mov", A, attrs=ONLINE)
    d.put("Work/busy/clip.mov", A)
    d.file("Work/busy/index.lock", 0)
    d.put("Work/branch/media/clip.mov", A)
    d.file("Work/branch/.git", 40)
    d.put("Media/hidden/clip.mov", A, attrs=winfs.FILE_ATTRIBUTE_HIDDEN)
    scanned(d)
    scan = store.current_index("q")
    assert scan is not None
    index = Index(open_index(store.index_dir() / scan["index_file"]))
    try:
        listed = candidates.collect([(DRIVE, index)], MB, ONEDRIVE, [])
    finally:
        index.conn.close()
    assert sorted("/".join(c.parts[1:]) for files in listed.values() for c in files) == [
        "Media/ends/same-ends.mov", "Media/one/clip.mov", "Media/other/same-size.mov", "Media/two/clip copy.mov"]


def test_a_onedrive_copy_on_this_pc_is_read_and_listed_with_no_move(run: Run) -> None:
    d = drive({CLOUD + "/clip.mov": A})
    d.put("Media/synced/pinned.mov", A, attrs=winfs.FILE_ATTRIBUTE_PINNED)
    run(d)
    [group] = found()
    held = {"/".join(c.file.parts[1:]): c.blocked for c in group.copies}
    assert held == {PAIR[0]: None, PAIR[1]: None, CLOUD + "/clip.mov": rules.IN_ONEDRIVE, "Media/synced/pinned.mov": rules.IN_ONEDRIVE}
    # Both movable copies can go: one that cannot move stays.
    assert group.reclaim == 6 * MB


def test_a_run_reads_only_what_is_new_or_changed(run: Run) -> None:
    d = drive()
    run(d)
    again = run(d)
    assert d.opens == [] and again["counts"]["unchanged"] == 4 and again["counts"]["groups"] == 1
    d.put("Media/three/clip.mov", A)
    d.put("Media/other/same-size.mov", A, days_old=0.5)  # changed: new bytes, new modified time
    run(d)
    assert d.read_paths() == {"Media/three/clip.mov", "Media/other/same-size.mov"}
    [group] = found()
    assert names(group) == ["Media/one/clip.mov", "Media/other/same-size.mov", "Media/three/clip.mov", "Media/two/clip copy.mov"]


def test_a_changed_file_leaves_its_group_before_the_next_run(run: Run) -> None:
    d = drive()
    run(d)
    d.put("Media/two/clip copy.mov", B, days_old=0.5)
    scanned(d)
    assert found() == []


def test_two_names_of_one_file_are_one_copy(run: Run) -> None:
    d = drive()
    d.alias("Media/two/clip copy.mov", of="Media/one/clip.mov")
    run(d)
    assert found() == []


def test_a_hard_linked_copy_is_listed_but_not_offered(run: Run) -> None:
    d = drive()
    d.links["q:\\media\\two\\clip copy.mov"] = 2
    run(d)
    [group] = found()
    assert [c.blocked for c in group.copies] == [None, groups.HARD_LINKED] and group.reclaim == 3 * MB


def test_a_file_that_cannot_be_read_is_counted_and_the_run_goes_on(run: Run) -> None:
    d = drive()
    d.busy.add("q:\\media\\ends\\same-ends.mov")
    done = run(d)
    assert done["status"] == store.STATUS_OK and done["counts"]["failed"] == 1
    assert [names(g) for g in found()] == [PAIR]
    assert "1 could not be read" in done["message"]


def test_one_run_at_a_time_and_a_dead_one_is_marked(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    left = repository.begin_run("test")
    guard = stage.lock()
    guard.acquire()
    try:
        with pytest.raises(ScanBusy):
            run(drive())
        assert stage.status()["running"] is True
        assert cli(["duplicates", "run"]) == 2
    finally:
        guard.release()
    assert stage.status()["state"] == "interrupted"
    run(drive())
    assert {r["id"]: r["status"] for r in repository.runs(5)}[left] == store.STATUS_INTERRUPTED
    assert stage.status()["finished_at"] is not None


def test_with_no_finished_scan_a_run_fails_and_says_so(dupes_config: Any) -> None:
    done = stage.run("test")
    assert done["status"] == store.STATUS_FAILED and done["message"] == "no root has a finished scan"


def test_a_failed_run_keeps_the_exception_text_out(dupes_config: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise PermissionError(13, "Access is denied", r"Z:\invented\secret.txt")

    monkeypatch.setattr(stage, "onedrive_folders", refuse)
    done = stage.run("test")
    assert done["message"].startswith("PermissionError")
    assert "invented" not in done["message"] and "invented" not in repository.runs(1)[0]["message"]


def test_a_file_whose_middle_differs_only_is_read_in_full_before_it_is_ruled_out(run: Run) -> None:
    d = drive()
    del d.entries["Media/two"]["clip copy.mov"]
    run(d)
    assert found() == []
    assert {"Media/one/clip.mov", "Media/ends/same-ends.mov"} <= d.read_paths()
    assert A[:MB] == A_MIDDLE[:MB] and A[-MB:] == A_MIDDLE[-MB:]
