"""Setting the password from Settings: who may, that sign-in accepts it at once, and when a restart is needed."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.webapp.routers.settings import EFFECTIVE_BIND_ENV
from app.webapp.server import app
from src import password
from src.remote_bind import STATE_NO_PASSWORD, STATE_TAILNET

LOCAL = ("127.0.0.1", 50000)
PHONE = ("100.64.0.9", 50000)
ROUTE = "/api/security/password"
TOKEN = "invented-token"
NEW = "invented-new-password"


@pytest.fixture(autouse=True)
def store(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A hash file of this test's own, a token, and a process that reports the bind it started with."""
    target = isolated / "app_password.json"
    monkeypatch.setenv(password.ENV_VAR, str(target))
    monkeypatch.setenv("FOLDER_EXPLORER_TOKEN", TOKEN)
    monkeypatch.setenv(EFFECTIVE_BIND_ENV, STATE_TAILNET)
    return target


def test_another_device_needs_the_token_to_read_or_set_it(store: Path) -> None:
    with TestClient(app, client=PHONE) as c:
        assert c.get(ROUTE).status_code == 401
        assert c.post(ROUTE, json={"password": NEW}).status_code == 401
        assert not store.exists()
        signed_in = {"Authorization": "Bearer " + TOKEN}
        assert c.get(ROUTE, headers=signed_in).json() == {"configured": False}
        assert c.post(ROUTE, headers=signed_in, json={"password": NEW}).status_code == 200


def test_a_saved_password_signs_in_at_once_and_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with TestClient(app, client=LOCAL) as pc, TestClient(app, client=PHONE) as phone:
        saved = pc.post(ROUTE, json={"password": NEW})
        assert saved.status_code == 200 and saved.json() == {"restart_needed": False, "access_token_created": False}
        assert saved.headers["cache-control"] == "no-store"
        assert pc.get(ROUTE).json() == {"configured": True}
        assert phone.post("/api/login", json={"password": NEW}).json() == {"token": TOKEN}
    assert NEW not in saved.text and NEW not in caplog.text


def test_the_old_env_password_counts_as_set_until_a_new_one_replaces_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOLDER_EXPLORER_PASSWORD", "invented-old-password")
    with TestClient(app, client=LOCAL) as c:
        assert c.get(ROUTE).json() == {"configured": True}
        assert c.post(ROUTE, json={"password": NEW}).status_code == 200
        assert c.post("/api/login", json={"password": "invented-old-password"}).status_code == 401
        assert c.post("/api/login", json={"password": NEW}).status_code == 200


def test_a_restart_is_asked_for_only_when_the_app_started_without_a_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(EFFECTIVE_BIND_ENV, STATE_NO_PASSWORD)
    with TestClient(app, client=LOCAL) as c:
        assert c.post(ROUTE, json={"password": NEW}).json() == {"restart_needed": True, "access_token_created": False}


@pytest.mark.parametrize("body", [{}, {"password": ""}, {"password": 1234}, ["invented"]])
def test_an_unusable_body_stores_nothing(store: Path, body: object) -> None:
    with TestClient(app, client=LOCAL) as c:
        assert c.post(ROUTE, json=body).status_code == 422
    assert not store.exists()
