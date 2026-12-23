"""Settings' Security group: set the password in the sheet, sign in with it, and the restart it may offer."""

from __future__ import annotations

import json
import re

from playwright.sync_api import Locator, Page, Route, expect

from scripts.dev.disposable_webapp import E2E_TOKEN
from tests.e2e._surface import surface

PASSWORD = "invented-e2e-password"


def _fill(sheet: Locator, first: str, second: str) -> None:
    sheet.locator(".security-password-new").fill(first)
    sheet.locator(".security-password-confirm").fill(second)
    sheet.locator(".security-password-save").click()


def _answer_restart_needed(route: Route) -> None:
    if route.request.method == "POST":
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"restart_needed": True}))
    else:
        route.continue_()


def walk_security(page: Page, app_url: str) -> None:
    """From the open Settings pane; it stores a password in the disposable instance's own hash file."""
    group = page.locator('#settingsDialog [data-surface="shared.security"]')
    row = group.locator("#securityPasswordRow")
    value = row.locator("[data-security-password-state]")
    group.scroll_into_view_if_needed()
    # A legacy password in the checkout's .env, or an earlier run on this instance, already reads Set.
    expect(value).to_have_text(re.compile("^(Set|Not set)$"))
    surface(page, "shared.security")

    row.click()
    sheet = page.locator('dialog[data-surface="shared.set-password"]')
    expect(sheet).to_be_visible()
    surface(page, "shared.set-password")
    _fill(sheet, PASSWORD, PASSWORD + "-typo")
    expect(sheet.locator(".security-password-error")).to_have_text("The two passwords differ")
    _fill(sheet, PASSWORD, PASSWORD)
    expect(sheet.locator(".security-password-hint")).to_have_text("Sign-ins use the new password from now on.")
    sheet.locator(".security-password-done").click()
    expect(value).to_have_text("Set")
    signed_in = page.request.post(app_url + "/api/login", data={"password": PASSWORD})
    assert signed_in.status == 200 and signed_in.json() == {"token": E2E_TOKEN}, "no restart between the save and the sign-in"

    # An app that started on this PC only answers restart_needed; the answer is faked and nothing is ever restarted.
    page.route("**/api/security/password", _answer_restart_needed)
    row.click()
    _fill(sheet, PASSWORD, PASSWORD)
    restart = sheet.locator(".security-password-restart")
    expect(restart).to_be_visible()
    restart.click()
    restart_sheet = page.locator('dialog[data-surface="app.restart-sheet"]')
    expect(restart_sheet).to_be_visible()
    expect(sheet).to_be_hidden()
    page.keyboard.press("Escape")
    expect(restart_sheet).to_be_hidden()
    page.unroute("**/api/security/password")
