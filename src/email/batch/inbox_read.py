"""
Read the Inbox without changing it: the newest mails, one mail's text and attachments, one attachment's bytes.

This is what ``email batch inbox-list`` and ``inbox-read`` run, for the service
API's Inbox routes (docs/service-api.md). ``plan`` ranks archive folders against
the email index and shows only a 500-character preview; these verbs read the live
Inbox and never touch the index.

Design decisions:

- **Read-only.** Nothing is moved, tagged, saved to the archive or marked read; an
  attachment is written only to the scratch path the caller names.
- **Identity is the Internet Message-ID**, like every batch verb. A mail with none
  is left out of the list and counted, never guessed at.
- **Inbox only.** The lookup is the Inbox's, so a mail filed or moved since the
  list was read is ``not_in_inbox``.
- **Caps are stated.** A body past ``max_body`` is cut with ``body_truncated``; an
  attachment past ``max_bytes`` is refused as ``too_large`` before it is written.
- **No mail text in logs.** Only counts and the outcome are logged.

Pure orchestration over the Outlook client, so a fake client drives it in a test.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from src.email.archiver.naming import normalize_message_id
from src.email.batch.common import ERROR_NOT_IN_INBOX, header
from src.outlook import attachments
from src.outlook.mapi import safe_com

logger = logging.getLogger(__name__)

VERB_LIST = "inbox-list"
VERB_READ = "inbox-read"

DEFAULT_LIMIT = 30
MAX_LIMIT = 200
DEFAULT_MAX_BODY = 20_000
DEFAULT_MAX_BYTES = 20 * 1024 * 1024

# ``outcome`` of an ``inbox-read`` document.
OUTCOME_OK = "ok"
OUTCOME_NOT_IN_INBOX = ERROR_NOT_IN_INBOX
OUTCOME_NO_SUCH_ATTACHMENT = "no_such_attachment"
OUTCOME_TOO_LARGE = "too_large"


def _iso(moment: datetime | None) -> str | None:
    """``moment`` (naive local time, as the client reads it) as ISO 8601 with the local offset."""
    return moment.astimezone().isoformat(timespec="seconds") if moment else None


def _summary(mail: Any) -> dict[str, Any]:
    """The fields the list and the read share. The raw subject, not the cleaned one a plan shows."""
    return {
        "message_id": mail.message_id,
        "date": _iso(mail.date_received or mail.date_sent),
        "sender": mail.sender,
        "subject": str(safe_com(lambda: mail.item.Subject, "") or mail.subject),
        "attachments": mail.attachment_count,
    }


def list_inbox(client: Any, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """The ``limit`` newest Inbox mails, newest first."""
    mails: list[dict[str, Any]] = []
    skipped = 0
    for mail in client.iter_inbox_newest(limit):
        if not mail.message_id:
            skipped += 1
            continue
        mails.append(_summary(mail))
    logger.info("Inbox list: %d mail(s), %d without a Message-ID.", len(mails), skipped)
    return {**header(VERB_LIST), "mails": mails, "skipped_no_message_id": skipped}


def read_mail(client: Any, message_id: str, max_body: int = DEFAULT_MAX_BODY) -> dict[str, Any]:
    """One Inbox mail: sender, date, subject, plain-text body (cut to ``max_body``) and its attachments listed."""
    doc = header(VERB_READ)
    item = client.find_by_message_id(normalize_message_id(message_id), None)
    if item is None:
        return {**doc, "outcome": OUTCOME_NOT_IN_INBOX}
    mail = client.read_mail(item, 0)
    body, truncated = attachments.body_text(item, max_body)
    logger.info("Inbox read: one mail, %d attachment(s).", mail.attachment_count)
    return {**doc, "outcome": OUTCOME_OK,
            "mail": {**_summary(mail), "recipients": mail.recipients, "body": body, "body_truncated": truncated,
                     "attachments": attachments.list_attachments(item)}}


def save_attachment(
    client: Any, message_id: str, n: int, out: str, max_bytes: int = DEFAULT_MAX_BYTES
) -> dict[str, Any]:
    """Write attachment ``n`` (counting from 1) of one Inbox mail to ``out``, unless it is missing or over ``max_bytes``."""
    doc = header(VERB_READ)
    item = client.find_by_message_id(normalize_message_id(message_id), None)
    if item is None:
        return {**doc, "outcome": OUTCOME_NOT_IN_INBOX}
    described, state = attachments.save_attachment(item, n, out, max_bytes)
    outcome = OUTCOME_OK if state == "saved" else state
    logger.info("Inbox attachment: %s.", outcome)
    return {**doc, "outcome": outcome, "attachment": described}
