"""What Reclaimable offers and what it never does, from the index and again on a fresh listing."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

import pytest

from src.files import winfs
from src.reclaim import find, rules, verify
from tests.unit.reclaim.invented import (
    NOW,
    ONEDRIVE,
    PROTECTED,
    ROOT,
    TEMP,
    Drive,
    drive,
    full,
    index_of,
)


def _find(d: Drive, tmp_path: Path, **root: str) -> list[find.Match]:
    entry, index, _ = index_of(d, tmp_path, **root)
    try:
        return find.find([(entry, index)], NOW, ONEDRIVE, PROTECTED)
    finally:
        index.conn.close()


def _paths(matches: list[find.Match], rule: str) -> set[str]:
    return {"/".join(m.parts[1:]) for m in matches if m.rule == rule}


def _check(d: Drive, rule: str, path: str, kind: str = "folder") -> Optional[str]:
    """The refusal the pre-move check gives, or None when it passes."""
    try:
        verify.check(rule, full(path), kind, NOW, ONEDRIVE, PROTECTED, verify.Listings(d.list_dir))
    except verify.Refused as exc:
        return str(exc)
    return None


EXPECTED = {
    rules.PYTHON_CACHES: {"Work/atlas/__pycache__", "Work/atlas/.pytest_cache"},
    rules.NODE_MODULES: {"Work/webshop/node_modules"},
    rules.PACKAGE_CACHES: {"Users/sample/AppData/Local/pip/cache", "Users/sample/AppData/Local/npm-cache"},
    rules.BUILD_OUTPUT: {"Work/atlas/build", "Work/atlas/dist"},
    rules.TEMP_AND_DUMPS: {TEMP + "/old-session", TEMP + "/stale.tmp", "Work/atlas/crash/atlas.dmp"},
    rules.OLD_DOWNLOADS: {"Users/sample/Downloads/tool-setup.msi", "Users/sample/Downloads/bundle.zip"},
    rules.OLD_PLAYWRIGHT: {"Users/sample/AppData/Local/ms-playwright/chromium-1100"},
    rules.RECYCLE_BIN: {"$Recycle.Bin"},
    rules.MODEL_COPIES: {"Users/sample/.cache/huggingface/hub/m1/weights.safetensors",
                         "Users/sample/.cache/torch/checkpoints/weights.safetensors"},
}


def test_every_rule_lists_its_matches_and_nothing_else(tmp_path: Path) -> None:
    matches = _find(drive(), tmp_path)
    assert {rule: _paths(matches, rule) for rule in EXPECTED} == EXPECTED


def test_a_match_inside_a_match_counts_once_and_totals_are_on_disk(tmp_path: Path) -> None:
    body = find.listing(_find(drive(), tmp_path))
    by_key = {r["key"]: r for r in body["rules"]}
    # node_modules holds a nested dist and __pycache__: one match, all its bytes.
    assert by_key[rules.NODE_MODULES]["disk"] == 9 * 1024 * 1024 + 100
    assert by_key[rules.PYTHON_CACHES]["disk"] == 4 * 1024 * 1024
    sizes = [m["disk"] for m in by_key[rules.PACKAGE_CACHES]["matches"]]
    assert sizes == sorted(sizes, reverse=True)
    movable = [m for r in body["rules"] for m in r["matches"] if m["movable"]]
    assert body["movable_count"] == len(movable) and body["movable_disk"] == sum(m["disk"] for m in movable)
    assert not any(m["movable"] for k in (rules.RECYCLE_BIN, rules.MODEL_COPIES) for m in by_key[k]["matches"])


def test_every_listed_match_passes_the_check_before_a_move(tmp_path: Path) -> None:
    d = drive()
    for match in _find(d, tmp_path):
        if match.movable:
            assert _check(d, match.rule, "/".join(match.parts[1:]), match.kind) is None, match.parts


# Each exclusion: what is added to the drive, the match it rules out, and its rule.
CACHE = "Work/atlas/__pycache__"
EXCLUSIONS: dict[str, tuple[Callable[[Drive], None], str, str]] = {
    "a .venv inside it": (lambda d: d.file("Work/webshop/node_modules/tool/.venv/pyvenv.cfg"),
                          "Work/webshop/node_modules", rules.NODE_MODULES),
    "an automation folder inside it": (lambda d: d.file(TEMP + "/old-session/automation/a.txt", days_old=30),
                                       TEMP + "/old-session", rules.TEMP_AND_DUMPS),
    "a linked worktree above it": (lambda d: d.file("Work/atlas/.git", 60), CACHE, rules.PYTHON_CACHES),
    "a linked worktree inside it": (lambda d: d.file(TEMP + "/old-session/wt/.git", 60, days_old=30),
                                    TEMP + "/old-session", rules.TEMP_AND_DUMPS),
    "a *.lock file inside it": (lambda d: d.file("Work/webshop/node_modules/left/yarn.lock", 10),
                                "Work/webshop/node_modules", rules.NODE_MODULES),
    "an index.lock inside it": (lambda d: d.file(CACHE + "/index.lock", 0), CACHE, rules.PYTHON_CACHES),
    "a Chrome Singleton file inside it": (lambda d: d.file(TEMP + "/old-session/profile/SingletonLock", 0, days_old=30),
                                          TEMP + "/old-session", rules.TEMP_AND_DUMPS),
}


@pytest.mark.parametrize("case", sorted(EXCLUSIONS))
def test_an_excluded_match_is_never_listed_and_never_moved(case: str, tmp_path: Path) -> None:
    add, path, rule = EXCLUSIONS[case]
    d = drive()
    assert path in _paths(_find(d, tmp_path), rule) and _check(d, rule, path) is None
    add(d)
    assert path not in _paths(_find(d, tmp_path), rule)
    assert _check(d, rule, path) == verify.EXCLUDED


@pytest.mark.parametrize("top", ["automation", "Automation", ".venv", "sqlite"])
def test_nothing_under_a_code_root_a_venv_or_app_data_is_offered(top: str, tmp_path: Path) -> None:
    d = Drive()
    d.file(top + "/proj/__pycache__/a.pyc")
    d.file(top + "/proj/crash.dmp")
    assert _find(d, tmp_path) == []
    assert _check(d, rules.PYTHON_CACHES, top + "/proj/__pycache__") == verify.EXCLUDED
    assert _check(d, rules.TEMP_AND_DUMPS, top + "/proj/crash.dmp", "file") == verify.EXCLUDED


def test_the_real_protected_folders_include_the_runtime_data_folder(isolated: Path) -> None:
    protected = rules.protected_folders()
    assert rules.never_offered(["C:", "sqlite", "app", "x"], protected)
    assert rules.never_offered(rules.split(str(isolated / "data" / "index")), protected)
    assert not rules.never_offered(["C:", "Work", "x"], protected)


def test_an_ordinary_git_checkout_is_not_a_linked_worktree(tmp_path: Path) -> None:
    d = drive()
    d.file("Work/atlas/.git/HEAD", 40)
    assert CACHE in _paths(_find(d, tmp_path), rules.PYTHON_CACHES)
    assert _check(d, rules.PYTHON_CACHES, CACHE) is None


def test_a_lock_file_is_not_itself_offered(tmp_path: Path) -> None:
    d = Drive()
    d.file(TEMP + "/held.lock", 10, days_old=30)
    d.file(TEMP + "/SingletonCookie", 10, days_old=30)
    assert _find(d, tmp_path) == []
    assert _check(d, rules.TEMP_AND_DUMPS, TEMP + "/held.lock", "file") == verify.EXCLUDED


@pytest.mark.parametrize("path", [
    "Program Files/tool/node_modules", "Windows/tool/node_modules", "ProgramData/tool/node_modules",
    "Users/sample/AppData/Roaming/tool/node_modules", "Users/sample/.vscode/extensions/ext/node_modules",
    "Users/sample/.vscode/extensions/ext/dist",
])
def test_an_installed_programs_packages_are_not_offered(path: str, tmp_path: Path) -> None:
    d = Drive()
    d.file(path.rpartition("/")[0] + "/package.json", 100)
    d.file(path + "/a.js")
    assert _find(d, tmp_path) == []
    rule = rules.NODE_MODULES if path.endswith("node_modules") else rules.BUILD_OUTPUT
    assert _check(d, rule, path) == verify.NO_LONGER


def test_node_modules_and_build_need_their_manifest_beside_them(tmp_path: Path) -> None:
    d = Drive()
    d.file("Photos/node_modules/a.js")
    d.file("Photos/build/a.raw")
    assert _find(d, tmp_path) == []
    assert _check(d, rules.NODE_MODULES, "Photos/node_modules") == verify.NO_LONGER
    assert _check(d, rules.BUILD_OUTPUT, "Photos/build") == verify.NO_LONGER


def test_online_only_items_are_listed_with_no_move(tmp_path: Path) -> None:
    d = drive()
    online = winfs.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    d.file("Users/sample/Downloads/archived.zip", 5 * 1024 * 1024, days_old=200, attrs=online, alloc=0)
    d.file("Work/atlas/.mypy_cache/cloud.json", 100, attrs=online, alloc=0)
    found = {"/".join(m.parts[1:]): m for m in _find(d, tmp_path)}
    for path, kind, rule in (("Users/sample/Downloads/archived.zip", "file", rules.OLD_DOWNLOADS),
                             ("Work/atlas/.mypy_cache", "folder", rules.PYTHON_CACHES)):
        assert found[path].blocked == rules.ONLINE_ONLY and not found[path].movable
        assert _check(d, rule, path, kind) == rules.ONLINE_ONLY


@pytest.mark.parametrize("folder,attrs", [
    ("Users/sample/OneDrive - Contoso/app", 0),
    ("Users/sample/Cloud/app", 0),  # the folder the sync client declares
    ("Team Library/app", winfs.FILE_ATTRIBUTE_PINNED),  # synced elsewhere: only the file says so
])
def test_a_onedrive_file_that_is_also_here_is_never_moved(folder: str, attrs: int, tmp_path: Path) -> None:
    d = Drive()
    d.file(folder + "/__pycache__/a.pyc", attrs=attrs)
    (match,) = _find(d, tmp_path)
    assert match.blocked == rules.IN_ONEDRIVE and not match.movable
    assert _check(d, rules.PYTHON_CACHES, folder + "/__pycache__") == rules.IN_ONEDRIVE


def test_everything_in_a_synced_root_is_listed_with_no_move(tmp_path: Path) -> None:
    d = Drive()
    d.file("Synced/app/__pycache__/a.pyc")
    (match,) = _find(d, tmp_path, kind="synced", key="c", root="Q:\\Synced")
    assert match.blocked == rules.IN_ONEDRIVE


def test_the_check_refuses_what_changed_since_the_scan(tmp_path: Path) -> None:
    d = drive()
    d.remove(CACHE)
    assert _check(d, rules.PYTHON_CACHES, CACHE) == verify.GONE

    d = drive()
    d.file(TEMP + "/old-session/just-written.log", days_old=0)
    assert _check(d, rules.TEMP_AND_DUMPS, TEMP + "/old-session") == verify.NO_LONGER

    d = drive()
    d.remove("Work/webshop/package.json")
    assert _check(d, rules.NODE_MODULES, "Work/webshop/node_modules") == verify.NO_LONGER

    d = drive()
    d.remove("Users/sample/AppData/Local/ms-playwright/chromium-1180")
    assert _check(d, rules.OLD_PLAYWRIGHT, "Users/sample/AppData/Local/ms-playwright/chromium-1100") == verify.NO_LONGER

    d = drive()
    d.denied.add(CACHE)
    assert _check(d, rules.PYTHON_CACHES, CACHE) == verify.UNCHECKED

    d = drive()
    d.link("Elsewhere/atlas")
    assert _check(d, rules.PYTHON_CACHES, "Elsewhere/atlas/__pycache__") == verify.LINKED


@pytest.mark.parametrize("rule,path,kind", [
    (rules.PYTHON_CACHES, "Work/atlas", "folder"),
    (rules.OLD_DOWNLOADS, "Users/sample/Downloads/notes.pdf", "file"),
    (rules.TEMP_AND_DUMPS, "Work/atlas/main.py", "file"),
    (rules.RECYCLE_BIN, "Work/atlas/__pycache__", "folder"),
    (rules.PYTHON_CACHES, "Work/atlas/__pycache__", "file"),
])
def test_a_rule_cannot_be_used_to_move_something_it_does_not_match(rule: str, path: str, kind: str) -> None:
    assert _check(drive(), rule, path, kind) == verify.NO_LONGER


def test_a_drive_itself_is_never_an_item() -> None:
    with pytest.raises(verify.Refused):
        verify.check(rules.PYTHON_CACHES, ROOT, "folder", NOW, [], PROTECTED, verify.Listings(drive().list_dir))
