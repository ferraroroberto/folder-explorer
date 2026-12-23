"""Boot a disposable folder-explorer for the browser suite, scanned over an invented tree.

Every run gets its own data folder, config and free port, so the suite never
touches the live tray on 8453 or this PC's real index. Without
``FOLDER_EXPLORER_E2E_AUTOBOOT=1`` or ``--e2e-autoboot`` (the gate sets the first), the vendored live guard
refuses to run while 8453 is occupied unless ``FOLDER_EXPLORER_E2E_LIVE=1``
says to point read-only checks at the live app instead. A boot failure is a
test failure, never a skip. The instance runs with Outlook and every desktop
launch off (``FOLDER_EXPLORER_OUTLOOK`` / ``FOLDER_EXPLORER_DESKTOP``), so no
test can start anything on this PC; tests that open things fake the route.

Two projections run each test: Chromium at desktop size and WebKit on an
iPhone viewport; ``desktop_only`` keeps a test off the phone projection.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import Browser, BrowserContext, Page

from scripts.dev.disposable_webapp import WebappBootError, disposable_webapp
from tests.e2e._e2e_live_guard import require_disposable_instance
from tests.e2e._port_pool import pytest_runtest_makereport, pytest_terminal_summary  # noqa: F401 — the hooks pytest looks for here
from tests.e2e._surface import pytest_collection_modifyitems  # noqa: F401 — the hook pytest looks for here: capture mode runs only the tests that call surface()

LIVE_PORT = 8453
#: Rows scrolled out of view inside a pane that scrolls on its own still report page boxes under the footer.
FOOT_UNDER_SCROLLED_ROWS = {"#buildReadout": "rows scrolled out of a pane that scrolls on its own"}
LIVE_ENV = "FOLDER_EXPLORER_E2E_LIVE"
AUTOBOOT_ENV = "FOLDER_EXPLORER_E2E_AUTOBOOT"
_BOOT_TIMEOUT_S = 20.0
# A cold build downloads esbuild first; the cache makes every later one a second or two.
_BUNDLE_TIMEOUT_S = 90.0
logger = logging.getLogger(__name__)
# Playwright's own 30 s default turns a stuck locator into a silent wait; 15 s names it sooner.
_DEFAULT_TIMEOUT_MS = 15_000
#: The page's pause between two hand-off polls the server answers at once (PENDING_MS in archive.js).
HANDOFF_POLL_MS = 3_000


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--e2e-autoboot", action="store_true", default=False,
                     help="boot the disposable instance even while the live app holds its port (the design review's capture run passes it)")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "desktop_only: not run on the WebKit iPhone projection")
    if not config.option.browser:
        config.option.browser.extend(["chromium", "webkit"])


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, Any], browser_name: str, playwright: Any) -> dict[str, Any]:
    if browser_name == "webkit":
        return {**browser_context_args, **playwright.devices["iPhone 14"]}
    return {**browser_context_args, "viewport": {"width": 1440, "height": 900}}


# Deselected rather than skipped, so the collected count the node budget reads is what the gate runs.
# ``specname``, because the name ``pytest_collection_modifyitems`` is taken by the vendored hook above.
@pytest.hookimpl(specname="pytest_collection_modifyitems")
def pytest_deselect_desktop_only(config: pytest.Config, items: list[pytest.Item]) -> None:
    dropped = [item for item in items
               if item.get_closest_marker("desktop_only")
               and getattr(item, "callspec", None) and item.callspec.params.get("browser_name") == "webkit"]
    if dropped:
        items[:] = [item for item in items if item not in dropped]
        config.hook.pytest_deselected(items=dropped)


@pytest.fixture(scope="session")
def context(browser: Browser, browser_context_args: dict[str, Any]) -> Iterator[BrowserContext]:
    """One browser context per projection, shared by every case.

    A context of its own per case opens about six fresh sockets to the app, and every closed one
    parks a loopback port pair in TIME_WAIT (``_port_pool.py``); one context keeps those sockets
    and the HTTP cache warm across the run. ``page`` below hands each case a new tab and resets
    what a context keeps between cases.
    """
    shared = _open_context(browser, browser_context_args)
    yield shared
    shared.close()


def _open_context(browser: Browser, args: dict[str, Any]) -> BrowserContext:
    opened = browser.new_context(**args)
    opened.set_default_timeout(_DEFAULT_TIMEOUT_MS)
    opened.set_default_navigation_timeout(_DEFAULT_TIMEOUT_MS)
    # The server holds the page's hand-off poll open for up to 25 s, and screenshot settling waits for an
    # idle network. A test that hands a mail over routes the poll on its page, which takes precedence.
    opened.route("**/api/archive/pending*", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                        body='{"mail": null}'))
    return opened


@pytest.fixture
def own_page(browser: Browser, browser_context_args: dict[str, Any]) -> Iterator[Page]:
    """A page in a context of its own, for a case that leaves something on the context a reset cannot drop.

    A fake clock is the one such thing: it belongs to the whole context, so on the shared one it would
    stay installed for every later case. A case whose helper installs the clock itself takes this.
    """
    own = _open_context(browser, browser_context_args)
    try:
        yield own.new_page()
    finally:
        own.close()


@pytest.fixture
def clock_page(own_page: Page) -> Page:
    """A page whose timers a test can jump (``page.clock``), to prove that nothing happens later.

    Time still passes by itself until a test jumps it.
    """
    own_page.clock.install()
    return own_page


def _reset_context_state(context: BrowserContext, page: Page, app_url: str) -> None:
    """Drop what a case leaves in the shared context: other tabs, cookies, grants and the app's local storage."""
    for other in context.pages:
        if other is not page:
            other.close()
    page.goto(app_url + "/healthz")  # an app-origin document to clear that origin's storage from
    page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    context.clear_cookies()
    context.clear_permissions()
    # A clock belongs to the whole context and cannot be uninstalled, so name the case that left one.
    assert page.evaluate("() => String(setTimeout).includes('[native code]')"), (
        "this case left a fake clock on the shared context, where every later case would run on it: "
        "take own_page, or clock_page to jump timers")


@pytest.fixture
def page(context: BrowserContext, app_url: str) -> Iterator[Page]:
    tab = context.new_page()
    try:
        yield tab
    finally:
        _reset_context_state(context, tab, app_url)
        tab.close()


@pytest.fixture(scope="session")
def roots_count() -> int:
    return 2


@pytest.fixture(scope="session")
def app_url(request: pytest.FixtureRequest, roots_count: int) -> Iterator[str]:
    autoboot = os.environ.get(AUTOBOOT_ENV) == "1" or request.config.getoption("--e2e-autoboot")
    if not autoboot and require_disposable_instance(LIVE_PORT, LIVE_ENV):
        yield "http://127.0.0.1:%d" % LIVE_PORT
        return
    try:
        with disposable_webapp(roots_count=roots_count, startup_timeout=_BOOT_TIMEOUT_S) as url:
            _wait_for_js_bundle(url)
            yield url
    except WebappBootError as exc:
        pytest.fail(str(exc))


def _wait_for_js_bundle(url: str) -> None:
    """Block until the shell names the ES-module bundle, so the suite runs on it.

    Without Node the page keeps the separate modules by design, so that is a warning;
    with Node a bundle that never lands is a failure.
    """
    deadline = time.monotonic() + _BUNDLE_TIMEOUT_S
    while time.monotonic() < deadline:
        with urllib.request.urlopen(url + "/", timeout=5) as response:
            if "/static/js-bundle/" in response.read().decode("utf-8"):
                return
        time.sleep(1)
    if shutil.which("npx") is None:
        logger.warning("⚠️ no npx: the e2e run serves the ES modules separately")
        return
    pytest.fail(f"the ES-module bundle did not land within {_BUNDLE_TIMEOUT_S:g}s")
