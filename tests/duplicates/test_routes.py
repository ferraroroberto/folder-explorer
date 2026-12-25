"""The Duplicates routes: the list, the run button, and a move this PC asks for or another device proves with a passkey."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from app.webapp.routers import duplicates, reclaim
from app.webapp.server import app
from app.webapp.state import POOL
from src.duplicates import move, stage
from src.reclaim import passkey, recycle
from src.settings import config
from src.windows import desktop
from tests.duplicates.invented import ONEDRIVE, A, Files, drive
from tests.unit.reclaim.authenticator import Authenticator
from tests.unit.reclaim.invented import MB

HOST = "pc.example.ts.net"
RP = passkey.RelyingParty(HOST, "https://%s:8453" % HOST)
PHONE = {"Authorization": "Bearer test-token"}


@pytest.fixture()
def served(run: Callable[..., dict[str, Any]], dupes_config: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[str]]]:
    """The app over a compared invented drive, its mover and reader faked; yields what reached the mover."""
    d: Files = drive({"Media/three/clip.mov": A})
    run(d)
    real = move.run
    monkeypatch.setattr(move, "run", lambda keep, others, paths, roots, onedrive: real(
        keep, others, paths, roots, ONEDRIVE, lister=d.list_dir, opener=d.opener))
    monkeypatch.setattr(duplicates, "onedrive_folders", lambda: ONEDRIVE)
    moved: list[list[str]] = []
    monkeypatch.setattr(recycle, "move", lambda paths: moved.append(paths) or [{"status": recycle.MOVED, "reason": ""} for _ in paths])
    monkeypatch.setattr(desktop, "desktop_off", lambda: False)
    monkeypatch.setattr(reclaim, "GATE", passkey.PasskeyGate(dupes_config / "passkeys.json"))
    monkeypatch.setenv("FOLDER_EXPLORER_TOKEN", "test-token")
    yield moved
    POOL.close_all()


def _client(peer: str = "127.0.0.1", base: str = "http://localhost") -> TestClient:
    return TestClient(app, base_url=base, client=(peer, 50000))


def _request(client: TestClient, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """Keep the first copy of the one group and move the rest."""
    copies = client.get("/api/duplicates", headers=headers).json()["groups"][0]["copies"]
    refs = [{k: c[k] for k in ("root", "scan_id", "id")} for c in copies]
    return {"keep": refs[0], "move": refs[1:]}


def test_this_pc_lists_the_group_and_keeps_one_copy(served: list[list[str]]) -> None:
    client = _client()
    body = client.get("/api/duplicates").json()
    assert body["move"] == {"mode": "pc", "reason": ""} and body["total"] == 1 and body["reclaim"] == 6 * MB
    [group] = body["groups"]
    assert (group["count"], group["size"]) == (3, 3 * MB)
    assert body["run"]["finished_at"] is not None and body["min_mb"] == 1
    done = client.post("/api/duplicates/move", json=_request(client)).json()
    assert [r["status"] for r in done["results"]] == ["moved", "moved"] and len(served[0]) == 2
    assert done["results"][0]["where"].endswith("three")
    # The indexes were corrected, so the group is gone with no new scan or run.
    assert client.get("/api/duplicates").json()["groups"] == []


def test_the_move_refuses_what_it_cannot_name(served: list[list[str]]) -> None:
    client = _client()
    good = _request(client)
    for body, status in (({}, 400), ({"keep": good["keep"], "move": []}, 400),
                         ({"keep": good["keep"], "move": [good["keep"]]}, 400),
                         ({"keep": good["keep"], "move": [{**good["move"][0], "id": "7"}]}, 400),
                         ({"keep": None, "move": good["move"]}, 400),
                         ({"keep": good["keep"], "move": good["move"] * 101}, 400),
                         ({"keep": {**good["keep"], "scan_id": 99}, "move": good["move"]}, 409)):
        assert client.post("/api/duplicates/move", json=body).status_code == status, body
    assert served == []
    gone = client.post("/api/duplicates/move", json={"keep": {**good["keep"], "id": 10_000}, "move": good["move"]}).json()
    assert {r["status"] for r in gone["results"]} == {"refused"} and served == [[]]


def test_a_post_a_browser_sends_without_asking_first_changes_nothing(served: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(stage, "spawn", started.append)
    client = _client()
    for path in ("/api/duplicates/move", "/api/duplicates/challenge", "/api/duplicates/run"):
        refused = client.post(path, content=b"{}", headers={"Content-Type": "text/plain", "Sec-Fetch-Site": "same-site"})
        assert refused.status_code == 415, path
    assert served == [] and started == []


def test_the_run_button_starts_one_child_and_not_a_second(served: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []
    monkeypatch.setattr(stage, "spawn", started.append)
    client = _client()
    assert client.post("/api/duplicates/run", json={}).status_code == 202 and started == ["app"]
    guard = stage.lock()
    guard.acquire()
    try:
        assert client.post("/api/duplicates/run", json={}).status_code == 409 and started == ["app"]
    finally:
        guard.release()
    status = client.get("/api/duplicates/status").json()
    assert status["running"] is False and status["last"]["status"] == "ok" and status["min_mb"] == 1


def test_another_device_answers_a_passkey_for_the_kept_copy_and_the_others(served: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reclaim, "relying_party", lambda request: RP)
    phone = _client("100.64.0.9", "https://%s:8453" % HOST)
    assert phone.get("/api/duplicates").status_code == 401
    assert _client().post("/api/passkey/window", json={}).json()["window_left"] > 0
    device = Authenticator(RP.origin, RP.rp_id)
    options = phone.post("/api/passkey/enroll/begin", json={"label": "Phone"}, headers=PHONE).json()
    assert phone.post("/api/passkey/enroll/finish", json=device.create(options), headers=PHONE).status_code == 200
    assert phone.get("/api/duplicates", headers=PHONE).json()["move"]["mode"] == "passkey"

    body = _request(phone, PHONE)
    assert phone.post("/api/duplicates/move", json=body, headers=PHONE).status_code == 403
    # An answer for keeping one copy cannot be spent on keeping another.
    challenge = phone.post("/api/duplicates/challenge", json=body, headers=PHONE).json()
    swapped = {"keep": body["move"][0], "move": [body["keep"], *body["move"][1:]], "passkey": device.get(challenge)}
    assert phone.post("/api/duplicates/move", json=swapped, headers=PHONE).status_code == 403 and served == []

    challenge = phone.post("/api/duplicates/challenge", json=body, headers=PHONE).json()
    done = phone.post("/api/duplicates/move", json={**body, "passkey": device.get(challenge)}, headers=PHONE)
    assert done.status_code == 200 and [r["status"] for r in done.json()["results"]] == ["moved", "moved"]


def test_an_instance_with_opening_off_moves_nothing(served: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    body = _request(client)
    monkeypatch.setattr(desktop, "desktop_off", lambda: True)
    assert client.get("/api/duplicates").json()["move"]["mode"] == "off"
    assert client.post("/api/duplicates/move", json=body).status_code == 403 and served == []


def test_the_threshold_is_read_from_the_file_and_never_set_by_a_page(dupes_config: Path) -> None:
    assert config.load()["duplicates"] == {"min_mb": 1}
    with pytest.raises(ValueError):
        config.validate_update({"duplicates": {"min_mb": 5}})
    for bad in (0, -1, "50", True, None):
        assert config._clean({"duplicates": {"min_mb": bad}})["duplicates"] == {"min_mb": 50}
