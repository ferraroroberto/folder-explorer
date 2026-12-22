"""The sign-in gate's request handling for callers on this PC, which need no token."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.webapp.server import app

LOCAL = ("127.0.0.1", 50000)
_ELSEWHERE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Origin": "https://example.invalid"}


def test_sign_in_gate_request_handling() -> None:
    """Only a GET may arrive from a page on another site; the app's own page and non-browser clients are unaffected."""
    with TestClient(app, client=LOCAL) as c:
        removed = c.delete("/api/searches/987654", headers=_ELSEWHERE)
        posted = c.post("/api/searches", headers={**_ELSEWHERE, "Content-Type": "text/plain"}, content=b'{"a":"=b"}')
        visited = c.get("/api/version", headers=_ELSEWHERE)
        own = c.delete("/api/searches/987654", headers={"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"})
        script = c.delete("/api/searches/987654")
    assert removed.status_code == 403 and removed.json()["reason"] == "other_site"
    assert posted.status_code == 403
    assert visited.status_code == 200
    assert own.status_code == 404 and script.status_code == 404


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "X-Real-IP", "CF-Connecting-IP", "Tailscale-Funnel-Request"])
def test_a_loopback_request_a_proxy_forwarded_signs_in_like_another_device(header: str) -> None:
    """A tunnel or proxy on this PC connects from loopback too; the header it stamps marks the caller as remote."""
    with TestClient(app, client=LOCAL) as c:
        assert c.get("/api/searches").status_code == 200
        forwarded = c.get("/api/searches", headers={header: "203.0.113.9"})
        assert forwarded.status_code == 401
        assert c.post("/api/open", headers={header: "203.0.113.9"}, json={}).status_code == 401


def test_this_pcs_own_address_with_a_forwarding_header_is_not_this_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.webapp import auth

    monkeypatch.setattr(auth, "is_local_address", lambda host: host == "198.51.100.7")
    own = ("198.51.100.7", 50000)
    with TestClient(app, client=own) as c:
        assert c.get("/api/searches").status_code == 200
        assert c.get("/api/searches", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 401
