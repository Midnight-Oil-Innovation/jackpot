"""Canary for the GIT_* scrub in conftest.py.

The scrub only matters when the suite runs from a git hook, which is exactly
when nobody is watching. Asserting `"GIT_DIR" not in os.environ` from a
hand-run test proves nothing -- it passes whether or not the fixture exists.
So these drive the fixture directly against a deliberately poisoned
environment instead.
"""

import os
import subprocess

import pytest


def test_scrub_removes_every_variable_it_claims_to(git_scrub_internals):
    # The real canary: poison all of them, run the fixture body, require an
    # empty environment. Dropping a name from _LEAKED_GIT_ENV fails here.
    leaked = git_scrub_internals["leaked"]
    monkeypatch = pytest.MonkeyPatch()
    for var in leaked:
        monkeypatch.setenv(var, "/poisoned")
    try:
        git_scrub_internals["scrub"].__wrapped__(monkeypatch)
        leftover = [var for var in leaked if var in os.environ]
        assert leftover == [], f"scrub left {leftover} in the environment"
    finally:
        monkeypatch.undo()


def test_scrub_covers_what_git_actually_exports(git_scrub_internals):
    # Guards the other direction: git grew GIT_QUARANTINE_PATH in 2.11 and
    # could grow another. These are the location-carrying variables git
    # documents as set for hooks; identity ones are intentionally absent.
    required = {
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_WORK_TREE",
        "GIT_PREFIX",
        "GIT_OBJECT_DIRECTORY",
        "GIT_QUARANTINE_PATH",
    }
    assert required <= set(git_scrub_internals["leaked"])
    # Identity is not location. A scrub that took these would strip the
    # author off commits the fixtures make.
    assert not {"GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"} & set(git_scrub_internals["leaked"])


def test_a_fixture_repo_is_addressed_not_the_real_one(tmp_path):
    # The failure this whole fixture exists to stop: with GIT_DIR inherited,
    # `git add` in a tmp repo writes the REAL staged index. Here the autouse
    # scrub has already run, so the add must land in tmp_path's own index.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "canary.txt").write_text("canary\n")
    subprocess.run(["git", "add", "canary.txt"], cwd=tmp_path, check=True)

    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert staged.stdout.splitlines() == ["canary.txt"]
