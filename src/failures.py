"""What a failed run or read says to the page: the kind of error, never its text."""

from __future__ import annotations


def failure_text(exc: BaseException) -> str:
    """An exception's text can hold a path, so it goes to the log and only the type leaves the server."""
    return "%s (details in the log)" % type(exc).__name__
