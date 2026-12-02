"""The build readout's restart route is mounted behind the sign-in gate.

`src/self_restart.py` is vendored verbatim and tested in project-scaffolding;
this covers the app-side wiring. No test posts a restart from the PC itself,
because that would run the real `tray.bat --restart`.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.webapp.server import app, create_app

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("100.64.0.7", 50000)
ORIGIN = {"Origin": "http://testserver"}


def test_the_app_declares_the_tray_recipe_as_its_only_target(isolated: Path) -> None:
    with TestClient(app, client=LOCAL) as c:
        res = c.get("/api/restart")
    assert res.status_code == 200
    assert [t["id"] for t in res.json()["targets"]] == ["app"]


def test_a_remote_caller_without_the_token_cannot_read_or_start_a_restart(isolated: Path) -> None:
    with TestClient(app, client=REMOTE) as c:
        assert c.get("/api/restart").status_code == 401
        assert c.post("/api/restart", json={"target": "app"}, headers=ORIGIN).status_code == 401


def test_the_recipe_runs_the_repos_own_tray_bat() -> None:
    from src.self_restart import TRAY_RESTART

    assert TRAY_RESTART[-2:] == (".\\tray.bat", "--restart")
    assert (Path(__file__).resolve().parents[2] / "tray.bat").is_file()


# The check answers once per process, so each of these builds its own app instead of the shared one.

def _startup_answer(client: TestClient) -> dict:
    """The startup check runs on a thread; wait for it to leave `checking`."""
    for _ in range(100):
        body = client.get("/api/restart/startup-check").json()
        if body["state"] != "checking":
            return body
        time.sleep(0.05)
    raise AssertionError("the startup check never answered")


def test_the_startup_check_runs_once_and_names_the_apps_own_target(isolated: Path) -> None:
    with TestClient(create_app(), client=LOCAL) as c:
        answer = _startup_answer(c)
    assert answer["state"] == "up-to-date"
    assert answer["target"] == "app"
    assert answer["auto_update"] is False


def test_a_checkout_that_is_behind_is_reported_and_not_pulled_while_the_setting_is_off(
    isolated: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.self_restart.inspect_update",
        lambda root, *, fetch: {"state": "behind", "branch": "main", "behind": 2, "ahead": 0, "subjects": ["a", "b"]},
    )
    monkeypatch.setattr("src.self_restart.pull_update", lambda *a, **k: pytest.fail("pulled with auto-update off"))
    with TestClient(create_app(), client=LOCAL) as c:
        answer = _startup_answer(c)
    assert answer["state"] == "behind"
    assert "pull" not in answer


def test_update_automatically_is_off_by_default_and_the_owner_can_turn_it_on(isolated: Path) -> None:
    with TestClient(create_app(), client=LOCAL) as c:
        assert c.get("/api/restart/auto-update").json() == {"enabled": False}
        assert c.post("/api/restart/auto-update", json={"enabled": True}, headers=ORIGIN).status_code == 200
        assert c.get("/api/restart/auto-update").json() == {"enabled": True}


def test_a_remote_caller_without_the_token_cannot_read_or_change_the_update_setting(isolated: Path) -> None:
    with TestClient(create_app(), client=REMOTE) as c:
        assert c.get("/api/restart/startup-check").status_code == 401
        assert c.get("/api/restart/auto-update").status_code == 401
        assert c.post("/api/restart/auto-update", json={"enabled": True}, headers=ORIGIN).status_code == 401
