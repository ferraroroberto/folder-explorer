"""Settings > Data structure: which of this app's own SQLite files are shown.

The reading is the vendored ``src/schema_routes.py``'s: names, types and links,
never a row. Only files this app writes are listed, so another app's index
named by ``email.index_path`` is not one of them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.email.index.schema import own_index_path
from src.email.live.live_index import live_path
from src.scan import store
from src.schema_routes import SchemaDatabase
from src.settings import features

# What the scan index row points at before the first finished scan; no scan writes this name, so it reads "missing".
_NO_INDEX = "none.sqlite3"


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        # Pruned between the listing and the look.
        return 0.0


def _newest_index() -> Path:
    """The newest finished scan index.

    Every root's index has the same tables, so one row stands for all of them.
    It is picked from the index folder and not from the scan history: opening
    the history to ask would write to it.
    """
    folder = store.index_dir()
    return max(folder.glob("*.sqlite3"), key=_modified, default=folder / _NO_INDEX)


def databases(cfg: dict[str, Any]) -> list[SchemaDatabase]:
    """This app's databases as the settings ``cfg`` leave them; a switched-off email block's index is never opened."""
    found = [
        SchemaDatabase("history", "Scan history", store.state_path()),
        SchemaDatabase("scan-index", "Scan index", _newest_index()),
    ]
    if features.enabled(cfg, "email"):
        found.append(SchemaDatabase("email-index", "Email index", own_index_path()))
        found.append(SchemaDatabase("live-mail", "Live mail index", live_path()))
    found.append(SchemaDatabase("usage", "Usage log", store.data_dir() / store.USAGE_DB))
    return found
