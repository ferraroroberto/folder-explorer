"""The passkey gate: enrolment only in the PC's window, and one assertion for exactly the items asked."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.reclaim import passkey
from tests.unit.reclaim.authenticator import Authenticator

RP = passkey.RelyingParty("pc.example.ts.net", "https://pc.example.ts.net:8453")
ITEMS = passkey.digest([["python-caches", "q", 1, "folder", 7], ["python-caches", "q", 1, "folder", 9]])


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _gate(tmp_path: Path) -> tuple[passkey.PasskeyGate, Clock]:
    clock = Clock()
    return passkey.PasskeyGate(tmp_path / "passkeys.json", clock), clock


def _enrolled(tmp_path: Path) -> tuple[passkey.PasskeyGate, Clock, Authenticator]:
    gate, clock = _gate(tmp_path)
    phone = Authenticator(RP.origin, RP.rp_id)
    gate.open_window()
    gate.finish_enrolment(RP, phone.create(gate.begin_enrolment(RP, "Phone")))
    return gate, clock, phone


def test_a_device_enrols_only_inside_the_window_and_one_per_window(tmp_path: Path) -> None:
    gate, clock = _gate(tmp_path)
    with pytest.raises(PermissionError, match="window is closed"):
        gate.begin_enrolment(RP, "Phone")
    gate.open_window()
    phone = Authenticator(RP.origin, RP.rp_id)
    options = gate.begin_enrolment(RP, "Phone")
    clock.now += passkey.WINDOW_S + 1
    with pytest.raises(PermissionError):
        gate.finish_enrolment(RP, phone.create(options))
    assert gate.devices() == []
    gate.open_window()
    gate.finish_enrolment(RP, phone.create(gate.begin_enrolment(RP, "Phone")))
    assert [d["label"] for d in gate.devices()] == ["Phone"] and "public_key" not in gate.devices()[0]
    assert gate.window_left() == 0


def test_an_assertion_is_for_these_items_once(tmp_path: Path) -> None:
    gate, clock, phone = _enrolled(tmp_path)
    answer = phone.get(gate.begin_assertion(RP, ITEMS))
    gate.check_assertion(RP, answer, ITEMS)
    with pytest.raises(PermissionError, match="expired"):  # spent
        gate.check_assertion(RP, answer, ITEMS)
    other = passkey.digest([["python-caches", "q", 1, "folder", 8]])
    with pytest.raises(PermissionError, match="other items"):
        gate.check_assertion(RP, phone.get(gate.begin_assertion(RP, ITEMS)), other)
    late = phone.get(gate.begin_assertion(RP, ITEMS))
    clock.now += passkey.CHALLENGE_TTL_S + 1
    with pytest.raises(PermissionError, match="expired"):
        gate.check_assertion(RP, late, ITEMS)


def test_the_order_of_the_items_does_not_matter() -> None:
    assert ITEMS == passkey.digest([["python-caches", "q", 1, "folder", 9], ["python-caches", "q", 1, "folder", 7]])


@pytest.mark.parametrize("case", ["stranger", "other origin", "old challenge", "not user-verified", "not a credential"])
def test_a_wrong_answer_never_passes(case: str, tmp_path: Path) -> None:
    gate, _, phone = _enrolled(tmp_path)
    old = gate.begin_assertion(RP, ITEMS)
    options = gate.begin_assertion(RP, ITEMS)
    if case == "stranger":
        answer: object = Authenticator(RP.origin, RP.rp_id).get(options)
    elif case == "other origin":
        phone.origin = "https://evil.example"
        answer = phone.get(options)
    elif case == "old challenge":
        answer = phone.get(old)
    elif case == "not user-verified":
        answer = phone.get(options, verified=False)
    else:
        answer = None
    with pytest.raises(PermissionError):
        gate.check_assertion(RP, answer, ITEMS)


def test_a_removed_device_and_an_unreadable_list_trust_nothing(tmp_path: Path) -> None:
    gate, _, _ = _enrolled(tmp_path)
    assert gate.remove(gate.devices()[0]["id"]) and not gate.remove("nope")
    with pytest.raises(PermissionError, match="no passkey is enrolled"):
        gate.begin_assertion(RP, ITEMS)
    (tmp_path / "passkeys.json").write_text("not json", encoding="utf-8")
    assert gate.devices() == []
