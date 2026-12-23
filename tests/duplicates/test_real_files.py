"""The whole path on real temp files: the real scan, listing and reader agree with each other. Nothing is moved.

A temp folder sits inside AppData, which is hidden and holds programs' data, so
those two exclusions are switched off here and nowhere else; the mover is faked.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from src.duplicates import groups, move, stage
from src.files import winfs
from src.reclaim import recycle, rules
from src.scan import scan_runner, store
from src.search.folder_search import open_scanned
from src.settings import config
from src.settings.roots import resolve_roots
from tests.conftest import write_config

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and share modes")
MB = 1024 * 1024


def test_real_files_are_scanned_compared_grouped_and_checked_for_a_move(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winfs, "is_hidden", lambda attrs: False)
    monkeypatch.setattr(rules, "INSTALLED_UNDER", frozenset())
    monkeypatch.setattr(rules, "protected_folders", lambda: [])
    monkeypatch.setattr(stage, "onedrive_folders", lambda: [])
    top = isolated / "tree"
    body = os.urandom(3 * MB)
    for name, content in (("one/clip.bin", body), ("two/clip.bin", body), ("odd/clip.bin", body[:-1] + b"?")):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(content)
    write_config(isolated, roots=[str(top)], duplicates={"min_mb": 1})
    assert [r["status"] for r in scan_runner.run_scans(None, trigger="test")] == [store.STATUS_OK]

    done = stage.run("test")
    assert done["status"] == store.STATUS_OK, done
    assert (done["counts"]["groups"], done["counts"]["failed"], done["counts"]["skipped"]) == (1, 0, 0)
    roots = resolve_roots(config.load()["roots"])
    with open_scanned(roots) as sources:
        [group] = groups.find(sources, MB, [])
    assert [c.file.parts[-2] for c in group.copies] == ["one", "two"]

    reached: list[list[str]] = []

    def mover(paths: list[str]) -> list[dict[str, str]]:
        reached.append(paths)
        with pytest.raises(OSError):
            os.remove(kept)  # held: nothing can delete it while the others move
        return [{"status": recycle.REFUSED, "reason": "faked"} for _ in paths]

    kept, twin, odd = (str(top / name / "clip.bin") for name in ("one", "two", "odd"))
    refs = [move.Ref(roots[0].key, 1, 1), move.Ref(roots[0].key, 1, 2)]
    answer = move.run(kept, refs, [twin, odd], roots, [], mover=mover)
    assert reached == [[twin]]
    assert [r["reason"] for r in answer["results"]] == ["faked", move.DIFFERENT]
    assert all(Path(p).is_file() for p in (kept, twin, odd))
