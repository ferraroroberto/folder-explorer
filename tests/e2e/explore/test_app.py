"""The rendered app: each tab, the folder tree and sheet, the type filter and scans."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e._filters import close_filters, open_filters
from tests.e2e._layout_lint import assert_layout_clean
from tests.e2e._shot import settle
from tests.e2e._surface import surface

TABS = ("search", "explore", "largest", "types", "scans")
TITLES = {"search": "Search", "explore": "Explore", "largest": "Largest", "types": "Types", "scans": "Scans"}
# The installed iPhone app's bottom safe-area inset (the home indicator) in portrait. Headless
# WebKit reports every env(safe-area-inset-*) as 0, so the pill test applies it from the page head.
HOME_INDICATOR_INSET = 34
# The vendored pill's outer geometry, the same in every fleet app: height, and the margin to
# the viewport's bottom, left and right edges.
PILL_HEIGHT = 61
PILL_MARGIN = 21


def _assert_pill_clears_safe_area(page: Page) -> None:
    """The phone pill keeps the fleet geometry and sits above the installed app's safe-area line.

    Under `viewport-fit=cover` the installed app's web view runs under the home indicator, while
    the pill's bottom offset is a fixed margin, so the device's inset applies; under
    `viewport-fit=auto` the web view ends above the indicator and the inset is 0."""
    viewport = page.locator('meta[name="viewport"]').get_attribute("content") or ""
    inset = HOME_INDICATOR_INSET if "viewport-fit=cover" in viewport else 0
    box = page.evaluate(
        """() => {
          const r = document.querySelector('nav.tabs').getBoundingClientRect();
          const labels = [...document.querySelectorAll('nav.tabs .tab-label')].map(l => {
            const b = l.getBoundingClientRect();
            return {top: b.top, bottom: b.bottom, cut: l.scrollWidth > l.clientWidth + 1};
          });
          return {w: innerWidth, h: innerHeight, left: r.left, right: r.right, top: r.top, bottom: r.bottom, labels};
        }"""
    )
    safe_line = box["h"] - inset
    assert box["bottom"] <= safe_line, f"pill bottom {box['bottom']} below the safe-area line {safe_line} ({viewport})"
    assert box["bottom"] - box["top"] == PILL_HEIGHT, box
    assert box["h"] - box["bottom"] == PILL_MARGIN and box["left"] == PILL_MARGIN, box
    assert box["w"] - box["right"] == PILL_MARGIN, box
    for label in box["labels"]:
        assert box["top"] <= label["top"] and label["bottom"] <= min(box["bottom"], safe_line), (label, box)
        assert not label["cut"], label
    expect(page.locator('meta[name="apple-mobile-web-app-status-bar-style"]')).to_have_attribute(
        "content", "black-translucent"
    )


def _open(page: Page, app_url: str) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(app_url + "/")
    page.locator('.tab[data-tab="explore"]').click()
    expect(page.locator("#tree .tree-row").first).to_be_visible()
    return errors


def _tab(page: Page, tab: str) -> Any:
    page.locator('.tab[data-tab="%s"]' % tab).click()
    pane = page.locator("#pane" + TITLES[tab])
    expect(pane).to_be_visible()
    return pane


def test_every_tab_leads_with_its_own_header_and_lays_out_clean(page: Page, app_url: str, browser_name: str) -> None:
    errors = _open(page, app_url)
    if browser_name == "webkit":
        _assert_pill_clears_safe_area(page)
    for theme in ("light", "dark"):
        page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        for tab in TABS:
            pane = _tab(page, tab)
            first = pane.locator("> *").first
            expect(first).to_have_class("card home-head")
            expect(first.locator(".home-title")).to_have_text(TITLES[tab])
            surface(page, tab + ".tab")
            page.wait_for_timeout(150)
            assert_layout_clean(page)
    assert errors == []


def test_tree_selecting_a_folder_shows_its_contents_and_the_basis_switches_totals(page: Page, app_url: str, browser_name: str) -> None:
    _open(page, app_url)
    videos = page.locator(".tree-main", has_text="Videos")
    videos.click()
    if browser_name == "webkit":
        sheet = page.locator("#contentsDialog")
        expect(sheet).to_be_visible()
        expect(sheet.locator(".list-row", has_text="drone-footage")).to_be_visible()
        surface(page, "explore.contents")
        assert_layout_clean(page)
        sheet.locator("[data-close]").click()
    else:
        expect(page.locator("#contentsDock .card-title")).to_have_text("Videos")
        expect(page.locator("#contentsDock .list-row", has_text="drone-footage")).to_be_visible()
    expect(page.locator("#scopePill")).to_contain_text("Videos")
    _tab(page, "largest")
    expect(page.locator("#topList .list-row").first).to_contain_text("river-01.mp4")
    _tab(page, "explore")
    expect(page.locator("#summary .stat-label").first).to_have_text("On disk")
    open_filters(page)
    surface(page, "chrome.filters")
    page.locator('#basisSeg [data-value="size"]').click()
    expect(page.locator("#filtersOpen")).to_have_attribute("aria-label", "Filters & sort, 1 on: totals by size")
    close_filters(page)
    expect(page.locator("#summary .stat-label").first).to_have_text("Total size")


def test_search_draws_before_the_type_list_which_the_filter_sheet_reads(page: Page, app_url: str) -> None:
    held: list[Route] = []
    page.route("**/api/types?*", lambda route: held.append(route))
    # Search asks for its data with nothing asked of the type list, the slow read after a scan.
    with page.expect_response("**/api/search/status*"):
        page.goto(app_url + "/")
    assert held == []
    _tab(page, "explore")
    with page.expect_request("**/api/types?*"):
        open_filters(page)
    held.pop().continue_()
    expect(page.locator('#typeSelect option[value="mp4"]')).to_have_count(1)


def test_type_filter_narrows_every_view(page: Page, app_url: str) -> None:
    _open(page, app_url)
    _tab(page, "types")
    page.locator('#typesList .list-row[data-ext="mp4"]').click()
    expect(page.locator("#typesFilterLine")).to_be_visible()
    _tab(page, "explore")
    names = page.locator("#tree .tree-label")
    expect(names).to_have_text(["Cloud drive", "Videos", "drone-footage"])
    _tab(page, "types")
    page.locator("#clearFilter").click()
    expect(page.locator("#typesFilterLine")).to_be_hidden()


def test_a_root_with_no_scan_yet_says_so_on_each_tree_tab(page: Page, app_url: str) -> None:
    def never_scanned(route: Route) -> None:
        body = route.fetch().json()
        for root in body["roots"]:
            root["current"] = None
        route.fulfill(status=200, json=body)

    page.route("**/api/roots", never_scanned)
    page.goto(app_url + "/")
    for tab in ("explore", "largest", "types"):
        empty = _tab(page, tab).locator(".pane-empty")
        expect(empty).to_contain_text("No scan of")
        expect(empty.get_by_role("button", name="Scan now")).to_be_visible()
        surface(page, tab + ".empty")


def test_each_update_notice_offers_its_one_action(page: Page, app_url: str) -> None:
    def moved_on(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "asset_hash": "0" * 8})

    page.route("**/api/restart/startup-check", lambda route: route.fulfill(
        status=200, json={"state": "behind", "target": "invented", "checked_at": "1"}))
    page.route("**/api/version", moved_on)
    page.goto(app_url + "/")
    startup = page.locator('[data-surface="app.startup-update"]')
    expect(startup.get_by_role("button", name="Pull and restart")).to_be_visible()
    surface(page, "app.startup-update")
    startup.get_by_role("button", name="Dismiss").click()
    expect(startup).to_be_hidden()
    # The build watch reads on the page's return to the foreground.
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    banner = page.locator('[data-surface="app.update-banner"]')
    expect(banner.get_by_role("button", name="Reload")).to_be_visible()
    surface(page, "app.update-banner")


@pytest.mark.desktop_only
def test_the_scan_progress_poll_outlives_a_failed_read(page: Page, app_url: str) -> None:
    reads: list[int] = []

    def roots(route: Route) -> None:
        reads.append(len(reads))
        if len(reads) == 2:  # the first poll: the connection drops mid-scan
            route.abort()
            return
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "scanning": True})

    page.route("**/api/roots", roots)
    with page.expect_event("requestfailed", timeout=10_000):
        page.goto(app_url + "/")
    page.wait_for_event("request", predicate=lambda r: r.url.endswith("/api/roots"), timeout=10_000)


def test_scans_lists_each_root_once_and_rescans(page: Page, app_url: str, roots_count: int) -> None:
    _open(page, app_url)
    _tab(page, "scans")
    rows = page.locator("#rootsList .root-row")
    expect(rows).to_have_count(roots_count)
    names = [t.strip() for t in rows.locator(".action-row-title").all_inner_texts()]
    assert len(set(names)) == len(names)
    expect(page.locator("#toolbar")).to_be_hidden()
    expect(page.locator("#emailCard")).to_be_visible()
    boxes = [page.locator(sel).bounding_box() for sel in ("#rescanAll", "#indexEmails")]
    assert all(boxes)
    left, right = boxes[0], boxes[1]
    assert abs(left["x"] - right["x"]) <= 1 and abs(left["width"] - right["width"]) <= 1
    assert abs(left["height"] - right["height"]) <= 1
    page.locator("#rescanAll").click()
    expect(page.locator(".toast")).to_be_visible()
    expect(page.locator("#rescanAll")).to_be_enabled(timeout=20_000)
    # A fixture rescan can end inside the nav pill's half-second spring to the Scans tab, whose
    # overshoot reaches past the bar; the lint measures the layout once that motion has ended.
    settle(page)
    assert_layout_clean(page)


def test_the_cleanup_shortlist_marks_a_largest_file_and_shows_it_in_explore(page: Page, app_url: str) -> None:
    # The instance is shared by every browser in the run: start from an empty list.
    for item in page.request.get(app_url + "/api/shortlist").json()["items"]:
        page.request.delete(app_url + "/api/shortlist/%d" % item["id"])
    _open(page, app_url)
    pane = _tab(page, "largest")
    entry = page.locator("#topList .row-item", has_text="river-01.mp4")
    sign = entry.get_by_role("img", name="On the shortlist")
    expect(sign).to_have_count(0)
    entry.locator(".row-kebab").click()
    page.locator(".row-menu-item", has_text="Bookmark").click()
    expect(sign).to_be_visible()
    entry.locator(".row-kebab").click()
    expect(page.locator(".row-menu-item", has_text="Remove bookmark")).to_be_visible()
    page.keyboard.press("Escape")
    opener = pane.locator("[data-shortlist-open]")
    expect(opener).to_contain_text("1 file")
    expect(_tab(page, "types").locator("[data-shortlist-meta]")).to_contain_text("1 file")
    _tab(page, "largest")
    opener.click()
    sheet = page.locator("#shortlistDialog")
    row = sheet.locator(".row-item", has_text="river-01.mp4")
    expect(row).to_contain_text("drone-footage")
    surface(page, "largest.shortlist")
    for theme in ("light", "dark"):
        page.evaluate("t => { document.documentElement.dataset.theme = t; }", theme)
        page.wait_for_timeout(150)
        assert_layout_clean(page)
    row.locator("[data-show]").click()
    expect(sheet).to_be_hidden()
    expect(page.locator("#paneExplore")).to_be_visible()
    expect(page.locator("#scopePill")).to_contain_text("drone-footage")
    _tab(page, "largest")
    opener.click()
    row.locator("[data-remove]").click()
    expect(sheet.locator(".rows-note")).to_contain_text("Nothing on the shortlist yet")


def _open_sheet(page: Page, opener: str, dialog: str) -> Any:
    page.locator(opener).click()
    sheet = page.locator(dialog)
    expect(sheet).to_be_visible()
    return sheet


def _close_sheet(sheet: Any) -> None:
    sheet.locator("[data-close]").first.click()
    expect(sheet).to_be_hidden()


def test_each_help_sheet_opens_over_its_tab_and_closes(page: Page, app_url: str, browser_name: str) -> None:
    _open(page, app_url)
    open_filters(page)
    sheet = _open_sheet(page, "#basisInfo", "#infoDialog")
    surface(page, "explore.sizes-info")
    _close_sheet(sheet)
    close_filters(page)
    _tab(page, "scans")
    sheet = _open_sheet(page, "#scanInfo", "#scanInfoDialog")
    surface(page, "scans.info")
    _close_sheet(sheet)
    sheet = _open_sheet(page, "#emailInfo", "#emailInfoDialog")
    surface(page, "scans.email-info")
    _close_sheet(sheet)
    if browser_name == "chromium":
        # The keyboard button shows only on a wide window with a mouse, which the desktop projection has.
        _tab(page, "search")
        sheet = _open_sheet(page, "#keysInfo", "#keysDialog")
        surface(page, "search.keys")
        _close_sheet(sheet)
