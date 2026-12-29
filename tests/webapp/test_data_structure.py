"""Settings > Data structure: which databases are listed, and what ``GET /api/schema`` sends and leaves alone."""

from __future__ import annotations

import json
import os
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.webapp.server import app
from src.email.index.schema import own_index_path
from src.email.live.live_index import live_path
from src.files import runtime_files
from src.scan import store
from src.settings import config, data_structure
from tests.conftest import write_config

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("100.64.0.7", 50000)
ROW_VALUE = "a-value-from-a-row"


def _database(path: Path, *, wal: bool = False) -> Path:
    with closing(runtime_files.connect(path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO visits (note) VALUES (?)", (ROW_VALUE,))
        conn.commit()
    return path


def _files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def _paths() -> dict[str, Path]:
    return {database.id: database.path for database in data_structure.databases(config.load())}


def test_the_scan_index_row_is_the_newest_finished_index(isolated: Path) -> None:
    write_config(isolated, roots=[])
    assert _paths()["scan-index"].exists() is False
    folder = store.index_dir()
    older, newer = _database(folder / "c-1.sqlite3"), _database(folder / "d-2.sqlite3")
    _database(folder / "c-3.sqlite3.part")
    os.utime(older, (1_000_000, 1_000_000))
    os.utime(newer, (2_000_000, 2_000_000))
    assert _paths()["scan-index"] == newer


def test_the_email_index_goes_with_the_email_switch(isolated: Path) -> None:
    write_config(isolated, roots=[])
    assert _paths()["email-index"] == own_index_path()
    assert _paths()["live-mail"] == live_path()
    write_config(isolated, roots=[], features={"email": False})
    assert list(_paths()) == ["history", "scan-index", "usage"]


def test_the_route_sends_structure_no_row_no_path_and_creates_no_file(isolated: Path) -> None:
    write_config(isolated, roots=[])
    with TestClient(app, client=LOCAL) as c:
        store.save_search("emails", "Invented", ROW_VALUE)
        # A closed WAL database is the case where a plain read-only open writes -wal and -shm beside the file.
        _database(store.data_dir() / store.USAGE_DB, wal=True)
        _database(store.index_dir() / "c-1.sqlite3")
        before = _files(store.data_dir())
        assert not [name for name in before if name.endswith(("-wal", "-shm"))]
        reply = c.get("/api/schema")
        assert _files(store.data_dir()) == before

    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    found = {entry["id"]: entry for entry in reply.json()["databases"]}
    assert "saved_searches" in [table["name"] for table in found["history"]["tables"]]
    assert [table["name"] for table in found["usage"]["tables"]] == ["visits"]
    assert [table["name"] for table in found["scan-index"]["tables"]] == ["visits"]
    assert (found["email-index"]["state"], found["email-index"]["reason"]) == ("unknown", "missing")
    assert ROW_VALUE not in reply.text and json.dumps(str(isolated))[1:-1] not in reply.text


def test_another_device_needs_to_sign_in(isolated: Path) -> None:
    write_config(isolated, roots=[])
    with TestClient(app, client=REMOTE) as c:
        assert c.get("/api/schema").status_code == 401
