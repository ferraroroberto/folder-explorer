"""Metadata-only directory listing: one directory handle per folder, never a file open.

On Windows each folder is opened once with ``FILE_LIST_DIRECTORY`` and paged
with ``GetFileInformationByHandleEx(FileIdBothDirectoryInfo)``. Every record
carries the name, ``EndOfFile`` (the logical size, what the cloud stores),
``AllocationSize`` (the bytes on this disk), the attributes, the last write
time and the file ID, so a scan reads them all without opening a single file. That
is what keeps an online-only OneDrive placeholder online-only: nothing here
reads data, so the sync client has nothing to download.

A junction or symlink is listed as the link it is, never its target, except
one the user named as a root (:func:`name_root`).

Elsewhere (CI, a developer laptop) ``os.scandir`` + ``lstat`` gives the same
record shape, with ``st_blocks`` standing in for the allocation.
"""

from __future__ import annotations

import logging
import os
import stat
import struct
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_PINNED = 0x80000
FILE_ATTRIBUTE_UNPINNED = 0x100000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000

# A reparse tag with this bit is a name surrogate: a junction, a symlink, a
# mount point. Following one would count another folder's bytes twice, or loop.
REPARSE_TAG_NAME_SURROGATE = 0x20000000

# Any of these means the file's data is not on this disk: reading it would
# make the sync client download it.
ONLINE_ONLY_ATTRS = FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_OFFLINE

# File Explorer leaves out an item with either attribute by default: hidden
# until "Hidden items" is on, system until protected files are shown too.
HIDDEN_ATTRS = FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM

# FILETIME counts 100 ns ticks from 1601-01-01; Unix time starts 1970-01-01.
_FILETIME_UNIX_EPOCH = 116_444_736_000_000_000
_FILETIME_TICKS_PER_SECOND = 10_000_000

# FILE_FULL_DIR_INFO up to FileName: NextEntryOffset, FileIndex, four
# LARGE_INTEGER times, EndOfFile, AllocationSize, FileAttributes,
# FileNameLength, EaSize (which holds the reparse tag on a reparse point).
_RECORD = struct.Struct("<IIqqqqqqIII")
_NAME_OFFSET = _RECORD.size
# FILE_ID_BOTH_DIR_INFO is the same up to there, then the short name (its
# length, a pad byte, 12 characters), two pad bytes, FileId and FileName.
_ID_OFFSET = 96
_ID_NAME_OFFSET = 104
_FILE_ID = struct.Struct("<q")

# One 64 KiB page holds several hundred records; bigger pages measured no faster.
_PAGE_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class Entry:
    """One directory record, as the listing reports it."""

    name: str
    is_dir: bool
    size: int
    alloc: int
    attrs: int
    mtime: int
    reparse_tag: int
    # The volume's own number for this item, which a rename or a move on the volume keeps; 0 when not known.
    file_id: int = 0


def is_link(entry: Entry) -> bool:
    """True for a junction, symlink or mount point, which the walk never follows."""
    return bool(entry.attrs & FILE_ATTRIBUTE_REPARSE_POINT) and bool(entry.reparse_tag & REPARSE_TAG_NAME_SURROGATE)


def is_online_only(attrs: int) -> bool:
    """True when the file's data lives only in the cloud."""
    return bool(attrs & ONLINE_ONLY_ATTRS)


def is_hidden(attrs: int) -> bool:
    """True for a hidden or system item, the kind File Explorer leaves out by default."""
    return bool(attrs & HIDDEN_ATTRS)


def cloud_state(attrs: int) -> str:
    """``online`` (in the cloud only), ``pinned`` (always kept here) or ``local``."""
    if is_online_only(attrs):
        return "online"
    if attrs & FILE_ATTRIBUTE_PINNED:
        return "pinned"
    return "local"


def extended_path(path: str) -> str:
    r"""``\\?\`` form of an absolute Windows path, so deep trees pass MAX_PATH."""
    if path.startswith("\\\\?\\"):
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


# The configured roots that are themselves links, as ``_spelled`` writes them.
_linked_roots: set[str] = set()


def _spelled(path: str) -> str:
    return os.path.normcase(os.path.abspath(path)).rstrip("\\/")


def _is_link_folder(path: str) -> bool:
    try:
        st = os.lstat(os.path.abspath(path))
    except OSError:
        return False
    return bool(getattr(st, "st_reparse_tag", 0) & REPARSE_TAG_NAME_SURROGATE)


def name_root(path: str) -> None:
    """Record that the user named ``path`` as a root.

    A root that is itself a junction or symlink is then listed at its target,
    or it would list as empty. Every other link stays listed as itself.
    """
    key = _spelled(path)
    if not _is_link_folder(path):
        _linked_roots.discard(key)
    elif key not in _linked_roots:
        _linked_roots.add(key)
        logger.info("ℹ️ a configured root is itself a link; it is listed at its target")


def _folder_to_open(path: str) -> str:
    """``path``, or the target of the linked root it names; ``OSError`` when that link resolves to no folder."""
    if not _linked_roots or _spelled(path) not in _linked_roots:
        return path
    target = os.path.realpath(path)
    if _is_link_folder(target):
        raise OSError("the link does not lead to a folder")
    return target


def folder_id(path: str) -> Optional[tuple[str, int]]:
    """``(volume, file ID)`` of the folder now at ``path``, a link followed; ``None`` when no folder is there.

    Reads the folder's own metadata, never what it holds. Any other ``OSError`` (access denied, a drive that
    does not answer) is raised: it does not say the folder is gone.
    """
    try:
        st = os.stat(extended_path(path) if sys.platform == "win32" else path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    low = st.st_ino & 0xFFFF_FFFF_FFFF_FFFF
    # Signed, as the listing and SQLite hold it.
    return str(st.st_dev), low - (1 << 64) if low >> 63 else low


def _filetime_to_unix(ticks: int) -> int:
    if ticks <= _FILETIME_UNIX_EPOCH:
        return 0
    return (ticks - _FILETIME_UNIX_EPOCH) // _FILETIME_TICKS_PER_SECOND


def parse_records(page: bytes | bytearray | memoryview, with_ids: bool = False) -> Iterator[Entry]:
    """Decode one page of FILE_FULL_DIR_INFO records (FILE_ID_BOTH_DIR_INFO ``with_ids``), skipping ``.`` and ``..``."""
    offset = 0
    name_offset = _ID_NAME_OFFSET if with_ids else _NAME_OFFSET
    while True:
        nxt, _index, _created, _accessed, written, _changed, eof, alloc, attrs, name_len, ea = _RECORD.unpack_from(page, offset)
        start = offset + name_offset
        name = bytes(page[start:start + name_len]).decode("utf-16-le")
        if name not in (".", ".."):
            tag = ea if attrs & FILE_ATTRIBUTE_REPARSE_POINT else 0
            file_id = _FILE_ID.unpack_from(page, offset + _ID_OFFSET)[0] if with_ids else 0
            yield Entry(name, bool(attrs & FILE_ATTRIBUTE_DIRECTORY), eof, alloc, attrs, _filetime_to_unix(written), tag, file_id)
        if not nxt:
            return
        offset += nxt


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.GetFileInformationByHandleEx.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    _FILE_LIST_DIRECTORY = 0x1
    _FILE_SHARE_ALL = 0x7
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _k32.GetVolumePathNameW.restype = wintypes.BOOL
    _k32.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]
    _k32.GetVolumeInformationW.restype = wintypes.BOOL

    # (next page, first page) of each information class.
    _FILE_ID_BOTH_DIRECTORY_INFO = (10, 11)
    _FILE_FULL_DIRECTORY_INFO = (14, 15)
    _ERROR_NO_MORE_FILES = 18
    # How a file system that has no file IDs to list refuses the class: not supported, invalid parameter, invalid level.
    _NO_ID_CLASS = (50, 87, 124)

    def lasting_folder_id(path: str) -> Optional[tuple[str, int]]:
        """:func:`folder_id` on a volume whose file IDs outlive a rename and are never handed on; else ``None``.

        Only NTFS says so: FAT and exFAT number an item by its place on the disk, and ReFS needs 128 bits.
        """
        target = os.path.realpath(path)
        volume = ctypes.create_unicode_buffer(32_768)
        file_system = ctypes.create_unicode_buffer(64)
        if not _k32.GetVolumePathNameW(target, volume, len(volume)):
            return None
        if not _k32.GetVolumeInformationW(volume.value, None, 0, None, None, None, file_system, len(file_system)):
            return None
        if file_system.value != "NTFS":
            return None
        try:
            return folder_id(target)
        except OSError:
            return None

    def list_dir(path: str) -> Iterator[Entry]:
        """Every record in ``path``, read through one directory handle.

        The handle asks for ``FILE_LIST_DIRECTORY`` only and opens the reparse
        point itself (a linked root's target aside), so neither the folder nor
        any file in it is read.
        """
        handle = _k32.CreateFileW(
            extended_path(_folder_to_open(path)), _FILE_LIST_DIRECTORY, _FILE_SHARE_ALL, None, _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        if handle is None or handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        page = ctypes.create_string_buffer(_PAGE_BYTES)
        classes, first = _FILE_ID_BOTH_DIRECTORY_INFO, True
        try:
            while True:
                if not _k32.GetFileInformationByHandleEx(handle, classes[first], page, _PAGE_BYTES):
                    err = ctypes.get_last_error()
                    if err == _ERROR_NO_MORE_FILES:
                        return
                    if first and err in _NO_ID_CLASS and classes is _FILE_ID_BOTH_DIRECTORY_INFO:
                        classes = _FILE_FULL_DIRECTORY_INFO
                        continue
                    raise ctypes.WinError(err)
                first = False
                yield from parse_records(memoryview(page).cast("B"), classes is _FILE_ID_BOTH_DIRECTORY_INFO)
        finally:
            _k32.CloseHandle(handle)

else:

    def lasting_folder_id(path: str) -> Optional[tuple[str, int]]:
        """Always ``None``: an inode number is handed on once its folder is deleted, so it names nothing across scans."""
        return None

    def list_dir(path: str) -> Iterator[Entry]:
        """Every record in ``path`` from ``os.scandir`` + ``lstat``; symlinks reported as links."""
        with os.scandir(path) as it:
            for item in it:
                st = item.stat(follow_symlinks=False)
                link = stat.S_ISLNK(st.st_mode)
                is_dir = stat.S_ISDIR(st.st_mode) or (link and item.is_dir())
                alloc = st.st_blocks * 512  # every POSIX stat has it; a missing one raises rather than passing length off as allocation
                attrs = (FILE_ATTRIBUTE_DIRECTORY if is_dir else 0) | (FILE_ATTRIBUTE_REPARSE_POINT if link else 0)
                yield Entry(item.name, is_dir, 0 if is_dir else st.st_size, 0 if is_dir else alloc,
                            attrs, int(st.st_mtime), REPARSE_TAG_NAME_SURROGATE if link else 0)
