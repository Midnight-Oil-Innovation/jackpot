"""Canary for the GIT_* scrub in conftest.py.

The scrub only matters when the suite runs from a git hook, which is exactly
when nobody is watching. Asserting `"GIT_DIR" not in os.environ` from a
hand-run test proves nothing -- it passes whether or not the fixture exists.
So this drives the scrub directly against a deliberately poisoned environment
instead.
"""

import os
import subprocess

# Spelled out here rather than read from conftest, so the scrub is checked
# against an independent list: dropping a name from _LEAKED_GIT_ENV, or
# failing to add one git grows (GIT_QUARANTINE_PATH arrived in 2.11), fails
# the test below.
_GIT_EXPORTS_TO_HOOKS = (
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_WORK_TREE",
    "GIT_PREFIX",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_INDEX_VERSION",
    "GIT_QUARANTINE_PATH",
)
_GIT_IDENTITY = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME")


def test_scrub_removes_every_variable_git_exports_to_hooks(git_env_scrub, monkeypatch):
    for var in _GIT_EXPORTS_TO_HOOKS:
        monkeypatch.setenv(var, "/poisoned")

    git_env_scrub(monkeypatch)

    leftover = [var for var in _GIT_EXPORTS_TO_HOOKS if var in os.environ]
    assert leftover == [], f"scrub left {leftover} in the environment"


def test_scrub_keeps_git_identity(git_env_scrub, monkeypatch):
    # Identity is not location. A scrub that took these would strip the
    # author off commits the fixtures make.
    for var in _GIT_IDENTITY:
        monkeypatch.setenv(var, "Canary")

    git_env_scrub(monkeypatch)

    assert [os.environ.get(var) for var in _GIT_IDENTITY] == ["Canary"] * len(_GIT_IDENTITY)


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
