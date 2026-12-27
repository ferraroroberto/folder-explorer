"""A move: what reaches the mover, and every index total corrected afterwards with ids unchanged."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.reclaim import index_patch, move, recycle, rules, verify
from src.scan import scan_runner, store
from src.scan.index import Index, open_index
from src.scan.scan_lock import ScanBusy
from src.search import folder_search
from src.settings.roots import Root
from tests.unit.reclaim.invented import MB, NOW, ROOT, Drive, drive, full, scanned

DRIVE = Root("q", "Q", ROOT, "local")


@pytest.fixture()
def on_drive(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Drive:
    """A scanned invented drive, with the pre-move check reading its fake listing."""
    d = drive()
    scanned(d)
    real = verify.check
    monkeypatch.setattr(verify, "check", lambda rule, path, kind, now, onedrive, **_: real(rule, path, kind, now, onedrive, [], verify.Listings(d.list_dir)))
    return d


def _open() -> tuple[dict[str, Any], Index]:
    scan = store.current_index("q")
    assert scan is not None
    return scan, Index(open_index(store.index_dir() / scan["index_file"]))


def _item(rule: str, path: str, kind: str = "folder") -> tuple[move.Item, str]:
    scan, index = _open()
    names = path.split("/")
    folder = index.find_folder(names if kind == "folder" else names[:-1])
    assert folder is not None
    if kind == "folder":
        item_id = folder
    else:
        found = index.find_file(folder, names[-1])
        assert found is not None
        item_id = found["id"]
    index.conn.close()
    return move.Item(rule, "q", scan["id"], kind, item_id), full(path)


class Mover:
    def __init__(self, *statuses: str) -> None:
        self.statuses = list(statuses)
        self.paths: list[str] = []

    def __call__(self, paths: list[str]) -> list[dict[str, str]]:
        self.paths = paths
        return [{"status": self.statuses[i] if i < len(self.statuses) else recycle.MOVED, "reason": ""} for i in range(len(paths))]


def _run(chosen: list[tuple[move.Item, str]], mover: Mover) -> dict[str, Any]:
    return move.run([c[0] for c in chosen], [c[1] for c in chosen], [DRIVE], [], now=NOW, mover=mover)


def test_a_moved_folder_and_file_leave_every_total_and_view(on_drive: Drive) -> None:
    chosen = [_item(rules.NODE_MODULES, "Work/webshop/node_modules"),
              _item(rules.OLD_DOWNLOADS, "Users/sample/Downloads/tool-setup.msi", "file")]
    gone = 9 * MB + 100 + 9 * MB
    before, index = _open()
    totals = index.totals(0, None)
    webshop = index.find_folder(["Work", "webshop"])
    downloads = index.find_folder(["Users", "sample", "Downloads"])
    kept_id = index.find_file(downloads, "bundle.zip")["id"]
    index.conn.close()

    mover = Mover()
    done = _run(chosen, mover)
    assert [r["status"] for r in done["results"]] == [recycle.MOVED, recycle.MOVED] and done["stale_roots"] == []
    assert mover.paths == [c[1] for c in chosen]

    after, index = _open()
    # The same scan, pointed at a corrected copy: ids a page already holds still name the same items.
    assert after["id"] == before["id"] and after["index_file"] != before["index_file"]
    assert (after["size"], after["files"]) == (before["size"] - gone, before["files"] - 5)
    assert after["finished_at"] == before["finished_at"]
    now = index.totals(0, None)
    assert (now["size"], now["alloc"], now["files"]) == (totals["size"] - gone, totals["alloc"] - gone, totals["files"] - 5)
    assert now["folders"] == totals["folders"] - 4  # node_modules, left, dist, __pycache__
    assert index.find_folder(["Work", "webshop", "node_modules"]) is None
    assert index.find_folder(["Work", "webshop"]) == webshop
    assert index.find_file(downloads, "bundle.zip")["id"] == kept_id
    assert index.find_file(downloads, "tool-setup.msi") is None
    # The folder that lost its only subfolder no longer says it has any; its row's totals say what is left.
    row = index.node(index.folder(webshop), None)
    assert (row["has_children"], row["size"], row["files"]) == (False, 300, 1)
    types = {t["ext"]: t for t in index.types(0, "size")["types"]}
    stored = index._types_uncached(0, "size")
    index._stores_types = False
    assert index._types_uncached(0, "size") == stored
    assert "msi" not in types and "js" not in types
    assert "tool-setup.msi" not in [f["name"] for f in index.largest(0, 100, "disk", None)]
    found = folder_search.search([(DRIVE, index)], "node_modules", False, 0)
    assert [r["name"] for r in found["results"] if r["name"] == "node_modules"] == []
    index.conn.close()


def test_a_second_move_corrects_the_corrected_index(on_drive: Drive) -> None:
    first = _item(rules.PYTHON_CACHES, "Work/atlas/__pycache__")
    _run([first], Mover())
    _, index = _open()
    size = index.totals(0, None)["size"]
    index.conn.close()
    _run([_item(rules.PYTHON_CACHES, "Work/atlas/.pytest_cache")], Mover())
    scan, index = _open()
    assert scan["index_file"].endswith(".r2.sqlite3")
    assert index.totals(0, None)["size"] == size - MB
    index.conn.close()


def test_only_what_passes_the_check_reaches_the_mover_and_only_what_moved_leaves_the_index(on_drive: Drive) -> None:
    stale = _item(rules.PYTHON_CACHES, "Work/atlas/__pycache__")
    held = _item(rules.PYTHON_CACHES, "Work/atlas/.pytest_cache")
    moved = _item(rules.BUILD_OUTPUT, "Work/atlas/dist")
    on_drive.file("Work/atlas/__pycache__/index.lock", 0)
    mover = Mover(recycle.FAILED, recycle.MOVED)
    done = _run([stale, held, moved], mover)
    assert [r["status"] for r in done["results"]] == [recycle.REFUSED, recycle.FAILED, recycle.MOVED]
    assert done["results"][0]["reason"] == verify.EXCLUDED
    assert mover.paths == [held[1], moved[1]]
    _, index = _open()
    assert index.find_folder(["Work", "atlas", "__pycache__"]) is not None
    assert index.find_folder(["Work", "atlas", ".pytest_cache"]) is not None
    assert index.find_folder(["Work", "atlas", "dist"]) is None
    index.conn.close()


def test_an_item_that_no_longer_resolves_or_sits_in_a_synced_root_is_refused(on_drive: Drive) -> None:
    item, path = _item(rules.PYTHON_CACHES, "Work/atlas/__pycache__")
    mover = Mover()
    done = move.run([item, item], [None, path], [Root("q", "Q", ROOT, "synced")], [], now=NOW, mover=mover)
    assert [r["status"] for r in done["results"]] == [recycle.REFUSED, recycle.REFUSED]
    assert done["results"][1]["reason"] == rules.IN_ONEDRIVE and mover.paths == []


def test_a_move_waits_for_no_scan(on_drive: Drive) -> None:
    guard = scan_runner.lock()
    guard.acquire()
    try:
        mover = Mover()
        with pytest.raises(ScanBusy):
            _run([_item(rules.PYTHON_CACHES, "Work/atlas/__pycache__")], mover)
        assert mover.paths == []
    finally:
        guard.release()


def test_removing_a_persons_folder_updates_the_folders_of_people(isolated: Path) -> None:
    d = Drive()
    d.file("People/ana@example.com/a.txt", 10)
    d.file("People/ben@example.com/b.txt", 10)
    scanned(d)
    scan, index = _open()
    index.conn.close()
    assert index_patch.patch(scan, [(["People", "ana@example.com"], "folder")])
    scan, index = _open()
    people = index.find_folder(["People"])
    assert [(p[2], p[3]) for p in index.people_folders()] == [(people, 1)]
    index.conn.close()
    # Nothing to take out: the index is left as it is.
    assert not index_patch.patch(scan, [(["People", "nobody"], "folder"), (["People", "nobody.txt"], "file")])
    assert _open()[0]["index_file"] == scan["index_file"]
