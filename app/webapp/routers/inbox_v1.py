"""The versioned Inbox API for other apps: ``/api/v1/mail/inbox``, shapes in ``docs/service-api.md``.

Each call runs the CLI's own verb (``email batch inbox-list``, ``inbox-read``, ``dismiss`` or ``apply``) as a
windowless child through ``archive_v1.run_verb``, so one Outlook call runs at a time and a dialog hangs the child,
never this server. The reads change nothing in Outlook and log no mail text; archiving writes, so it answers a
caller on this PC only. ``src.api.inbox_api`` owns the states and the ids.
"""

from __future__ import annotations

import logging
import mimetypes
import tempfile
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, model_validator

from app.webapp.feature_gate import require
from app.webapp.routers import archive_v1
from app.webapp.routers.archive import OFF_REASON, bridge_off
from src.api import archive_api, inbox_api
from src.api.inbox_api import doc
from src.email.batch import inbox_read

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/mail/inbox", dependencies=[Depends(require("archive"))])


class ArchiveBody(BaseModel):
    """``keep_copy`` false dismisses (nothing on disk); true files a ``.msg`` copy into ``folder_path`` first."""

    model_config = ConfigDict(extra="forbid")
    keep_copy: bool = False
    folder_path: Optional[str] = None

    @model_validator(mode="after")
    def _folder_goes_with_copy(self) -> "ArchiveBody":
        if self.keep_copy != bool(self.folder_path):
            raise ValueError("folder_path goes with keep_copy true, and only with it")
        return self


def _answer(body: dict[str, Any], status: Optional[int] = None) -> JSONResponse:
    logger.info("ℹ️ inbox v1: %s", body["state"])
    return JSONResponse(body, status_code=status or inbox_api.HTTP_STATUS[body["state"]])


def _not_found() -> JSONResponse:
    return _answer(doc(inbox_api.NOT_FOUND, "no mail with this id is in the Inbox"))


def _run(verb: str, flags: list[str]) -> tuple[Optional[dict[str, Any]], Optional[JSONResponse]]:
    """One read verb's document, or the answer to give instead: Outlook off, busy, unanswered or refused."""
    if bridge_off():
        return None, _answer(doc(inbox_api.NOT_CONFIGURED, OFF_REASON))
    proc, failure = archive_v1.run_verb(verb, flags)
    if failure is not None:
        code, reason, status = failure
        return None, _answer(doc(inbox_api.BUSY if code == archive_api.BUSY else inbox_api.ERROR, reason), status)
    document = archive_v1.document_of(verb, proc)
    if not isinstance(document, dict) or document.get("schema_version") != inbox_api.SCHEMA_VERSION:
        return None, _answer(doc(inbox_api.ERROR, "the archiver printed no usable document (exit %s)" % proc.returncode),
                             502)
    error = document.get("error")
    if isinstance(error, dict):
        code = str(error.get("code") or "unknown")
        return None, _answer(doc(inbox_api.child_state(code), str(error.get("message") or code)))
    return document, None


@router.get("")
def inbox(limit: int = Query(inbox_read.DEFAULT_LIMIT, ge=1, le=inbox_read.MAX_LIMIT)) -> JSONResponse:
    """The newest Inbox mails, newest first: id, date, sender, subject and attachment count."""
    document, refusal = _run(inbox_read.VERB_LIST, ["--limit=%d" % limit])
    if refusal is not None or document is None:
        return refusal or _answer(doc(inbox_api.ERROR, "no document"))
    mails = [inbox_api.with_id(m) for m in document.get("mails") or []]
    return _answer(doc(inbox_api.OK, None, mails=mails, skipped_no_message_id=document.get("skipped_no_message_id", 0)))


@router.get("/{mail_id}")
def read(mail_id: str) -> JSONResponse:
    """One Inbox mail: sender, date, subject, the plain-text body (capped) and its attachments listed. Marks nothing read."""
    message_id = inbox_api.decode_id(mail_id)
    if message_id is None:
        return _not_found()
    document, refusal = _run(inbox_read.VERB_READ, ["--message-id=%s" % message_id])
    if refusal is not None or document is None:
        return refusal or _answer(doc(inbox_api.ERROR, "no document"))
    if document.get("outcome") != inbox_read.OUTCOME_OK:
        return _not_found()
    return _answer(doc(inbox_api.OK, None, mail=inbox_api.with_id(document["mail"])))


def _download(name: str, content_type: str, data: bytes) -> Response:
    return Response(data, media_type=content_type,
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(name or "attachment")})


@router.get("/{mail_id}/attachments/{n}")
def attachment(mail_id: str, n: int = PathParam(..., ge=1)) -> Response:
    """One attachment's bytes, with its own content type and name; over the cap it answers ``too-large`` (413)."""
    message_id = inbox_api.decode_id(mail_id)
    if message_id is None:
        return _not_found()
    with tempfile.TemporaryDirectory(prefix="folder-explorer-inbox-") as scratch:
        out = Path(scratch) / "attachment.bin"
        document, refusal = _run(inbox_read.VERB_READ, ["--message-id=%s" % message_id, "--attachment=%d" % n,
                                                          "--out=%s" % out])
        if refusal is not None or document is None:
            return refusal or _answer(doc(inbox_api.ERROR, "no document"))
        outcome, described = document.get("outcome"), document.get("attachment") or {}
        if outcome == inbox_read.OUTCOME_TOO_LARGE:
            return _answer(doc(inbox_api.TOO_LARGE, "the attachment is larger than the %d-byte cap"
                               % inbox_read.DEFAULT_MAX_BYTES, size=described.get("size")))
        if outcome != inbox_read.OUTCOME_OK:
            return _not_found()
        if not out.is_file():
            return _answer(doc(inbox_api.ERROR, "Outlook saved no file for this attachment"))
        name = str(described.get("name") or "")
        content_type = str(described.get("type") or mimetypes.guess_type(name)[0] or "application/octet-stream")
        return _download(name, content_type, out.read_bytes())


@router.post("/{mail_id}/archive")
def archive(request: Request, mail_id: str, body: ArchiveBody) -> JSONResponse:
    """Dismiss an Inbox mail (moved to the archive folder, nothing on disk), or with ``keep_copy`` file a copy first."""
    message_id = inbox_api.decode_id(mail_id)
    if message_id is None:
        body_out, status = archive_api.answer("dismiss", archive_api.NOT_FOUND, 404, code="not_in_inbox",
                                              reason="no mail with this id is in the Inbox")
        return JSONResponse(body_out, status_code=status)
    if not body.keep_copy:
        return archive_v1.batch(request, "dismiss", ["--message-id=%s" % message_id])
    decision = {"message_id": message_id, "folder_path": body.folder_path, "date_prefix": "auto"}
    return archive_v1.batch(request, "apply", [], ("decisions", [decision]))
