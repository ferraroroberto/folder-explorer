"""The mover's guards, with every Windows call replaced: no test moves anything to the Recycle Bin."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Optional

import pytest

from src.reclaim import recycle, verify
from src.windows import desktop

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def no_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(path: str) -> tuple[str, str]:
        raise AssertionError("a test reached the shell")

    monkeypatch.setattr(recycle, "_recycle_one", never)


def _bin(monkeypatch: pytest.MonkeyPatch, used: Optional[int] = 0, off: Optional[bool] = False,
         limit: Optional[int] = 1000, size: Optional[int] = 10) -> None:
    monkeypatch.setattr(recycle, "bin_used", lambda path: used)
    monkeypatch.setattr(recycle, "bin_settings", lambda path: (off, limit))
    monkeypatch.setattr(recycle, "measure", lambda path, listings: size)


@pytest.mark.parametrize("facts,reason", [
    ({}, None),
    ({"used": None}, recycle.NO_BIN),
    ({"off": True}, recycle.BIN_OFF),
    ({"off": None}, recycle.BIN_UNKNOWN),
    ({"limit": None}, recycle.BIN_UNKNOWN),
    ({"size": None}, recycle.UNMEASURED),
    ({"size": 2000}, recycle.TOO_BIG),  # bigger than the bin: the shell would destroy it
    ({"used": 995, "size": 10}, recycle.TOO_BIG),  # would push older items out of the bin for good
])
def test_an_item_the_bin_would_not_keep_never_reaches_the_shell(facts: dict, reason: Optional[str], monkeypatch: pytest.MonkeyPatch) -> None:
    _bin(monkeypatch, **facts)
    assert recycle.blocked("Q:\\x", verify.Listings()) == reason


def _child(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], paths: list[str]) -> list[dict[str, str]]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"paths": paths})))
    assert recycle.main() == 0
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_the_child_stops_after_an_item_that_never_reached_the_bin(monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    _bin(monkeypatch)
    tried: list[str] = []

    def one(path: str) -> tuple[str, str]:
        tried.append(path)
        return (recycle.UNCONFIRMED, recycle.GONE_UNBINNED) if path == "Q:\\b" else (recycle.MOVED, "")

    monkeypatch.setattr(recycle, "_recycle_one", one)
    rows = _child(monkeypatch, capsys, ["Q:\\a", "Q:\\b", "Q:\\c"])
    assert [r["status"] for r in rows] == [recycle.MOVED, recycle.UNCONFIRMED, recycle.REFUSED]
    assert rows[2]["reason"] == recycle.SKIPPED and tried == ["Q:\\a", "Q:\\b"]


def test_the_child_answers_for_each_item_when_one_raises(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _bin(monkeypatch)

    def one(path: str) -> tuple[str, str]:
        if path == "Q:\\a":
            raise RuntimeError("shell")
        return recycle.MOVED, ""

    monkeypatch.setattr(recycle, "_recycle_one", one)
    assert [r["status"] for r in _child(monkeypatch, capsys, ["Q:\\a", "Q:\\b"])] == [recycle.FAILED, recycle.MOVED]


def test_an_item_the_child_never_answered_for_is_not_confirmed() -> None:
    out = json.dumps({"i": 0, "status": "moved", "reason": ""}) + "\nnoise\n"
    assert [r["status"] for r in recycle._answers(out.encode("utf-8"), 2)] == [recycle.MOVED, recycle.UNCONFIRMED]


def test_with_opening_off_no_child_is_started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "desktop_off", lambda: True)
    monkeypatch.setattr(recycle, "run_child", lambda *a, **k: pytest.fail("a child was started"))
    assert [r["status"] for r in recycle.move(["Q:\\a"])] == [recycle.REFUSED]
    assert recycle.move([]) == []


def test_the_size_is_the_logical_size_below_the_item_without_following_links(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.unit.reclaim.invented import Drive

    d = Drive()
    d.file("a/b/one.bin", 100, alloc=0)
    d.file("a/two.bin", 11)
    d.link("a/out")
    monkeypatch.setattr(recycle.os.path, "abspath", lambda p: p)
    listings = verify.Listings(d.list_dir)
    assert recycle.measure("Q:\\a", listings) == 111
    assert recycle.measure("Q:\\a\\two.bin", listings) == 11
    assert recycle.measure("Q:\\a\\gone", listings) is None


def test_only_the_mover_moves_and_only_the_move_calls_it() -> None:
    """The one module that may send a file to the Recycle Bin, and its one caller."""
    shell = re.compile(r"CLSID_FileOperation|SHFileOperation|send2trash|IFileOperation\b.*CoCreate|DeleteItem\(")
    callers = re.compile(r"recycle\.move\b|from src\.reclaim\.recycle import")
    sources = [p for folder in ("src", "app", "scripts") for p in (ROOT / folder).rglob("*.py")]
    movers = sorted(p.relative_to(ROOT).as_posix() for p in sources if shell.search(p.read_text(encoding="utf-8")))
    assert movers == ["src/reclaim/recycle.py"]
    used = sorted(p.relative_to(ROOT).as_posix() for p in sources if callers.search(p.read_text(encoding="utf-8")))
    assert used == ["src/reclaim/move.py"]
