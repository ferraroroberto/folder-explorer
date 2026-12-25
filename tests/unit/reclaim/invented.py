"""An invented drive for the Reclaimable tests: a fake directory listing, so nothing real is read or moved.

The paths are on ``Q:``, which the tests never touch: the scanner and the
pre-move check both read this lister in place of ``winfs.list_dir``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterator, Optional

from src.files import winfs
from src.scan import scanner, store
from src.scan.index import Index, open_index
from src.settings.roots import Root

NOW = time.time()
DAY = 86400
MB = 1024 * 1024
ROOT = "Q:\\"
# What stands in for the app-data folders the fleet writes.
PROTECTED = [["q:", "sqlite"]]
ONEDRIVE = ["Q:\\Users\\sample\\Cloud"]

TEMP = "Users/sample/AppData/Local/Temp"


class Drive:
    """A tree of invented folders and files, listed as the real lister lists one."""

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, winfs.Entry]] = {"": {}}
        self.denied: set[str] = set()

    def folder(self, path: str, attrs: int = 0, tag: int = 0) -> None:
        parent = ""
        names = path.split("/")
        for i, name in enumerate(names):
            here = "/".join(names[: i + 1])
            last = i == len(names) - 1
            if here not in self.entries or (last and (attrs or tag)):
                self.entries.setdefault(here, {})
                own = (attrs, tag) if last else (0, 0)
                self.entries[parent][name] = winfs.Entry(name, True, 0, 0, winfs.FILE_ATTRIBUTE_DIRECTORY | own[0], 0, own[1])
            parent = here

    def file(self, path: str, size: int = MB, days_old: float = 1, attrs: int = 0, alloc: Optional[int] = None) -> None:
        folder, _, name = path.rpartition("/")
        if folder:
            self.folder(folder)
        stored = size if alloc is None else alloc
        self.entries[folder][name] = winfs.Entry(name, False, size, stored, attrs, int(NOW - days_old * DAY), 0)

    def link(self, path: str) -> None:
        folder, _, name = path.rpartition("/")
        self.folder(folder)
        self.entries[folder][name] = winfs.Entry(
            name, True, 0, 0, winfs.FILE_ATTRIBUTE_DIRECTORY | winfs.FILE_ATTRIBUTE_REPARSE_POINT, 0, winfs.REPARSE_TAG_NAME_SURROGATE)

    def remove(self, path: str) -> None:
        folder, _, name = path.rpartition("/")
        del self.entries[folder][name]
        for key in [k for k in self.entries if k == path or k.startswith(path + "/")]:
            del self.entries[key]

    def list_dir(self, path: str) -> Iterator[winfs.Entry]:
        key = "/".join(p for p in path.replace("\\", "/").split("/")[1:] if p)
        found = next((k for k in self.entries if k.casefold() == key.casefold()), None)
        if found is None:
            raise FileNotFoundError(path)
        if found in self.denied:
            raise PermissionError(path)
        yield from list(self.entries[found].values())


def drive() -> Drive:
    """One drive with a match for every rule."""
    d = Drive()
    # Python caches, one of them inside a node_modules that counts it once.
    d.file("Work/atlas/__pycache__/atlas.pyc", 3 * MB)
    d.file("Work/atlas/.pytest_cache/v/cache", 1 * MB)
    d.file("Work/atlas/main.py", 1000)
    d.file("Work/atlas/pyproject.toml", 200)
    d.file("Work/atlas/build/lib/atlas.bin", 8 * MB)
    d.file("Work/atlas/dist/atlas.whl", 4 * MB)
    d.file("Work/webshop/package.json", 300)
    d.file("Work/webshop/node_modules/left/index.js", 6 * MB)
    d.file("Work/webshop/node_modules/left/package.json", 100)
    d.file("Work/webshop/node_modules/left/dist/left.min.js", 2 * MB)
    d.file("Work/webshop/node_modules/left/__pycache__/x.pyc", 1 * MB)
    d.file("Users/sample/AppData/Local/pip/cache/http/aa", 20 * MB)
    d.file("Users/sample/AppData/Local/npm-cache/_cacache/bb", 10 * MB)
    d.file(TEMP + "/old-session/trace.log", 5 * MB, days_old=30)
    d.file(TEMP + "/fresh-session/trace.log", 5 * MB, days_old=1)
    d.file(TEMP + "/stale.tmp", 2 * MB, days_old=8)
    d.file(TEMP + "/new.tmp", 2 * MB, days_old=2)
    d.file("Work/atlas/crash/atlas.dmp", 7 * MB)
    d.file("Users/sample/Downloads/tool-setup.msi", 9 * MB, days_old=200)
    d.file("Users/sample/Downloads/bundle.zip", 3 * MB, days_old=91)
    d.file("Users/sample/Downloads/recent.zip", 3 * MB, days_old=10)
    d.file("Users/sample/Downloads/notes.pdf", 3 * MB, days_old=400)
    d.file("Users/sample/AppData/Local/ms-playwright/chromium-1100/chrome.bin", 12 * MB)
    d.file("Users/sample/AppData/Local/ms-playwright/chromium-1180/chrome.bin", 13 * MB)
    d.file("Users/sample/AppData/Local/ms-playwright/webkit-2000/pw.bin", 11 * MB)
    d.file("$Recycle.Bin/S-1-5-21/$R1/old/__pycache__/y.pyc", 4 * MB)
    d.file("Users/sample/.cache/huggingface/hub/m1/weights.safetensors", 60 * MB)
    d.file("Users/sample/.cache/torch/checkpoints/weights.safetensors", 60 * MB)
    d.file("Users/sample/.cache/torch/checkpoints/other.safetensors", 61 * MB)
    return d


def index_of(d: Drive, tmp_path: Path, root: str = ROOT, key: str = "q", kind: str = "local") -> tuple[Root, Index, Path]:
    """The drive's index, written by the real scanner over the fake lister."""
    path = tmp_path / (key + ".sqlite3")
    scanner.scan_to_index(root, path, root_name=key.upper(), lister=d.list_dir)
    return Root(key, key.upper(), root, kind), Index(open_index(path)), path


def scanned(d: Drive, root: str = ROOT, key: str = "q") -> int:
    """Record a finished scan of the drive in the (isolated) state store, as a real scan does; returns its id."""
    scan_id = store.begin_scan(key, root, "test")
    name = store.index_name(key, scan_id)
    counters = scanner.scan_to_index(root, store.index_dir() / name, root_name=key.upper(), lister=d.list_dir)
    store.finish_scan(scan_id, store.STATUS_OK, counters.as_dict(), name)
    return scan_id


def full(path: str) -> str:
    return ROOT + path.replace("/", "\\")
