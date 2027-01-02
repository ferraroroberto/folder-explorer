"""The scanner writes a correct index, and every query reads it back right."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from src.files import winfs
from src.scan import index
from src.scan.index import Index, IndexPool, open_index
from src.scan.scanner import extension, scan_to_index
from tests.fixture_tree import FILES, TOTAL_BYTES, build_tree


@pytest.fixture()
def indexed(tmp_path: Path) -> Index:
    root = build_tree(tmp_path / "Invented root")
    scan_to_index(str(root), tmp_path / "idx.sqlite3", root_name="Invented root")
    return Index(open_index(tmp_path / "idx.sqlite3"))


def _child(ix: Index, parent: int, name: str) -> dict:
    return next(c for c in ix.children(parent, "size", None)["children"] if c["name"] == name)


def test_extension_rules() -> None:
    assert extension("a.JPG") == "jpg"
    assert extension("archive.tar.gz") == "gz"
    assert extension("README") == ""
    assert extension(".gitignore") == ""


def test_totals_match_the_files_written(indexed: Index) -> None:
    t = indexed.totals(0, None)
    assert t["size"] == TOTAL_BYTES
    assert t["files"] == len(FILES)
    assert t["alloc"] >= 0
    assert indexed.folder(0)["name"] == "Invented root"


def test_children_are_heaviest_first_with_shares(indexed: Index) -> None:
    kids = indexed.children(0, "size", None)["children"]
    sizes = [k["size"] for k in kids]
    assert sizes == sorted(sizes, reverse=True)
    assert kids[0]["name"] in ("Photos", "Videos")
    empty = next(k for k in kids if k["name"] == "Empty folder")
    assert empty["size"] == 0 and not empty["has_children"]


def test_subtree_interval_covers_nested_files(indexed: Index) -> None:
    photos = _child(indexed, 0, "Photos")
    expected = sum(size for rel, size in FILES if rel.startswith("Photos/"))
    assert indexed.totals(photos["id"], None)["size"] == expected


def test_type_filter_narrows_tree_and_totals(indexed: Index) -> None:
    jpg = sum(size for rel, size in FILES if rel.endswith(".jpg"))
    assert indexed.totals(0, "jpg")["size"] == jpg
    kids = indexed.children(0, "size", "jpg")["children"]
    assert [k["name"] for k in kids] == ["Photos"]
    assert indexed.totals(0, "")["files"] == 1  # README, no extension


def test_largest_files_carry_their_path(indexed: Index) -> None:
    top = indexed.largest(0, 3, "size", None)
    assert [f["name"] for f in top] == ["river-01.mp4", "river-02.mp4", "clip-01.mov"]
    assert top[0]["path"] == ["Videos", "drone-footage"]


def test_contents_mixes_folders_and_files_biggest_first(indexed: Index) -> None:
    body = indexed.contents(0, "size", None)
    kinds = [(i["kind"], i["name"]) for i in body["items"]]
    assert ("file", "notes.txt") in kinds and ("folder", "Photos") in kinds
    sizes = [i["size"] for i in body["items"]]
    assert sizes == sorted(sizes, reverse=True)


def test_percentile_groups_by_top_level_folder(indexed: Index) -> None:
    r = indexed.percentile(0, 10, "size", None)
    assert r["count"] == 2  # ceil(18 * 10%) = 2
    assert r["bytes"] == 2_400_000 + 2_100_000
    assert r["where"] == [{"name": "Videos", "files": 2, "bytes": 4_500_000}]


@pytest.mark.parametrize("basis", index.BASES)
def test_stored_type_totals_match_the_on_demand_query(indexed: Index, basis: str) -> None:
    assert indexed.stores_types()
    stored = indexed._types_uncached(0, basis)
    indexed._stores_types = False
    assert indexed._types_uncached(0, basis) == stored


def test_types_breakdown_sums_to_the_whole(indexed: Index) -> None:
    body = indexed.types(0, "size")
    assert body["whole"] == TOTAL_BYTES
    assert sum(t["files"] for t in body["types"]) == len(FILES)
    assert body["types"][0]["ext"] == "mp4"


def test_disk_basis_orders_by_allocation(indexed: Index) -> None:
    top = indexed.largest(0, 18, "disk", None)
    allocs = [f["disk"] for f in top]
    assert allocs == sorted(allocs, reverse=True)


def test_unknown_folder_raises_key_error(indexed: Index) -> None:
    with pytest.raises(KeyError):
        indexed.totals(10_000, None)


def _fake_lister(tree: dict) -> "winfs.Lister":
    def lister(path: str) -> Iterator[winfs.Entry]:
        node = tree
        for part in Path(path).parts[2:]:
            node = node[part]
        if node == "denied":
            raise PermissionError("access denied")
        for name, value in node.items():
            if isinstance(value, tuple):
                size, alloc, attrs = value
                yield winfs.Entry(name, False, size, alloc, attrs, 0, 0)
            elif value == "junction":
                yield winfs.Entry(name, True, 0, 0, winfs.FILE_ATTRIBUTE_DIRECTORY | winfs.FILE_ATTRIBUTE_REPARSE_POINT, 0, 0xA0000003)
            else:
                yield winfs.Entry(name, True, 0, 0, winfs.FILE_ATTRIBUTE_DIRECTORY, 0, 0)
    return lister


def test_online_only_links_and_errors_are_counted_not_followed(tmp_path: Path) -> None:
    online = 0x20 | winfs.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    tree = {
        "cloud": {"report.docx": (580_946, 0, online), "pinned.pdf": (1_000, 4_096, winfs.FILE_ATTRIBUTE_PINNED)},
        "elsewhere": "junction",
        "locked": "denied",
        "local.txt": (10, 16, 0x20),
    }
    root = str(Path(tmp_path.anchor) / "fake")
    counters = scan_to_index(root, tmp_path / "f.sqlite3", lister=_fake_lister(tree))
    assert (counters.files, counters.skipped_links, counters.errors) == (3, 1, 1)
    assert (counters.online_files, counters.online_size) == (1, 580_946)
    ix = Index(open_index(tmp_path / "f.sqlite3"))
    t = ix.totals(0, None)
    assert (t["size"], t["alloc"]) == (580_946 + 1_000 + 10, 4_096 + 16)
    assert ix.largest(0, 1, "size", None)[0]["online"] is True


def test_unlistable_root_raises_and_leaves_no_index(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        scan_to_index(str(tmp_path / "missing"), tmp_path / "m.sqlite3")
    assert not (tmp_path / "m.sqlite3").exists()
    assert not (tmp_path / "m.sqlite3.part").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_real_junction_is_skipped(tmp_path: Path) -> None:
    import _winapi

    root = build_tree(tmp_path / "r")
    _winapi.CreateJunction(str(root / "Photos"), str(root / "Photos again"))
    counters = scan_to_index(str(root), tmp_path / "j.sqlite3")
    assert counters.files == len(FILES)
    assert counters.skipped_links == 1


def test_pool_reuses_and_retires_connections(tmp_path: Path) -> None:
    root = build_tree(tmp_path / "r")
    path = tmp_path / "p.sqlite3"
    scan_to_index(str(root), path)
    pool = IndexPool()
    first, _ = pool.get(path)
    again, _ = pool.get(path)
    assert first is again
    pool.retire(set())
    path.unlink()  # closed, so Windows lets it go
    assert not path.exists()


def _plans(ix: Index, call) -> tuple[object, bool]:
    """``call``'s result and whether it read the size index."""
    seen: list[str] = []
    ix.conn.set_trace_callback(seen.append)
    try:
        result = call()
    finally:
        ix.conn.set_trace_callback(None)
    return result, any("INDEXED BY" in s for s in seen)


@pytest.fixture()
def tied(tmp_path: Path) -> Index:
    """Two folders of invented files, many of the same length, so the order among equals shows."""
    def files(prefix: str, n: int) -> dict:
        return {"%s-%02d.bin" % (prefix, i): (100 * (i % 3 + 1), 100 * (i % 3 + 1), 0x20) for i in range(n)}

    root = str(Path(tmp_path.anchor) / "fake")
    tree = {"Big": files("big", 30), "Mid": files("mid", 8), "Small": files("small", 2)}
    scan_to_index(root, tmp_path / "tied.sqlite3", lister=_fake_lister(tree))
    return Index(open_index(tmp_path / "tied.sqlite3"))


@pytest.mark.parametrize("basis", ["size", "disk"])
def test_both_plans_return_the_same_rows(tied: Index, monkeypatch: pytest.MonkeyPatch, basis: str) -> None:
    big = _child(tied, 0, "Big")["id"]
    for fid in (0, big):
        for listing, call in ((True, lambda: tied.largest(fid, 7, basis, None)),
                              (False, lambda: tied.percentile(fid, 20, basis, None))):
            by_size, used = _plans(tied, call)
            # A walk of nothing always ends short, so the same call reads the folder's own files.
            with monkeypatch.context() as m:
                m.setattr(index, "SIZE_INDEX_LIST_WALK", 0)
                m.setattr(index, "SIZE_INDEX_PERCENTILE_WALK", 0)
                by_folder = call()
            assert by_size == by_folder
            # Big holds three quarters of the root: enough for a list, not for a percentile.
            assert used == (listing or fid == 0)


def test_a_short_size_index_walk_falls_back(tied: Index, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = tied.largest(0, 7, "size", None)
    monkeypatch.setattr(index, "SIZE_INDEX_LIST_WALK", 3)
    short, used = _plans(tied, lambda: tied.largest(0, 7, "size", None))
    assert used and short == whole


def test_a_small_folder_and_a_type_filter_skip_the_size_index(tied: Index) -> None:
    small = _child(tied, 0, "Small")["id"]
    assert not _plans(tied, lambda: tied.largest(small, 3, "size", None))[1]
    assert not _plans(tied, lambda: tied.largest(0, 3, "size", "bin"))[1]


@pytest.mark.parametrize("basis", ["size", "disk"])
def test_a_root_percentile_reads_the_size_index_alone(tied: Index, basis: str) -> None:
    seen: list[str] = []
    tied.conn.set_trace_callback(seen.append)
    body = tied.percentile(0, 50, basis, None)
    tied.conn.set_trace_callback(None)
    walk = next(s for s in seen if "INDEXED BY" in s)
    plan = [r["detail"] for r in tied.conn.execute("EXPLAIN QUERY PLAN " + walk)]
    assert any("USING COVERING INDEX files_" + index.column(basis) in step for step in plan), plan
    assert [(w["name"], w["files"]) for w in body["where"]] == [("Big", 14), ("Mid", 5), ("Small", 1)]


def test_percentile_groups_by_subfolder_around_empty_ones(tmp_path: Path) -> None:
    """Files are told apart by row id, so a folder's own files and subfolders holding none must not shift the groups."""
    def file(size: int) -> tuple[int, int, int]:
        return (size, size, 0x20)

    tree = {"own.bin": file(50), "A-empty": {}, "B": {"b.bin": file(40), "deep": {"d.bin": file(30)}},
            "C-empty": {}, "D": {"d.bin": file(20)}, "E-empty": {}}
    path = tmp_path / "groups.sqlite3"
    scan_to_index(str(Path(tmp_path.anchor) / "fake"), path, lister=_fake_lister(tree))
    ix = Index(open_index(path))
    folders = [r[0] for r in ix.conn.execute("SELECT folder_id FROM files ORDER BY rowid")]
    assert folders == sorted(folders)
    where = ix.percentile(0, 100, "size", None)["where"]
    assert {w["name"]: (w["files"], w["bytes"]) for w in where} == {"": (1, 50), "B": (2, 70), "D": (1, 20)}
