"""`needs_docker_or_network` tests skip in the loop's sandbox, run everywhere else.

The loop launches each session under srt, which denies the Docker socket and
proxies outbound network to a 403, and exports JACKPOT_SANDBOXED=1 so the suite
can tell. A marked test is skipped there (so a green sandbox run is reachable)
and runs normally anywhere else. Observed through a real pytest run of a
throwaway test file, not by calling the hook.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

THROWAWAY = """
import pytest

@pytest.mark.needs_docker_or_network
def test_marked():
    pass

def test_unmarked():
    pass
"""


def _run(tmp_path: Path, sandboxed: bool) -> str:
    (tmp_path / "test_throwaway.py").write_text(THROWAWAY)
    env = {k: v for k, v in os.environ.items() if k != "JACKPOT_SANDBOXED"}
    if sandboxed:
        env["JACKPOT_SANDBOXED"] = "1"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "sandbox_skip",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-o",
            "markers=needs_docker_or_network: x",
            "-rs",
            "-q",
            "--rootdir",
            str(tmp_path),
            str(tmp_path / "test_throwaway.py"),
        ],
        env={**env, "PYTHONPATH": str(TESTS_DIR)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def test_a_marked_test_is_skipped_in_the_sandbox(tmp_path):
    out = _run(tmp_path, sandboxed=True)
    assert "1 passed, 1 skipped" in out


def test_a_marked_test_runs_outside_the_sandbox(tmp_path):
    out = _run(tmp_path, sandboxed=False)
    assert "2 passed" in out and "skipped" not in out
