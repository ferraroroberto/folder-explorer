"""The Reclaimable routes: this PC moves at once, another device signs in and answers a passkey for the exact items."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi.testclient import TestClient

from app.webapp.routers import reclaim
from app.webapp.server import app
from app.webapp.state import POOL
from src.reclaim import passkey, recycle, rules, verify
from src.windows import desktop
from tests.conftest import write_config
from tests.unit.reclaim.authenticator import Authenticator
from tests.unit.reclaim.invented import ROOT, drive, scanned

HOST = "pc.example.ts.net"
RP = passkey.RelyingParty(HOST, "https://%s:8453" % HOST)
PHONE = {"Authorization": "Bearer test-token"}


class Moves(list):
    def __call__(self, paths: list[str]) -> list[dict[str, str]]:
        self.append(paths)
        return [{"status": recycle.MOVED, "reason": ""} for _ in paths]


@pytest.fixture()
def moves(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Moves:
    """The app over a scanned invented drive, its mover faked and its passkey gate and name fixed."""
    d = drive()
    write_config(isolated, roots=[ROOT])
    scanned(d)
    real = verify.check
    monkeypatch.setattr(verify, "check", lambda rule, path, kind, now, onedrive, onedrive_ok=False, **_: real(
        rule, path, kind, now, onedrive, [], verify.Listings(d.list_dir), onedrive_ok))
    monkeypatch.setattr(rules, "protected_folders", lambda: [])
    made = Moves()
    monkeypatch.setattr(recycle, "move", made)
    monkeypatch.setattr(desktop, "desktop_off", lambda: False)
    monkeypatch.setattr(reclaim, "GATE", passkey.PasskeyGate(isolated / "passkeys.json"))
    monkeypatch.setenv("FOLDER_EXPLORER_TOKEN", "test-token")
    yield made
    POOL.close_all()


def _client(peer: str = "127.0.0.1", base: str = "http://localhost") -> TestClient:
    return TestClient(app, base_url=base, client=(peer, 50000))


def _phone(monkeypatch: pytest.MonkeyPatch, rp: Optional[passkey.RelyingParty] = RP) -> TestClient:
    monkeypatch.setattr(reclaim, "relying_party", lambda request: rp)
    return _client("100.64.0.9", "https://%s:8453" % HOST)


def _items(client: TestClient, rule: str, count: int = 1, headers: Optional[dict[str, str]] = None) -> list[dict[str, Any]]:
    body = client.get("/api/reclaim", headers=headers).json()
    matches = next(r for r in body["rules"] if r["key"] == rule)["matches"]
    return [{k: m[k] for k in ("rule", "root", "scan_id", "kind", "id")} for m in matches[:count]]


def test_this_pc_lists_and_moves_with_no_passkey(moves: Moves) -> None:
    client = _client()
    body = client.get("/api/reclaim").json()
    assert body["move"] == {"mode": "pc", "reason": ""} and body["scanned_roots"] == 1
    caches = next(r for r in body["rules"] if r["key"] == rules.PYTHON_CACHES)
    done = client.post("/api/reclaim/move", json={"items": _items(client, rules.PYTHON_CACHES, 2)}).json()
    assert [r["status"] for r in done["results"]] == ["moved", "moved"]
    assert {r["name"] for r in done["results"]} == {"__pycache__", ".pytest_cache"}
    assert len(moves) == 1 and len(moves[0]) == 2
    after = client.get("/api/reclaim").json()
    assert not any(r["key"] == rules.PYTHON_CACHES for r in after["rules"])
    assert client.get("/api/summary?root=q").json()["totals"]["alloc"] == body_total(client) and caches["disk"] > 0


def body_total(client: TestClient) -> int:
    return client.get("/api/tree?root=q").json()["folder"]["disk"]


def test_the_move_refuses_what_it_cannot_name(moves: Moves) -> None:
    client = _client()
    good = _items(client, rules.PYTHON_CACHES)[0]
    for items, status in (([], 400), ([{"rule": "nope"}], 400), ([{**good, "id": "7"}], 400),
                          ([{**good, "rule": rules.RECYCLE_BIN}], 400), ([{**good, "onedrive": "yes"}], 400),
                          ([{**good, "scan_id": good["scan_id"] + 1}], 409), ([good] * 201, 400)):
        assert client.post("/api/reclaim/move", json={"items": items}).status_code == status, items
    assert moves == []
    missing = client.post("/api/reclaim/move", json={"items": [{**good, "id": 10_000}]}).json()
    assert missing["results"][0]["status"] == "refused" and moves == [[]]


def test_build_folders_move_together(moves: Moves) -> None:
    client = _client()
    done = client.post("/api/reclaim/move", json={"items": _items(client, rules.BUILD_OUTPUT, 2)}).json()
    assert [r["status"] for r in done["results"]] == ["moved", "moved"] and len(moves[0]) == 2


def test_onedrive_moves_only_with_the_override(moves: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reclaim, "onedrive_folders", lambda: [ROOT + "Work"])
    client = _client()
    body = client.get("/api/reclaim").json()
    held = next(m for r in body["rules"] if r["key"] == rules.PYTHON_CACHES for m in r["matches"] if m["name"] == "__pycache__")
    assert held["onedrive"] and not held["movable"]
    item = {k: held[k] for k in ("rule", "root", "scan_id", "kind", "id")}
    (result,) = client.post("/api/reclaim/move", json={"items": [item]}).json()["results"]
    assert (result["status"], result["reason"], result["onedrive"]) == ("refused", rules.IN_ONEDRIVE, True) and moves == [[]]
    (result,) = client.post("/api/reclaim/move", json={"items": [{**item, "onedrive": True}]}).json()["results"]
    assert result["status"] == "moved" and len(moves[-1]) == 1


def test_another_site_cannot_ask_for_a_move(moves: Moves) -> None:
    client = _client()
    items = _items(client, rules.PYTHON_CACHES)
    refused = client.post("/api/reclaim/move", json={"items": items}, headers={"Sec-Fetch-Site": "cross-site"})
    assert refused.status_code == 403 and moves == []


@pytest.mark.parametrize("headers", [{}, {"Content-Type": "text/plain"}])
def test_a_post_a_browser_sends_without_asking_first_changes_nothing(headers: dict[str, str], moves: Moves) -> None:
    """Another local app's page is the same site as this one, and this PC needs no token."""
    client = _client()
    body = json.dumps({"items": _items(client, rules.PYTHON_CACHES)}).encode("utf-8")
    headers = {**headers, "Sec-Fetch-Site": "same-site"}
    for path in ("/api/reclaim/move", "/api/reclaim/challenge", "/api/passkey/window", "/api/passkey/enroll/begin"):
        assert client.post(path, content=body, headers=headers).status_code == 415, path
    assert moves == [] and client.get("/api/passkey").json()["window_left"] == 0


def test_another_device_needs_the_token_then_a_passkey_for_these_items(moves: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    phone = _phone(monkeypatch)
    assert phone.get("/api/reclaim").status_code == 401
    assert phone.post("/api/reclaim/move", json={"items": []}).status_code == 401

    body = phone.get("/api/reclaim", headers=PHONE).json()
    assert body["move"]["mode"] == "off" and "passkey" in body["move"]["reason"]
    items = _items(phone, rules.PYTHON_CACHES, 1, PHONE)
    assert phone.post("/api/reclaim/move", json={"items": items}, headers=PHONE).status_code == 403

    # Only this PC opens the window; the phone then enrols inside it.
    assert phone.post("/api/passkey/window", json={}, headers=PHONE).status_code == 403
    assert phone.post("/api/passkey/enroll/begin", json={}, headers=PHONE).status_code == 403
    assert _client().post("/api/passkey/window", json={}).json()["window_left"] > 0
    device = Authenticator(RP.origin, RP.rp_id)
    options = phone.post("/api/passkey/enroll/begin", json={"label": "Phone"}, headers=PHONE).json()
    assert phone.post("/api/passkey/enroll/finish", json=device.create(options), headers=PHONE).status_code == 200
    assert phone.get("/api/reclaim", headers=PHONE).json()["move"]["mode"] == "passkey"

    # No assertion, or one for other items, moves nothing.
    assert phone.post("/api/reclaim/move", json={"items": items}, headers=PHONE).status_code == 403
    challenge = phone.post("/api/reclaim/challenge", json={"items": items}, headers=PHONE).json()
    others = _items(phone, rules.PACKAGE_CACHES, 1, PHONE)
    wrong = phone.post("/api/reclaim/move", json={"items": others, "passkey": device.get(challenge)}, headers=PHONE)
    assert wrong.status_code == 403 and moves == []

    # A passkey answered for a plain move does not answer the same items with the OneDrive override added.
    challenge = phone.post("/api/reclaim/challenge", json={"items": items}, headers=PHONE).json()
    forced = [{**items[0], "onedrive": True}]
    assert phone.post("/api/reclaim/move", json={"items": forced, "passkey": device.get(challenge)}, headers=PHONE).status_code == 403

    challenge = phone.post("/api/reclaim/challenge", json={"items": items}, headers=PHONE).json()
    answer = device.get(challenge)
    done = phone.post("/api/reclaim/move", json={"items": items, "passkey": answer}, headers=PHONE)
    assert done.status_code == 200 and done.json()["results"][0]["status"] == "moved" and len(moves) == 1
    assert phone.post("/api/reclaim/move", json={"items": items, "passkey": answer}, headers=PHONE).status_code in (403, 409)
    assert len(moves) == 1

    # Removing a device is for this PC too.
    device_id = _client().get("/api/passkey").json()["devices"][0]["id"]
    assert phone.delete("/api/passkey/devices/" + device_id, headers=PHONE).status_code == 403
    assert _client().delete("/api/passkey/devices/" + device_id).json()["devices"] == []


def test_without_a_certificate_another_device_cannot_move(moves: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    phone = _phone(monkeypatch, rp=None)
    body = phone.get("/api/reclaim", headers=PHONE).json()
    assert body["move"]["mode"] == "off" and "certificate" in body["move"]["reason"]
    assert phone.post("/api/passkey/enroll/begin", json={}, headers=PHONE).status_code == 503


def test_an_instance_with_opening_off_moves_nothing(moves: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    items = _items(client, rules.PYTHON_CACHES)
    monkeypatch.setattr(desktop, "desktop_off", lambda: True)
    assert client.get("/api/reclaim").json()["move"]["mode"] == "off"
    assert client.post("/api/reclaim/move", json={"items": items}).status_code == 403 and moves == []
