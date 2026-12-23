"""The versioned Inbox API: list, read, an attachment's bytes and archive, on an invented mailbox and a fake Outlook.

As in the archive API's tests, the child is ``email_batch.main`` called in this process against a fake Outlook, so
the semantics under test are the CLI's own. Nothing reaches a real mailbox.
"""

from __future__ import annotations

import logging
import types
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.webapp.routers import archive_v1, inbox_v1
from src.api import archive_api, inbox_api
from src.windows import child
from tests.archive.api.test_archive_api_v1 import MAIL_A, MAIL_B, Cli, api  # noqa: F401 - the fixture is used by name
from tests.archive.batch_support import (  # noqa: F401 - fixtures are used by name
    _FakeAttachment,
    _FakePropertyAccessor,
    _mail,
    _no_retry_pauses,
    archive_root,
    cfg,
)

SLASHED = "odd/id+1@example.invalid"
BODY_SECRET = "body-text-that-must-never-reach-a-log"
PIXELS = b"\x89PNG-invented-bytes"


class _Attachments(list):
    """A COM collection: counted and fetched from 1."""

    @property
    def Count(self) -> int:  # noqa: N802 - COM's spelling
        return len(self)

    def Item(self, n: int) -> Any:  # noqa: N802 - COM's spelling
        return self[n - 1]


class _Attachment(_FakeAttachment):
    def __init__(self, name: str, payload: bytes, mime: str | None = None, size: int | None = None) -> None:
        super().__init__(name, payload)
        self.Size = len(payload) if size is None else size
        if mime:
            self.PropertyAccessor = _FakePropertyAccessor({"http://schemas.microsoft.com/mapi/proptag/0x370E001E": mime})


def _inbox_mail(message_id: str, subject: str, received: datetime, attachments=(), body: str = "") -> Any:
    item = _mail(message_id, subject, attachments=_Attachments(attachments))
    item.received = received
    item.Body = body or "Hello\r\nsecond line"
    return item


@pytest.fixture
def inbox(api):  # noqa: F811
    """The archive API's client over an Inbox of three mails: two older ones and a newest one with two attachments."""
    outlook = api.outlook
    shot = _Attachment("screenshot.png", PIXELS, "image/png")
    notes = _Attachment("notes.txt", b"plain notes")
    outlook.folders[None] = [
        _inbox_mail(MAIL_A, "Older", datetime(2026, 3, 1, 8, 0), body=BODY_SECRET),
        _inbox_mail(SLASHED, "Newest", datetime(2026, 3, 3, 8, 0), [shot, notes], body="Hello\r\nsecond line"),
        _inbox_mail(MAIL_B, "Middle", datetime(2026, 3, 2, 8, 0)),
    ]

    def newest(self, limit: int):
        for item in sorted(self.folders[None], key=lambda i: i.received, reverse=True)[:limit]:
            yield self.read_mail(item, 0)

    outlook.iter_inbox_newest = types.MethodType(newest, outlook)
    return api


def _id(message_id: str) -> str:
    return inbox_api.encode_id(message_id)


def test_the_list_is_newest_first_with_ids_that_survive_a_slash(inbox) -> None:
    resp = inbox.get("/api/v1/mail/inbox")

    body = resp.json()
    assert resp.status_code == 200 and body["state"] == "ok" and body["reason"] is None and body["schema_version"] == 1
    assert [m["message_id"] for m in body["mails"]] == [SLASHED, MAIL_B, MAIL_A]
    first = body["mails"][0]
    assert first["id"] == _id(SLASHED) and "/" not in first["id"]
    assert first["subject"] == "Newest" and first["attachments"] == 2 and first["sender"] == "sender@example.invalid"
    assert first["date"].startswith("2026-03-03T08:00:00")
    assert inbox.cli.calls[0][3:] == ["inbox-list", "--limit=30"]


def test_the_list_honours_its_limit(inbox) -> None:
    body = inbox.get("/api/v1/mail/inbox", params={"limit": 2}).json()

    assert [m["message_id"] for m in body["mails"]] == [SLASHED, MAIL_B]
    assert inbox.get("/api/v1/mail/inbox", params={"limit": 0}).status_code == 422


def test_an_empty_inbox_is_ok_with_no_mails(inbox) -> None:
    inbox.outlook.folders[None] = []

    body = inbox.get("/api/v1/mail/inbox").json()

    assert body["state"] == "ok" and body["mails"] == []


def test_read_gives_the_text_and_lists_the_attachments(inbox) -> None:
    resp = inbox.get("/api/v1/mail/inbox/" + _id(SLASHED))

    mail = resp.json()["mail"]
    assert resp.status_code == 200 and resp.json()["state"] == "ok"
    assert mail["subject"] == "Newest" and mail["body"] == "Hello\nsecond line" and mail["body_truncated"] is False
    assert mail["recipients"] == "me@example.invalid" and mail["id"] == _id(SLASHED)
    assert [(a["n"], a["name"], a["type"], a["size"]) for a in mail["attachments"]] == [
        (1, "screenshot.png", "image/png", len(PIXELS)), (2, "notes.txt", "text/plain", len(b"plain notes"))]


def test_read_cuts_a_long_body_and_says_so(inbox, monkeypatch) -> None:
    monkeypatch.setattr(inbox_v1.inbox_read, "DEFAULT_MAX_BODY", 5)
    inbox.outlook.folders[None][1].Body = "x" * 50

    mail = inbox.get("/api/v1/mail/inbox/" + _id(SLASHED)).json()["mail"]

    assert mail["body"] == "xxxxx" and mail["body_truncated"] is True


def test_a_read_changes_nothing_in_outlook(inbox) -> None:
    before = [(i.message_id, i.Categories) for i in inbox.outlook.folders[None]]

    inbox.get("/api/v1/mail/inbox")
    inbox.get("/api/v1/mail/inbox/" + _id(SLASHED))
    inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/1")

    assert [(i.message_id, i.Categories) for i in inbox.outlook.folders[None]] == before
    assert set(inbox.outlook.folders) == {None}


def test_an_unknown_id_is_not_found_whether_or_not_it_decodes(inbox) -> None:
    for mail_id in (_id("gone@example.invalid"), "not*an*id"):
        resp = inbox.get("/api/v1/mail/inbox/" + mail_id)
        assert resp.status_code == 404 and resp.json()["state"] == "not-found" and resp.json()["reason"]


def test_an_attachment_comes_back_as_its_bytes(inbox) -> None:
    resp = inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/1")

    assert resp.status_code == 200 and resp.content == PIXELS
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["content-disposition"] == "attachment; filename*=UTF-8''screenshot.png"
    assert not any(Path(p).exists() for p in inbox.cli.payload_paths)


def test_an_attachment_that_is_not_there_is_not_found(inbox) -> None:
    resp = inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/3")
    assert resp.status_code == 404 and resp.json()["state"] == "not-found"
    assert inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/0").status_code == 422
    assert inbox.get("/api/v1/mail/inbox/" + _id("gone@example.invalid") + "/attachments/1").status_code == 404


def test_an_attachment_over_the_cap_is_refused_unwritten(inbox, monkeypatch) -> None:
    monkeypatch.setattr(inbox_v1.inbox_read, "DEFAULT_MAX_BYTES", 4)
    inbox.outlook.folders[None][1].Attachments[0] = _Attachment("big.bin", b"0123456789")

    resp = inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/1")

    body = resp.json()
    assert resp.status_code == 413 and body["state"] == "too-large" and body["size"] == 10


def test_an_attachment_whose_size_is_unknown_is_checked_once_written(inbox, monkeypatch) -> None:
    monkeypatch.setattr(inbox_v1.inbox_read, "DEFAULT_MAX_BYTES", 4)
    unsized = _Attachment("big.bin", b"0123456789")
    unsized.Size = None
    inbox.outlook.folders[None][1].Attachments[0] = unsized

    resp = inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/1")

    assert resp.status_code == 413 and resp.json()["state"] == "too-large"


def test_dismiss_is_the_default_archive(inbox) -> None:
    resp = inbox.post("/api/v1/mail/inbox/" + _id(SLASHED) + "/archive", json={"keep_copy": False})

    body = resp.json()
    assert resp.status_code == 200 and body["outcome"] == "done" and body["confirmed"] == [SLASHED]
    assert body["verb"] == "dismiss" and inbox.cli.calls[0][3:] == ["dismiss", "--message-id=" + SLASHED]
    assert [i.message_id for i in inbox.outlook.folders[None]] == [MAIL_A, MAIL_B]
    assert list(inbox.root.rglob("*.msg")) == [], "a dismissal keeps no file"


def test_an_empty_body_dismisses_too(inbox) -> None:
    resp = inbox.post("/api/v1/mail/inbox/" + _id(MAIL_A) + "/archive", json={})

    assert resp.status_code == 200 and resp.json()["verb"] == "dismiss"


def test_keep_copy_files_the_mail_into_the_named_folder_first(inbox) -> None:
    folder = inbox.root / "Project Alpha"

    resp = inbox.post("/api/v1/mail/inbox/" + _id(SLASHED) + "/archive",
                      json={"keep_copy": True, "folder_path": str(folder)})

    body = resp.json()
    assert resp.status_code == 200 and body["verb"] == "apply" and body["confirmed"] == [SLASHED]
    files = [Path(f) for f in body["result"]["results"][0]["files"]]
    assert any(f.suffix == ".msg" for f in files) and all(f.is_file() and f.parent == folder for f in files)
    assert inbox.cli.payloads == [[{"message_id": SLASHED, "folder_path": str(folder), "date_prefix": "auto"}]]


def test_keep_copy_into_a_folder_outside_the_email_folders_writes_nothing(inbox) -> None:
    outside = inbox.root.parent / "elsewhere"

    resp = inbox.post("/api/v1/mail/inbox/" + _id(SLASHED) + "/archive",
                      json={"keep_copy": True, "folder_path": str(outside)})

    assert resp.status_code in (404, 502) and resp.json()["failed"][0]["code"] == "bad_decision"
    assert not outside.exists()
    assert SLASHED in [i.message_id for i in inbox.outlook.folders[None]]


@pytest.mark.parametrize("payload", [{"keep_copy": True}, {"keep_copy": False, "folder_path": "x"}, {"extra": 1}])
def test_a_body_that_does_not_say_where_the_copy_goes_is_a_422(inbox, payload) -> None:
    resp = inbox.post("/api/v1/mail/inbox/" + _id(SLASHED) + "/archive", json=payload)

    assert resp.status_code == 422 and inbox.cli.calls == []


def test_archiving_an_unknown_id_is_not_found(inbox) -> None:
    for mail_id in (_id("gone@example.invalid"), "not*an*id"):
        resp = inbox.post("/api/v1/mail/inbox/" + mail_id + "/archive", json={})
        assert resp.status_code == 404 and resp.json()["outcome"] == "not-found" and resp.json()["code"] == "not_in_inbox"


def test_only_this_pc_may_archive_but_a_read_needs_no_such_check(inbox, monkeypatch) -> None:
    monkeypatch.setattr(archive_v1, "is_pc_itself", lambda _request: False)

    resp = inbox.post("/api/v1/mail/inbox/" + _id(SLASHED) + "/archive", json={})

    assert resp.status_code == 403 and resp.json()["code"] == "not_this_pc"
    assert inbox.get("/api/v1/mail/inbox").status_code == 200
    assert [i.message_id for i in inbox.outlook.folders[None]].count(SLASHED) == 1


# ------------------------------------------------------------- the other states ---

def test_outlook_not_running_is_its_own_state(inbox, monkeypatch) -> None:
    from src.outlook.mapi import OutlookUnavailableError

    def down(timeout: float) -> None:
        raise OutlookUnavailableError("Outlook did not answer")

    monkeypatch.setattr(inbox.outlook, "ensure_running", down, raising=False)

    for resp in (inbox.get("/api/v1/mail/inbox"), inbox.get("/api/v1/mail/inbox/" + _id(SLASHED)),
                 inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/1")):
        body = resp.json()
        assert resp.status_code == 503 and body["state"] == "outlook-unavailable" and body["reason"]
        assert "mails" not in body or body["mails"] == []


def test_a_pc_with_no_config_is_not_configured(inbox, monkeypatch) -> None:
    from app.cli import email_batch

    def broken() -> dict[str, Any]:
        raise FileNotFoundError("config.json")

    monkeypatch.setattr(email_batch, "load_config", broken)

    resp = inbox.get("/api/v1/mail/inbox")

    assert resp.status_code == 503 and resp.json()["state"] == "not-configured"


def test_an_instance_with_outlook_off_never_spawns_the_reader(inbox, monkeypatch) -> None:
    monkeypatch.setenv("FOLDER_EXPLORER_OUTLOOK", "off")

    for resp in (inbox.get("/api/v1/mail/inbox"), inbox.get("/api/v1/mail/inbox/" + _id(SLASHED))):
        assert resp.status_code == 503 and resp.json()["state"] == "not-configured"
    assert inbox.cli.calls == []


def test_a_second_call_while_one_runs_is_busy(inbox, monkeypatch) -> None:
    seen: list[int] = []
    real = inbox.cli

    def reentrant(argv: list[str], timeout: float):
        seen.append(inbox.get("/api/v1/mail/inbox").json()["state"])
        return real(argv, timeout)

    monkeypatch.setattr(child, "run_child", reentrant)

    first = inbox.get("/api/v1/mail/inbox")

    assert seen == ["busy"] and first.status_code == 200


def test_a_child_that_never_answers_is_an_error_not_an_empty_list(inbox, monkeypatch) -> None:
    import subprocess

    def hung(argv: list[str], timeout: float) -> None:
        raise subprocess.TimeoutExpired("x", 1)

    monkeypatch.setattr(child, "run_child", hung)

    resp = inbox.get("/api/v1/mail/inbox")

    assert resp.status_code == 504 and resp.json()["state"] == "error" and "mails" not in resp.json()


def test_the_codes_the_child_can_refuse_with_map_to_states() -> None:
    assert inbox_api.child_state("config_missing") == "not-configured"
    assert inbox_api.child_state("outlook_unavailable") == "outlook-unavailable"
    assert inbox_api.child_state("com_unavailable") == "outlook-unavailable"
    assert inbox_api.child_state("run_failed") == "error" and inbox_api.child_state("surprise") == "error"
    assert archive_api.NOT_FOUND == inbox_api.NOT_FOUND


def test_no_mail_text_reaches_the_logs(inbox, caplog) -> None:
    with caplog.at_level(logging.DEBUG):
        inbox.get("/api/v1/mail/inbox")
        inbox.get("/api/v1/mail/inbox/" + _id(MAIL_A))
        inbox.get("/api/v1/mail/inbox/" + _id(SLASHED) + "/attachments/1")
        inbox.post("/api/v1/mail/inbox/" + _id(MAIL_B) + "/archive", json={})

    text = caplog.text
    for secret in (BODY_SECRET, "Older", "Newest", "Middle", "screenshot.png", "sender@example.invalid"):
        assert secret not in text


def test_the_ids_round_trip() -> None:
    for message_id in (MAIL_A, SLASHED, "ünï@example.invalid", "a" * 300):
        assert inbox_api.decode_id(inbox_api.encode_id(message_id)) == message_id
    assert inbox_api.decode_id("***") is None and inbox_api.decode_id("") is None


@pytest.mark.parametrize("argv", [
    ["inbox-list", "--limit=0"], ["inbox-list", "--limit=201"],
    ["inbox-read", "--message-id=a@example.invalid", "--attachment=1"],
    ["inbox-read", "--message-id=a@example.invalid", "--out=x.bin"],
    ["inbox-read", "--message-id=a@example.invalid", "--attachment=0", "--out=x.bin"],
    ["inbox-read", "--message-id= ", "--max-body=10"],
])
def test_the_cli_refuses_unusable_input_before_touching_outlook(inbox, capsys, argv) -> None:
    from app.cli import email_batch

    capsys.readouterr()
    code = email_batch.main(argv)

    assert code == email_batch.EXIT_CANNOT_START
    assert '"code": "bad_input"' in capsys.readouterr().out
