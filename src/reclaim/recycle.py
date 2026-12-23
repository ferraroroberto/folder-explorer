"""Move one folder or file to the Recycle Bin, or refuse: the only module that does (a test holds it).

Nothing may ever be deleted for good, and the shell alone does not promise
that, so each item passes two guards:

- before the call, the volume's bin settings are read: a drive with no bin,
  "don't move files to the Recycle Bin" (setting or policy), and an item that
  would not fit beside what the bin already holds are refused. Such a *file*
  reaches the sink below still marked for recycling and is then destroyed, and
  a full bin drops its older items for good, so this check cannot be left to it.
- the progress sink of ``IFileOperation`` stops an item the shell means to
  delete instead of recycle. It stops it by **raising**: a returned failure
  code is ignored and the delete goes ahead.

An item counts as moved only when the shell names what it created in the bin;
should one ever vanish without that, nothing after it is touched.

The call runs in a windowless child (``python -m src.reclaim.recycle``), one
JSON request on stdin and one JSON line per item on stdout, so a shell that
hangs costs the child and not the server. It refuses while
``FOLDER_EXPLORER_DESKTOP=off``, the switch the test instances set.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from typing import Any, Optional

from src.files import winfs
from src.reclaim import verify
from src.windows import desktop
from src.windows.child import run_child
from src.windows.com_apartment import ComUnavailableError, com_apartment

logger = logging.getLogger(__name__)

MOVED = "moved"
REFUSED = "refused"
FAILED = "failed"
# The child ended without a word about an item, or the item went without reaching the bin.
UNCONFIRMED = "not_confirmed"

NO_BIN = "its drive has no Recycle Bin, so moving it would delete it for good"
BIN_OFF = "the Recycle Bin is switched off for its drive, so moving it would delete it for good"
BIN_UNKNOWN = "the Recycle Bin's size limit for its drive could not be read, so it is not confirmed it would be kept"
TOO_BIG = "it does not fit in the Recycle Bin beside what is already there: empty the bin first, or delete it yourself"
UNMEASURED = "part of it could not be listed, so its size is not confirmed"
NOT_RECYCLABLE = "Windows would delete it for good instead of keeping it in the Recycle Bin"
GONE_UNBINNED = "it is gone, but Windows did not name it in the Recycle Bin: check the bin"
SKIPPED = "not attempted: an earlier item did not reach the Recycle Bin"

# A large node_modules takes the shell a while; one request never waits longer than this.
TIMEOUT_S = 600.0

_DRIVE_FIXED = 3
_BIN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
# What the sink raises to stop a delete: COPYENGINE_E_USER_CANCELLED.
_CANCELLED = -2144927744


def move(paths: list[str]) -> list[dict[str, str]]:
    """Each path's outcome ``{status, reason}``, in order, from a child that moves them one at a time."""
    if not paths:
        return []
    if desktop.desktop_off():
        return [{"status": REFUSED, "reason": "moving is off for this instance"} for _ in paths]
    if sys.platform != "win32":
        return [{"status": REFUSED, "reason": "the Recycle Bin is only on Windows"} for _ in paths]
    cmd = [sys.executable, "-m", "src.reclaim.recycle"]
    try:
        done = run_child(cmd, TIMEOUT_S, stdin_text=json.dumps({"paths": paths}))
        out: Any = done.stdout
        tail = (done.stderr or "")[-500:]
    except subprocess.TimeoutExpired as exc:
        out, tail = exc.stdout or "", "no answer within %.0f s" % TIMEOUT_S
    except OSError as exc:
        logger.warning("⚠️ reclaim: the move could not start: %s", exc)
        return [{"status": FAILED, "reason": "the move could not start"} for _ in paths]
    results = _answers(out, len(paths))
    if any(r["status"] == UNCONFIRMED for r in results):
        logger.warning("⚠️ reclaim: a move is not confirmed: %s", tail)
    return results


def _answers(out: Any, count: int) -> list[dict[str, str]]:
    """The child's lines by item number; an item it never answered for is not confirmed."""
    text = out.decode("utf-8", "replace") if isinstance(out, bytes) else out
    seen: dict[int, dict[str, str]] = {}
    for line in text.splitlines():
        try:
            row = json.loads(line)
            seen[int(row["i"])] = {"status": str(row["status"]), "reason": str(row["reason"])}
        except (ValueError, KeyError, TypeError):
            continue
    lost = {"status": UNCONFIRMED, "reason": "no answer from Windows: check the folder and the Recycle Bin"}
    return [seen.get(i, dict(lost)) for i in range(count)]


def bin_used(path: str) -> Optional[int]:
    """The bytes the Recycle Bin of ``path``'s drive holds; None when it is not a local fixed drive with a bin."""
    import ctypes
    from ctypes import wintypes

    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if len(drive) != 2:  # a share, or no drive letter
        return None
    root = drive + os.sep
    if ctypes.WinDLL("kernel32").GetDriveTypeW(ctypes.c_wchar_p(root)) != _DRIVE_FIXED:
        return None

    class _Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]

    info = _Info(cbSize=ctypes.sizeof(_Info))
    if ctypes.WinDLL("shell32").SHQueryRecycleBinW(ctypes.c_wchar_p(root), ctypes.byref(info)) != 0:
        return None
    return int(info.i64Size)


def _registry(hive: Any, key: str, name: str) -> Optional[int]:
    """One registry number, read only; None when it is not set."""
    import winreg

    try:
        with winreg.OpenKey(hive, key) as handle:
            return int(winreg.QueryValueEx(handle, name)[0])
    except (OSError, ValueError, TypeError):
        return None


def bin_settings(path: str) -> tuple[Optional[bool], Optional[int]]:
    """``(deletes for good, size limit in bytes)`` of the bin on ``path``'s drive, as Windows has them set; None is unknown."""
    import ctypes
    import winreg

    if any(_registry(hive, _POLICY_KEY, "NoRecycleFiles") for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)):
        return True, None
    name = ctypes.create_unicode_buffer(64)
    root = os.path.splitdrive(os.path.abspath(path))[0] + os.sep
    if not ctypes.WinDLL("kernel32").GetVolumeNameForVolumeMountPointW(ctypes.c_wchar_p(root), name, 64):
        return None, None
    guid = name.value[name.value.index("{"):name.value.index("}") + 1]
    key = _BIN_KEY + "\\" + guid
    nuke = _registry(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete")
    megabytes = _registry(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
    return (None if nuke is None else bool(nuke)), (None if megabytes is None else megabytes * 1024 * 1024)


def measure(path: str, listings: verify.Listings) -> Optional[int]:
    """The logical size of the file or folder at ``path`` from directory listings alone, links not followed; None if unsure."""
    parent, name = os.path.split(os.path.abspath(path))
    try:
        entry = listings.above(parent)[0].get(name.casefold())
        if entry is None or winfs.is_link(entry):
            return None
        if not entry.is_dir:
            return entry.size
        total, pending = 0, [os.path.join(parent, entry.name)]
        while pending:
            folder = pending.pop()
            for child in listings.lister(folder):
                if winfs.is_link(child):
                    continue
                if child.is_dir:
                    pending.append(os.path.join(folder, child.name))
                else:
                    total += child.size
        return total
    except (OSError, verify.Refused):
        return None


def blocked(path: str, listings: verify.Listings) -> Optional[str]:
    """Why ``path`` must not be handed to the shell, or None: every fact that cannot be read is a refusal."""
    used = bin_used(path)
    if used is None:
        return NO_BIN
    off, limit = bin_settings(path)
    if off:
        return BIN_OFF
    if off is None or limit is None:
        return BIN_UNKNOWN
    size = measure(path, listings)
    if size is None:
        return UNMEASURED
    return TOO_BIG if used + size >= limit else None


def _recycle_one(path: str) -> tuple[str, str]:
    """In the child: recycle one path and say what happened. Call only for a path :func:`blocked` passed."""
    import pythoncom
    import pywintypes
    from win32com.server.exception import COMException
    from win32com.server.policy import DesignatedWrapPolicy
    from win32com.shell import shell, shellcon

    class _Sink(DesignatedWrapPolicy):  # type: ignore[misc]  # pywin32 has no types
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = [
            "StartOperations", "FinishOperations", "PreRenameItem", "PostRenameItem", "PreMoveItem", "PostMoveItem",
            "PreCopyItem", "PostCopyItem", "PreDeleteItem", "PostDeleteItem", "PreNewItem", "PostNewItem",
            "UpdateProgress", "ResetTimer", "PauseTimer", "ResumeTimer",
        ]

        def __init__(self) -> None:
            self._wrap_(self)
            self.refused = False
            self.binned = False

        def PreDeleteItem(self, flags: int, item: Any) -> None:  # noqa: N802 -- COM's name
            if flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE:
                return
            self.refused = True
            # Only raising stops it: a returned failure code lets the shell delete the item.
            raise COMException(description="would not be recycled", scode=_CANCELLED)

        def PostDeleteItem(self, flags: int, item: Any, hr: int, newly_created: Any) -> None:  # noqa: N802
            if newly_created is not None:
                self.binned = True

        # The rest of the interface has nothing to say about a delete.
        def _quiet(self, *args: Any) -> None:
            return None

        StartOperations = FinishOperations = PreRenameItem = PostRenameItem = PreMoveItem = PostMoveItem = _quiet
        PreCopyItem = PostCopyItem = PreNewItem = PostNewItem = _quiet
        UpdateProgress = ResetTimer = PauseTimer = ResumeTimer = _quiet

    with com_apartment():
        sink = _Sink()
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation)
        # Silent, with no dialog to answer; FOFX_RECYCLEONDELETE, FOFX_ADDUNDORECORD, FOFX_EARLYFAILURE.
        operation.SetOperationFlags(shellcon.FOF_NOCONFIRMATION | shellcon.FOF_NOERRORUI | shellcon.FOF_SILENT
                                    | 0x00080000 | 0x20000000 | 0x00100000)
        try:
            item = shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem)
            operation.DeleteItem(item, pythoncom.WrapObject(sink, shell.IID_IFileOperationProgressSink))
            operation.PerformOperations()
        except pywintypes.com_error as exc:
            if sink.refused:
                return REFUSED, NOT_RECYCLABLE
            return FAILED, "Windows could not move it (error %s)" % hex(exc.hresult & 0xFFFFFFFF)
        if os.path.lexists(path):
            if sink.refused:
                return REFUSED, NOT_RECYCLABLE
            return FAILED, "it is still there: something inside may be open in another program"
        if not sink.binned or sink.refused:
            return UNCONFIRMED, GONE_UNBINNED
        return MOVED, ""


def main() -> int:
    """The child: read ``{"paths": [...]}`` and print one result line per item as it ends."""
    request = json.loads(sys.stdin.read())
    lost = False
    listings = verify.Listings()
    for i, path in enumerate(request["paths"]):
        try:
            why = SKIPPED if lost else blocked(path, listings)
            status, reason = (REFUSED, why) if why else _recycle_one(path)
        except ComUnavailableError:
            status, reason = FAILED, "Windows' shell could not be reached"
        except Exception as exc:  # noqa: BLE001 -- one item's trouble must not silence the rest
            status, reason = FAILED, "the move failed: " + type(exc).__name__
        lost = lost or reason == GONE_UNBINNED
        sys.stdout.write(json.dumps({"i": i, "status": status, "reason": reason}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
