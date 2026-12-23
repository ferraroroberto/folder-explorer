"""The filing log over a fake Outlook: what each filing path lists, what revert and the renames do to it.

The route's own contract is pinned in tests/api/search/test_search_api_v1.py. Invented trees and mail throughout; no live mailbox.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.webapp.server import app
from src.email.archiver import archive_sheet, filed_log
from src.email.archiver import renumber as renumber_module
from src.email.archiver.renumber import MsgFacts, renumber_folder
from src.email.batch import fix_cut_names
from src.email.batch import verbs as batch
from src.email.batch.revert import revert
from src.email.index.manifest import Manifest, MsgFile
from src.email.index.repository import EmailRepository, open_index
from src.email.index.stage import Stage
from src.files import runtime_files
from src.scan import store
from tests.archive.batch_support import (  # noqa: F401 - fixtures are used by name
    FakeOutlookClient,
    _mail,
    archive_root,
    cfg,
)

LOCAL = ("127.0.0.1", 50000)
TODAY = date.today().isoformat()
TOMORROW = (date.today() + timedelta(days=1)).isoformat()


@pytest.fixture()
def api() -> Iterator[TestClient]:
    with TestClient(app, client=LOCAL) as client:
        yield client


def _filed(api: TestClient, first: str = TODAY, last: str = TODAY, **params: Any) -> dict[str, Any]:
    return api.get("/api/v1/mail/filed", params={"from": first, "to": last, **params}).json()


def _apply(cfg: dict, folder: Path, *items: Any, client: Any = None) -> dict[str, Any]:
    decisions = [{"message_id": i.message_id, "folder_path": str(folder), "date_prefix": False} for i in items]
    return batch.apply(client or FakeOutlookClient(list(items)), cfg, decisions)


def test_a_sheet_filing_and_an_apply_are_each_listed_once_oldest_first(
        cfg: dict, archive_root: Path, api: TestClient) -> None:
    sheet = _mail("sheet@example.invalid", "Kickoff agenda")
    saved = archive_sheet.save_mail(FakeOutlookClient([sheet]), cfg, sheet, str(archive_root), None)[0]
    applied = _apply(cfg, archive_root / "Invoices", _mail("apply@example.invalid", "Budget notes"))["results"][0]
    body = _filed(api)
    assert body["schema_version"] == 1 and body["state"] == "ok" and body["reason"] is None
    assert set(body) == {"schema_version", "state", "reason", "mails", "total", "since"} and body["total"] == 2
    first, second = body["mails"]
    assert set(first) == {"path", "filename", "folder", "message_id", "subject", "filed_at"}
    # Spelled as each filing's own result spells them: the consumer matches on both.
    assert (first["path"], first["message_id"]) == (saved["files"][0], "sheet@example.invalid")
    assert (second["path"], second["message_id"]) == (applied["files"][0], applied["message_id"])
    assert second["filename"] == Path(applied["files"][0]).name and second["folder"] == str(Path(second["path"]).parent)
    assert second["subject"] == "Budget notes"
    assert datetime.fromisoformat(first["filed_at"]).date().isoformat() == TODAY
    assert datetime.fromisoformat(first["filed_at"]).utcoffset() is not None


def test_a_mail_with_no_message_id_is_listed_with_an_empty_one(
        cfg: dict, archive_root: Path, api: TestClient) -> None:
    item = _mail("", "No id at all")
    archive_sheet.save_mail(FakeOutlookClient([item]), cfg, item, str(archive_root), None)
    mails = _filed(api)["mails"]
    assert [(m["message_id"], m["subject"]) for m in mails] == [("", "No id at all")]


def test_an_apply_run_again_lists_the_mail_once(cfg: dict, archive_root: Path, api: TestClient) -> None:
    item = _mail("again@example.invalid", "Once only")
    _apply(cfg, archive_root, item)
    assert _apply(cfg, archive_root, item)["results"][0]["reused"]
    assert _filed(api)["total"] == 1


def test_a_reverted_mail_is_no_longer_listed(cfg: dict, archive_root: Path, api: TestClient) -> None:
    keep, undo = _mail("keep@example.invalid", "Kept"), _mail("undo@example.invalid", "Undone")
    client = FakeOutlookClient([keep, undo])
    results = _apply(cfg, archive_root, keep, undo, client=client)["results"]
    assert revert(client, cfg, [results[1]])["results"][0]["ok"]
    assert [m["message_id"] for m in _filed(api)["mails"]] == ["keep@example.invalid"]


def test_renumbered_mails_are_listed_under_their_new_paths_even_when_they_swap(
        cfg: dict, archive_root: Path, api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = archive_root / "Invoices"
    results = _apply(cfg, folder, _mail("newer@example.invalid", "Same", sent=datetime(2026, 3, 2, 9, 0)),
                     _mail("older@example.invalid", "Same", sent=datetime(2026, 3, 1, 9, 0)))["results"]
    before = {r["message_id"]: Path(r["files"][0]).name for r in results}
    sent = {before["newer@example.invalid"]: datetime(2026, 3, 2, 9, 0),
            before["older@example.invalid"]: datetime(2026, 3, 1, 9, 0)}
    monkeypatch.setattr(renumber_module, "read_msg_facts",
                        lambda path: MsgFacts(sent_date=sent[Path(path).name], attachment_names=()))
    stamps = {m["message_id"]: m["filed_at"] for m in _filed(api)["mails"]}
    conn = open_index(cfg)
    try:
        renumber_folder(str(folder), EmailRepository(conn), [archive_root.resolve()])
    finally:
        conn.close()
    after = {m["message_id"]: m for m in _filed(api)["mails"]}
    # The two traded numbers, so each now has the name the other had.
    assert after["newer@example.invalid"]["filename"] == before["older@example.invalid"]
    assert after["older@example.invalid"]["filename"] == before["newer@example.invalid"]
    assert all(Path(m["path"]).is_file() for m in after.values())
    assert {i: m["filed_at"] for i, m in after.items()} == stamps


def test_a_name_fixed_by_fix_cut_names_is_followed(cfg: dict, archive_root: Path, api: TestClient) -> None:
    old = _apply(cfg, archive_root, _mail("cut@example.invalid", "Cut name"))["results"][0]["files"][0]
    new = str(Path(old).with_name("001 - Whole name.msg"))
    conn = open_index(cfg)
    try:
        outcome, _ = fix_cut_names._move(EmailRepository(conn), [archive_root.resolve()], old, new)
    finally:
        conn.close()
    assert outcome == fix_cut_names.OUTCOME_RENAMED and [m["path"] for m in _filed(api)["mails"]] == [new]


def test_the_email_stage_changes_neither_the_time_nor_the_list(
        cfg: dict, archive_root: Path, api: TestClient) -> None:
    saved = Path(_apply(cfg, archive_root, _mail("stage@example.invalid", "Indexed later"))["results"][0]["files"][0])
    before = _filed(api)

    def read(path: str, preview: int) -> dict[str, Any]:
        return {"subject": "As the file says", "sender": "", "recipients": "", "to_addrs": "", "cc_addrs": "",
                "date_sent": "2026-01-02T03:04:05+01:00", "body_preview": "", "flag_status": 0,
                "message_id": "other@example.invalid", "attachment_names": "", "has_attachments": 0}

    listed = Manifest(str(saved.parent), [MsgFile(str(saved), saved.stat().st_size, 100, False)], True)
    conn = open_index(cfg)
    try:
        # The filed row has file_mtime 0, so the stage reads the file again and rewrites the row.
        counts = Stage(conn, 1024 * 1024, read).run([listed]).as_dict()
        row = conn.execute("SELECT subject, message_id FROM emails WHERE file_path = ?", (str(saved),)).fetchone()
    finally:
        conn.close()
    assert counts["changed"] == 1 and (row["subject"], row["message_id"]) == ("As the file says", "other@example.invalid")
    assert _filed(api) == before


def test_paging_keeps_the_total_of_all(cfg: dict, archive_root: Path, api: TestClient) -> None:
    _apply(cfg, archive_root, *[_mail("p%d@example.invalid" % n, "Page %d" % n) for n in range(3)])
    pages = [_filed(api, limit=2, offset=offset) for offset in (0, 2)]
    assert [p["total"] for p in pages] == [3, 3]
    assert [m["message_id"] for p in pages for m in p["mails"]] == ["p%d@example.invalid" % n for n in range(3)]
    assert _filed(api, "0001-01-01", "9999-12-31")["total"] == 3


def _failing_connect() -> Any:
    raise sqlite3.OperationalError("database is locked")


def test_a_filing_that_could_not_be_logged_still_files_and_its_day_reads_error(
        cfg: dict, archive_root: Path, api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(store, "connect", _failing_connect)
        result = _apply(cfg, archive_root, _mail("lost@example.invalid", "Not logged"))["results"][0]
    assert result["ok"] and Path(result["files"][0]).is_file()
    body = _filed(api)
    assert body["state"] == "error" and TODAY in body["reason"] and body["since"] == TOMORROW
    # Only the days the failure touches: a window that ends before it, or starts after it, still answers.
    assert _filed(api, "2020-01-01", "2020-12-31")["state"] == "ok"
    assert _filed(api, TOMORROW, TOMORROW)["state"] == "ok"


def test_a_revert_that_could_not_be_logged_puts_every_earlier_day_in_doubt(
        cfg: dict, archive_root: Path, api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    item = _mail("stuck@example.invalid", "Stays logged")
    client = FakeOutlookClient([item])
    result = _apply(cfg, archive_root, item, client=client)["results"][0]
    with monkeypatch.context() as broken:
        broken.setattr(store, "connect", _failing_connect)
        doc = revert(client, cfg, [result])
    assert doc["results"][0]["ok"] and not Path(result["files"][0]).exists()
    assert _filed(api, "2020-01-01", "2020-01-01")["state"] == "error"
    assert _filed(api, TOMORROW, TOMORROW)["state"] == "ok"


def test_damaged_or_unwritable_notes_never_pass(
        tmp_path: Path, api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    filed_log.gaps_path().write_text("{not json\n", encoding="utf-8")
    assert _filed(api)["state"] == "error"
    filed_log.gaps_path().unlink()

    def no_write(path: Any, mode: str) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(runtime_files, "open_file", no_write)
    monkeypatch.setattr(store, "connect", _failing_connect)
    filed_log.record(str(tmp_path / "001 - x.msg"), "", "x")  # logged as an error, never raised
