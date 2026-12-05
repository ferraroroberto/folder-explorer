"""Reclaimable and the Passkeys sheet in the browser: nothing is moved.

The list is the real one over an invented drive; the move is faked at the route.
The passkey case answers the page's routes with the server's own gate, so what
the page serialises from a (virtual) authenticator is really verified.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

from src.reclaim import find, passkey, rules
from tests.e2e._layout_lint import assert_layout_clean
from tests.e2e._surface import surface
from tests.e2e.conftest import FOOT_UNDER_SCROLLED_ROWS, LIVE_PORT
from tests.reclaim.invented import NOW, ONEDRIVE, drive, index_of

BLOCKED_REASON = "it is still there: something inside may be open in another program"


def _listing(tmp_path: Path, mode: str, reason: str = "") -> dict[str, Any]:
    d = drive()
    d.file("Users/sample/OneDrive - Contoso/report-tool/__pycache__/report.pyc", 24 * 1024 * 1024)
    root, index, _ = index_of(d, tmp_path)
    try:
        body = find.listing(find.find([(root, index)], NOW, ONEDRIVE, []))
    finally:
        index.conn.close()
    for rule in body["rules"]:
        for match in rule["matches"]:
            match["scan_id"] = 1
    return {**body, "move": {"mode": mode, "reason": reason}, "scanned_roots": 1}


def _json(route: Route, body: Any, status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _open_reclaim(page: Page, url: str) -> None:
    page.goto(url + "/")
    page.locator('.tab[data-tab="largest"]').click()
    page.locator("#reclaimOpen").click()
    expect(page.locator("#reclaimMeta")).to_contain_text("can be moved")


def _assert_over_column(page: Page, dialog: str, *, as_wide: bool = False) -> None:
    """The sheet's middle is the page column's, which a wide window's rail pushes off the window's own."""
    sheet = page.locator(dialog).bounding_box()
    column = page.locator("#paneLargest").bounding_box()
    assert sheet and column
    assert abs((sheet["x"] + sheet["width"] / 2) - (column["x"] + column["width"] / 2)) <= 1, (dialog, sheet, column)
    size = page.viewport_size
    assert size
    if as_wide and size["width"] >= 1100:
        assert abs(sheet["width"] - column["width"]) <= 1, (dialog, sheet, column)


def test_matches_by_rule_and_a_confirmed_move(page: Page, app_url: str, tmp_path: Path) -> None:
    listing = _listing(tmp_path, "pc")
    asked: list[dict[str, Any]] = []
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def move(route: Route) -> None:
        body = route.request.post_data_json
        asked.append(body)
        statuses = ["moved", "failed"] + ["moved"] * len(body["items"])
        _json(route, {"results": [{"name": ".pytest_cache" if i == 1 else "x", "status": statuses[i],
                                   "reason": BLOCKED_REASON if i == 1 else ""} for i in range(len(body["items"]))], "stale_roots": []})

    page.route("**/api/reclaim", lambda route: _json(route, listing))
    page.route("**/api/reclaim/move", move)
    _open_reclaim(page, app_url)
    sheet = page.locator("#reclaimDialog")
    expect(sheet.locator("details")).to_have_count(len(listing["rules"]))
    surface(page, "largest.reclaim")
    _assert_over_column(page, "#reclaimDialog", as_wide=True)

    caches =sheet.locator('details[data-rule="%s"]' % rules.PYTHON_CACHES)
    caches.locator("summary").click()
    held = caches.locator("li.is-held")
    expect(held).to_contain_text(rules.IN_ONEDRIVE)
    expect(held.locator("[data-move]")).to_have_count(0)
    expect(caches.locator("[data-move]")).to_have_count(2)
    # Report-only rules offer nothing to move.
    for key in (rules.RECYCLE_BIN, rules.MODEL_COPIES):
        expect(sheet.locator('details[data-rule="%s"] :is([data-move], [data-move-all])' % key)).to_have_count(0)
    page.wait_for_timeout(250)
    assert_layout_clean(page, allow={**FOOT_UNDER_SCROLLED_ROWS, "#reclaimRules summary": "rules below the fold of a sheet that scrolls on its own"})

    caches.locator("[data-move-all]").click()
    confirm = page.locator("#reclaimConfirm")
    expect(confirm.locator("#reclaimConfirmText")).to_contain_text("2 items, 4.00 MB on disk")
    expect(confirm).to_contain_text("only when you empty the Recycle Bin")
    surface(page, "largest.reclaim-confirm")
    _assert_over_column(page, "#reclaimConfirm")
    assert asked == []  # nothing is sent before the confirm
    confirm.locator("#reclaimConfirmMove").click()
    expect(page.locator("#reclaimResults")).to_contain_text(".pytest_cache not moved")
    (sent,) = asked
    assert "passkey" not in sent
    assert [sorted(i) for i in sent["items"]] == [["id", "kind", "root", "rule", "scan_id"]] * 2
    assert {i["rule"] for i in sent["items"]} == {rules.PYTHON_CACHES}
    assert errors == []


def test_a_device_that_cannot_move_is_told_why_and_offered_nothing(page: Page, app_url: str, tmp_path: Path) -> None:
    why = "To move from this device, add a passkey for it in Settings, under Remote access"
    page.route("**/api/reclaim", lambda route: _json(route, _listing(tmp_path, "off", why)))
    _open_reclaim(page, app_url)
    expect(page.locator("#reclaimHow")).to_have_text(why)
    expect(page.locator("#reclaimDialog :is([data-move], [data-move-all])")).to_have_count(0)


@pytest.mark.desktop_only  # the virtual authenticator is Chromium's
def test_a_passkey_is_added_then_answers_a_move(own_page: Page, app_url: str, tmp_path: Path) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("not on the live app")
    page = own_page
    # A passkey needs a name, not an address: the same instance as localhost.
    url = app_url.replace("127.0.0.1", "localhost")
    rp = passkey.RelyingParty("localhost", url)
    gate = passkey.PasskeyGate(tmp_path / "passkeys.json")
    gate.open_window()
    listing = _listing(tmp_path, "passkey")
    moved: list[int] = []
    digest = lambda items: passkey.digest([[i[k] for k in ("rule", "root", "scan_id", "kind", "id")] for i in items])  # noqa: E731

    def status(route: Route) -> None:
        _json(route, {"pc": False, "window_left": gate.window_left(), "devices": gate.devices(), "problem": ""})

    def move(route: Route) -> None:
        body = route.request.post_data_json
        try:
            gate.check_assertion(rp, body.get("passkey"), digest(body["items"]))
        except PermissionError as exc:
            _json(route, {"detail": str(exc)}, 403)
            return
        moved.append(len(body["items"]))
        _json(route, {"results": [{"name": "x", "status": "moved", "reason": ""}], "stale_roots": []})

    page.route("**/api/passkey", status)
    page.route("**/api/passkey/enroll/begin", lambda r: _json(r, gate.begin_enrolment(rp, r.request.post_data_json["label"])))
    page.route("**/api/passkey/enroll/finish", lambda r: _json(r, gate.finish_enrolment(rp, r.request.post_data_json)))
    page.route("**/api/reclaim", lambda r: _json(r, listing))
    page.route("**/api/reclaim/challenge", lambda r: _json(r, gate.begin_assertion(rp, digest(r.request.post_data_json["items"]))))
    page.route("**/api/reclaim/move", move)

    page.goto(url + "/")
    cdp = page.context.new_cdp_session(page)
    cdp.send("WebAuthn.enable")
    cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
        "isUserVerified": True, "automaticPresenceSimulation": True}})

    page.locator('.tab[data-tab="largest"]').click()
    page.locator("#paneLargest .open-settings").click()
    page.locator('[data-open="passkeys"]').click()
    surface(page, "settings.passkeys")
    page.locator("#passkeyAdd").click()
    expect(page.locator("#passkeyDevices .settings-row")).to_have_count(1)
    assert len(gate.devices()) == 1

    _open_reclaim(page, url)
    downloads = page.locator('details[data-rule="%s"]' % rules.OLD_DOWNLOADS)
    downloads.locator("summary").click()
    downloads.locator("[data-move]").first.click()
    page.locator("#reclaimConfirmMove").click()
    expect(page.locator("#toast")).to_contain_text("Moved 1 item")
    assert moved == [1]
