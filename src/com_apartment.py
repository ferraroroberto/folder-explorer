"""The one COM apartment set-up: a single-threaded apartment on the calling thread, ended on the way out."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator


class ComUnavailableError(RuntimeError):
    """COM can't be started here (pywin32 missing, or Windows refused); carries the cause's own words."""


@contextmanager
def com_apartment() -> Iterator[None]:
    """Run the block inside a COM apartment; only a failed start raises :class:`ComUnavailableError`.

    CoInitialize is reference-counted, so a thread that already has an apartment pairs it with the uninitialize here.
    """
    try:
        import pythoncom  # noqa: PLC0415 - Windows only, imported where it is used

        pythoncom.CoInitialize()
    except Exception as exc:  # noqa: BLE001 - every way of not starting is the same answer to a caller
        raise ComUnavailableError(str(exc)) from exc
    try:
        yield
    finally:
        pythoncom.CoUninitialize()
