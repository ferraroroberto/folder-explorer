"""The Windows tray: owns the webapp process, watches it, and offers Quick search / Open / Rescan / Screenshot / Restart / Quit.

Started by ``tray.bat`` as ``pythonw -m app.tray``. One tray per session (a
named mutex); the webapp start retries with backoff, a dead webapp is
respawned through one ``RespawnGuard`` (never a second copy while the first
boots), and a wedged one (listening, not answering) is only reported.
Every start, retry, respawn and recovery is written to ``watchdog.log`` in
the runtime-data folder, the one record a console-less tray leaves.

The region screenshot (``src.snap``) runs in this process on a Tk thread of its own, its settings in the
**Screenshot** submenu; Settings' Available features switches the whole block off, and the tray then neither loads nor starts it.

A left click runs the menu's default item, which ``tray.left_click`` picks at
click time: the Quick search window (``src.search_window``) or the web app.
"""

from __future__ import annotations

import io
import logging
import os
import sys
import threading
import webbrowser
from typing import TYPE_CHECKING, Optional

# Under pythonw there is no console: anything that touches sys.stdout or
# sys.stderr would crash the tray, so bind them to a null sink first.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, io.TextIOWrapper(open(os.devnull, "wb"), encoding="utf-8"))

import pystray  # noqa: E402 -- after the stream rebind above
from PIL import Image  # noqa: E402

from app.tray.respawn import make_launch, make_on_wedge, make_restart  # noqa: E402
from app.tray.single_instance import SingleInstance  # noqa: E402
from app.tray.watchdog import (  # noqa: E402
    BreadcrumbLog,
    HealthWatchdog,
    RespawnGuard,
    retry_with_backoff,
)
from app.webapp.bind import resolve_bind  # noqa: E402
from app.webapp.manager import WebappManager  # noqa: E402
from src import config, features, scan_runner, store  # noqa: E402
from src.config import PROJECT_ROOT  # noqa: E402
from src.scan_lock import ScanBusy  # noqa: E402
from src.search_window import QuickSearch  # noqa: E402

if TYPE_CHECKING:
    from src.snap.service import SnapService

logger = logging.getLogger(__name__)

MUTEX_NAME = r"Local\folder-explorer-tray"


def left_click_searches() -> bool:
    """A left click opens Quick search (the default) rather than the web app; read per click, so Settings applies at once."""
    return config.load()["tray"]["left_click"] == "quick_search"


def local_base() -> str:
    """The web app's loopback address over the scheme its bind uses now, for the Quick search window's API calls."""
    return resolve_bind(config.load()).local_url


def start_screenshot(crumbs: BreadcrumbLog) -> "Optional[SnapService]":
    """The region screenshot's service, started beside the tray icon so a slow start never delays it; None when its feature block is off.

    The block is read once, at tray start: the Tk thread and the hotkey come up with the tray, so a change in Settings applies at the next
    start. The snap modules load only here, so a machine without tkinter or mss never imports them.
    """
    if not features.enabled(config.load(), "screenshot"):
        crumbs("screenshot is switched off (Settings, Available features)")
        return None
    from src.snap.service import SnapService

    snap = SnapService()
    threading.Thread(target=snap.start, name="snap-start", daemon=True).start()
    return snap


def screenshot_menu(snap: "Optional[SnapService]") -> tuple["pystray.MenuItem", ...]:
    """The tray's Screenshot submenu, or nothing when the block is off."""
    if snap is None:
        return ()
    from app.tray.snap_menu import snap_menu_item

    return (snap_menu_item(snap),)


def watch_screenshot_menu(snap: "Optional[SnapService]", icon: "pystray.Icon", stop: threading.Event) -> None:
    """Redraw the Screenshot submenu's checks when a setting changes, on or off the tray's own menu."""
    if snap is None:
        return
    from app.tray.snap_menu import refresh_when_config_changes

    snap.on_change = icon.update_menu
    threading.Thread(target=refresh_when_config_changes, args=(icon.update_menu, stop), name="snap-menu-watch", daemon=True).start()


def main() -> int:
    log_dir = store.data_dir()
    logging.basicConfig(level=logging.INFO, filename=str(log_dir / "tray.log"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", encoding="utf-8")
    crumbs = BreadcrumbLog(log_dir / "watchdog.log")
    instance = SingleInstance(MUTEX_NAME)
    if not instance.acquired:
        crumbs("tray already running in this session; exiting")
        return 0
    manager = WebappManager()
    stop = threading.Event()
    guard = RespawnGuard(crumbs)
    launch = make_launch(manager, guard, crumbs)
    restart = make_restart(manager, launch, crumbs)

    def start_webapp() -> None:
        crumbs("webapp start attempt")
        launch()

    def on_recover() -> None:
        guard.mark_healthy()
        crumbs("webapp recovered")

    on_wedge = make_on_wedge(manager, guard, crumbs, lambda: watchdog.rearm())
    watchdog = HealthWatchdog(manager.healthy, on_wedge, on_recover)

    def boot() -> None:
        try:
            retry_with_backoff(start_webapp, on_attempt_failed=lambda n, e: crumbs("start attempt %d failed: %s" % (n, e)))
            crumbs("webapp started")
        except Exception as exc:  # noqa: BLE001 -- recorded; the watchdog keeps trying
            crumbs("webapp failed to start after every retry: %s" % exc)
        watchdog.run(stop)

    quick = QuickSearch(local_base)
    snap = start_screenshot(crumbs)

    def on_open(icon: "pystray.Icon", item: object) -> None:
        webbrowser.open(manager.url)

    def on_quick_search(icon: "pystray.Icon", item: object) -> None:
        quick.show()

    def on_rescan(icon: "pystray.Icon", item: object) -> None:
        try:
            scan_runner.start_background(None, "tray")
            icon.notify("Scanning every root in the background.", "Folder explorer")
        except ScanBusy:
            icon.notify("A scan is already running.", "Folder explorer")

    def on_restart(icon: "pystray.Icon", item: object) -> None:
        crumbs("webapp restart from the tray menu")
        try:
            if not restart():
                icon.notify("The web app was not restarted: another process holds its port. Close it, then restart again.", "Folder explorer")
        except Exception as exc:  # noqa: BLE001
            crumbs("restart failed: %s" % exc)

    def on_quit(icon: "pystray.Icon", item: object) -> None:
        stop.set()
        if snap is not None:
            snap.stop()
        manager.stop()
        icon.stop()

    threading.Thread(target=boot, name="webapp-boot", daemon=True).start()
    icon = pystray.Icon(
        "folder-explorer",
        Image.open(PROJECT_ROOT / "assets" / "tray" / "folder-explorer.ico"),
        "Folder explorer",
        menu=pystray.Menu(
            pystray.MenuItem("Quick search", on_quick_search, default=lambda _item: left_click_searches()),
            pystray.MenuItem("Open", on_open, default=lambda _item: not left_click_searches()),
            pystray.MenuItem("Rescan now", on_rescan),
            *screenshot_menu(snap),
            pystray.MenuItem("Restart web app", on_restart),
            pystray.MenuItem("Quit", on_quit),
        ),
    )
    watch_screenshot_menu(snap, icon, stop)
    icon.run()
    instance.release()
    return 0
