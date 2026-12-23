"""The chosen Outlook archive folder, on every path that archives (fake Outlook, invented data only)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import outlook
from app.webapp.server import app
from src.email.archiver import archive_sheet
from src.email.batch.dismiss import dismiss
from src.email.batch.revert import revert
from src.email.batch.verbs import apply
from src.email.index import mailboxes
from src.outlook import client as outlook_client
from src.settings import config
from tests.archive.batch_support import (  # noqa: F401
    FAKE_STORE_ID,
    FakeOutlookClient,
    _mail,
    archive_root,
    cfg,
)
from tests.archive.test_outlook_entry import LOCAL, fake  # noqa: F401

CHOSEN = "Archivo"
_NO_INDEX = tuple(s for s in archive_sheet.FOLLOW_UP_STEPS if s.name != "index")


def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    path = tmp_path / "mailboxes.json"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(mailboxes, "mailboxes_path", lambda: path)


def _own_folder_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _registry(tmp_path, monkeypatch, json.dumps({"schema_version": 1, "default": "owner", "mailboxes": {
        "owner": {"address": "owner@example.invalid"},
        "second": {"address": "second@example.invalid", "archive_folder": "Filed"},
    }}))


def _filing(cfg: dict) -> tuple[FakeOutlookClient, object]:
    cfg["outlook"].update(move_to_archive=True, archive_folder=CHOSEN)
    item = _mail("kick@example.invalid", "Kickoff agenda")
    return FakeOutlookClient([item]), item


def _file(client: FakeOutlookClient, cfg: dict, item: object, folder: Path) -> dict:
    """A filing as the Archive sheet runs it: the save, then its follow-up, read as one document."""
    doc, saved = archive_sheet.save_mail(client, cfg, item, str(folder), None)
    return {**doc, **archive_sheet.follow_up(client, saved, steps=_NO_INDEX)}


def test_settings_saves_the_folder_blank_goes_back_to_archive_and_a_path_is_refused(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps({"outlook": {"category": "Mine", "move_to_archive": True}}),
                                          encoding="utf-8")
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        saved = c.post("/api/config", json={"outlook": {"archive_folder": "  Archivo "}}).json()["config"]["outlook"]
        assert (saved["archive_folder"], saved["category"], saved["move_to_archive"]) == (CHOSEN, "Mine", True)
        for bad in ({"archive_folder": "Old\\Mail"}, {"archive_folder": "x" * 256}, {"archive_folder": None}):
            assert c.post("/api/config", json={"outlook": bad}).status_code == 400
        assert config.load()["outlook"]["archive_folder"] == CHOSEN
        blank = c.post("/api/config", json={"outlook": {"archive_folder": "  "}}).json()["config"]["outlook"]
        assert blank["archive_folder"] == "Archive"


def test_the_sheet_moves_into_the_chosen_folder(cfg: dict, archive_root: Path) -> None:
    client, item = _filing(cfg)
    doc = _file(client, cfg, item, archive_root)
    assert doc["ok"] and client.moves == [(item.message_id, CHOSEN)]


def test_a_missing_chosen_folder_is_named_and_not_invented(cfg: dict, archive_root: Path) -> None:
    client, item = _filing(cfg)
    client.missing_folders = frozenset({CHOSEN})
    doc = _file(client, cfg, item, archive_root)
    assert doc["error"]["code"] == "no_archive_folder" and '"Archivo" folder' in doc["error"]["message"]
    assert client.moves == [] and CHOSEN not in client.folders


@pytest.mark.parametrize("store_alias, expected", [("second", "Filed"), (None, CHOSEN)])
def test_a_mailbox_that_names_its_own_folder_keeps_it(cfg: dict, archive_root: Path, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch, store_alias: str | None,
                                                      expected: str) -> None:
    _own_folder_registry(tmp_path, monkeypatch)
    client, item = _filing(cfg)
    client.store_alias = store_alias
    doc = _file(client, cfg, item, archive_root)
    assert doc["ok"] and client.moves == [(item.message_id, expected)]


def test_an_unusable_registry_or_an_unnamed_mailbox_moves_nothing(cfg: dict, archive_root: Path, tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    client, item = _filing(cfg)
    _registry(tmp_path, monkeypatch, "{not json")
    doc = _file(client, cfg, item, archive_root)
    assert doc["error"]["code"] == "move_failed" and "mailboxes.json" in doc["error"]["message"]

    _own_folder_registry(tmp_path, monkeypatch)

    def unreadable(_mailboxes: object) -> None:
        raise OSError("no StoreID")

    client.mailbox_of_store = unreadable  # type: ignore[method-assign]
    other = _mail("other@example.invalid", "Budget notes")
    client.folders = {None: [other]}
    doc = _file(client, cfg, other, archive_root)
    assert doc["error"]["code"] == "move_failed" and "which mailbox" in doc["error"]["message"]
    assert client.moves == []


def test_the_macros_file_verb_moves_into_the_chosen_folder(fake: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    config.save({"outlook": {"move_to_archive": True, "archive_folder": CHOSEN}})
    assert outlook.main(["file", "--entry-id", fake.item.EntryID, "--store-id", FAKE_STORE_ID,
                         "--folder", str(fake.root / "Project Alpha")]) == outlook.EXIT_OK
    saved, after = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert saved["ok"] and after["moved"] is True
    assert fake.client.moves == [(fake.item.message_id, CHOSEN)]


def test_the_macros_archive_window_moves_into_the_chosen_folder(fake: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = config.save({"outlook": {"move_to_archive": True, "archive_folder": CHOSEN}, "macro": {"prefer_window": True}})

    def window(doc: dict, on_file, find_folders, current_explorer=None, rank=None, progress=None) -> None:  # type: ignore[no-untyped-def]
        on_file(str(fake.root / "Project Alpha"), None, False, "auto")

    monkeypatch.setattr("src.archive_window.show_window", window)
    assert outlook.archive(cfg, fake.item.EntryID, FAKE_STORE_ID) == outlook.EXIT_OK
    assert fake.client.moves == [(fake.item.message_id, CHOSEN)] and fake.notices == []


def test_find_in_mailbox_names_a_folder_the_mailbox_has_none_of(fake: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    config.save({"outlook": {"archive_folder": CHOSEN}})
    fake.client.missing_folders = frozenset({CHOSEN})
    assert outlook.main(["show", "--message-id", "gone@example.invalid"]) == outlook.EXIT_REFUSED
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "not_in_mailbox" and 'no "Archivo" folder' in error["message"]


def test_the_batch_verbs_use_the_chosen_folder(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["archive_folder"] = CHOSEN
    filed, dropped = _mail("a@example.invalid", "Kickoff agenda"), _mail("b@example.invalid", "Newsletter")
    client = FakeOutlookClient([filed, dropped])
    applied = apply(client, cfg, [{"message_id": filed.message_id, "folder_path": str(archive_root)}])
    dismissed = dismiss(client, cfg, [dropped.message_id])
    assert applied["archive_folder"] == dismissed["archive_folder"] == CHOSEN
    assert client.moves == [(filed.message_id, CHOSEN), (dropped.message_id, CHOSEN)]
    undone = revert(client, cfg, [{"message_id": filed.message_id, "files": applied["results"][0]["files"]}])
    assert undone["results"][0]["moved_back"] and client.folders[CHOSEN] == [dropped]


def test_the_client_names_the_mailbox_whose_store_it_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    owner = mailboxes.Mailbox(alias="owner", address="owner@example.invalid", archive_folder="Filed")
    absent = mailboxes.Mailbox(alias="absent", address="absent@example.invalid", archive_folder="Other")

    def resolve(_namespace: object, mailbox: mailboxes.Mailbox) -> SimpleNamespace:
        if mailbox is absent:
            raise outlook_client.MailboxNotInOutlookError("no store")
        return SimpleNamespace(StoreID="S1")

    monkeypatch.setattr(outlook_client, "resolve_store", resolve)
    client = outlook_client.OutlookClient()
    monkeypatch.setattr(client, "_namespace", lambda: object())
    client._resolved_store = SimpleNamespace(StoreID="S1")
    assert client.mailbox_of_store([absent, owner]) is owner
    client._resolved_store = SimpleNamespace(StoreID="S2")
    assert client.mailbox_of_store([absent, owner]) is None
