"""The Settings sheet: remote access, the schedule and the download budget, the data structure viewer, then the folder lists (add and remove a scan root and an email folder, a refusal), Scans without settings, and the tray-click switch."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e._data_structure import walk_data_structure
from tests.e2e._layout_lint import assert_layout_clean
from tests.e2e._security import walk_security
from tests.e2e._settings import close_setting, open_setting
from tests.e2e._surface import surface
from tests.e2e.conftest import LIVE_PORT

# The sheet scrolls, so its controls above or below the visible part sit outside
# the viewport; the rows' and lists' own overflow is still linted.
BELOW_FOLD = {dialog + tag: "outside the visible part of the scrolling sheet"
              for dialog in ("#settingsDialog ", "#settingDialog ")
              for tag in ("button", "input", "select", "[role=switch]")}


def _add(section: Locator, path: str) -> None:
    section.locator(".folder-add input").fill(path)
    section.locator(".folder-add button[type=submit]").click()


def _ask_remove(page: Page, section: Locator, path: str) -> Locator:
    """Choose Remove on a folder's row and return the confirm sheet, open and naming that folder."""
    section.locator(".action-row", has_text=path).locator(".action-row-kebab").click()
    expect(page.get_by_role("menuitem", name="Remove")).to_be_visible()
    surface(page, "settings.folder-menu")
    page.get_by_role("menuitem", name="Remove").click()
    confirm = page.locator('dialog[data-track-view="folder-remove"]')
    expect(confirm).to_be_visible()
    expect(confirm.locator(".prose .mono")).to_have_text(path)
    return confirm


def _remove(page: Page, section: Locator, path: str) -> None:
    confirm = _ask_remove(page, section, path)
    confirm.locator('[data-confirm="remove"]').click()
    expect(confirm).to_be_hidden()


@pytest.fixture()
def saved_lists(page: Page, app_url: str) -> Iterator[None]:
    """Put the session app's folder lists back however the test ends, so later tests see the fixture roots."""
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("the lists write the settings: never on the live app")
    cfg = page.request.get(app_url + "/api/config").json()["config"]
    yield
    page.request.post(app_url + "/api/config", data={"email": cfg["email"]})
    page.request.post(app_url + "/api/config", data={"roots": cfg["roots"]})


@pytest.mark.usefixtures("saved_lists")
def test_settings_show_remote_access_and_the_schedule_and_edit_the_folder_lists(page: Page, app_url: str, tmp_path: Path) -> None:
    extra = tmp_path / "Invented archive"
    inbox = extra / "Inbox"
    inbox.mkdir(parents=True)
    page.goto(app_url + "/")
    page.locator('.tab[data-tab="scans"]').click()
    scans = page.locator("#paneScans")
    expect(scans).to_be_visible()
    assert scans.locator("textarea, input[type=text], #emailBudget").count() == 0

    scans.locator(".open-settings").click()
    expect(page.locator("#settingsDialog")).to_be_visible()
    surface(page, "settings.sheet")
    walk_data_structure(page)
    walk_security(page, app_url)
    remote = open_setting(page, "remote")
    surface(page, "settings.remote")
    expect(remote.locator("#remoteSwitchSlot [role=switch]")).to_have_attribute("aria-checked", "false")
    expect(remote.locator("#remoteNote")).to_contain_text("this PC only")
    close_setting(page)
    sheet = open_setting(page, "schedule")
    expect(sheet.locator("#scheduleSelect")).to_have_value("off")
    surface(page, "settings.schedule")
    close_setting(page)
    # A config that never set a download budget has no limit, and the menu offers that first.
    sheet = open_setting(page, "budget")
    expect(sheet.locator("#emailBudget")).to_have_value("")
    expect(sheet.locator("#emailBudget option").first).to_have_text("No limit (recommended)")
    surface(page, "settings.budget")
    close_setting(page)
    roots = open_setting(page, "roots").locator("#rootsEditor")
    expect(roots).to_be_visible()
    surface(page, "settings.roots")
    field, add = (roots.locator(".folder-add " + sel).bounding_box() for sel in ("input", "button"))
    # A fine pointer's 44px field box holds a 36px visible control (transparent hit inset); a coarse pointer's field is a real 44px.
    visible = 44 if page.evaluate("matchMedia('(pointer: coarse)').matches") else 36
    assert field and add and abs(add["height"] - visible) <= 1, "Add matches the field's visible height, not the 48px primary"
    assert abs((field["y"] + field["height"] / 2) - (add["y"] + add["height"] / 2)) <= 1
    before = roots.locator(".action-row").count()

    _add(roots, str(tmp_path / "Not there"))
    expect(roots.locator(".folder-error")).to_contain_text("Folder not found")
    _add(roots, str(extra))
    expect(roots.locator(".action-row")).to_have_count(before + 1)
    expect(roots.locator(".folder-error")).to_be_empty()
    close_setting(page)

    emails = open_setting(page, "email-roots").locator("#emailRootsEditor")
    _add(emails, str(inbox))
    expect(emails.locator(".action-row", has_text=str(inbox))).to_be_visible()
    surface(page, "settings.email-roots")
    assert_layout_clean(page, allow=BELOW_FOLD)
    close_setting(page)
    for name in ("exclude", "email-exclude", "remote-html", "explorer-window"):
        expect(open_setting(page, name).locator('[data-surface="settings.%s"]' % name)).to_be_visible()
        surface(page, "settings." + name)
        close_setting(page)

    roots = open_setting(page, "roots").locator("#rootsEditor")
    _remove(page, roots, str(extra))
    expect(roots.locator(".folder-error")).to_contain_text("Remove " + str(inbox) + " from email folders first")
    expect(roots.locator(".action-row")).to_have_count(before + 1)
    close_setting(page)

    emails = open_setting(page, "email-roots").locator("#emailRootsEditor")
    _remove(page, emails, str(inbox))
    expect(emails.locator(".action-row", has_text=str(inbox))).to_have_count(0)
    close_setting(page)
    roots = open_setting(page, "roots").locator("#rootsEditor")
    confirm = _ask_remove(page, roots, str(extra))
    surface(page, "doc.confirm")
    confirm.locator('[data-confirm="remove"]').click()
    expect(confirm).to_be_hidden()
    expect(roots.locator(".action-row")).to_have_count(before)
    expect(roots.locator(".folder-error")).to_be_empty()


def test_the_tray_click_switch_saves_with_a_toast_and_says_what_a_click_opens(page: Page, app_url: str) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("the switch writes the settings: never on the live app")
    page.goto(app_url + "/")
    page.locator("#paneSearch .home-settings").click()
    expect(page.locator("#settingsDialog")).to_be_visible()
    sheet = open_setting(page, "tray-click")
    tray = sheet.locator("#trayClickSlot [role=switch]")
    expect(tray).to_have_attribute("aria-checked", "true")
    expect(sheet.locator("#trayClickNote")).to_contain_text("opens the small Quick search window")
    surface(page, "settings.tray-click")
    try:
        tray.click()
        expect(tray).to_have_attribute("aria-checked", "false")
        expect(page.locator(".toast")).to_contain_text("Tray click opens the app")
        expect(sheet.locator("#trayClickNote")).to_contain_text("Quick search stays in the tray menu")
        assert page.request.get(app_url + "/api/config").json()["config"]["tray"] == {"left_click": "open_app"}
        tray.click()
        expect(tray).to_have_attribute("aria-checked", "true")
        expect(page.locator(".toast")).to_contain_text("Tray click opens Quick search")
    finally:
        page.request.post(app_url + "/api/config", data={"tray": {"left_click": "quick_search"}})


def test_the_archive_category_switch_is_off_by_default_and_saves(page: Page, app_url: str) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("the switch writes the settings: never on the live app")
    page.goto(app_url + "/")
    page.locator("#paneSearch .home-settings").click()
    expect(page.locator("#settingsDialog")).to_be_visible()
    sheet = open_setting(page, "outlook")
    surface(page, "settings.outlook")
    category = sheet.locator("#archiveCategorySlot [role=switch]")
    expect(category).to_have_attribute("aria-label", "Outlook category")
    expect(category).to_have_attribute("aria-checked", "false")
    expect(sheet.locator("#archiveCategoryNote")).to_contain_text("show no category row")
    try:
        category.click()
        expect(category).to_have_attribute("aria-checked", "true")
        expect(sheet.locator("#archiveCategoryNote")).to_contain_text("stamp it on the mail")
        assert page.request.get(app_url + "/api/config").json()["config"]["outlook"]["add_category"] is True
    finally:
        page.request.post(app_url + "/api/config", data={"outlook": {"add_category": False}})


def test_the_move_to_archive_switch_is_off_by_default_and_saves(page: Page, app_url: str) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("the switch writes the settings: never on the live app")
    page.goto(app_url + "/")
    page.locator("#paneSearch .home-settings").click()
    expect(page.locator("#settingsDialog")).to_be_visible()
    sheet = open_setting(page, "outlook")
    move = sheet.locator("#archiveMoveSlot [role=switch]")
    expect(move).to_have_attribute("aria-label", "Also archive in Outlook")
    expect(move).to_have_attribute("aria-checked", "false")
    expect(sheet.locator("#archiveMoveNote")).to_contain_text("leaves it where it is in Outlook")
    try:
        move.click()
        expect(move).to_have_attribute("aria-checked", "true")
        expect(sheet.locator("#archiveMoveNote")).to_contain_text("also move it to the Outlook folder")
        assert page.request.get(app_url + "/api/config").json()["config"]["outlook"]["move_to_archive"] is True
    finally:
        page.request.post(app_url + "/api/config", data={"outlook": {"move_to_archive": False}})


def test_the_archive_folder_field_is_empty_by_default_saves_and_empties_back(page: Page, app_url: str) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("the field writes the settings: never on the live app")
    page.goto(app_url + "/")
    page.locator("#paneSearch .home-settings").click()
    expect(page.locator("#settingsDialog")).to_be_visible()
    sheet = open_setting(page, "outlook")
    folder, note = sheet.locator("#archiveFolder"), sheet.locator("#archiveFolderNote")
    expect(folder).to_have_value("")
    expect(folder).to_have_attribute("placeholder", "Archive")
    expect(note).to_contain_text('the Outlook folder "Archive"')
    try:
        folder.fill("Archivo")
        folder.press("Tab")
        expect(note).to_contain_text('the Outlook folder "Archivo"')
        assert page.request.get(app_url + "/api/config").json()["config"]["outlook"]["archive_folder"] == "Archivo"
        folder.fill("")
        folder.press("Tab")
        expect(note).to_contain_text('the Outlook folder "Archive"')
        assert page.request.get(app_url + "/api/config").json()["config"]["outlook"]["archive_folder"] == "Archive"
    finally:
        page.request.post(app_url + "/api/config", data={"outlook": {"archive_folder": ""}})
