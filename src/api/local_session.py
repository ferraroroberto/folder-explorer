"""The HTTP session for this app's own server on this PC, for the processes that call it over loopback."""

from __future__ import annotations

import requests

from src.pooled_http import build_session


def local_session(pool_size: int = 1) -> requests.Session:
    """A pooled session for ``127.0.0.1``, which the tailnet certificate does not name, so it is not verified."""
    session = build_session(pool_size=pool_size)
    # security-exempt: this app's own server on 127.0.0.1, whose certificate names the tailnet host
    session.verify = False
    # Off the environment: a CA bundle there overrides verify=False, and a proxy cannot reach loopback.
    session.trust_env = False
    try:
        import urllib3  # noqa: PLC0415 - only its warning filter is needed

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except ImportError:
        pass
    return session
