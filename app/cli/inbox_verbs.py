"""``email batch inbox-list`` and ``inbox-read``: the flags, the checks and the dispatch of the verbs that read the
Inbox for the service API (``src/email/batch/inbox_read.py`` holds the reading).

They act on one mailbox like ``plan``, so ``email_batch`` adds ``--mailbox`` to both and runs them in its own Outlook
loop; this module only owns what is specific to them.
"""
from __future__ import annotations

import argparse
from typing import Any

from src.email.archiver.naming import normalize_message_id
from src.email.batch import inbox_read

VERBS = (inbox_read.VERB_LIST, inbox_read.VERB_READ)


def add_parsers(sub: Any) -> list[argparse.ArgumentParser]:
    p_list = sub.add_parser(
        inbox_read.VERB_LIST,
        help="List the newest Inbox mails (id, date, sender, subject, attachment count). Writes nothing.",
    )
    p_list.add_argument(
        "--limit", type=int, default=inbox_read.DEFAULT_LIMIT,
        help=f"Mails to list, 1 to {inbox_read.MAX_LIMIT} (default: %(default)s).",
    )
    p_read = sub.add_parser(
        inbox_read.VERB_READ,
        help="Read one Inbox mail's text and attachment list, or save one attachment. Changes nothing in Outlook.",
    )
    p_read.add_argument("--message-id", required=True, help="The mail's Internet Message-ID.")
    p_read.add_argument(
        "--max-body", type=int, default=inbox_read.DEFAULT_MAX_BODY, metavar="CHARS",
        help="Cut the body to this many characters (default: %(default)s).",
    )
    p_read.add_argument(
        "--attachment", type=int, metavar="N",
        help="Save attachment N (counting from 1) to --out instead of reading the mail.",
    )
    p_read.add_argument("--out", metavar="FILE", help="Where --attachment writes the bytes.")
    p_read.add_argument(
        "--max-bytes", type=int, default=inbox_read.DEFAULT_MAX_BYTES, metavar="B",
        help="Refuse an attachment larger than this (default: %(default)s).",
    )
    return [p_list, p_read]


def check(args: argparse.Namespace) -> None:
    """Raise ``ValueError`` naming the flag when the verb's input is unusable; read before Outlook is touched."""
    if args.verb == inbox_read.VERB_LIST:
        if not 1 <= args.limit <= inbox_read.MAX_LIMIT:
            raise ValueError(f"--limit must be 1 to {inbox_read.MAX_LIMIT}")
        return
    if not normalize_message_id(args.message_id):
        raise ValueError("--message-id must not be blank")
    if args.max_body < 1 or args.max_bytes < 1:
        raise ValueError("--max-body and --max-bytes must be positive")
    if (args.attachment is None) != (args.out is None):
        raise ValueError("--attachment and --out go together")
    if args.attachment is not None and args.attachment < 1:
        raise ValueError("--attachment counts from 1")


def run(client: Any, args: argparse.Namespace) -> dict[str, Any]:
    """The verb's document, read from the started Outlook."""
    if args.verb == inbox_read.VERB_LIST:
        return inbox_read.list_inbox(client, args.limit)
    if args.attachment is None:
        return inbox_read.read_mail(client, args.message_id, args.max_body)
    return inbox_read.save_attachment(client, args.message_id, args.attachment, args.out, args.max_bytes)
