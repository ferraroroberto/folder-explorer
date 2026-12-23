"""One Outlook mail's text and attachments, read off the COM item without changing it.

``email batch inbox-read`` is the only caller. Reading the body or saving an
attachment to a scratch file does not mark the mail read or move it, and
nothing here logs a subject, a name or any of the text.
"""

from __future__ import annotations

import mimetypes
import os
from typing import Any

from src.email.archiver.archive import _is_inline
from src.outlook.mapi import safe_com

# MAPI PR_ATTACH_MIME_TAG: the attachment's declared content type, absent on many.
_MIME_TAG = "http://schemas.microsoft.com/mapi/proptag/0x370E001E"
FALLBACK_TYPE = "application/octet-stream"


def body_text(item: Any, cap: int) -> tuple[str, bool]:
    """The mail's plain-text body with Unix line ends, cut to ``cap`` characters, and whether it was cut."""
    text = str(safe_com(lambda: item.Body, "") or "").replace("\r\n", "\n").replace("\r", "\n")
    return text[:cap], len(text) > cap


def _attachment(item: Any, n: int) -> Any:
    return item.Attachments.Item(n)


def _describe(attachment: Any, n: int) -> dict[str, Any]:
    name = str(safe_com(lambda: attachment.FileName, "") or "")
    declared = safe_com(lambda: attachment.PropertyAccessor.GetProperty(_MIME_TAG), None)
    content_type = str(declared or "") or mimetypes.guess_type(name)[0] or FALLBACK_TYPE
    return {"n": n, "name": name, "type": content_type, "size": safe_com(lambda: int(attachment.Size), None),
            "inline": _is_inline(attachment)}


def list_attachments(item: Any) -> list[dict[str, Any]]:
    """Each attachment as ``{n, name, type, size, inline}``, ``n`` counting from 1 as Outlook does."""
    count = safe_com(lambda: int(item.Attachments.Count), 0)
    return [_describe(_attachment(item, n), n) for n in range(1, count + 1)]


def save_attachment(item: Any, n: int, path: str, max_bytes: int) -> tuple[dict[str, Any], str]:
    """Save attachment ``n`` to ``path`` unless it is missing or larger than ``max_bytes``.

    Returns its description and ``saved``, ``no_such_attachment`` or ``too_large``. The size is read before
    the save when Outlook reports one; a size it does not report is checked on the written file, which is then
    removed.
    """
    count = safe_com(lambda: int(item.Attachments.Count), 0)
    if not 1 <= n <= count:
        return {"n": n, "name": "", "type": FALLBACK_TYPE, "size": None, "inline": False}, "no_such_attachment"
    attachment = _attachment(item, n)
    described = _describe(attachment, n)
    if described["size"] is not None and described["size"] > max_bytes:
        return described, "too_large"
    attachment.SaveAsFile(path)
    if described["size"] is None and os.path.getsize(path) > max_bytes:
        os.remove(path)
        return described, "too_large"
    return described, "saved"
