"""The row menus of Explore and Largest on and off the PC, Explore's hidden-items switch and double-click, with the open route faked."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e._layout_lint import assert_layout_clean
from tests.e2e._surface import surface
from tests.e2e.conftest import FOOT_UNDER_SCROLLED_ROWS, LIVE_PORT
from tests.fixture_tree import HIDDEN_FILE, HIDDEN_FOLDER


def _wait_for(page: Page, asked: list[dict[str, Any]], n: int) -> dict[str, Any]:
    for _ in range(50):
        if len(asked) >= n:
            return asked[n - 1]
        page.wait_for_timeout(100)
    pytest.fail("the page never asked to open item %d" % n)


@pytest.mark.desktop_only
def test_hidden_items_switch_and_opening_items_on_and_off_the_pc(page: Page, app_url: str) -> None:
    if app_url.endswith(":%d" % LIVE_PORT):
        pytest.skip("the switch writes the settings: never on the live app")
    asked: list[dict[str, Any]] = []

    def fake_open(route: Route) -> None:
        asked.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body='{"status": "opened"}')

    page.route("**/api/open", fake_open)
    page.goto(app_url + "/")
    page.locator('.tab[data-tab="explore"]').click()
    dock = page.locator("#contentsDock")
    switch = dock.locator('[data-act="hidden"]')
    expect(switch).to_have_attribute("aria-checked", "false")
    expect(dock.locator(".contents-note")).to_have_text("2 hidden items not listed. Sizes include hidden items.")
    expect(page.locator("#tree .tree-label", has_text=HIDDEN_FOLDER)).to_have_count(0)

    switch.click()
    expect(page.locator("#tree .tree-label", has_text=HIDDEN_FOLDER)).to_be_visible()
    expect(dock.locator(".row-item.is-hidden")).to_have_count(2)
    expect(dock.locator(".row-item.is-hidden .hidden-mark").first).to_be_visible()
    assert_layout_clean(page, allow=FOOT_UNDER_SCROLLED_ROWS)
    page.reload()
    expect(page.locator("#contentsDock [data-act=hidden]")).to_have_attribute("aria-checked", "true")
    page.locator("#contentsDock [data-act=hidden]").click()
    expect(page.locator("#contentsDock .list-row", has_text=HIDDEN_FILE)).to_have_count(0)

    notes = dock.locator('.list-row[data-open="file"]', has_text="notes.txt")
    file_id = int(notes.get_attribute("data-id") or "-1")
    notes.dblclick()
    first = _wait_for(page, asked, 1)
    assert (first["kind"], first["id"], first["verb"]) == ("file", file_id, "open")

    dock.locator(".row-item", has_text="notes.txt").locator(".row-kebab").click()
    menu = page.locator(".row-menu")
    expect(menu.locator(".row-menu-label")).to_have_text(["Open", "Edit", "Show in File Explorer", "Copy path"])
    surface(page, "explore.row-menu")
    menu.locator(".row-menu-item", has_text="Edit").click()
    assert _wait_for(page, asked, 2)["verb"] == "edit"

    videos = page.locator(".tree-main", has_text="Videos")
    folder_id = int(videos.get_attribute("data-id") or "-1")
    videos.dblclick()
    third = _wait_for(page, asked, 3)
    assert (third["kind"], third["id"], third["verb"]) == ("folder", folder_id, "explore")
    assert all(a["scan_id"] == asked[0]["scan_id"] and a["root"] for a in asked)

    # A caller off the PC: the same folder listing says opening is not possible, and the menu offers only the copy.
    def as_remote(route: Route) -> None:
        body = route.fetch().json()
        body["can_open"] = False
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route("**/api/folder?*", as_remote)
    page.reload()
    page.locator('.tab[data-tab="explore"]').click()
    dock.locator(".row-item", has_text="notes.txt").locator(".row-kebab").click()
    menu = page.locator(".row-menu")
    expect(menu.locator(".row-menu-head")).to_have_text("Opening files and folders works on the PC")
    expect(menu.locator(".row-menu-label")).to_have_text(["Copy path"])


def _invented_roots(route: Route) -> None:
    """The roots under invented paths: the menu prints the full path, and a capture must not show this machine's."""
    body = route.fetch().json()
    for root in body["roots"]:
        root["path"] = "X:\\Invented\\" + root["name"]
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def test_a_largest_row_menu_copies_the_path_and_opens_only_on_the_pc(page: Page, app_url: str) -> None:
    asked: list[dict[str, Any]] = []

    def fake_open(route: Route) -> None:
        asked.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body='{"status": "opened"}')

    page.route("**/api/open", fake_open)
    page.route("**/api/roots", _invented_roots)
    # No clipboard API, so the copy takes its fallback; what the fallback selected is what gets recorded.
    page.add_init_script("""
        Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
        document.execCommand = () => { window.__copied = document.activeElement.value; return true; };
    """)
    page.goto(app_url + "/")
    page.locator('.tab[data-tab="largest"]').click()
    entry = page.locator("#topList .row-item", has_text="river-01.mp4")
    full_path = "X:\\Invented\\Cloud drive\\Videos\\drone-footage\\river-01.mp4"
    expect(entry.locator(".list-row")).to_have_attribute("title", re.compile("^" + re.escape(full_path) + "\n"))
    expect(entry.locator(".row-mark")).to_have_count(0)

    menu = page.locator(".row-menu")
    labels = menu.locator(".row-menu-label")
    kebab = entry.locator(".row-kebab")
    kebab.click()
    expect(labels).to_have_text(["Copy path", "Open file", "Open folder", re.compile("^(Remove bookmark|Bookmark)$")])
    expect(menu.locator(".row-menu-head")).to_have_text(full_path, use_inner_text=True)
    surface(page, "largest.row-menu")
    for theme in ("light", "dark"):
        page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        page.wait_for_timeout(150)
        assert_layout_clean(page, allow=FOOT_UNDER_SCROLLED_ROWS)
    menu.locator(".row-menu-item", has_text="Copy path").click()
    expect(page.locator(".toast")).to_contain_text("Path copied")
    assert page.evaluate("window.__copied") == full_path

    kebab.click()
    menu.locator(".row-menu-item", has_text="Open file").click()
    first = _wait_for(page, asked, 1)
    kebab.click()
    menu.locator(".row-menu-item", has_text="Open folder").click()
    second = _wait_for(page, asked, 2)
    assert (first["kind"], first["verb"], second["verb"]) == ("file", "open", "reveal")
    assert first["id"] == second["id"] and first["root"] and first["scan_id"] == second["scan_id"]

    def as_remote(route: Route) -> None:
        body = route.fetch().json()
        body["can_open"] = False
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route("**/api/top?*", as_remote)
    page.reload()
    page.locator('.tab[data-tab="largest"]').click()
    kebab.click()
    expect(labels).to_have_text(["Copy path", re.compile("^(Remove bookmark|Bookmark)$")])
    expect(menu.locator(".row-menu-head")).to_contain_text("Opening files and folders works on the PC")
