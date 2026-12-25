"""The loopback calls ignore the environment's CA bundle and proxy, and a failed terminate never blocks a restart.

A managed network sets ``REQUESTS_CA_BUNDLE`` / ``HTTPS_PROXY`` machine-wide; neither describes
this app's own self-signed listener on 127.0.0.1. The listener here is real HTTPS.
"""

from __future__ import annotations

import datetime
import socket
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app import launcher
from app.tray.respawn import make_restart
from app.webapp import manager as manager_module
from src.search_window.client import SearchClient


class _Handler(BaseHTTPRequestHandler):
    def _ok(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def do_GET(self) -> None:  # noqa: N802 - the http.server hook name
        self._ok()

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self._ok()

    def log_message(self, *args: Any) -> None:
        return


class _Quiet(HTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        return  # the probe's plain-HTTP fallback and a rejected handshake are expected


def _self_signed(folder: Path, name: str) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = folder / f"{name}.crt", folder / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path


@pytest.fixture
def port(tmp_path: Path) -> Iterator[int]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*_self_signed(tmp_path, "some-pc"))
    server = _Quiet(("127.0.0.1", 0), _Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


@pytest.fixture(params=["ca-bundle", "proxy"])
def hostile_env(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    if request.param == "ca-bundle":
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(_self_signed(tmp_path, "unrelated")[0]))
    else:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{dead}")


def test_the_tray_probe_reads_a_healthy_app(hostile_env: None, port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module.WebappManager, "port", property(lambda _self: port))
    assert manager_module.WebappManager().healthy() is True


def test_the_launcher_reaches_the_app(hostile_env: None, port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "resolve_bind", lambda _cfg: SimpleNamespace(local_url=f"https://127.0.0.1:{port}"))
    place = SimpleNamespace(as_request=lambda: {})
    assert launcher._send(place).status_code == 200  # type: ignore[arg-type]


def test_quick_search_reaches_the_app(hostile_env: None, port: int) -> None:
    assert SearchClient(lambda: f"https://127.0.0.1:{port}").folders("a") == {}


def test_a_terminate_that_raises_still_lets_the_restart_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone() -> None:
        raise OSError(22, "The handle is invalid", None, 6)

    manager = manager_module.WebappManager()
    manager._proc = SimpleNamespace(pid=101, poll=lambda: None, terminate=gone)  # type: ignore[assignment]
    monkeypatch.setattr(manager, "port_in_use", lambda: False)
    launched: list[bool] = []

    assert make_restart(manager, lambda: launched.append(True), lambda _line: None)() is True
    assert launched == [True]
