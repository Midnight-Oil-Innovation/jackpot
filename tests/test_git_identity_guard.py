"""Canary for the session guard in the root conftest.py (Critical Rule 74)."""

import subprocess

import pytest


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_the_guard_fails_when_a_config_gains_an_identity(tmp_path, git_identity_guard):
    snapshot, assert_unchanged, _ = git_identity_guard
    _git(tmp_path, "init", "-q")
    config = tmp_path / ".git" / "config"
    before = snapshot([config])
    assert_unchanged(before)  # untouched passes

    _git(tmp_path, "config", "user.name", "leaked")
    with pytest.raises(AssertionError, match="real repository's .git/config"):
        assert_unchanged(before)


def test_the_guard_fails_when_an_identity_is_removed(tmp_path, git_identity_guard):
    snapshot, assert_unchanged, _ = git_identity_guard
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b.c")
    before = snapshot([tmp_path / ".git" / "config"])
    _git(tmp_path, "config", "--unset", "user.email")
    with pytest.raises(AssertionError):
        assert_unchanged(before)


def test_the_guard_watches_this_repo_and_scripts_jackpot(git_identity_guard):
    _, _, real_config_files = git_identity_guard
    files = real_config_files()
    assert files and all(f.is_file() for f in files)
    assert any(f.parent.parent.name == "scripts_jackpot" for f in files) or len(files) == 1
