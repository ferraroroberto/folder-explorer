"""The reader on real temp files: the two hashes, which file is which, the hold; and that nothing else here reads."""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

import pytest

from src.duplicates import hasher
from src.reclaim import verify

ROOT = Path(__file__).resolve().parents[2]
MB = hasher.PARTIAL_BYTES


def _write(path: Path, content: bytes) -> str:
    path.write_bytes(content)
    return str(path)


def test_the_partial_hash_is_the_two_ends_and_the_full_hash_every_byte(tmp_path: Path) -> None:
    content = b"a" * MB + b"middle" + b"z" * MB
    heard: list[int] = []
    with hasher.opened(_write(tmp_path / "one.bin", content)) as f:
        assert f.size == len(content)
        assert f.partial() == hashlib.sha256(content[:MB] + content[-MB:]).hexdigest()
        assert f.full(heard.append) == hashlib.sha256(content).hexdigest()
    assert sum(heard) == len(content)
    with hasher.opened(_write(tmp_path / "small.bin", b"tiny")) as f:
        assert f.partial() == f.full() == hashlib.sha256(b"tiny").hexdigest()


def test_a_hard_link_is_the_same_file_and_a_copy_is_not(tmp_path: Path) -> None:
    one = _write(tmp_path / "one.bin", b"same")
    two = _write(tmp_path / "two.bin", b"same")
    os.link(one, tmp_path / "link.bin")
    with hasher.opened(one) as a, hasher.opened(two) as b, hasher.opened(str(tmp_path / "link.bin")) as c:
        assert a.identity == c.identity != b.identity
        assert (a.links, b.links) == (2, 1)


def test_a_file_that_is_gone_is_refused(tmp_path: Path) -> None:
    with pytest.raises(verify.Refused, match=verify.GONE), hasher.opened(str(tmp_path / "nothing.bin")):
        pass


def test_a_file_that_grew_shorter_while_open_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "one.bin", b"x" * 100)
    with hasher.opened(path) as f:
        os.truncate(path, 10)
        with pytest.raises(verify.Refused, match=hasher.CHANGED):
            f.full()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows share modes")
def test_a_held_file_cannot_be_deleted_renamed_or_written(tmp_path: Path) -> None:
    folder = tmp_path / "kept"
    folder.mkdir()
    path = _write(folder / "one.bin", b"keep me")
    with hasher.opened(path, keep=True):
        for attempt in (lambda: os.remove(path), lambda: os.rename(path, path + ".moved"),
                        lambda: os.rename(folder, str(folder) + "-away"), lambda: open(path, "r+b")):
            with pytest.raises(OSError):
                attempt()
        assert Path(path).read_bytes() == b"keep me"
    os.remove(path)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows share modes")
def test_a_file_another_program_is_writing_cannot_be_held(tmp_path: Path) -> None:
    path = _write(tmp_path / "one.bin", b"busy")
    with open(path, "r+b"), pytest.raises(verify.Refused, match=hasher.IN_USE), hasher.opened(path, keep=True):
        pass


def test_only_the_hasher_opens_a_file_and_only_the_run_and_the_move_call_it() -> None:
    """The scoped exception to the metadata-only rule: one module reads, two use it."""
    reads = re.compile(r"\bopen\(|CreateFileW|os\.open|fdopen|read_bytes|read_text|\.read\(|extract_msg")
    package = sorted((ROOT / "src" / "duplicates").glob("*.py"))
    # stage.py opens its own log file to hand to the child, never a scanned file.
    log = 'with open(store.data_dir() / "duplicates.log", "ab") as log:'
    readers = [p.name for p in package if reads.search(p.read_text(encoding="utf-8").replace(log, ""))]
    assert readers == ["hasher.py"]
    users = re.compile(r"from src\.duplicates import [^\n]*\bhasher\b|src\.duplicates\.hasher")
    sources = [p for folder in ("src", "app", "scripts") for p in (ROOT / folder).rglob("*.py")]
    assert sorted(p.relative_to(ROOT).as_posix() for p in sources if users.search(p.read_text(encoding="utf-8"))) == [
        "src/duplicates/move.py", "src/duplicates/stage.py"]
