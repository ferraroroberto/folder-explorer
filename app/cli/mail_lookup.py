"""``python -m app.cli email lookup``: find a mail in the archive, the Inbox and Sent Items, one JSON document on stdout.

    python -m app.cli email lookup [--from WHO] [--subject WORDS] [--after DAY] [--before DAY]
                                   [--text QUERY] [--sort newest|relevance] [--limit N] --json

For an agent skill or another local app. It asks the running app (``GET /api/v1/mail/lookup``)
and prints its answer unchanged, so the fields and states are those of docs/service-api.md. It
opens no index itself: with the app down the document says ``unknown``, never "no mail".

Exit codes: 0 answered (mails found, or none and that is certain), 1 the question can't be
searched for, 3 nothing found but the index is behind, so that is no proof (``stale``), 4 no mail
index is set up here, 5 ``unknown``: an index or the app could not be read. A question refused
prints ``{"schema_version": 1, "error": {"code", "message"}}``; bad flags exit 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Callable, Optional

import requests

from app.webapp.bind import resolve_bind
from src.api import mail_lookup
from src.api.local_session import local_session
from src.api.search_api import DEFAULT_LIMIT, MAX_LIMIT, NOT_CONFIGURED, SCHEMA_VERSION
from src.email.search.search import SORTS
from src.pooled_http import pooled_request
from src.settings import config

EXIT_OK, EXIT_BAD_QUERY, EXIT_NO_PROOF, EXIT_NOT_SET_UP, EXIT_UNKNOWN = 0, 1, 3, 4, 5
# The route answers well under a second; past this the app is treated as not answering.
TIMEOUT_S = 10.0
CLIENT_ID = "folder-explorer/mail-lookup-cli"

Send = Callable[[dict[str, Any]], Any]


def _send(params: dict[str, Any]) -> Any:
    # security-exempt: the URL is this app's own loopback bind address plus a literal path; the question travels as parameters
    return pooled_request("GET", resolve_bind(config.load()).local_url + "/api/v1/mail/lookup", timeout=TIMEOUT_S,
                          session=local_session(), params=params, headers={"X-Client-Id": CLIENT_ID})


def _limit(raw: str) -> int:
    value = int(raw)
    if not 1 <= value <= MAX_LIMIT:
        raise argparse.ArgumentTypeError("--limit must be between 1 and %d" % MAX_LIMIT)
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli email lookup")
    parser.add_argument("--from", dest="sender", default="", help="words of the sender's name or address")
    parser.add_argument("--subject", default="", help="words of the subject")
    parser.add_argument("--after", default="", help="first day: 2025, 2025-06 or 2025-06-30")
    parser.add_argument("--before", default="", help="last day, included")
    parser.add_argument("--text", default="", help="words, phrases and operators, as in the Search tab")
    parser.add_argument("--sort", choices=SORTS, default="newest")
    parser.add_argument("--limit", type=_limit, default=DEFAULT_LIMIT, help="mails to return")
    parser.add_argument("--json", action="store_true", required=True, help="print one JSON document")
    return parser


def _emit(doc: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(doc, ensure_ascii=False) + "\n")


def _unknown(reason: str) -> int:
    _emit(mail_lookup.empty(mail_lookup.UNKNOWN, reason))
    return EXIT_UNKNOWN


def _exit_code(doc: dict[str, Any]) -> int:
    if doc["state"] == NOT_CONFIGURED:
        return EXIT_NOT_SET_UP
    if doc["state"] == mail_lookup.UNKNOWN:
        return EXIT_UNKNOWN
    return EXIT_NO_PROOF if doc["state"] == mail_lookup.STALE and not doc["hits"] else EXIT_OK


def lookup(params: dict[str, Any], send: Send = _send) -> int:
    """Ask the app and print its answer; the exit code says which case it was."""
    try:
        response = send(params)
    except requests.RequestException as exc:
        return _unknown("the folder-explorer app isn't answering (%s); start it from the tray" % type(exc).__name__)
    try:
        doc = response.json()
    except ValueError:
        doc = None
    if response.status_code == 422 and isinstance(doc, dict):
        _emit({"schema_version": SCHEMA_VERSION, "error": {"code": "bad_query", "message": str(doc.get("detail"))}})
        return EXIT_BAD_QUERY
    if not isinstance(doc, dict) or doc.get("state") not in mail_lookup.HTTP_STATUS:
        return _unknown("the folder-explorer app answered %d with no lookup result" % response.status_code)
    _emit(doc)
    return _exit_code(doc)


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    return lookup({"from": args.sender, "subject": args.subject, "after": args.after, "before": args.before,
                   "q": args.text, "sort": args.sort, "limit": args.limit})
