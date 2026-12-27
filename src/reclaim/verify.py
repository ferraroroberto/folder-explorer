"""The last check before a move, on a fresh listing: the scan may be old, so every condition is asked again.

Directory listings only (``src.files.winfs``): from the drive down to the item, then
everything below it. Anything that cannot be listed is a refusal, never a pass.
"""

from __future__ import annotations

import os
from typing import Callable, Iterator, Optional

from src.files import winfs
from src.reclaim import rules
from src.scan.scanner import extension

Lister = Callable[[str], Iterator[winfs.Entry]]

GONE = "it is no longer there"
UNCHECKED = "it could not be listed again, so it is not confirmed safe to move"
EXCLUDED = "it is on the never-offered list now (a code folder, a .venv, a git worktree, a lock file or app data)"
LINKED = "it is reached through a junction or link, which a move never follows"
NO_LONGER = "it no longer matches the rule: scan again"

# A cloud-files reparse tag is 0x9000001A with a nibble for the provider's own type.
_CLOUD_TAG, _CLOUD_MASK = 0x9000001A, 0xFFFF0FFF


class Refused(Exception):
    """Why the item is not moved; the message is shown as it is."""


def cloud_reason(entry: winfs.Entry) -> Optional[str]:
    if winfs.is_online_only(entry.attrs):
        return rules.ONLINE_ONLY
    if entry.attrs & rules.CLOUD_ATTRS or (entry.reparse_tag & _CLOUD_MASK) == _CLOUD_TAG:
        return rules.IN_ONEDRIVE
    return None


def _refuse_cloud(entry: winfs.Entry, onedrive_ok: bool) -> None:
    """Refuse a cloud file; ``onedrive_ok`` lets one that is on this PC through, never an online-only one."""
    reason = cloud_reason(entry)
    if reason and not (onedrive_ok and reason == rules.IN_ONEDRIVE):
        raise Refused(reason)


def join(parts: list[str]) -> str:
    return parts[0] + os.sep + os.sep.join(parts[1:])


def _list(lister: Lister, path: str) -> list[winfs.Entry]:
    try:
        return list(lister(path))
    except FileNotFoundError as exc:
        raise Refused(GONE) from exc
    except OSError as exc:
        raise Refused(UNCHECKED) from exc


class Listings:
    """The folders *above* items, listed once per move request: a temp folder can hold very many of them.

    What is below an item is never kept here: it is listed afresh for each item.
    """

    def __init__(self, lister: Lister = winfs.list_dir) -> None:
        self.lister = lister
        self._above: dict[str, tuple[dict[str, winfs.Entry], bool]] = {}

    def above(self, path: str) -> tuple[dict[str, winfs.Entry], bool]:
        """``(entries by case-folded name, holds a .git file)`` of the folder at ``path``."""
        key = path.casefold()
        if key not in self._above:
            entries = {e.name.casefold(): e for e in _list(self.lister, path)}
            mark = any(not e.is_dir and rules.is_worktree_mark(e.name) for e in entries.values())
            self._above[key] = (entries, mark)
        return self._above[key]


def _walk_down(parts: list[str], listings: Listings, onedrive_ok: bool) -> tuple[winfs.Entry, dict[str, winfs.Entry]]:
    """The item's own record and its folder's listing, every folder above it checked on the way."""
    entry: Optional[winfs.Entry] = None
    siblings: dict[str, winfs.Entry] = {}
    for depth in range(1, len(parts)):
        siblings, marked = listings.above(join(parts[:depth]))
        if marked:
            raise Refused(EXCLUDED)
        entry = siblings.get(parts[depth].casefold())
        if entry is None:
            raise Refused(GONE)
        if winfs.is_link(entry):
            raise Refused(LINKED)
        _refuse_cloud(entry, onedrive_ok)
    if entry is None:  # a drive itself is never an item
        raise Refused(EXCLUDED)
    return entry, siblings


def _check_below(path: str, lister: Lister, onedrive_ok: bool) -> tuple[int, int]:
    """``(newest modified time, files)`` below the folder; raises for a lock, a worktree, a ``.venv`` or a cloud file."""
    newest = files = 0
    pending = [path]
    while pending:
        folder = pending.pop()
        for entry in _list(lister, folder):
            if winfs.is_link(entry):
                continue
            _refuse_cloud(entry, onedrive_ok)
            if entry.is_dir:
                if entry.name.casefold() in rules.FORBIDDEN_FOLDERS:
                    raise Refused(EXCLUDED)
                pending.append(os.path.join(folder, entry.name))
            else:
                if rules.is_lock_file(entry.name) or rules.is_worktree_mark(entry.name):
                    raise Refused(EXCLUDED)
                newest, files = max(newest, entry.mtime), files + 1
    return newest, files


def _still_matches(rule: str, parts: list[str], is_dir: bool, newest: int, siblings: dict[str, winfs.Entry], now: float) -> bool:
    name, above = parts[-1], parts[:-1]
    if rule in (rules.PYTHON_CACHES, rules.PACKAGE_CACHES, rules.NODE_MODULES, rules.BUILD_OUTPUT):
        needed = rules.BESIDE.get(rule)
        beside = needed is None or any(name in siblings and not siblings[name].is_dir for name in needed)
        return is_dir and beside and rules.folder_rule(parts) == rule
    if rule == rules.TEMP_AND_DUMPS:
        if not is_dir and extension(name) == rules.DUMP_EXT:
            return not rules.never_within(parts)
        return rules.is_temp_folder(above) and rules.older_than(newest, rules.TEMP_AGE_DAYS, now)
    if rule == rules.OLD_DOWNLOADS:
        return (not is_dir and rules.is_downloads_folder(above) and extension(name) in rules.DOWNLOAD_EXTS
                and rules.older_than(newest, rules.DOWNLOAD_AGE_DAYS, now))
    if rule == rules.OLD_PLAYWRIGHT:
        return (is_dir and bool(above) and above[-1].casefold() == "ms-playwright"
                and rules.superseded(name, [e.name for e in siblings.values() if e.is_dir]))
    return False  # a report-only rule moves nothing


def check(rule: str, path: str, kind: str, now: float, onedrive: list[str], protected: Optional[list[list[str]]] = None,
          listings: Optional[Listings] = None, onedrive_ok: bool = False) -> None:
    """Raise :class:`Refused` unless the item at ``path`` may be moved under ``rule`` right now.

    ``onedrive_ok`` is the user's confirmed override for this one item: it lifts the OneDrive refusal and nothing else.
    """
    parts = rules.split(path)
    protected = rules.protected_folders() if protected is None else protected
    if len(parts) < 2 or rules.never_offered(parts, protected) or rules.never_within(parts):
        raise Refused(EXCLUDED)
    if not onedrive_ok and rules.in_onedrive(parts, onedrive):
        raise Refused(rules.IN_ONEDRIVE)
    listings = Listings() if listings is None else listings
    entry, siblings = _walk_down(parts, listings, onedrive_ok)
    if entry.is_dir != (kind == "folder"):
        raise Refused(NO_LONGER)
    if entry.is_dir:
        newest, files = _check_below(path, listings.lister, onedrive_ok)
        if not files and rule == rules.TEMP_AND_DUMPS:
            raise Refused(NO_LONGER)
    else:
        if rules.is_lock_file(entry.name) or rules.is_worktree_mark(entry.name):
            raise Refused(EXCLUDED)
        newest = entry.mtime
    if not _still_matches(rule, parts, entry.is_dir, newest, siblings, now):
        raise Refused(NO_LONGER)
