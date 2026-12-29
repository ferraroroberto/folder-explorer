"""The live Inbox and Sent Items for the live mail index: which mails are there now, and one mail's facts.

The listing is one MAPI table per folder (id, class, last change), so knowing what
arrived, changed or left opens no mail. Addresses come from the SMTP properties Outlook
already stores, never from ``GetExchangeUser``, which can raise the address-book security
prompt in front of nobody. Read-only: nothing is moved, saved, flagged or marked read.
"""
from __future__ import annotations

import calendar
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from src.email.archiver.naming import clean_subject, normalize_message_id
from src.email.content.preview import clean_preview
from src.email.index.bodies import BODY_CHARS
from src.email.index.mailboxes import Mailbox
from src.outlook.client import sent_datetime
from src.outlook.mapi import (
    DASL_FLAG_STATUS,
    DASL_INTERNET_MESSAGE_ID,
    OL_FOLDER_INBOX,
    OL_FOLDER_SENT_MAIL,
    safe_com,
)
from src.outlook.stores import resolve_store

logger = logging.getLogger(__name__)

INBOX, SENT = "inbox", "sent"
FOLDERS = {INBOX: OL_FOLDER_INBOX, SENT: OL_FOLDER_SENT_MAIL}

_PROPTAG = "http://schemas.microsoft.com/mapi/proptag/"
# By property tag a table gives UTC; by name it gives local time, which would shift every stamp at a clock change.
_MODIFIED_UTC = _PROPTAG + "0x30080040"
_RECEIVED_UTC = _PROPTAG + "0x0E060040"
_SENDER_SMTP = _PROPTAG + "0x5D01001F"
_RECIPIENT_SMTP = _PROPTAG + "0x39FE001F"

# Rows fetched from Outlook per call.
_ROWS = 500
# Every message class of a mail starts so; meeting requests and delivery reports do not.
_MAIL_CLASS = "ipm.note"
# Recipients resolved one by one; the display line stands in for a longer list, which costs a call per name.
_MAX_RECIPIENTS = 25
_MAX_ATTACHMENTS = 25
_TO, _CC = 1, 2


class ListingIncomplete(RuntimeError):
    """Outlook handed over fewer rows than it counted, so an absent mail proves nothing."""


@dataclass(frozen=True)
class LiveRef:
    """One mail as the listing shows it: its id, when it last changed and when it arrived (seconds, UTC)."""

    entry_id: str
    modified: float
    received: float


def _epoch(value: Any) -> float:
    """A UTC table date as seconds; 0 for a missing one."""
    try:
        return float(calendar.timegm((value.year, value.month, value.day, value.hour, value.minute, value.second)))
    except (AttributeError, TypeError, ValueError):
        return 0.0


def _prop(item: Any, tag: str) -> Any:
    return safe_com(lambda: item.PropertyAccessor.GetProperty(tag), None)


def _named(name: str, address: str) -> str:
    """``Ana Lopez <ana@example.com>``, or whichever half there is."""
    if not address or not name or name.casefold() == address.casefold():
        return address or name
    return "%s <%s>" % (name, address)


def _sender(item: Any) -> str:
    address = _prop(item, _SENDER_SMTP)
    if not address and safe_com(lambda: item.SenderEmailType, "") == "SMTP":
        address = safe_com(lambda: item.SenderEmailAddress, "")
    return _named(str(safe_com(lambda: item.SenderName, "") or ""), str(address or ""))


def _recipients(item: Any) -> tuple[str, str]:
    """The To and Cc lines, with addresses where Outlook stores them."""
    people = safe_com(lambda: item.Recipients, None)
    count = safe_com(lambda: int(people.Count), 0)
    if count > _MAX_RECIPIENTS:
        return str(safe_com(lambda: item.To, "") or ""), str(safe_com(lambda: item.CC, "") or "")
    lines: dict[int, list[str]] = {_TO: [], _CC: []}
    for n in range(1, count + 1):
        person = safe_com(lambda n=n: people.Item(n), None)
        kind = safe_com(lambda p=person: int(p.Type), 0)
        if kind in lines:
            name = str(safe_com(lambda p=person: p.Name, "") or "")
            lines[kind].append(_named(name, str(_prop(person, _RECIPIENT_SMTP) or "")))
    return "; ".join(lines[_TO]), "; ".join(lines[_CC])


def _attachments(item: Any) -> tuple[int, list[str]]:
    count = safe_com(lambda: int(item.Attachments.Count), 0)
    names = [str(safe_com(lambda n=n: item.Attachments.Item(n).FileName, "") or "")
             for n in range(1, min(count, _MAX_ATTACHMENTS) + 1)]
    return count, [n for n in names if n]


class LiveSource:
    """One mailbox's live folders, over an attached MAPI namespace."""

    def __init__(self, namespace: Any, mailbox: Mailbox) -> None:
        self._namespace = namespace
        self._mailbox = mailbox
        self._store: Any = None

    def _resolved(self) -> Any:
        if self._store is None:
            self._store = resolve_store(self._namespace, self._mailbox)
        return self._store

    def listing(self, folder: str) -> list[LiveRef]:
        """Every mail in ``folder`` now; raises ``ListingIncomplete`` when the rows fall short of the count."""
        table = self._resolved().GetDefaultFolder(FOLDERS[folder]).GetTable()
        table.Columns.RemoveAll()
        for column in ("EntryID", "MessageClass", _MODIFIED_UTC, _RECEIVED_UTC):
            table.Columns.Add(column)
        expected = int(table.GetRowCount())
        rows = list(self._rows(table))
        if len(rows) < expected:
            raise ListingIncomplete("%d of %d rows" % (len(rows), expected))
        return [LiveRef(str(entry_id), _epoch(modified), _epoch(received)) for entry_id, kind, modified, received in rows
                if str(kind or "").casefold().startswith(_MAIL_CLASS)]

    @staticmethod
    def _rows(table: Any) -> Iterator[Any]:
        while not table.EndOfTable:
            batch = table.GetArray(_ROWS)
            if not batch:
                return
            yield from batch

    def read(self, entry_id: str, preview_chars: int) -> dict[str, Any]:
        """The fields the index stores for one mail; raises when Outlook will not hand the mail or its text over."""
        item = self._namespace.GetItemFromID(entry_id, self._resolved().StoreID)
        to, cc = _recipients(item)
        count, names = _attachments(item)
        sent = sent_datetime(item)
        flag = _prop(item, DASL_FLAG_STATUS)
        body = clean_preview(str(item.Body or ""))
        return {
            "subject": clean_subject(str(item.Subject or "")), "sender": _sender(item),
            "recipients": to, "to_addrs": to, "cc_addrs": cc,
            "date_sent": sent.astimezone().isoformat(timespec="seconds") if sent else "",
            "body_preview": body[:preview_chars], "body_text": body[:BODY_CHARS],
            "flag_status": int(flag) if isinstance(flag, int) else 0,
            "message_id": normalize_message_id(_prop(item, DASL_INTERNET_MESSAGE_ID)),
            "attachment_names": "\n".join(names), "has_attachments": 1 if count else 0,
            "size": safe_com(lambda: int(item.Size), None),
        }


def attached_sources(namespace: Any) -> Callable[[Mailbox], LiveSource]:
    """What opens each mailbox's live folders over one attached Outlook."""
    return lambda mailbox: LiveSource(namespace, mailbox)
