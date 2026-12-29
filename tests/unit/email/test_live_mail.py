"""The live mail index: what a pass stores, drops and records, over invented mail and a fake Outlook."""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from src.email.index.mailboxes import Mailbox
from src.email.live import live_index, live_pass, live_schedule
from src.email.live.live_index import LiveIndex, freshness
from src.email.live.live_pass import LivePass
from src.email.search.search import EmailIndex, open_ro
from src.outlook import live as outlook_live
from src.outlook import process
from src.outlook.live import INBOX, SENT, ListingIncomplete, LiveRef, LiveSource
from src.windows import child
from tests.conftest import write_config

BOX = Mailbox(alias="garden", synthesized=True)
NOW = 1_800_000_000.0


class FakeMailbox:
    """An invented mailbox: ``folders[folder][entry_id] = (modified, received, body)``."""

    def __init__(self) -> None:
        self.folders: dict[str, dict[str, tuple[float, float, str]]] = {INBOX: {}, SENT: {}}
        self.broken: set[str] = set()
        self.reads: list[str] = []

    def put(self, folder: str, entry_id: str, body: str, received: float = 1.0, modified: float = 1.0) -> None:
        self.folders[folder][entry_id] = (modified, received, body)

    def listing(self, folder: str) -> list[LiveRef]:
        if folder in self.broken:
            raise ListingIncomplete("1 of 2 rows")
        return [LiveRef(e, m, r) for e, (m, r, _) in self.folders[folder].items()]

    def read(self, entry_id: str, preview_chars: int) -> dict[str, Any]:
        self.reads.append(entry_id)
        body = next(f[entry_id][2] for f in self.folders.values() if entry_id in f)
        return {"subject": "About " + entry_id, "sender": "Ana Lopez <ana@example.com>", "recipients": "leo@example.org",
                "to_addrs": "leo@example.org", "cc_addrs": "", "date_sent": "2026-01-02T03:04:05+00:00",
                "body_preview": body[:preview_chars], "flag_status": 0, "message_id": entry_id + "@example.com",
                "attachment_names": "", "has_attachments": 0, "size": 10}


@pytest.fixture()
def path(tmp_path: Path) -> Path:
    return tmp_path / "live.sqlite3"


def _pass(path: Path, box: FakeMailbox, now: float = NOW, budget_s: float = 10.0, tick: float = 0.0) -> live_pass.PassCounts:
    clock = SimpleNamespace(at=0.0)

    def read_clock() -> float:
        clock.at += tick
        return clock.at

    index = LiveIndex(path)
    try:
        return LivePass(index, lambda _: box, budget_s, read_clock, lambda: now).run([BOX])
    finally:
        index.close()


def _found(path: Path, words: str) -> list[str]:
    conn = open_ro(path)
    try:
        return [h["message_id"] for h in EmailIndex(conn).search(words)["hits"] if h["tier"] == "exact"]
    finally:
        conn.close()


def test_a_mail_is_found_once_it_arrives_and_gone_once_it_leaves(path: Path) -> None:
    box = FakeMailbox()
    box.put(INBOX, "m1", "the greenhouse quotation")
    box.put(SENT, "m2", "the orchard invoice")
    assert _pass(path, box).read == 2
    assert _found(path, "greenhouse") == ["m1@example.com"] and _found(path, "in:sent orchard") == ["m2@example.com"]
    del box.folders[INBOX]["m1"]
    counts = _pass(path, box)
    assert (counts.dropped, counts.read) == (1, 0)
    assert _found(path, "greenhouse") == [] and _found(path, "orchard") == ["m2@example.com"]


def test_a_dropped_mails_text_is_gone_from_the_files(path: Path) -> None:
    box = FakeMailbox()
    for n in range(40):
        box.put(INBOX, "keep%d" % n, "an ordinary note")
    box.put(INBOX, "m1", "zanzibarquokka")
    _pass(path, box)
    files = [path, path.with_name(path.name + "-wal")]
    del box.folders[INBOX]["m1"]
    _pass(path, box)
    assert not any(b"zanzibarquokka" in f.read_bytes() for f in files if f.exists())


def test_only_the_first_500_characters_are_stored(path: Path) -> None:
    box = FakeMailbox()
    box.put(INBOX, "m1", "x" * 499 + "y" + "z" * 300)
    _pass(path, box)
    conn = open_ro(path)
    [stored] = conn.execute("SELECT body_preview FROM emails").fetchone()
    conn.close()
    assert stored == "x" * 499 + "y"


def test_an_unchanged_mail_is_never_read_again_and_a_changed_one_is(path: Path) -> None:
    box = FakeMailbox()
    box.put(INBOX, "m1", "first")
    box.put(INBOX, "m2", "second")
    _pass(path, box)
    box.reads.clear()
    _pass(path, box)
    assert box.reads == []
    box.put(INBOX, "m2", "rewritten", modified=2.0)
    _pass(path, box)
    assert box.reads == ["m2"] and _found(path, "rewritten") == ["m2@example.com"] and _found(path, "second") == []


def test_a_folder_that_will_not_list_keeps_its_mail_and_stops_being_fresh(path: Path) -> None:
    box = FakeMailbox()
    box.put(INBOX, "m1", "greenhouse")
    _pass(path, box)
    assert freshness(path, NOW + 60).fresh
    box.broken.add(INBOX)
    del box.folders[INBOX]["m1"]
    counts = _pass(path, box, now=NOW + 300)
    assert (counts.dropped, counts.folders_failed) == (0, 1) and _found(path, "greenhouse") == ["m1@example.com"]
    seen = freshness(path, NOW + 301)
    states = {f["folder"]: (f["state"], f["fresh"]) for f in seen.folders}
    assert not seen.fresh and states == {INBOX: ("failed", False), SENT: ("ok", True)}


def test_a_short_budget_reads_the_newest_mail_of_any_folder_first(path: Path) -> None:
    box = FakeMailbox()
    for n in range(5):
        box.put(SENT, "s%d" % n, "old", received=float(n))
    box.put(INBOX, "new", "just in", received=99.0)
    counts = _pass(path, box, budget_s=2.5, tick=1.0)
    assert box.reads == ["new", "s4"] and counts.pending == 4 and freshness(path, NOW).pending == 4
    _pass(path, box)
    assert freshness(path, NOW).pending == 0


def test_a_mailbox_no_longer_set_up_is_dropped(path: Path) -> None:
    box = FakeMailbox()
    box.put(INBOX, "m1", "greenhouse")
    _pass(path, box)
    index = LiveIndex(path)
    LivePass(index, lambda _: FakeMailbox()).run([Mailbox(alias="other")])
    index.close()
    assert _found(path, "greenhouse") == [] and {f["mailbox"] for f in freshness(path).folders} == {"other"}


# ------------------------------------------------------------ the Outlook side


class _Table:
    def __init__(self, rows: list[tuple[Any, ...]], counted: int) -> None:
        self.rows, self.counted = rows, counted
        self.Columns = SimpleNamespace(RemoveAll=lambda: None, Add=lambda _name: None)

    @property
    def EndOfTable(self) -> bool:  # noqa: N802 -- Outlook's name
        return not self.rows

    def GetRowCount(self) -> int:  # noqa: N802
        return self.counted

    def GetArray(self, _n: int) -> list[tuple[Any, ...]]:  # noqa: N802
        out, self.rows = self.rows, []
        return out


def _source(monkeypatch: pytest.MonkeyPatch, table: Optional[_Table] = None, item: Any = None) -> LiveSource:
    store = SimpleNamespace(StoreID="s", GetDefaultFolder=lambda _k: SimpleNamespace(GetTable=lambda: table))
    monkeypatch.setattr(outlook_live, "resolve_store", lambda _ns, _box: store)
    return LiveSource(SimpleNamespace(GetItemFromID=lambda _e, _s: item), BOX)


def test_the_listing_keeps_mails_only_and_refuses_to_come_up_short(monkeypatch: pytest.MonkeyPatch) -> None:
    at = datetime(1970, 1, 1, 0, 1)
    rows = [("a", "IPM.Note", at, at), ("b", "IPM.Schedule.Meeting.Request", at, at), ("c", "IPM.Note.SMIME", None, at)]
    assert _source(monkeypatch, _Table(rows, 3)).listing(INBOX) == [LiveRef("a", 60.0, 60.0), LiveRef("c", 0.0, 60.0)]
    with pytest.raises(ListingIncomplete):
        _source(monkeypatch, _Table(rows, 4)).listing(INBOX)


def test_reading_a_mail_never_asks_the_address_book(monkeypatch: pytest.MonkeyPatch) -> None:
    def prompt() -> None:
        pytest.fail("GetExchangeUser can raise a security prompt nobody sees")

    entry = SimpleNamespace(GetExchangeUser=prompt)
    addresses = SimpleNamespace(GetProperty=lambda tag: "leo@example.org" if tag.endswith("39FE001F") else None)
    people = [SimpleNamespace(Type=kind, Name=name, PropertyAccessor=addresses, AddressEntry=entry)
              for kind, name in ((1, "Leo"), (2, "Mia"))]
    item = SimpleNamespace(
        Subject="RE: Beds", Body="b" * 600, Size=9, SenderName="Ana", SenderEmailType="EX", SenderEmailAddress="/o=x",
        Sender=entry, SentOn=datetime(2026, 1, 2, 3, 4, 5), Attachments=SimpleNamespace(Count=0),
        PropertyAccessor=SimpleNamespace(GetProperty=lambda tag: "ana@example.com" if tag.endswith("5D01001F") else None),
        Recipients=SimpleNamespace(Count=2, Item=lambda n: people[n - 1]))
    facts = _source(monkeypatch, item=item).read("a", 500)
    assert (facts["sender"], facts["to_addrs"], facts["cc_addrs"]) == (
        "Ana <ana@example.com>", "Leo <leo@example.org>", "Mia <leo@example.org>")
    assert len(facts["body_preview"]) == 500 and facts["subject"] == "Beds"


# ------------------------------------------------------------------ the timer


def test_the_timer_waits_for_another_outlook_call_and_survives_a_hung_one(
        isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_config(isolated, roots=[], email={"roots": [str(isolated)]})
    ran: list[list[str]] = []
    busy = [True, False]

    def hang(cmd: list[str], timeout: float) -> None:
        ran.append(cmd[1:])
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(child, "run_child", hang)
    timer = live_schedule.LiveSchedule(lambda: busy.pop(0))
    assert timer.tick() == live_schedule.BUSY_RETRY_S and ran == []
    assert timer.tick() == live_schedule.EVERY_S and ran == [["-m", "app.cli", "email", "live"]]


def test_switching_the_live_index_off_empties_it(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    box = FakeMailbox()
    box.put(INBOX, "m1", "greenhouse")
    path = live_index.live_path()
    _pass(path, box)
    monkeypatch.setattr(child, "run_child", lambda *_a: pytest.fail("no pass may start"))
    write_config(isolated, roots=[], email={"roots": [str(isolated)]})
    monkeypatch.setenv(process.OUTLOOK_ENV, "off")
    live_schedule.LiveSchedule(lambda: False).tick()
    assert _found(path, "greenhouse") == ["m1@example.com"]
    monkeypatch.delenv(process.OUTLOOK_ENV)
    write_config(isolated, roots=[], email={"roots": [str(isolated)], "live": False})
    live_schedule.LiveSchedule(lambda: False).tick()
    assert _found(path, "greenhouse") == []


def test_a_pass_without_outlook_reads_nothing_and_says_so(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process, "get_active_application", lambda: None)
    assert live_pass.run() is None
    seen = freshness(live_index.live_path())
    assert not seen.listed and {f["state"] for f in seen.folders} == {live_index.OUTLOOK_OFF}
