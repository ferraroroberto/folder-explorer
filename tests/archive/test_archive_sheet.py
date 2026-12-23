"""The Archive sheet's steps over a fake Outlook client: what it suggests and why, and filing (invented data only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.email.archiver import archive_sheet
from src.email.archiver.archive_sheet import (
    ERR_ALREADY,
    ERR_NO_ROOT,
    ERR_OUTSIDE,
    SheetError,
)
from src.email.index.repository import open_index
from src.windows.explorer_window import ExplorerUnavailableError
from tests.archive.batch_support import (  # noqa: F401
    FakeOutlookClient,
    _index_archived_file,
    _mail,
    _seed_index,
    archive_root,
    cfg,
)


def _client_with(subject: str, sender: str = "lead@example.invalid") -> tuple[FakeOutlookClient, object]:
    item = _mail("kick@example.invalid", subject, sender=sender)
    return FakeOutlookClient([item]), item


# Every step after the save but the indexer, which would start a real child here.
_NO_INDEX = tuple(s for s in archive_sheet.FOLLOW_UP_STEPS if s.name != "index")


def _file(client: FakeOutlookClient, cfg: dict, item: object, folder: str, category: str | None,
          duplicate: bool = False, date_prefix: str = "auto") -> dict:
    """A filing as a caller runs it: the save, then its follow-up, read as one document."""
    doc, saved = archive_sheet.save_mail(client, cfg, item, folder, category, duplicate, date_prefix)
    return {**doc, **archive_sheet.follow_up(client, saved, steps=_NO_INDEX)}


def test_the_save_writes_the_mail_and_leaves_tagging_and_indexing_to_the_follow_up(
        cfg: dict, archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg["outlook"]["add_category"] = True
    spawned: list[tuple[str, str]] = []
    monkeypatch.setattr("src.email.index.indexer.spawn", lambda trigger, scope: spawned.append((trigger, scope)))
    client, item = _client_with("Kickoff agenda")
    doc, saved = archive_sheet.save_mail(client, cfg, item, str(archive_root), "Filed")
    assert doc["ok"] and Path(doc["files"][0]).is_file()
    assert item.Categories == "" and spawned == [], "nothing after the save runs while the user waits"
    after = archive_sheet.follow_up(client, saved)
    assert after == {"ok": True, "error": None, "categorized": True, "moved": False, "indexing": True}
    assert item.Categories == "Filed" and spawned == [("archive", saved.folder_path)]


def test_every_step_after_the_save_runs_and_each_failure_is_reported(
        cfg: dict, archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg["outlook"]["add_category"] = True

    def no_child(trigger: str, scope: str) -> None:
        raise OSError("no process")

    monkeypatch.setattr("src.email.index.indexer.spawn", no_child)
    client, item = _client_with("No tag, no index")
    client.category_should_fail = True
    _, saved = archive_sheet.save_mail(client, cfg, item, str(archive_root), "Filed")
    after = archive_sheet.follow_up(client, saved)
    assert not after["ok"] and not after["categorized"] and not after["indexing"]
    assert after["error"]["code"] == "category_failed"
    assert "category" in after["error"]["message"] and "indexing" in after["error"]["message"]


def test_a_save_outlook_reports_but_that_left_no_file_is_a_failure_and_records_nothing(
        cfg: dict, archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, item = _client_with("Vanished")
    monkeypatch.setattr(item, "SaveAs", lambda path, fmt: None)
    with pytest.raises(SheetError) as refused:
        archive_sheet.save_mail(client, cfg, item, str(archive_root), None)
    assert refused.value.code == "archive_failed" and "isn't there" in str(refused.value)
    conn = open_index(cfg)
    try:
        assert conn.execute("SELECT COUNT(*) FROM emails WHERE message_id = ?", ("kick@example.invalid",)).fetchone()[0] == 0
    finally:
        conn.close()


def test_suggest_ranks_the_thread_folder_first_and_says_why(cfg: dict, archive_root: Path) -> None:
    _seed_index(cfg, archive_root, {"Project Alpha": ["Kickoff agenda", "Budget notes"], "Internal": ["Team agenda"]})
    (archive_root / "Project Alpha").mkdir()
    client, item = _client_with("Kickoff agenda", sender="sender@example.invalid")
    doc = archive_sheet.suggest(client, cfg, item, "Inbox")
    assert doc["ok"] and doc["mail"]["subject"] == "Kickoff agenda" and doc["mail"]["where"] == "Inbox"
    first = doc["suggestions"][0]
    assert first["folder_path"] == str(archive_root / "Project Alpha")
    assert [c["label"] for c in first["why"]] == ["Same subject", "Sender"]
    assert first["note"] == "This conversation is filed here"
    assert first["saved_as"] == {"auto": "001 - Kickoff agenda.msg", "on": "2026-03-14 - 001 - Kickoff agenda.msg",
                                 "off": "001 - Kickoff agenda.msg"}
    assert 0 < first["score"] <= 1 and first["similar"] >= 1 and first["example"] in {"Kickoff agenda", "Budget notes"}
    assert first["display_name"] == "archive\\Project Alpha"
    assert doc["mail"]["preview"].startswith("synthetic body")
    assert doc["already_archived"] is None and doc["roots"] == [str(archive_root.resolve())]


def test_suggest_reports_a_mail_already_filed(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Filed before")
    filed = archive_root / "Done" / "001 - Filed before.msg"
    filed.parent.mkdir()
    filed.write_text("synthetic", encoding="utf-8")
    _index_archived_file(cfg, {"files": [str(filed)]}, message_id="kick@example.invalid", subject="Filed before")
    assert archive_sheet.suggest(client, cfg, item)["already_archived"] == str(filed)


def test_no_mounted_email_folder_is_its_own_error(cfg: dict, tmp_path: Path) -> None:
    cfg["email"]["roots"] = [str(tmp_path / "not-mounted")]
    client, item = _client_with("Anything")
    with pytest.raises(SheetError) as exc:
        archive_sheet.suggest(client, cfg, item)
    assert exc.value.code == ERR_NO_ROOT and "No archive root is mounted" in str(exc.value)


def test_filing_saves_the_mail_and_tags_it_without_moving_it(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["add_category"] = True
    client, item = _client_with("Kickoff agenda")
    dest = archive_root / "Project Alpha" / "2026"
    doc = _file(client, cfg, item, str(dest), "Filed")
    assert doc["ok"] and doc["categorized"] and item.Categories == "Filed"
    assert Path(doc["files"][0]).name == "001 - Kickoff agenda.msg" and Path(doc["files"][0]).is_file()
    assert client.moves == [] and client.folders[None] == [item]


def test_with_the_move_setting_on_the_follow_up_moves_the_mail_to_the_archive_folder_after_tagging_it(
        cfg: dict, archive_root: Path) -> None:
    cfg["outlook"].update(add_category=True, move_to_archive=True, archive_folder="Filed away")
    client, item = _client_with("Kickoff agenda")
    doc, saved = archive_sheet.save_mail(client, cfg, item, str(archive_root / "Project Alpha"), "Filed")
    assert client.moves == [] and client.folders[None] == [item], "nothing moves while the user waits"
    after = archive_sheet.follow_up(client, saved, steps=_NO_INDEX)
    assert after == {"ok": True, "error": None, "categorized": True, "moved": True}
    assert client.moves == [(item.message_id, "Filed away")] and client.folders[None] == []
    assert item.Categories == "Filed" and Path(doc["files"][0]).is_file()


def test_a_filed_sent_item_stays_in_sent_items_like_the_apply_verb_leaves_it(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["move_to_archive"] = True
    client, item = _client_with("Kickoff agenda")
    client.folders = {"Sent Items": [item]}
    doc = _file(client, cfg, item, str(archive_root / "Project Alpha"), None)
    assert doc["ok"] and doc["moved"] is False and Path(doc["files"][0]).is_file()
    assert client.moves == [] and client.folders["Sent Items"] == [item]


def test_a_mail_whose_folder_outlook_will_not_name_is_not_moved_and_says_so(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["move_to_archive"] = True
    client, item = _client_with("Kickoff agenda")
    client.sent_check_unknown = True
    doc = _file(client, cfg, item, str(archive_root / "Project Alpha"), None)
    assert not doc["ok"] and doc["moved"] is False and doc["error"]["code"] == "move_failed"
    assert "which folder" in doc["error"]["message"] and Path(doc["files"][0]).is_file()
    assert client.moves == [] and client.folders[None] == [item]


def test_a_mailbox_with_no_archive_folder_gets_its_own_outcome_and_the_mail_stays_put(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"].update(add_category=True, move_to_archive=True)
    client, item = _client_with("Kickoff agenda")
    client.missing_folders = frozenset({"Archive"})
    doc = _file(client, cfg, item, str(archive_root / "Project Alpha"), "Filed")
    assert not doc["ok"] and doc["moved"] is False and doc["categorized"], "the other steps still ran"
    assert doc["error"]["code"] == "no_archive_folder" and '"Archive" folder' in doc["error"]["message"]
    assert Path(doc["files"][0]).is_file(), "the save stands"
    assert client.moves == [] and client.folders[None] == [item] and "Archive" not in client.folders, "no folder was invented"


def test_the_move_goes_through_the_client_of_the_mails_own_store(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["move_to_archive"] = True
    default_store, item = _client_with("Kickoff agenda")
    own_store = FakeOutlookClient([item])
    default_store.for_store_of = lambda mail: own_store  # type: ignore[method-assign]
    default_store.folders = {None: []}
    doc = _file(default_store, cfg, item, str(archive_root / "Project Alpha"), None)
    assert doc["ok"] and doc["moved"] is True
    assert own_store.moves == [(item.message_id, "Archive")] and default_store.moves == []


def test_a_mail_whose_mailbox_outlook_will_not_name_is_not_moved_and_says_so(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["move_to_archive"] = True
    client, item = _client_with("Kickoff agenda")
    client.store_unknown = True
    doc = _file(client, cfg, item, str(archive_root / "Project Alpha"), None)
    assert not doc["ok"] and doc["moved"] is False and doc["error"]["code"] == "move_failed"
    assert "which mailbox" in doc["error"]["message"] and client.moves == []


def test_a_failed_save_moves_nothing_even_with_the_move_setting_on(cfg: dict, archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg["outlook"]["move_to_archive"] = True
    client, item = _client_with("Vanished")
    monkeypatch.setattr(item, "SaveAs", lambda path, fmt: None)
    with pytest.raises(SheetError):
        archive_sheet.save_mail(client, cfg, item, str(archive_root), None)
    assert client.moves == [] and client.folders[None] == [item]


def test_with_the_move_setting_off_the_mail_stays_where_it_is(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Kickoff agenda")
    doc = _file(client, cfg, item, str(archive_root / "Project Alpha"), None)
    assert doc["ok"] and doc["moved"] is False
    assert client.moves == [] and client.folders[None] == [item]


def test_a_move_outlook_refuses_is_reported_and_the_file_and_the_other_steps_stay(
        cfg: dict, archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg["outlook"].update(add_category=True, move_to_archive=True)
    spawned: list[tuple[str, str]] = []
    monkeypatch.setattr("src.email.index.indexer.spawn", lambda trigger, scope: spawned.append((trigger, scope)))
    client, item = _client_with("Kickoff agenda")
    client.move_should_fail = True
    doc, saved = archive_sheet.save_mail(client, cfg, item, str(archive_root / "Project Alpha"), "Filed")
    after = archive_sheet.follow_up(client, saved)
    assert not after["ok"] and after["moved"] is False
    assert after["categorized"] and after["indexing"] and spawned, "a failed move does not stop the steps after it"
    assert after["error"]["code"] == "move_failed" and "still where it was" in after["error"]["message"]
    assert "the store refused the move" in after["error"]["message"]
    assert Path(doc["files"][0]).is_file() and client.folders[None] == [item]


def test_with_the_switch_off_the_document_offers_no_category_and_filing_stamps_none(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Kickoff agenda")
    doc = archive_sheet.suggest(client, cfg, item, "Inbox")
    assert doc["add_category"] is False and doc["category"] == ""
    # An older window or page still sends the category it was once offered: the server stamps nothing.
    filed = _file(client, cfg, item, str(archive_root), "Filed by batch")
    assert filed["ok"] and filed["category"] == "" and not filed["categorized"] and item.Categories == ""


def test_with_the_switch_on_the_document_offers_the_configured_category(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["add_category"] = True
    client, item = _client_with("Kickoff agenda")
    doc = archive_sheet.suggest(client, cfg, item, "Inbox")
    assert doc["add_category"] is True and doc["category"] == "Filed by batch"
    filed = _file(client, cfg, item, str(archive_root), doc["category"])
    assert filed["categorized"] and item.Categories == "Filed by batch"


def test_filing_with_no_category_leaves_the_mail_untagged(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Untagged")
    doc = _file(client, cfg, item, str(archive_root), None)
    assert doc["ok"] and not doc["categorized"] and item.Categories == ""


def test_a_folder_outside_the_email_folders_is_refused_before_anything_is_written(cfg: dict, tmp_path: Path) -> None:
    client, item = _client_with("Elsewhere")
    outside = tmp_path / "elsewhere"
    with pytest.raises(SheetError) as exc:
        _file(client, cfg, item, str(outside), "Filed")
    assert exc.value.code == ERR_OUTSIDE and not outside.exists() and item.saved_as == []


def test_a_mail_already_filed_is_not_filed_twice(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Twice")
    first = _file(client, cfg, item, str(archive_root), None)
    _index_archived_file(cfg, first, message_id="kick@example.invalid", subject="Twice")
    with pytest.raises(SheetError) as exc:
        _file(client, cfg, item, str(archive_root), None)
    assert exc.value.code == ERR_ALREADY and "001 - Twice.msg" in str(exc.value)


def test_a_mail_filed_a_moment_ago_is_flagged_already_archived_with_no_scan_between(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Just filed")
    first = _file(client, cfg, item, str(archive_root), None)
    assert archive_sheet.suggest(client, cfg, item)["already_archived"] == first["files"][0]
    with pytest.raises(SheetError) as exc:
        _file(client, cfg, item, str(archive_root), None)
    assert exc.value.code == ERR_ALREADY


def test_the_row_written_at_filing_carries_the_ids_the_lookup_uses(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Row check", sender="lead@example.invalid")
    doc = _file(client, cfg, item, str(archive_root), None)
    conn = open_index(cfg)
    try:
        rows = conn.execute("SELECT file_path, folder_path, filename, subject, sender, message_id, to_addrs "
                            "FROM emails").fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    row = rows[0]
    assert row["file_path"] == doc["files"][0] and row["filename"] == "001 - Row check.msg"
    assert row["folder_path"] == str(archive_root.resolve())
    assert (row["subject"], row["sender"], row["message_id"]) == ("Row check", "lead@example.invalid", "kick@example.invalid")
    # Left unset so the email stage reads the file once and fills the rest.
    assert row["to_addrs"] is None


def test_the_email_stage_completes_the_row_filing_wrote_instead_of_adding_another(cfg: dict, archive_root: Path) -> None:
    from src.email.index.manifest import Manifest, MsgFile
    from src.email.index.stage import Stage

    client, item = _client_with("Stage meets row")
    doc = _file(client, cfg, item, str(archive_root), None)
    path = doc["files"][0]
    facts = {"subject": "Stage meets row", "sender": "lead@example.invalid", "recipients": "to@example.invalid",
             "to_addrs": "to@example.invalid", "cc_addrs": "", "date_sent": "", "body_preview": "x", "flag_status": 0,
             "message_id": "kick@example.invalid", "attachment_names": "", "has_attachments": 0}
    st = Path(path).stat()
    conn = open_index(cfg)
    try:
        counts = Stage(conn, None, lambda p, n: facts).run([Manifest(str(archive_root), [MsgFile(path, st.st_size, int(st.st_mtime), False)], True)])
        conn.commit()
        rows = conn.execute("SELECT file_path, to_addrs FROM emails").fetchall()
    finally:
        conn.close()
    assert counts.changed == 1 and counts.new == 0
    assert [(r["file_path"], r["to_addrs"]) for r in rows] == [(path, "to@example.invalid")]


def test_an_explicit_duplicate_files_a_numbered_second_copy_and_overwrites_nothing(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Twice")
    first = _file(client, cfg, item, str(archive_root), None)
    _index_archived_file(cfg, first, message_id="kick@example.invalid", subject="Twice")
    first_bytes = Path(first["files"][0]).read_bytes()
    other = archive_root / "Elsewhere"
    copy = _file(client, cfg, item, str(other), None, duplicate=True)
    again = _file(client, cfg, item, str(archive_root), None, duplicate=True)
    assert copy["ok"] and Path(copy["files"][0]).name == "001 - Twice.msg" and Path(copy["files"][0]).parent == other.resolve()
    assert Path(again["files"][0]).name == "002 - Twice.msg" and Path(first["files"][0]).read_bytes() == first_bytes
    _index_archived_file(cfg, copy, message_id="kick@example.invalid", subject="Twice")
    _index_archived_file(cfg, again, message_id="kick@example.invalid", subject="Twice")
    conn = open_index(cfg)
    try:
        rows = conn.execute("SELECT file_path FROM emails WHERE message_id = ?", ("kick@example.invalid",)).fetchall()
    finally:
        conn.close()
    assert len(rows) == 3
    assert archive_sheet.suggest(client, cfg, item)["already_archived"] in {r["file_path"] for r in rows}


def test_a_category_outlook_refuses_still_reports_the_files(cfg: dict, archive_root: Path) -> None:
    cfg["outlook"]["add_category"] = True
    client, item = _client_with("No tag")
    client.category_should_fail = True
    doc = _file(client, cfg, item, str(archive_root), "Filed")
    assert not doc["ok"] and doc["error"]["code"] == "category_failed" and Path(doc["files"][0]).is_file()


def test_a_folder_offered_on_topic_alone_says_so_with_its_count_and_an_example(cfg: dict, archive_root: Path) -> None:
    _seed_index(cfg, archive_root, {"Gardening": ["Tulip bulbs order", "Tulip bulbs delivery"]})
    client, item = _client_with("Tulip bulbs invoice", sender="nobody@example.invalid")
    first = archive_sheet.suggest(client, cfg, item)["suggestions"][0]
    assert [c["label"] for c in first["why"]] == ["Topic"] and first["note"] == ""
    assert first["similar"] == 2 and first["example"].startswith("Tulip bulbs")


@pytest.mark.parametrize("choice, name", [("on", "2026-03-14 - 001 - Dated.msg"), ("off", "001 - Dated.msg")])
def test_the_date_prefix_choice_names_the_filed_mail(cfg: dict, archive_root: Path, choice: str, name: str) -> None:
    client, item = _client_with("Dated")
    doc = _file(client, cfg, item, str(archive_root), None, date_prefix=choice)
    assert Path(doc["files"][0]).name == name


def test_an_unknown_date_prefix_choice_writes_nothing(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Dated")
    with pytest.raises(ValueError):
        _file(client, cfg, item, str(archive_root), None, date_prefix="sometimes")
    assert item.saved_as == []


def test_reopening_a_filed_mail_offers_its_folder_as_the_same_email(cfg: dict, archive_root: Path) -> None:
    """File, index the copy as the email stage would, reopen: already archived, and its folder leads at 100%."""
    _seed_index(cfg, archive_root, {"Elsewhere": ["Quarterly figures draft"]})
    client, item = _client_with("Quarterly figures")
    filed = _file(client, cfg, item, str(archive_root / "Finance"), None)
    _index_archived_file(cfg, filed, message_id="kick@example.invalid", subject="Quarterly figures")

    doc = archive_sheet.suggest(client, cfg, item)

    first = doc["suggestions"][0]
    assert doc["already_archived"] == filed["files"][0]
    assert Path(first["folder_path"]) == Path(filed["folder_path"]) and first["score"] == 1.0
    assert [c["label"] for c in first["why"]][:2] == ["Same email", "Same subject"]
    assert first["note"] == "This email is already filed here" and first["example"] == "Quarterly figures"


def test_another_mail_with_the_same_subject_is_only_the_same_subject(cfg: dict, archive_root: Path) -> None:
    client, item = _client_with("Quarterly figures")
    filed = _file(client, cfg, item, str(archive_root / "Finance"), None)
    _index_archived_file(cfg, filed, message_id="other@example.invalid", subject="Quarterly figures")

    doc = archive_sheet.suggest(client, cfg, item)

    first = doc["suggestions"][0]
    assert doc["already_archived"] is None and first["score"] < 1.0
    assert [c["label"] for c in first["why"]][0] == "Same subject" and first["note"] == "This conversation is filed here"


# ---------------------------------------------------------------- the folder open in File Explorer

def test_the_explorer_folder_inside_the_email_folders_is_offered(cfg: dict, archive_root: Path) -> None:
    (archive_root / "Project Alpha").mkdir()
    doc = archive_sheet.explorer_folder(cfg, lambda: str(archive_root / "Project Alpha"))
    assert doc == {"ok": True, "folder_path": str((archive_root / "Project Alpha").resolve())}


def test_no_explorer_folder_open_and_an_unreadable_shell_are_different_errors(cfg: dict) -> None:
    with pytest.raises(SheetError) as nothing:
        archive_sheet.explorer_folder(cfg, lambda: None)
    assert nothing.value.code == archive_sheet.ERR_NO_EXPLORER

    def unreachable() -> str:
        raise ExplorerUnavailableError("COM server unavailable")

    with pytest.raises(SheetError) as cannot:
        archive_sheet.explorer_folder(cfg, unreachable)
    assert cannot.value.code == archive_sheet.ERR_EXPLORER_UNAVAILABLE
    assert str(nothing.value) != str(cannot.value)
    assert str(cannot.value).startswith("Cannot read Explorer windows") and str(nothing.value).startswith("No Explorer folder")


def test_an_explorer_folder_outside_the_email_folders_is_refused_like_any_other(cfg: dict, tmp_path: Path) -> None:
    elsewhere = tmp_path / "Elsewhere"
    elsewhere.mkdir()
    with pytest.raises(SheetError) as refused:
        archive_sheet.explorer_folder(cfg, lambda: str(elsewhere))
    assert refused.value.code == ERR_OUTSIDE


def test_the_explorer_folder_asks_the_shell_module_by_default(cfg: dict, archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive_sheet, "get_current_explorer_folder", lambda: str(archive_root))
    assert archive_sheet.explorer_folder(cfg)["folder_path"] == str(archive_root.resolve())
