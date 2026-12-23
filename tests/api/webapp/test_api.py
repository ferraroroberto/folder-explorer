"""The HTTP API: browse, scan, settings, the sign-in gate and the bind rule."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.webapp import bind as app_bind
from app.webapp.bind import page_base, resolve_bind
from app.webapp.server import app
from src.remote_bind import (
    STATE_NO_PASSWORD,
    STATE_OFF,
    STATE_SELF_SIGNED,
    STATE_TAILNET,
)
from tests.conftest import write_config
from tests.fixture_tree import FILES, TOTAL_BYTES, build_tree, make_sparse

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("100.64.0.7", 50000)


@pytest.fixture()
def scanned(isolated: Path) -> str:
    write_config(isolated, roots=[str(build_tree(isolated / "Invented root"))])
    with TestClient(app, client=LOCAL) as c:
        assert c.post("/api/scan", json={}).status_code == 202
        for _ in range(100):
            if not c.get("/api/scan").json()["scanning"]:
                break
            time.sleep(0.05)
        return c.get("/api/roots").json()["roots"][0]["key"]


def test_browse_endpoints_answer_from_the_index(scanned: str) -> None:
    with TestClient(app, client=LOCAL) as c:
        tree = c.get("/api/tree", params={"root": scanned}).json()
        assert tree["folder"]["size"] == TOTAL_BYTES and tree["path"][0]["name"] == "Invented root"
        assert c.get("/api/top", params={"root": scanned, "n": 1}).json()["files"][0]["name"] == "river-01.mp4"
        assert c.get("/api/percentile", params={"root": scanned, "p": 10}).json()["count"] == 2
        assert c.get("/api/types", params={"root": scanned}).json()["count"] > 5
        summary = c.get("/api/summary", params={"root": scanned, "type": "-"}).json()
        assert summary["totals"]["files"] == 1
        nested = c.get("/api/folder", params={"root": scanned, "mode": "nested"}).json()
        assert nested["total_items"] == len(FILES)
        assert c.get("/api/tree", params={"root": scanned, "basis": "bogus"}).status_code == 400
        assert c.get("/api/tree", params={"root": scanned, "folder": 9999}).status_code == 404
        assert c.get("/api/tree", params={"root": "unknown"}).status_code == 404


def test_totals_default_to_space_on_disk_not_length(isolated: Path) -> None:
    root = isolated / "Sparse root"
    make_sparse(root / "Hollow" / "preallocated.log", 300 * 1024 * 1024)
    (root / "Solid").mkdir(parents=True)
    (root / "Solid" / "data.bin").write_bytes(b"y" * (8 * 1024 * 1024))
    write_config(isolated, roots=[str(root)])
    with TestClient(app, client=LOCAL) as c:
        assert c.post("/api/scan", json={}).status_code == 202
        for _ in range(100):
            if not c.get("/api/scan").json()["scanning"]:
                break
            time.sleep(0.05)
        key = c.get("/api/roots").json()["roots"][0]["key"]
        by_length = [n["name"] for n in c.get("/api/tree", params={"root": key, "basis": "size"}).json()["children"]]
        by_default = [n["name"] for n in c.get("/api/tree", params={"root": key}).json()["children"]]
        by_disk = [n["name"] for n in c.get("/api/tree", params={"root": key, "basis": "disk"}).json()["children"]]
    assert by_length == ["Hollow", "Solid"]
    assert by_disk == ["Solid", "Hollow"]
    assert by_default == by_disk


def test_roots_report_the_last_scan(scanned: str) -> None:
    with TestClient(app, client=LOCAL) as c:
        body = c.get("/api/roots").json()
    root = body["roots"][0]
    assert root["current"]["files"] == len(FILES) and root["running"] is None and root["failed"] is None
    assert body["scanning"] is False


def test_scan_rejects_unknown_roots(scanned: str) -> None:
    with TestClient(app, client=LOCAL) as c:
        assert c.post("/api/scan", json={"roots": ["nope"]}).status_code == 400
        assert c.post("/api/scan", json={"roots": "c"}).status_code == 400


def test_remote_callers_need_a_token(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app, client=REMOTE) as c:
        assert c.get("/api/roots").status_code == 401
        assert c.get("/api/version").status_code == 200
        assert c.get("/healthz").status_code == 200
        assert c.post("/api/login", json={"password": "x"}).status_code == 503
    monkeypatch.setenv("FOLDER_EXPLORER_PASSWORD", "invented-password")
    monkeypatch.setenv("FOLDER_EXPLORER_TOKEN", "invented-token")
    with TestClient(app, client=REMOTE) as c:
        assert c.post("/api/login", json={"password": "wrong"}).status_code == 401
        token = c.post("/api/login", json={"password": "invented-password"}).json()["token"]
        assert token == "invented-token"
        assert c.get("/api/roots", headers={"Authorization": "Bearer " + token}).status_code == 200
        assert c.get("/api/roots", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_loopback_needs_no_token(isolated: Path) -> None:
    with TestClient(app, client=LOCAL) as c:
        assert c.get("/api/roots").status_code == 200


def test_config_round_trip_and_rejection(isolated: Path) -> None:
    with TestClient(app, client=LOCAL) as c:
        body = c.post("/api/config", json={"remote_access": False, "schedule": "hourly"}).json()
        assert body["config"]["remote_access"] is False and body["config"]["schedule"] == "hourly"
        assert body["remote"]["would_be"] == STATE_OFF
        assert c.post("/api/config", json={"schedule": "sometimes"}).status_code == 400


def test_shell_and_assets_carry_cache_rules(isolated: Path) -> None:
    with TestClient(app, client=LOCAL) as c:
        shell = c.get("/")
        assert shell.headers["cache-control"] == "no-cache, must-revalidate"
        assert "/static/main.js?v=" in shell.text
        js = c.get("/static/main.js")
        assert "immutable" in js.headers["cache-control"] and "./shared/api.js?v=" in js.text
        assert c.get("/favicon.ico").status_code == 200


def test_shell_answers_a_repeat_with_304(isolated: Path) -> None:
    with TestClient(app, client=LOCAL) as c:
        first = c.get("/")
        etag = first.headers["etag"]
        repeat = c.get("/", headers={"If-None-Match": etag})
        assert repeat.status_code == 304 and repeat.content == b""
        assert repeat.headers["etag"] == etag
        assert repeat.headers["cache-control"] == "no-cache, must-revalidate"
        assert c.get("/", headers={"If-None-Match": f'"other", {etag}'}).status_code == 304
        stale = c.get("/", headers={"If-None-Match": 'W/"stale"'})
        assert stale.status_code == 200 and "/static/main.js?v=" in stale.text


def test_bind_follows_the_remote_access_setting_and_the_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = {"port": 8453, "remote_access": False}
    monkeypatch.setattr(app_bind, "password_set", lambda: True)
    assert resolve_bind(cfg, tmp_path).state == STATE_OFF
    assert resolve_bind(cfg, tmp_path).host == "127.0.0.1"
    cfg["remote_access"] = True
    monkeypatch.setattr(app_bind, "password_set", lambda: False)
    no_password = resolve_bind(cfg, tmp_path)
    assert (no_password.state, no_password.host, no_password.scheme) == (STATE_NO_PASSWORD, "127.0.0.1", "http")
    assert not list(tmp_path.iterdir()), "no certificate is made while the app stays on this PC"
    monkeypatch.setattr(app_bind, "password_set", lambda: True)
    own = resolve_bind(cfg, tmp_path)
    assert (own.state, own.host, own.scheme) == (STATE_SELF_SIGNED, "0.0.0.0", "https")
    assert (tmp_path / "cert.pem").is_file() and (tmp_path / "key.pem").is_file()
    assert resolve_bind(cfg, tmp_path).cert == own.cert


def test_a_certificate_not_made_here_is_the_tailnet_one_and_names_the_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "invented.tailnet.ts.net")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=60))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("invented.tailnet.ts.net")]), critical=False)
            .sign(key, hashes.SHA256()))
    (tmp_path / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
    monkeypatch.setattr(app_bind, "password_set", lambda: True)
    cfg = {"port": 8453, "remote_access": True}
    assert resolve_bind(cfg, tmp_path).state == STATE_TAILNET
    assert page_base(cfg, tmp_path) == "https://invented.tailnet.ts.net:8453"


def test_a_window_on_this_pc_opens_the_loopback_address_without_a_tailnet_certificate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_bind, "password_set", lambda: True)
    cfg = {"port": 8453, "remote_access": True}
    assert page_base(cfg, tmp_path) == "https://127.0.0.1:8453"
    monkeypatch.setattr(app_bind, "password_set", lambda: False)
    assert page_base(cfg, tmp_path) == "http://127.0.0.1:8453"
