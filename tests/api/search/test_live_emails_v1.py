"""``/api/v1/search/live-emails``: its states, its shape and how it says it is out of date, on invented mail."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from app.webapp.server import app
from app.webapp.state import LIVE_EMAILS
from src.api import search_api
from src.email.live import live_index
from src.email.live.live_index import LiveIndex
from tests.conftest import write_config

URL = "/api/v1/search/live-emails"


@pytest.fixture()
def client(isolated: Path) -> Iterator[TestClient]:
    write_config(isolated, roots=[str(isolated)], email={"roots": [str(isolated)]})
    LIVE_EMAILS.close()
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        yield c
    LIVE_EMAILS.close()


def _fill(state: str = live_index.OK, age_s: float = 0.0, reason: str | None = None) -> None:
    index = LiveIndex(live_index.live_path())
    index.write("garden/inbox", "outlook:garden/inbox/a", 1.0, {
        "subject": "Greenhouse quotation", "sender": "Ana Lopez <ana@example.com>", "recipients": "leo@example.org",
        "date_sent": "2026-01-02T03:04:05+00:00", "body_preview": "Glass and frame", "flag_status": 2,
        "message_id": "m1@example.com", "attachment_names": "plan.pdf", "has_attachments": 1, "size": 10})
    index.record("garden/inbox", state, reason, 3, time.time() - age_s)
    index.settle(0)
    index.close()


def test_a_live_hit_names_its_mailbox_and_folder_and_no_file(client: TestClient) -> None:
    _fill()
    body = client.get(URL, params={"q": "greenhouse"}).json()
    assert (body["state"], body["fresh"], body["pending"], body["total"]) == ("ok", True, 3, 1)
    [hit] = body["hits"]
    assert tuple(hit) == search_api.LIVE_FIELDS
    assert (hit["mailbox"], hit["in"], hit["message_id"], hit["from_addr"], hit["flagged"], hit["attachments"]) == (
        "garden", "inbox", "m1@example.com", "ana@example.com", True, 1)
    status = client.get("/api/v1/search/status").json()["live_emails"]
    assert (status["state"], status["count"], status["fresh"]) == ("ok", 1, True)


def test_an_old_listing_still_answers_but_not_as_fresh(client: TestClient) -> None:
    _fill(age_s=live_index.FRESH_S + 5)
    body = client.get(URL, params={"q": "greenhouse"}).json()
    assert body["total"] == 1 and body["fresh"] is False and body["as_of"]


def test_nothing_read_yet_is_a_state_never_an_empty_result(client: TestClient, isolated: Path) -> None:
    answer = client.get(URL)
    assert (answer.status_code, answer.json()["state"]) == (503, "indexing")
    _fill(state=live_index.OUTLOOK_OFF, reason="Outlook isn't running on this PC")
    answer = client.get(URL)
    assert (answer.status_code, answer.json()["state"], answer.json()["reason"]) == (
        503, "not-configured", "Outlook isn't running on this PC")
    write_config(isolated, roots=[str(isolated)], email={"roots": [str(isolated)], "live": False})
    assert "email.live" in client.get(URL).json()["reason"]
