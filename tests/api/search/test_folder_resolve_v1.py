"""``GET /api/v1/folders/resolve`` over a real temp tree scanned before and after each change."""

from __future__ import annotations

import shutil
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.webapp.server import app
from app.webapp.state import POOL
from src.files import winfs
from src.scan import folder_moves, scan_runner, store
from tests.conftest import write_config

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="file IDs that outlive a rename are read on NTFS only")

LOCAL = ("127.0.0.1", 50000)
FIELDS = {"schema_version", "state", "reason", "query", "answer", "path", "moved_at", "candidates", "truncated",
          "nearest_existing"}


@pytest.fixture()
def tree(isolated: Path) -> Iterator[Path]:
    root = isolated / "Invented drive"
    for rel in ("House/Supplies/Phone/2024", "House/Bills", "Work/Alpha/Docs", "Work/Beta"):
        (root / rel).mkdir(parents=True)
    write_config(isolated, roots=[str(root)])
    scan()
    yield root
    POOL.close_all()


def scan(*keys: str) -> None:
    POOL.close_all()
    assert all(r["status"] == "ok" for r in scan_runner.run_scans(list(keys) or None))


def ask(path: Path | str, status: int = 200) -> dict[str, Any]:
    with TestClient(app, client=LOCAL) as c:
        got = c.get("/api/v1/folders/resolve", params={"path": str(path)})
    assert got.status_code == status, got.text
    body = got.json()
    assert set(body) == FIELDS and body["query"] == str(path)
    return body


def moved_to(path: Path, new: Path) -> None:
    body = ask(path)
    assert (body["answer"], body["path"]) == ("moved", str(new))
    assert body["moved_at"] and body["candidates"] == [] and body["nearest_existing"] is None


def offered(body: dict[str, Any]) -> list[tuple[str, str]]:
    assert body["answer"] == "candidates" and body["path"] is None and body["nearest_existing"]
    return [(c["path"], c["match"]) for c in body["candidates"]]


def test_the_listing_gives_the_id_the_disk_gives(tree: Path) -> None:
    for entry in winfs.list_dir(str(tree)):
        assert entry.file_id and winfs.folder_id(str(tree / entry.name))[1] == entry.file_id


def test_a_folder_still_there_is_found(tree: Path) -> None:
    body = ask(str(tree / "work" / "ALPHA") + "\\")
    assert (body["answer"], body["path"], body["nearest_existing"]) == ("found", str(tree / "Work" / "Alpha"), None)


def test_a_renamed_folder_and_what_is_in_it_resolve_as_moved(tree: Path) -> None:
    (tree / "Work/Alpha").rename(tree / "Work/Gamma")
    scan()
    moved_to(tree / "Work/Alpha", tree / "Work/Gamma")
    moved_to(tree / "Work/Alpha/Docs", tree / "Work/Gamma/Docs")


def test_a_folder_moved_elsewhere_on_the_volume_resolves_as_moved(tree: Path) -> None:
    shutil.move(tree / "House/Supplies/Phone", tree / "Work/Phone line")
    scan()
    moved_to(tree / "House/Supplies/Phone/2024", tree / "Work/Phone line/2024")


def test_moves_over_several_scans_still_lead_to_the_folder(tree: Path) -> None:
    (tree / "Work/Alpha").rename(tree / "Work/Gamma")
    scan()
    (tree / "Work/Gamma/Docs").rename(tree / "House/Papers")
    scan()
    (tree / "Work/Gamma").rename(tree / "Delta")
    scan()
    scan()
    moved_to(tree / "Work/Alpha", tree / "Delta")
    moved_to(tree / "Work/Gamma", tree / "Delta")
    moved_to(tree / "Work/Alpha/Docs", tree / "House/Papers")


def test_a_folder_moved_to_another_root_resolves_whatever_the_scan_order(isolated: Path) -> None:
    a, b = isolated / "Root A", isolated / "Root B"
    (a / "Plan").mkdir(parents=True)
    b.mkdir()
    write_config(isolated, roots=[str(a), str(b)])
    scan()
    (a / "Plan").rename(b / "Plan 2")
    scan()
    moved_to(a / "Plan", b / "Plan 2")
    POOL.close_all()


def test_a_deleted_folder_is_gone_with_its_nearest_ancestor(tree: Path) -> None:
    shutil.rmtree(tree / "House/Supplies")
    for _ in range(2):  # before the scan that notices, and after it
        body = ask(tree / "House/Supplies/Phone/2024")
        assert (body["answer"], body["nearest_existing"], body["path"]) == ("gone", str(tree / "House"), None)
        scan()


def test_a_renamed_then_deleted_folder_is_gone(tree: Path) -> None:
    (tree / "Work/Alpha").rename(tree / "Work/Gamma")
    scan()
    shutil.rmtree(tree / "Work/Gamma")
    scan()
    body = ask(tree / "Work/Alpha")
    assert (body["answer"], body["nearest_existing"]) == ("gone", str(tree / "Work"))


def test_two_same_named_folders_are_candidates_the_likelier_first(tree: Path) -> None:
    for rel in ("House/Old/Phone", "House/Bills/Providers/Phone"):
        (tree / rel).mkdir(parents=True)
    scan()
    # A path no scan ever listed, as for a link older than the folder IDs.
    body = ask(tree / "House/Providers/Phone")
    assert offered(body) == [(str(tree / "House/Bills/Providers/Phone"), "name"), (str(tree / "House/Old/Phone"), "name"),
                             (str(tree / "House/Supplies/Phone"), "name")]
    assert body["nearest_existing"] == str(tree / "House") and body["truncated"] is False


def test_a_sibling_whose_name_grew_is_offered_never_asserted(tree: Path) -> None:
    (tree / "Work/Béta 2025 final").mkdir()
    scan()
    assert offered(ask(tree / "Work/Beta 2025")) == [(str(tree / "Work/Béta 2025 final"), "words")]


def test_a_path_two_folders_have_had_is_never_a_guess(tree: Path) -> None:
    (tree / "Work/Alpha").rename(tree / "Work/First")
    scan()
    (tree / "Work/Alpha").mkdir()
    scan()
    # In use again, by a folder that never held Docs: the old one is offered.
    assert offered(ask(tree / "Work/Alpha/Docs"))[0] == (str(tree / "Work/First/Docs"), "moved")
    (tree / "Work/Alpha").rename(tree / "Work/Second")
    scan()
    assert offered(ask(tree / "Work/Alpha")) == [(str(tree / "Work/Second"), "moved"), (str(tree / "Work/First"), "moved")]


def test_a_deleted_folder_is_not_taken_for_its_namesake_in_a_moved_parent(tree: Path) -> None:
    shutil.rmtree(tree / "Work/Alpha/Docs")
    scan()
    (tree / "Work/Alpha").rename(tree / "Work/Gamma")
    (tree / "Work/Gamma/Docs").mkdir()
    scan()
    body = ask(tree / "Work/Alpha/Docs")
    assert offered(body) == [(str(tree / "Work/Gamma/Docs"), "name")]
    assert body["nearest_existing"] == str(tree / "Work/Gamma")


def test_a_folder_moved_since_the_last_scan_is_not_said_to_be_moved_yet(tree: Path) -> None:
    (tree / "Work/Alpha").rename(tree / "Work/Gamma")
    body = ask(tree / "Work/Alpha")
    assert (body["answer"], body["nearest_existing"]) == ("gone", str(tree / "Work"))


def test_a_folder_in_the_recycle_bin_is_gone(tree: Path) -> None:
    (tree / "$Recycle.Bin").mkdir()
    (tree / "Work/Alpha").rename(tree / "$Recycle.Bin/Alpha")
    scan()
    assert ask(tree / "Work/Alpha")["answer"] == "gone"


def test_a_path_outside_every_root_says_so_and_never_gone(tree: Path, isolated: Path) -> None:
    for path in (isolated / "Elsewhere", "\\\\invented-host\\share\\Alpha", "Work\\Alpha"):
        body = ask(path, 503)
        assert body["state"] == "not-configured" and body["answer"] is None and "outside" in body["reason"]


def test_a_root_without_a_scan_and_no_scan_at_all_have_their_own_reasons(tree: Path, isolated: Path) -> None:
    (isolated / "New root").mkdir()
    write_config(isolated, roots=[str(tree), str(isolated / "New root")])
    body = ask(isolated / "New root" / "x", 503)
    assert body["state"] == "not-configured" and "no finished scan" in body["reason"]
    write_config(isolated, roots=[str(isolated / "New root")])
    with scan_runner.lock():
        assert ask(isolated / "New root" / "x", 503)["state"] in ("indexing", "not-configured")


def test_a_disk_that_cannot_say_is_an_error_never_gone(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: str) -> None:
        raise PermissionError(13, "Access is denied")

    with monkeypatch.context() as m:
        m.setattr(winfs, "folder_id", refuse)
        assert ask(tree / "Work/None", 500)["state"] == "error"
    tree.rename(tree.with_name("Unplugged"))
    body = ask(tree / "Work", 500)
    assert body["state"] == "error" and "not there now" in body["reason"]


def test_an_index_from_before_folder_ids_still_answers(tree: Path) -> None:
    POOL.close_all()
    index = store.index_dir() / store.current_index("invented-drive")["index_file"]
    conn = sqlite3.connect(index)
    conn.executescript("DROP INDEX folders_file_id; ALTER TABLE folders DROP COLUMN file_id; DELETE FROM meta WHERE key = 'volume';")
    conn.close()
    (tree / "Work/Alpha").rename(tree / "Work/Gamma")
    assert ask(tree / "Work/Alpha")["answer"] == "gone"
    scan()
    assert ask(tree / "Work/Alpha")["answer"] == "gone"


def test_only_the_folder_that_moved_is_recorded_and_deleted_ones_are_dropped_later(
        tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tree / "Work").rename(tree / "Jobs")
    shutil.rmtree(tree / "House/Supplies")
    (tree / "House/Bills").rename(tree / "House/BILLS")
    scan()

    def names() -> list[str]:
        with store.connect() as conn:
            return sorted(r[0].rsplit("\\", 1)[1] for r in conn.execute("SELECT path_key FROM folder_departures"))

    assert names() == ["supplies", "work"]
    later = time.time() + folder_moves.KEEP_UNLISTED_S + 60
    monkeypatch.setattr(folder_moves.time, "time", lambda: later)
    scan()
    assert names() == ["work"]


def test_a_failed_comparison_never_fails_the_scan(tree: Path, monkeypatch: pytest.MonkeyPatch, caplog: Any) -> None:
    monkeypatch.setattr(folder_moves, "open_index", lambda path: (_ for _ in ()).throw(sqlite3.OperationalError("no")))
    scan()
    assert "could not be recorded" in caplog.text


def test_a_missing_or_impossible_path_is_a_422(tree: Path) -> None:
    with TestClient(app, client=LOCAL) as c:
        assert c.get("/api/v1/folders/resolve").status_code == 422
        assert c.get("/api/v1/folders/resolve", params={"path": "C:\\a\0b"}).status_code == 422
