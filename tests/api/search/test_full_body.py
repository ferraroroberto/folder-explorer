"""The opt-in full-body index (``email.full_body``): what the lookup finds with it, and what it costs a mail to leave. Invented mail."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from app.webapp.server import app
from app.webapp.state import EMAILS, LIVE_EMAILS
from src.email.index.manifest import Manifest, MsgFile
from src.email.index.schema import open_writer, own_index_path
from src.email.index.stage import Stage
from src.email.live import live_index
from src.email.live.live_index import LiveIndex
from src.scan import store
from tests.conftest import write_config

# Far past the 500 characters either index keeps as text.
FILLER = "Glass and frame. " * 60


def _facts(name: str, deep: str) -> dict[str, Any]:
    body = FILLER + deep
    return {"subject": "About " + name, "sender": "Ana Lopez <ana@example.com>", "recipients": "leo@example.org",
            "to_addrs": "leo@example.org", "cc_addrs": "", "date_sent": "2026-01-02T03:04:05+00:00",
            "body_preview": body[:500], "body_text": body, "flag_status": 0, "message_id": name + "@example.invalid",
            "attachment_names": "", "has_attachments": 0, "size": 10}


ARCHIVED = {"a.msg": "the zinnia clause", "b.msg": "the dahlia clause", "cloud.msg": "the peony clause"}


def _stage(root: Path, full_body: bool, online: str = "cloud.msg") -> tuple[dict[str, int], list[str]]:
    """One email stage over three invented mails, one of them only in the cloud; returns the counts and what was read."""
    reads: list[str] = []

    def read(path: str, preview: int) -> dict[str, Any]:
        reads.append(Path(path).name)
        return _facts(Path(path).stem, ARCHIVED[Path(path).name])

    files = [MsgFile(str(root / n), 1000, 100, n == online) for n in ARCHIVED]
    conn = open_writer(own_index_path())
    try:
        counts = Stage(conn, 0, read, full_body=full_body).run([Manifest(str(root), files, True)]).as_dict()
    finally:
        conn.close()
    run = store.begin_email_run("cli", "all")
    store.finish_email_run(run, store.STATUS_OK, {}, "")
    return counts, reads


def _live(full_body: bool, mails: dict[str, str]) -> None:
    index = LiveIndex(live_index.live_path(), full_body)
    for name, deep in mails.items():
        index.write("garden/inbox", "outlook:garden/inbox/" + name, 1.0, _facts(name, deep))
    for folder in ("garden/inbox", "garden/sent"):
        index.record(folder, live_index.OK, None, 0, time.time())
    index.settle(0)
    index.close()


def _setting(isolated: Path, full_body: bool) -> None:
    write_config(isolated, roots=[str(isolated)], email={"roots": [str(isolated)], "full_body": full_body})


@pytest.fixture()
def client(isolated: Path) -> Iterator[TestClient]:
    """Both indexes built with the setting off."""
    _setting(isolated, False)
    EMAILS.close()
    LIVE_EMAILS.close()
    own_index_path().parent.mkdir(parents=True, exist_ok=True)
    _stage(isolated, False, online="")
    _live(False, {"live": "the orchid clause"})
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        yield c
    EMAILS.close()
    LIVE_EMAILS.close()


def _subjects(client: TestClient, **params: Any) -> list[str]:
    hits = client.get("/api/v1/mail/lookup", params=params).json()["hits"]
    return sorted(h["subject"] for h in hits if h["tier"] == "exact")


def test_words_deep_in_a_mail_are_found_only_with_the_setting_on(client: TestClient, isolated: Path) -> None:
    assert _subjects(client, q="zinnia") == [] and _subjects(client, q="orchid") == []
    _setting(isolated, True)
    counts, reads = _stage(isolated, True)
    # Unchanged mails on this PC are read once more; the one only in the cloud is never downloaded for this.
    assert sorted(reads) == ["a.msg", "b.msg"] and counts["reread"] == 2 and counts["downloaded"] == 0
    _live(True, {"live": "the orchid clause"})
    assert _subjects(client, q="zinnia") == ["About a"] and _subjects(client, q="orchid clause") == ["About live"]
    # A field, a word found in the indexed text and one found only deep all narrow together.
    assert _subjects(client, q="glass dahlia", **{"from": "ana"}) == ["About b"]
    assert _subjects(client, q="glass -zinnia", subject="about") == ["About b", "About cloud", "About live"]
    body = client.get("/api/v1/mail/lookup", params={"q": "peony"}).json()
    assert body["hits"] == [] and body["sources"]["archive"]["body_missing"] == 1 and body["notes"]
    assert _stage(isolated, True)[1] == []


def test_a_mail_that_leaves_takes_its_words_out_of_the_file(isolated: Path) -> None:
    _setting(isolated, True)
    _live(True, {"stays": "the orchid clause", "leaves": "qqmarigoldqq"})
    index = LiveIndex(live_index.live_path(), True)
    index.drop(["outlook:garden/inbox/leaves"])
    index.settle(1)
    index.close()
    assert b"qqmarigoldqq" not in live_index.live_path().read_bytes()
    # Switching the setting off drops the word index.
    LiveIndex(live_index.live_path()).close()
    conn = sqlite3.connect(live_index.live_path())
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'body%'").fetchone()[0] == 0
    conn.close()
