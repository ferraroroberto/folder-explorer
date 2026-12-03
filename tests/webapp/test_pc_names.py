"""A caller counts as this PC only when its request names this PC, not merely when it arrives over loopback."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.webapp import auth
from app.webapp.server import app

LOCAL = ("127.0.0.1", 50000)


def _scope(host: bytes | None, peer: str = "127.0.0.1") -> dict[str, object]:
    headers = [(b"host", host)] if host is not None else []
    return {"type": "http", "path": "/api/config", "client": (peer, 50000), "headers": headers}


@pytest.mark.parametrize("host", [b"127.0.0.1:8453", b"localhost:8453", b"LOCALHOST", b"[::1]:8453", b"127.0.0.1", None])
def test_loopback_naming_this_pc_is_this_pc(host: bytes | None) -> None:
    assert auth.is_pc_itself(_scope(host))


@pytest.mark.parametrize("host", [b"site.invalid:8453", b"site.invalid", b"localhost.site.invalid:8453"])
def test_loopback_naming_another_host_is_not_this_pc(host: bytes) -> None:
    assert not auth.is_pc_itself(_scope(host))


def test_machine_name_is_this_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth, "this_pc_names", lambda: frozenset({"pc-invented", "pc-invented.tail-invented.ts.net"}))
    assert auth.is_pc_itself(_scope(b"PC-Invented:8453"))
    assert auth.is_pc_itself(_scope(b"pc-invented.tail-invented.ts.net:8453"))


def test_api_over_loopback_naming_another_host_needs_sign_in(isolated: Path) -> None:
    with TestClient(app, client=LOCAL, base_url="http://site.invalid:8453") as c:
        assert c.get("/api/config").status_code == 401
        assert c.post("/api/config", json={}).status_code == 401
        assert c.post("/api/open", json={}).status_code == 401


def test_api_over_loopback_naming_this_pc_passes(isolated: Path) -> None:
    with TestClient(app, client=LOCAL, base_url="http://127.0.0.1:8453") as c:
        assert c.get("/api/config").status_code == 200
    with TestClient(app, client=LOCAL, base_url="http://localhost:8453") as c:
        assert c.get("/api/config").status_code == 200
