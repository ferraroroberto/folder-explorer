"""The fresh listing a file passes before its bytes are read, and again before it is moved.

Directory listings only (``src.files.winfs``), from the drive down to the file. The
scan may be old, so every exclusion is asked again of what is there now; a
folder that cannot be listed is a refusal, never a pass.
"""

from __future__ import annotations

from typing import Optional

from src.duplicates.candidates import excluded_by_name
from src.files import winfs
from src.reclaim import rules, verify

HIDDEN = "it is hidden or a system item, or inside one"
NOT_PLAIN = "it is not a plain file on this disk"


def listed(path: str, listings: verify.Listings, onedrive: list[str], *, may_be_synced: bool,
           protected: Optional[list[list[str]]] = None) -> winfs.Entry:
    """The file's record now, or raise :class:`verify.Refused` with why it is left alone.

    ``may_be_synced`` lets a OneDrive file that is on this PC through, to be read and kept; one whose
    data is only in the cloud never passes, so nothing here can make the sync client download it.
    """
    parts = rules.split(path)
    protected = rules.protected_folders() if protected is None else protected
    if len(parts) < 2 or excluded_by_name(parts, protected):
        raise verify.Refused(verify.EXCLUDED)
    if not may_be_synced and rules.in_onedrive(parts, onedrive):
        raise verify.Refused(rules.IN_ONEDRIVE)
    entry: Optional[winfs.Entry] = None
    siblings: dict[str, winfs.Entry] = {}
    for depth in range(1, len(parts)):
        siblings, in_worktree = listings.above(verify.join(parts[:depth]))
        if in_worktree:
            raise verify.Refused(verify.EXCLUDED)
        entry = siblings.get(parts[depth].casefold())
        if entry is None:
            raise verify.Refused(verify.GONE)
        if winfs.is_link(entry):
            raise verify.Refused(verify.LINKED)
        if winfs.is_hidden(entry.attrs):
            raise verify.Refused(HIDDEN)
        if not may_be_synced and verify.cloud_reason(entry):
            raise verify.Refused(str(verify.cloud_reason(entry)))
    if entry is None or entry.is_dir:
        raise verify.Refused(verify.NO_LONGER)
    if winfs.is_online_only(entry.attrs):
        raise verify.Refused(rules.ONLINE_ONLY)
    # A reparse point other than a cloud file's keeps its data elsewhere, so reading it here would compare the wrong bytes.
    if entry.attrs & winfs.FILE_ATTRIBUTE_REPARSE_POINT and verify.cloud_reason(entry) is None:
        raise verify.Refused(NOT_PLAIN)
    if any(not e.is_dir and rules.is_lock_file(e.name) for e in siblings.values()):
        raise verify.Refused(verify.EXCLUDED)
    return entry
