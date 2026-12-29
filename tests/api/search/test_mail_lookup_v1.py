"""``/api/v1/mail/lookup`` and ``email lookup``: one answer over both mail indexes, and when an empty one is no proof. Invented mail."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest
import requests
from fastapi.testclient import TestClient

from app.cli import mail_lookup as cli
from app.webapp.server import app
from app.webapp.state import EMAILS, LIVE_EMAILS
from src.api import inbox_api, mail_lookup
from src.email.index.schema import own_index_path
from src.email.live import live_index
from src.email.live.live_index import LiveIndex
from src.scan import store
from tests.conftest import write_config
from tests.email_fixture import build_email_index

URL = "/api/v1/mail/lookup"


def _live_mail(key: str, folder: str, subject: str, sender: str, sent: str, message_id: str) -> tuple[str, str, dict[str, Any]]:
    return key, folder, {"subject": subject, "sender": sender, "recipients": "leo@example.org", "date_sent": sent,
                         "body_preview": "Glass and frame. " * 40, "flag_status": 0, "message_id": message_id,
                         "attachment_names": "", "has_attachments": 0, "size": 10}


def _fill_live(age_s: float = 0.0, pending: int = 0) -> None:
    index = LiveIndex(live_index.live_path())
    for key, folder, facts in (
            _live_mail("a", "garden/inbox", "Greenhouse budget", "Ana Lopez <ana@example.com>", "2026-06-02T01:00:00+02:00", "live-1@example.invalid"),
            _live_mail("b", "garden/sent", "Greenhouse reply", "Leo Marsh <leo@example.org>", "2026-06-01T23:30:00+00:00", "live-2@example.invalid"),
            # The archive fixture's first mail, still in the Inbox.
            _live_mail("c", "garden/inbox", "Q4 budget draft", "Ana Lopez <ana@example.com>", "2025-10-14T09:12:00+02:00", "msg-1@example.invalid")):
        index.write(folder, "outlook:" + folder + "/" + key, 1.0, facts)
    for folder in ("garden/inbox", "garden/sent"):
        index.record(folder, live_index.OK, None, pending, time.time() - age_s)
    index.settle(0)
    index.close()


def _archive_run(age_s: float = 0.0, scope: str = "all") -> None:
    run = store.begin_email_run("cli", scope)
    store.finish_email_run(run, store.STATUS_OK, {}, "")
    with store.connect() as conn:
        conn.execute("UPDATE email_runs SET started_at = ? WHERE id = ?", (time.time() - age_s, run))


@pytest.fixture()
def client(isolated: Path) -> Iterator[TestClient]:
    """Both indexes built and up to date."""
    write_config(isolated, roots=[str(isolated)], email={"roots": [str(isolated)]})
    EMAILS.close()
    LIVE_EMAILS.close()
    own_index_path().parent.mkdir(parents=True, exist_ok=True)
    build_email_index(own_index_path(), isolated / "Mail", extra_fields=True, write_files=False)
    _archive_run()
    _fill_live()
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        yield c
    EMAILS.close()
    LIVE_EMAILS.close()


def _ask(client: TestClient, **params: Any) -> dict[str, Any]:
    return client.get(URL, params=params).json()


def test_one_answer_holds_the_archive_and_the_live_mail_newest_first(client: TestClient) -> None:
    body = _ask(client, **{"from": "lopez ana", "subject": "budget"})
    assert (body["state"], body["reason"], body["truncated"]) == ("ok", None, False)
    live, both, archived = body["hits"]
    assert all(tuple(h) == mail_lookup.FIELDS for h in body["hits"])
    # A mail filed and still in the Inbox is one hit.
    assert [h["places"] for h in body["hits"]] == [["inbox"], ["archive", "inbox"], ["archive"]]
    assert (live["subject"], live["mailbox"], live["path"], len(live["snippet"])) == ("Greenhouse budget", "garden", None, 500)
    assert inbox_api.decode_id(live["id"]) == "live-1@example.invalid" and live["open"] == "/api/v1/mail/inbox/" + live["id"]
    assert both["path"].endswith(".msg") and both["open"] == "/api/emails/1/body" and archived["mailbox"] is None
    assert body["sources"]["archive"]["fresh"] and body["sources"]["live"]["age_s"] is not None


def test_look_alikes_are_never_offered_as_the_mail(client: TestClient) -> None:
    assert client.get("/api/v1/search/emails", params={"q": "qkoffzz"}).json()["hits"]
    body = _ask(client, q="qkoffzz")
    assert (body["state"], body["hits"], body["sources"]["archive"]["total"]) == ("ok", [], 0)


def test_dates_and_text_narrow_it_and_offsets_do_not_reorder_it(client: TestClient) -> None:
    # 23:30 UTC is later than 01:00 at +02:00, though its text sorts lower.
    assert [h["subject"] for h in _ask(client, q="greenhouse")["hits"]] == ["Greenhouse reply", "Greenhouse budget"]
    assert _ask(client, q="greenhouse", limit=1)["truncated"] is True
    assert [h["subject"] for h in _ask(client, after="2024", before="2024-06-30")["hits"]] == ["Invoice 0042"]
    sent = _ask(client, subject="reply")["hits"][0]
    assert (sent["places"], sent["open"]) == (["sent"], None)


def test_only_an_up_to_date_answer_makes_an_empty_list_a_no(client: TestClient) -> None:
    nobody = {"from": "nobody"}
    assert (_ask(client, **nobody)["state"], _ask(client, **nobody)["hits"]) == ("ok", [])
    _fill_live(pending=4)
    assert _ask(client, **nobody)["state"] == "stale"
    _fill_live(age_s=live_index.FRESH_S + 5)
    body = _ask(client, **nobody)
    assert body["state"] == "stale" and body["reason"].startswith("live:") and body["sources"]["archive"]["fresh"]
    _fill_live()
    with store.connect() as conn:
        conn.execute("DELETE FROM email_runs")
    _archive_run(mail_lookup.ARCHIVE_FRESH_S + 60)
    # A run over one folder says nothing about the others.
    _archive_run(scope="one folder")
    body = _ask(client, **nobody)
    assert body["state"] == "stale" and body["reason"].startswith("archive:") and body["sources"]["archive"]["age_s"] > 0


def test_an_index_that_cannot_be_read_is_unknown_or_partial_never_empty(client: TestClient) -> None:
    EMAILS.close()
    own_index_path().write_bytes(b"not a database, " * 64)
    answer = client.get(URL, params={"from": "nobody"})
    assert (answer.status_code, answer.json()["state"], answer.json()["sources"]["archive"]["state"]) == (503, "unknown", "error")
    found = client.get(URL, params={"q": "greenhouse"})
    assert (found.status_code, found.json()["state"], len(found.json()["hits"])) == (200, "partial", 2)


def test_a_search_sqlite_refuses_is_unknown(client: TestClient) -> None:
    EMAILS.close()
    conn = sqlite3.connect(own_index_path())
    conn.execute("DROP TABLE emails_fts")
    conn.commit()
    conn.close()
    body = _ask(client, q="nobody")
    assert (body["state"], body["sources"]["archive"]["state"]) == ("unknown", "error")


def test_an_index_switched_off_does_not_hold_the_verdict_back(client: TestClient, isolated: Path) -> None:
    write_config(isolated, roots=[str(isolated)], email={"roots": [str(isolated)], "live": False})
    body = _ask(client, **{"from": "nobody"})
    assert body["state"] == "ok" and body["sources"]["live"]["state"] == "not-configured"
    write_config(isolated, roots=[str(isolated)], email={"roots": []}, features={"email": False})
    answer = client.get(URL, params={"from": "ana"})
    assert (answer.status_code, answer.json()["state"], answer.json()["hits"]) == (503, "not-configured", [])


@pytest.mark.parametrize("params", [{"after": "soon"}, {"after": "2026", "before": "2025"}, {"from": "***"}, {"q": "?"},
                                    {"sort": "oldest"}, {"limit": 0}])
def test_a_filter_that_cannot_apply_is_refused_not_left_out(client: TestClient, params: dict[str, Any]) -> None:
    assert client.get(URL, params=params).status_code == 422


def test_it_answers_this_pc_only_and_logs_no_question_or_mail(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="app"):
        assert _ask(client, q="greenhouse")["hits"]
    assert "2 hit(s)" in caplog.text and "greenhouse" not in caplog.text.lower()
    with TestClient(app, client=("100.64.0.7", 50000)) as other:
        assert other.get(URL, params={"q": "greenhouse"}).status_code in (401, 403)


def _run_cli(client: Optional[TestClient], capsys: pytest.CaptureFixture[str], **params: Any) -> tuple[int, dict[str, Any]]:
    def send(asked: dict[str, Any]) -> Any:
        if client is None:
            raise requests.ConnectionError("refused")
        return client.get(URL, params=asked)
    code = cli.lookup(params, send)
    return code, json.loads(capsys.readouterr().out)


def test_the_cli_prints_the_answer_and_its_exit_code_tells_no_from_no_proof(client: TestClient,
                                                                         capsys: pytest.CaptureFixture[str]) -> None:
    code, doc = _run_cli(client, capsys, **{"from": "ana"})
    assert code == cli.EXIT_OK and doc["hits"] and doc["state"] == "ok"
    assert _run_cli(client, capsys, **{"from": "nobody"})[0] == cli.EXIT_OK
    code, doc = _run_cli(client, capsys, after="soon")
    assert code == cli.EXIT_BAD_QUERY and doc["error"]["code"] == "bad_query"
    _fill_live(age_s=live_index.FRESH_S + 5)
    assert _run_cli(client, capsys, **{"from": "nobody"})[0] == cli.EXIT_NO_PROOF
    assert _run_cli(client, capsys, **{"from": "ana"})[0] == cli.EXIT_OK
    code, doc = _run_cli(None, capsys, q="greenhouse")
    assert (code, doc["state"], doc["hits"]) == (cli.EXIT_UNKNOWN, "unknown", [])
