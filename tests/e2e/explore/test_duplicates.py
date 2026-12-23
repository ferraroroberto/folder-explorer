"""Duplicates in the browser: the groups, keeping one copy, and the Scans card. Nothing is moved.

The list is built by the real ``groups.listing`` over invented files; the move
is faked at the route. The one real call is "Find duplicates" on the disposable
instance, whose tiny fixture files are all under the threshold.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

from src.duplicates import groups
from src.duplicates.candidates import Candidate
from src.reclaim import rules
from src.settings.roots import Root
from tests.e2e._layout_lint import assert_layout_clean
from tests.e2e._surface import surface
from tests.e2e.conftest import FOOT_UNDER_SCROLLED_ROWS

GB = 1024 ** 3
MEDIA = Root("q", "Media disk", "Q:\\", "local")
CHANGED = "its bytes are not the same as the kept copy's any more"
KEPT_NOT_MOVED = {**FOOT_UNDER_SCROLLED_ROWS, "#dupesGroups summary": "groups below the fold of a sheet that scrolls on its own",
                  "#dupesGroups .list-row": "copies below the fold of a sheet that scrolls on its own"}


def _copy(i: int, size: int, *parts: str, blocked: str = "") -> groups.Copy:
    return groups.Copy(Candidate(MEDIA, i, ("Q:", *parts), size, size, 0), blocked or None)


def listing(mode: str = "pc", reason: str = "") -> dict[str, Any]:
    """Two groups: three copies of a recording, one of them in OneDrive, and two of an installer."""
    video = groups.Group(4 * GB, (
        _copy(1, 4 * GB, "Footage", "2024", "workshop-recording.mp4"),
        _copy(2, 4 * GB, "Users", "sample", "Downloads", "workshop-recording.mp4"),
        _copy(3, 4 * GB, "Users", "sample", "OneDrive - Contoso", "Talks", "workshop-recording.mp4", blocked=rules.IN_ONEDRIVE)))
    image = groups.Group(GB, (
        _copy(4, GB, "Installers", "design-suite-setup.iso"),
        _copy(5, GB, "Users", "sample", "Desktop", "to sort", "design-suite-setup.iso")))
    body = groups.listing([video, image])
    for group in body["groups"]:
        for copy in group["copies"]:
            copy["scan_id"] = 1
    return {**body, "move": {"mode": mode, "reason": reason}, "scanned_roots": 1, "min_mb": 50,
            "run": {"state": "ok", "reason": None, "running": False, "attention": False, "last": None, "finished_at": 1_700_000_000.0}}


def card(**over: Any) -> dict[str, Any]:
    """The Scans card's status while a run is in its second step."""
    counts = {"phase": 2, "files": 14, "done_files": 14, "total_bytes": 12 * GB, "done_bytes": 3 * GB}
    return {"state": "running", "reason": None, "running": True, "attention": False, "finished_at": None, "min_mb": 50,
            "last": {"id": 7, "status": "running", "message": None, "counts": counts}, **over}


def _json(route: Route, body: Any, status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def open_sheet(page: Page, url: str) -> None:
    page.goto(url + "/")
    page.locator('.tab[data-tab="largest"]').click()
    page.locator("#dupesOpen").click()


def test_keeping_one_copy_asks_first_and_names_both_sides(page: Page, app_url: str) -> None:
    asked: list[dict[str, Any]] = []
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def move(route: Route) -> None:
        asked.append(route.request.post_data_json)
        _json(route, {"results": [{"name": "workshop-recording.mp4", "where": "Q:\\Users\\sample\\Downloads", "status": "refused",
                                   "reason": CHANGED}], "stale_roots": []})

    page.route("**/api/duplicates", lambda route: _json(route, listing()))
    page.route("**/api/duplicates/move", move)
    open_sheet(page, app_url)
    sheet = page.locator("#dupesDialog")
    expect(sheet.locator("#dupesMeta")).to_contain_text("2 groups of identical files · 9.00 GB on disk could be freed")
    first = sheet.locator("details").first
    first.locator("summary").click()
    expect(first.locator("[data-keep]")).to_have_count(3)
    expect(first).to_contain_text(rules.IN_ONEDRIVE)
    surface(page, "largest.duplicates")
    page.wait_for_timeout(250)
    assert_layout_clean(page, allow=KEPT_NOT_MOVED)

    # Keeping the first: the other movable copy goes, the OneDrive one stays.
    first.locator("[data-keep]").first.click()
    confirm = page.locator("#dupesConfirm")
    expect(confirm.locator("#dupesConfirmKeep")).to_contain_text("Q:\\Footage\\2024")
    expect(confirm.locator("#dupesConfirmText")).to_contain_text("1 other copy, 4.00 GB on disk")
    expect(confirm.locator("#dupesConfirmList li")).to_have_count(1)
    expect(confirm.locator("#dupesConfirmStays")).to_contain_text("1 more copy stays")
    surface(page, "largest.duplicates-confirm")
    assert asked == []  # nothing is sent before the confirm
    confirm.locator("#dupesConfirmMove").click()
    expect(page.locator("#dupesResults")).to_contain_text("workshop-recording.mp4 in Q:\\Users\\sample\\Downloads not moved")
    (sent,) = asked
    assert sent == {"keep": {"root": "q", "scan_id": 1, "id": 1}, "move": [{"root": "q", "scan_id": 1, "id": 2}]}
    assert errors == []


@pytest.mark.desktop_only  # no geometry and no engine branch
def test_a_device_that_cannot_move_is_told_why_and_offered_nothing(page: Page, app_url: str) -> None:
    why = "To move from this device, add a passkey for it in Settings, under Remote access"
    page.route("**/api/duplicates", lambda route: _json(route, listing("off", why)))
    open_sheet(page, app_url)
    expect(page.locator("#dupesHow")).to_have_text(why)
    expect(page.locator("#dupesDialog details")).to_have_count(2)
    expect(page.locator("#dupesDialog [data-keep]")).to_have_count(0)


def test_the_scans_card_shows_a_runs_progress(page: Page, app_url: str) -> None:
    answer = [card()]
    page.route("**/api/duplicates/status", lambda route: _json(route, answer[0]))
    page.goto(app_url + "/")
    page.locator('.tab[data-tab="scans"]').click()
    shown = page.locator("#dupesCard")
    expect(shown.locator("#dupesProgress")).to_contain_text("Reading matching files in full: 3.00 GB of 12.0 GB")
    expect(shown.locator("#findDupes")).to_be_disabled()
    surface(page, "scans.duplicates")
    assert_layout_clean(page, allow=FOOT_UNDER_SCROLLED_ROWS)
    # The process died: its row still says running, and the card goes by the state derived from the free lock.
    answer[0] = card(state="interrupted", reason="the run stopped before it finished", running=False, attention=True)
    expect(shown.locator("#dupesCardNote")).to_have_text("Last run: the run stopped before it finished.")
    expect(shown.locator("#findDupes")).to_be_enabled()


@pytest.mark.desktop_only  # no geometry and no engine branch
def test_find_duplicates_runs_its_own_process_and_reports(page: Page, app_url: str) -> None:
    page.goto(app_url + "/")
    page.locator('.tab[data-tab="scans"]').click()
    shown = page.locator("#dupesCard")
    shown.locator("#findDupes").click()
    expect(shown.locator("#dupesCardNote")).to_contain_text("0 groups of identical files")
    expect(shown.locator("#dupesCardMeta")).to_contain_text("Checked")
    expect(shown.locator("#findDupes")).to_be_enabled()
