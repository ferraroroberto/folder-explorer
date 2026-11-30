"""Where the Archive window opens: centred across the work area, near its top, and inside it on a short screen."""

from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path
from typing import Iterator

import pytest

from src.archive_window import theme
from src.archive_window.view import CHROME, TOP_MARGIN, WIDTH, ArchiveView
from tests.archive.window.test_archive_window import _doc, root  # noqa: F401 - the invented mail

# A work area that starts away from the screen's origin, as a second monitor or a side taskbar gives.
WORK = (100, 50, 2020, 1130)
SHORT = (0, 0, 1920, 500)


@pytest.fixture()
def hidden(tk_root: tk.Tk) -> Iterator[tk.Toplevel]:
    """A top-level that is never mapped: Tk still lays it out and keeps the position asked for."""
    top = tk.Toplevel(tk_root)
    top.withdraw()
    yield top
    top.destroy()


def _open(top: tk.Toplevel, root: Path, work: tuple[int, int, int, int]) -> tuple[ArchiveView, int, int]:  # noqa: F811
    """Build the window over the invented mail and answer it with the ``x, y`` it asked to open at."""
    view = ArchiveView(_doc(root), lambda *_a: {}, None, theme.palette(False), top, work_area=lambda: work)  # type: ignore[arg-type]
    view.build()
    top.update_idletasks()
    x, y = (int(n) for n in re.findall(r"-?\d+", top.wm_geometry())[2:])
    return view, x, y


def test_the_window_opens_centred_near_the_top_of_the_work_area(hidden: tk.Toplevel, root: Path) -> None:  # noqa: F811
    view, x, y = _open(hidden, root, WORK)
    assert hidden.winfo_reqheight() + CHROME + TOP_MARGIN <= WORK[3] - WORK[1] and not view.clamped, "the invented mail fits below the margin"
    assert (x, y) == (WORK[0] + (WORK[2] - WORK[0] - WIDTH) // 2, WORK[1] + TOP_MARGIN)


def test_on_a_short_screen_the_first_placement_stays_inside_the_work_area(hidden: tk.Toplevel, root: Path) -> None:  # noqa: F811
    view, _x, y = _open(hidden, root, SHORT)
    assert hidden.winfo_reqheight() > SHORT[3] - CHROME, "the screen is shorter than the content"
    # A never-shown window does not take the held height, so what is read back is that it was asked for.
    assert view.clamped and y == SHORT[1]
