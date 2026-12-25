"""The app's calls to its own loopback server go through ``safe_outbound``, against a real local listener.

Four callers (the Outlook hand-off, the install probe, the standalone restart's build check and the
disposable webapp's health poll) each reach ``127.0.0.1:<port>``. They all stay on loopback and
answer the same way a plain client did: a body for a 2xx, nothing for a refusal or a dead port.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from app import outlook
from scripts import standalone_restart
from scripts.dev import disposable_webapp
from src import safe_outbound
from src.install import probes

BUILD = {"git_sha": "abc1234", "asset_hash": "h1"}


class _Handler(BaseHTTPRequestHandler):
    seen: list[dict[str, Any]] = []

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - the http.server hook name
        if self.path == "/api/version":
            self._send(200, json.dumps(BUILD).encode())
        elif self.path == "/healthz":
            self._send(200, b"ok")
        else:
            self._send(404, b"{}")

    def do_POST(self) -> None:  # noqa: N802
        doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(doc)
        if self.path == "/api/archive/handoff":
            self._send(200, json.dumps({"shown": True}).encode())
        elif self.path == "/refused":
            self._send(403, b"{}")
        else:
            self._send(200, b"not json")

    def log_message(self, *args: Any) -> None:
        return


@pytest.fixture
def base() -> Iterator[str]:
    _Handler.seen = []
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _dead_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_the_handoff_posts_json_and_reads_the_answer(base: str) -> None:
    assert outlook._post_json(base + "/api/archive/handoff", {"a": 1}, 2) == (200, {"shown": True})
    assert _Handler.seen == [{"a": 1}]


def test_the_handoff_reports_a_refusal_by_its_status_and_a_non_json_answer_as_unreachable(base: str) -> None:
    assert outlook._post_json(base + "/refused", {}, 2) == (403, {})
    with pytest.raises(OSError, match="isn't JSON"):
        outlook._post_json(base + "/other", {}, 2)


def test_the_handoff_to_a_dead_port_is_an_oserror(base: str) -> None:
    with pytest.raises(OSError):
        outlook._post_json(f"http://127.0.0.1:{_dead_port()}/api/archive/handoff", {}, 1)


def test_the_handoff_turns_a_refused_address_into_an_oserror() -> None:
    """A non-loopback private address is never reached, even though the caller names it."""
    with pytest.raises(OSError, match="refused"):
        outlook._post_json("http://192.168.1.1/api/archive/handoff", {}, 1)


def test_the_install_probe_reads_the_served_build(base: str) -> None:
    assert probes.served_sha(int(base.rsplit(":", 1)[1])) == "abc1234"
    assert probes.served_sha(_dead_port()) is None


def test_the_standalone_restart_reads_only_this_apps_version_body(base: str) -> None:
    assert standalone_restart._served_sha(base + "/api/version") == "abc1234"
    assert standalone_restart._served_sha(base + "/missing") is None
    assert standalone_restart._served_sha(f"http://127.0.0.1:{_dead_port()}/api/version") is None


def test_the_disposable_webapp_polls_health_on_loopback(base: str) -> None:
    assert disposable_webapp._healthy(base) is True
    assert disposable_webapp._healthy(f"http://127.0.0.1:{_dead_port()}") is False


def test_the_helper_refuses_a_private_address_these_callers_never_name() -> None:
    with pytest.raises(safe_outbound.OutboundRefused):
        safe_outbound.fetch("http://192.168.1.1/", allow_loopback=True, timeout=1)
