"""The only reader of a file's bytes for Duplicates: open one file, name which file it is, and hash it.

A test holds that no other module of the package opens a file. Callers pass the
path through ``check.listed`` first, so a cloud-only file is refused before this
is reached; the open also asks Windows not to recall data
(``FILE_FLAG_OPEN_NO_RECALL``), so a placeholder the listing missed fails
instead of downloading. The bytes go into a SHA-256 and nowhere else.

``keep=True`` holds the file so that nothing can delete, rename or write it
until the block ends: how the copy that is kept stays there while the others
move.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
from contextlib import contextmanager
from typing import BinaryIO, Callable, Iterator

from src.files import winfs
from src.reclaim import verify

logger = logging.getLogger(__name__)

# What the first step compares: this much of each end of the file.
PARTIAL_BYTES = 1024 * 1024
# One read of a full hash: large enough that a big file is not thousands of calls.
_CHUNK = 4 * 1024 * 1024

IN_USE = "another program has it open"
UNREADABLE = "Windows could not read it"
CHANGED = "it changed while it was read"
NO_IDENTITY = "Windows does not say which file it is, so two names for it could not be told apart"

_SHARING_VIOLATION = 32


class OpenFile:
    """One open file: which file it is, how many names it has, and its hashes."""

    def __init__(self, handle: BinaryIO) -> None:
        info = os.fstat(handle.fileno())
        if not info.st_ino:
            raise verify.Refused(NO_IDENTITY)
        self._handle = handle
        # The volume and the file on it: the same for every path that reaches this one file.
        self.identity = "%x:%x" % (info.st_dev, info.st_ino)
        self.links = int(info.st_nlink)
        self.size = int(info.st_size)

    def _read(self, digest: "hashlib._Hash", offset: int, length: int, on_bytes: Callable[[int], None]) -> None:
        try:
            self._handle.seek(offset)
            while length:
                chunk = self._handle.read(min(_CHUNK, length))
                if not chunk:
                    raise verify.Refused(CHANGED)
                digest.update(chunk)
                length -= len(chunk)
                on_bytes(len(chunk))
        except OSError as exc:
            logger.info("ℹ️ duplicates: a file could not be read: %s", type(exc).__name__)
            raise verify.Refused(UNREADABLE) from exc

    def partial(self) -> str:
        """The hash of the first and last :data:`PARTIAL_BYTES`; of the whole file when that is all of it."""
        digest = hashlib.sha256()
        if self.size <= 2 * PARTIAL_BYTES:
            self._read(digest, 0, self.size, lambda _n: None)
        else:
            self._read(digest, 0, PARTIAL_BYTES, lambda _n: None)
            self._read(digest, self.size - PARTIAL_BYTES, PARTIAL_BYTES, lambda _n: None)
        return digest.hexdigest()

    def full(self, on_bytes: Callable[[int], None] = lambda _n: None) -> str:
        """The hash of every byte; ``on_bytes`` hears each chunk's length as it is read."""
        digest = hashlib.sha256()
        self._read(digest, 0, self.size, on_bytes)
        return digest.hexdigest()


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    _GENERIC_READ = 0x80000000
    _SHARE_READ = 0x1
    _SHARE_ALL = 0x7
    _OPEN_EXISTING = 3
    _FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FLAG_OPEN_NO_RECALL = 0x00100000
    _FLAG_SEQUENTIAL_SCAN = 0x08000000
    _INVALID_HANDLE = ctypes.c_void_p(-1).value

    def _handle(path: str, keep: bool) -> BinaryIO:
        flags = _FLAG_OPEN_REPARSE_POINT | _FLAG_OPEN_NO_RECALL | _FLAG_SEQUENTIAL_SCAN
        # Sharing reads only is what refuses a delete, a rename or a write while the file is held.
        share = _SHARE_READ if keep else _SHARE_ALL
        handle = _k32.CreateFileW(winfs.extended_path(path), _GENERIC_READ, share, None, _OPEN_EXISTING, flags, None)
        if handle is None or handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            _k32.CloseHandle(handle)
            raise
        return os.fdopen(fd, "rb")

else:

    def _handle(path: str, keep: bool) -> BinaryIO:
        """Off Windows there is no share mode and no placeholder: a plain read that refuses a symlink."""
        return os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb")


@contextmanager
def opened(path: str, keep: bool = False) -> Iterator[OpenFile]:
    """The file at ``path``, open for the block; raises :class:`verify.Refused` when it cannot be."""
    try:
        handle = _handle(path, keep)
    except FileNotFoundError as exc:
        raise verify.Refused(verify.GONE) from exc
    except OSError as exc:
        busy = getattr(exc, "winerror", None) == _SHARING_VIOLATION
        raise verify.Refused(IN_USE if busy else UNREADABLE) from exc
    with handle:
        try:
            found = OpenFile(handle)
        except OSError as exc:
            raise verify.Refused(UNREADABLE) from exc
        yield found
