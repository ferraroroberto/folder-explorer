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
from tests.unit.reclaim.invented import NOW, ONEDRIVE, drive, index_of

BLOCKED_REASON = "it is still there: something inside may be open in another program"
# The rules Clean all moves, in the sheet's order, and the ones it never sends.
CLEAN_ORDER = [rules.PYTHON_CACHES, rules.NODE_MODULES, rules.PACKAGE_CACHES, rules.TEMP_AND_DUMPS, rules.OLD_DOWNLOADS]
NEVER_SENT = {rules.RECYCLE_BIN, rules.MODEL_COPIES, rules.BUILD_OUTPUT, rules.OLD_PLAYWRIGHT}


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
    expect(held.locator("[data-anyway]")).to_have_count(1)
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
    expect(confirm).not_to_contain_text("OneDrive")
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


def test_a_one_by_one_rule_moves_all_after_every_folder_is_listed(page: Page, app_url: str, tmp_path: Path) -> None:
    listing, asked = _clean_all_page(page, app_url, tmp_path, lambda body: (200, _moved_all(body)))
    sheet = page.locator("#reclaimDialog")
    rule = next(r for r in listing["rules"] if r["key"] == rules.OLD_PLAYWRIGHT)
    assert rule["count"] == 1  # a single match still has Move all
    for key in (rules.OLD_PLAYWRIGHT, rules.BUILD_OUTPUT):
        sheet.locator('details[data-rule="%s"] summary' % key).click()
        expect(sheet.locator('details[data-rule="%s"] [data-move-all]' % key)).to_be_visible()
    sheet.locator('details[data-rule="%s"] [data-move-all]' % rules.BUILD_OUTPUT).click()
    build = next(r for r in listing["rules"] if r["key"] == rules.BUILD_OUTPUT)
    confirm = page.locator("#reclaimConfirm")
    expect(confirm.locator("#reclaimConfirmList li")).to_have_count(len(build["matches"]))
    expect(confirm.locator("#reclaimConfirmNote")).to_contain_text("can also hold source files")
    confirm.locator("#reclaimConfirmMove").click()
    expect(page.locator("#reclaimMeta")).to_contain_text("can be moved")
    assert [i["rule"] for i in asked[0]["items"]] == [rules.BUILD_OUTPUT] * len(build["matches"])


def test_onedrive_moves_only_after_move_anyway(page: Page, app_url: str, tmp_path: Path) -> None:
    def answer(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if len(asked) == 1:  # the plain move: one refused for being in OneDrive
            refused = {"name": "a", "status": "refused", "reason": rules.IN_ONEDRIVE, "onedrive": True, "retry": False}
            return 200, {"results": [refused] + _moved_all({"items": body["items"][1:]})["results"], "stale_roots": []}
        return 200, _moved_all(body)

    _, asked = _clean_all_page(page, app_url, tmp_path, answer)
    caches = page.locator('#reclaimDialog details[data-rule="%s"]' % rules.PYTHON_CACHES)
    caches.locator("summary").click()
    confirm = page.locator("#reclaimConfirm")

    caches.locator("li.is-held [data-anyway]").click()
    expect(confirm.locator("#reclaimConfirmNote")).to_contain_text("removes the cloud copy too")
    expect(confirm.locator("#reclaimConfirmMove")).to_have_text("Move anyway")
    confirm.locator("[data-close]").click()
    assert asked == []  # backing out moves nothing

    caches.locator("[data-move-all]").click()
    expect(confirm.locator("#reclaimConfirmMove")).to_have_text("Move to Recycle Bin")
    confirm.locator("#reclaimConfirmMove").click()
    results = page.locator("#reclaimResults")
    expect(results).to_contain_text("a not moved: " + rules.IN_ONEDRIVE)
    assert all("onedrive" not in i for i in asked[0]["items"])

    results.get_by_role("button", name="Move anyway").click()
    expect(confirm.locator("#reclaimConfirmNote")).to_contain_text("removes the cloud copy too")
    confirm.locator("#reclaimConfirmMove").click()
    expect(results).to_be_hidden()
    assert [(i["id"], i.get("onedrive")) for i in asked[1]["items"]] == [(asked[0]["items"][0]["id"], True)]


def test_try_again_sends_the_failed_item_after_a_confirm(page: Page, app_url: str, tmp_path: Path) -> None:
    def answer(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if len(asked) == 1:
            failed = {"name": "b", "status": "failed", "reason": BLOCKED_REASON, "onedrive": False, "retry": True}
            return 200, {"results": [failed] + _moved_all({"items": body["items"][1:]})["results"], "stale_roots": []}
        return 200, _moved_all(body)

    _, asked = _clean_all_page(page, app_url, tmp_path, answer)
    caches = page.locator('#reclaimDialog details[data-rule="%s"]' % rules.PYTHON_CACHES)
    caches.locator("summary").click()
    caches.locator("[data-move-all]").click()
    page.locator("#reclaimConfirmMove").click()
    page.locator("#reclaimResults").get_by_role("button", name="Try again").click()
    assert len(asked) == 1  # nothing is sent before the confirm
    page.locator("#reclaimConfirmMove").click()
    expect(page.locator("#reclaimResults")).to_be_hidden()
    assert asked[1]["items"] == asked[0]["items"][:1]


def test_a_device_that_cannot_move_is_told_why_and_offered_nothing(page: Page, app_url: str, tmp_path: Path) -> None:
    why = "To move from this device, add a passkey for it in Settings, under Remote access"
    page.route("**/api/reclaim", lambda route: _json(route, _listing(tmp_path, "off", why)))
    _open_reclaim(page, app_url)
    expect(page.locator("#reclaimHow")).to_have_text(why)
    expect(page.locator("#reclaimDialog :is([data-move], [data-move-all])")).to_have_count(0)


def _clean_all_page(page: Page, app_url: str, tmp_path: Path, answer: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The sheet open over the invented drive, its moves answered by ``answer(body)``; ``(listing, bodies sent)``."""
    listing = _listing(tmp_path, "pc")
    asked: list[dict[str, Any]] = []
    page.add_init_script("""
      window.__meta = [];
      new MutationObserver(() => { const t = document.getElementById('reclaimMeta'); if (t && t.textContent) window.__meta.push(t.textContent); })
        .observe(document, { subtree: true, childList: true, characterData: true });
    """)

    def move(route: Route) -> None:
        body = route.request.post_data_json
        asked.append(body)
        status, payload = answer(body)
        _json(route, payload, status)

    page.route("**/api/reclaim", lambda route: _json(route, listing))
    page.route("**/api/reclaim/move", move)
    _open_reclaim(page, app_url)
    return listing, asked


def _moved_all(body: dict[str, Any]) -> dict[str, Any]:
    return {"results": [{"name": "x", "status": "moved", "reason": ""} for _ in body["items"]], "stale_roots": []}


def test_clean_all_moves_every_group_after_one_confirm(page: Page, app_url: str, tmp_path: Path) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def answer(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        rule = body["items"][0]["rule"]
        if rule == rules.TEMP_AND_DUMPS:
            return 409, {"detail": "a scan is running: move after it finishes"}
        if rule == rules.OLD_DOWNLOADS:
            return 200, {"results": [{"name": "bundle.zip", "status": "failed", "reason": BLOCKED_REASON}]
                         + _moved_all({"items": body["items"][1:]})["results"], "stale_roots": []}
        return 200, _moved_all(body)

    listing, asked = _clean_all_page(page, app_url, tmp_path, answer)
    sheet = page.locator("#reclaimDialog")
    groups = {r["key"]: [m for m in r["matches"] if m["movable"]] for r in listing["rules"] if r["action"] == "all"}
    count = sum(len(g) for g in groups.values())

    button = sheet.locator("#reclaimCleanAll")
    expect(button).to_contain_text("Clean all ·")
    surface(page, "largest.reclaim")
    button.click()
    confirm = page.locator("#reclaimConfirm")
    expect(confirm.locator("#reclaimConfirmText")).to_contain_text("%d items," % count)
    expect(confirm.locator("#reclaimConfirmText")).to_contain_text("in 5 groups")
    expect(confirm.locator("#reclaimConfirmList li")).to_have_count(5)
    expect(confirm.locator("#reclaimConfirmNote")).to_contain_text("The Recycle Bin itself is not emptied.")
    expect(confirm.locator("#reclaimConfirmNote")).to_contain_text("build and dist (")
    expect(confirm.locator("#reclaimConfirmNote")).to_contain_text("Older Playwright browsers (")
    surface(page, "largest.reclaim-confirm")
    _assert_over_column(page, "#reclaimConfirm")
    assert asked == []  # nothing is sent before the confirm

    confirm.locator("#reclaimConfirmMove").click()
    results = page.locator("#reclaimResults")
    expect(results).to_contain_text("Python caches")
    expect(results.locator("li.is-ok")).to_have_count(3)  # Python caches, node_modules, pip and npm caches
    expect(results).to_contain_text("Temp files and crash dumps not moved: a scan is running")
    expect(results).to_contain_text("bundle.zip not moved: " + BLOCKED_REASON)
    expect(results).not_to_contain_text("Stopped")
    # One request per group, in the sheet's order, each naming that group's movable rows only; the next group ran after a refusal.
    assert [b["items"][0]["rule"] for b in asked] == CLEAN_ORDER
    assert all({i["rule"] for i in b["items"]} == {b["items"][0]["rule"]} for b in asked)
    assert [len(b["items"]) for b in asked] == [len(groups[k]) for k in CLEAN_ORDER]
    assert not NEVER_SENT & {i["rule"] for b in asked for i in b["items"]}
    seen = page.evaluate("window.__meta")
    for at, title in enumerate(["Python caches", "node_modules", "pip and npm caches", "Temp files and crash dumps", "Old installers"], 1):
        assert any(line.startswith("Cleaning group %d of 5: %s" % (at, title)) for line in seen), (at, seen)
    page.wait_for_timeout(250)
    surface(page, "largest.reclaim")
    assert errors == []


def test_clean_all_stops_at_a_move_that_is_not_confirmed(page: Page, app_url: str, tmp_path: Path) -> None:
    def answer(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if body["items"][0]["rule"] == rules.NODE_MODULES:
            return 200, {"results": [{"name": "left", "status": "not_confirmed", "reason": "no answer from Windows: check the folder and the Recycle Bin"}]
                         + _moved_all({"items": body["items"][1:]})["results"], "stale_roots": []}
        return 200, _moved_all(body)

    _, asked = _clean_all_page(page, app_url, tmp_path, answer)
    page.locator("#reclaimCleanAll").click()
    page.locator("#reclaimConfirmMove").click()
    results = page.locator("#reclaimResults")
    expect(results).to_contain_text("Stopped: a move was not confirmed")
    expect(results).to_contain_text("left not confirmed: no answer from Windows")
    for title in ("pip and npm caches", "Temp files and crash dumps", "Old installers and archives in Downloads"):
        expect(results).to_contain_text(title + " not attempted")
    assert [b["items"][0]["rule"] for b in asked] == CLEAN_ORDER[:2]


def test_clean_all_is_not_offered_where_nothing_can_move(page: Page, app_url: str, tmp_path: Path) -> None:
    page.route("**/api/reclaim", lambda route: _json(route, _listing(tmp_path, "off", "Moving is off for this instance")))
    _open_reclaim(page, app_url)
    expect(page.locator("#reclaimCleanAll")).to_be_hidden()


def _enrolled_device(page: Page, app_url: str, tmp_path: Path) -> tuple[str, list[int], dict[str, Any]]:
    """A page with a passkey added from Settings through a virtual authenticator; ``(url, sizes of the moves the gate allowed, listing)``."""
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
    return url, moved, listing


@pytest.mark.desktop_only  # the virtual authenticator is Chromium's
def test_a_passkey_is_added_then_answers_a_move(own_page: Page, app_url: str, tmp_path: Path) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("not on the live app")
    page = own_page
    url, moved, _ = _enrolled_device(page, app_url, tmp_path)

    _open_reclaim(page, url)
    downloads = page.locator('details[data-rule="%s"]' % rules.OLD_DOWNLOADS)
    downloads.locator("summary").click()
    downloads.locator("[data-move]").first.click()
    page.locator("#reclaimConfirmMove").click()
    expect(page.locator("#toast")).to_contain_text("Moved 1 item")
    assert moved == [1]


@pytest.mark.desktop_only  # the virtual authenticator is Chromium's
def test_clean_all_from_a_device_asks_a_passkey_after_a_tap_for_each_group(own_page: Page, app_url: str, tmp_path: Path) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("not on the live app")
    page = own_page
    url, moved, listing = _enrolled_device(page, app_url, tmp_path)
    groups = [[m for m in rule["matches"] if m["movable"]] for rule in listing["rules"] if rule["key"] in CLEAN_ORDER]

    _open_reclaim(page, url)
    page.locator("#reclaimCleanAll").click()
    expect(page.locator("#reclaimConfirmNote")).to_contain_text("Each group asks for your passkey")
    page.locator("#reclaimConfirmMove").click()
    # The first group answers its passkey at once; each later one waits for a tap.
    for rule_at in range(1, len(CLEAN_ORDER)):
        expect(page.locator("#reclaimContinue")).to_be_visible()
        assert len(moved) == rule_at
        page.locator("#reclaimContinue").click()
    expect(page.locator("#toast")).to_contain_text("Moved %d items" % len(CLEAN_ORDER))
    assert moved == [len(g) for g in groups]
    expect(page.locator("#reclaimContinue")).to_be_hidden()
