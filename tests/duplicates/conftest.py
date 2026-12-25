"""A config with a 1 MB threshold over the invented drive, and a way to scan it and run Duplicates on it."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

from src.duplicates import groups, stage
from src.scan import store
from src.scan.index import Index, open_index
from tests.conftest import write_config
from tests.duplicates.invented import DRIVE, ONEDRIVE, Files
from tests.unit.reclaim.invented import MB, ROOT, scanned


@pytest.fixture()
def dupes_config(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    write_config(isolated, roots=[ROOT], duplicates={"min_mb": 1})
    monkeypatch.setattr(stage, "onedrive_folders", lambda: ONEDRIVE)
    return isolated


@pytest.fixture()
def run(dupes_config: Path) -> Callable[..., dict[str, Any]]:
    """Scan the drive and run Duplicates over it; ``scan=False`` reuses the last scan."""

    def go(d: Files, scan: bool = True) -> dict[str, Any]:
        if scan:
            scanned(d)
        d.opens.clear()
        return stage.run("test", lister=d.list_dir, opener=d.opener)

    return go


def found() -> list[groups.Group]:
    """The groups as the view would list them, from the current index and the stored hashes."""
    scan = store.current_index("q")
    assert scan is not None
    index = Index(open_index(store.index_dir() / scan["index_file"]))
    try:
        return groups.find([(DRIVE, index)], MB, ONEDRIVE, [])
    finally:
        index.conn.close()


def names(group: groups.Group) -> list[str]:
    return ["/".join(c.file.parts[1:]) for c in group.copies]
