"""The browser run's timing log: what one run records, and how many runs it keeps."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from src.no_window import NO_WINDOW
from tests.e2e import _progress_log

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = """\
import pytest

def test_green():
    pass

def test_red():
    assert 1 == 2

def test_left_out():
    pytest.skip("not here")
"""


def test_a_parallel_run_is_appended_whole_by_one_writer(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text(SAMPLE, encoding="utf-8")
    log = tmp_path / "primary" / "e2e-progress.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env[_progress_log.PROGRESS_ENV] = str(log)

    subprocess.run(
        [sys.executable, "-m", "pytest", str(tmp_path / "test_sample.py"), "--rootdir", str(tmp_path),
         "-n", "2", "-p", "tests.e2e._progress_log", "-p", "no:cacheprovider"],
        cwd=ROOT, env=env, capture_output=True, check=False, timeout=120, creationflags=NO_WINDOW)

    text = log.read_text(encoding="utf-8")
    assert text.count(_progress_log.RUN_HEADER) == 1
    assert text.count("] DONE  ") == 3 and "[gw" in text
    assert "] FAILED (call) test_sample.py::test_red" in text and "    | " in text
    assert "] SKIPPED (" in text
    assert "pytest session finished (exit status 1)" in text


def test_only_the_newest_runs_are_kept(tmp_path: Path) -> None:
    log = tmp_path / "e2e-progress.log"
    extra = 3
    for number in range(_progress_log.KEPT_RUNS + extra):
        _progress_log.publish(log, f"{_progress_log.RUN_HEADER} run-{number}\nline of run-{number}\n")

    headers = [line for line in log.read_text(encoding="utf-8").splitlines()
               if line.startswith(_progress_log.RUN_HEADER)]
    assert len(headers) == _progress_log.KEPT_RUNS
    assert headers[0].endswith(f"run-{extra}")
    assert headers[-1].endswith(f"run-{_progress_log.KEPT_RUNS + extra - 1}")
