"""The versioned Inbox contract another app calls (``/api/v1/mail/inbox/...``): ids, states and shapes.

The routes in ``app/webapp/routers/inbox_v1.py`` run ``email batch inbox-list`` and
``inbox-read`` as the CLI does, one child process each (every Outlook call stays out
of the server); this module names what each answer says, so the shapes
``docs/service-api.md`` documents live in one place. An answer starts like the search
envelope: ``schema_version``, ``state`` and ``reason``, and ``ok`` is the only state
that carries mail. Archiving an Inbox mail answers in the archive envelope
(``src/api/archive_api.py``), not here.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Optional

SCHEMA_VERSION = 1

OK = "ok"
NOT_FOUND = "not-found"
NOT_CONFIGURED = "not-configured"
OUTLOOK_UNAVAILABLE = "outlook-unavailable"
BUSY = "busy"
TOO_LARGE = "too-large"
ERROR = "error"

HTTP_STATUS = {OK: 200, NOT_FOUND: 404, NOT_CONFIGURED: 503, OUTLOOK_UNAVAILABLE: 503, BUSY: 409, TOO_LARGE: 413,
               ERROR: 500}

# A child's "the run could not start" codes (``email batch``'s own), by the state the caller is told.
_CHILD_STATES = {"config_missing": NOT_CONFIGURED, "mailbox_registry_invalid": NOT_CONFIGURED,
                 "outlook_off": NOT_CONFIGURED, "outlook_unavailable": OUTLOOK_UNAVAILABLE,
                 "com_unavailable": OUTLOOK_UNAVAILABLE, "mailbox_not_in_outlook": OUTLOOK_UNAVAILABLE}


def doc(state: str, reason: Optional[str] = None, **fields: Any) -> dict[str, Any]:
    """One answer: the envelope, then the route's own fields."""
    return {"schema_version": SCHEMA_VERSION, "state": state, "reason": reason, **fields}


def child_state(code: str) -> str:
    """The state for a child's error code; a code this API does not know is an ``error``."""
    return _CHILD_STATES.get(code, ERROR)


def encode_id(message_id: str) -> str:
    """A mail's Internet Message-ID as a path-safe id: unpadded URL-safe base64, since a Message-ID may hold ``/``."""
    return base64.urlsafe_b64encode(message_id.encode("utf-8")).rstrip(b"=").decode("ascii")


def decode_id(mail_id: str) -> Optional[str]:
    """The Message-ID an id stands for, or ``None`` when it is not an id this API issued."""
    try:
        text = base64.urlsafe_b64decode(mail_id + "=" * (-len(mail_id) % 4)).decode("utf-8")
    except (binascii.Error, ValueError):
        return None
    return text or None


def with_id(mail: dict[str, Any]) -> dict[str, Any]:
    """A child's mail with its ``id`` in front; ``message_id`` stays, for the archive verbs that name a mail by it."""
    return {"id": encode_id(mail["message_id"]), **mail}
