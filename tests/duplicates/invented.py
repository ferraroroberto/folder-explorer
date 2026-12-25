"""Reclaimable's invented drive with bytes in its files: a fake opener beside the fake lister, so nothing real is read.

The opener hands out the real ``hasher.OpenFile`` over bytes in memory, so the
two hashing steps run as they do on disk. It records every open, fails the test
on a read of an online-only file, and knows which files are held.
"""

from __future__ import annotations

import io
from contextlib import contextmanager
from typing import Iterator, Optional

from src.duplicates import hasher
from src.files import winfs
from src.reclaim import verify
from src.settings.roots import Root
from tests.unit.reclaim.invented import MB, ROOT, Drive, full

DRIVE = Root("q", "Q", ROOT, "local")
CLOUD = "Users/sample/Cloud"
ONEDRIVE = [full(CLOUD)]

ONLINE = winfs.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS

# Three bodies of one size: A and B differ throughout; A_MIDDLE has A's two ends and its own middle.
A = b"A" * (3 * MB)
B = b"B" * (3 * MB)
A_MIDDLE = b"A" * MB + b"C" * MB + b"A" * MB


class _InMemory(hasher.OpenFile):
    def __init__(self, content: bytes, identity: str, links: int) -> None:
        self._handle = io.BytesIO(content)
        self.identity = identity
        self.links = links
        self.size = len(content)


class Files(Drive):
    def __init__(self) -> None:
        super().__init__()
        self.contents: dict[str, bytes] = {}
        self.identities: dict[str, str] = {}
        self.links: dict[str, int] = {}
        self.busy: set[str] = set()
        self.opens: list[str] = []
        self.held: set[str] = set()

    def put(self, path: str, content: bytes, days_old: float = 1, attrs: int = 0) -> str:
        """A file holding ``content``; returns its full path."""
        self.file(path, len(content), days_old=days_old, attrs=attrs)
        self.contents[full(path).casefold()] = content
        return full(path)

    def alias(self, path: str, of: str) -> None:
        """Make ``path`` another name of the file at ``of``, as a hard link or a second route to it is."""
        self.identities[full(path).casefold()] = full(of).casefold()

    @contextmanager
    def opener(self, path: str, keep: bool = False) -> Iterator[hasher.OpenFile]:
        key = path.casefold()
        folder, _, name = path[len(ROOT):].replace("\\", "/").rpartition("/")
        entry = next(e for e in self.list_dir(full(folder)) if e.name.casefold() == name.casefold())
        assert not winfs.is_online_only(entry.attrs), "an online-only file was read"
        if key in self.busy:
            raise verify.Refused(hasher.IN_USE)
        self.opens.append(path)
        if keep:
            self.held.add(key)
        try:
            yield _InMemory(self.contents[key], self.identities.get(key, key), self.links.get(key, 1))
        finally:
            self.held.discard(key)

    def read_paths(self) -> set[str]:
        return {p[len(ROOT):].replace("\\", "/") for p in self.opens}


def drive(extra: Optional[dict[str, bytes]] = None) -> Files:
    """Two identical files, one of the same size with other bytes, one with the same ends, and a lone size."""
    d = Files()
    d.put("Media/one/clip.mov", A)
    d.put("Media/two/clip copy.mov", A)
    d.put("Media/other/same-size.mov", B)
    d.put("Media/ends/same-ends.mov", A_MIDDLE)
    d.put("Media/lone/only-of-its-size.mov", b"D" * (4 * MB))
    for path, content in (extra or {}).items():
        d.put(path, content)
    return d
