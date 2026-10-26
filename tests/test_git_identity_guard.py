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


def test_the_guard_fails_when_a_config_turns_bare(tmp_path, git_identity_guard):
    snapshot, assert_unchanged, _ = git_identity_guard
    _git(tmp_path, "init", "-q")
    before = snapshot([tmp_path / ".git" / "config"])

    _git(tmp_path, "config", "core.bare", "true")
    with pytest.raises(AssertionError, match=r"core\.bare true"):
        assert_unchanged(before)


def test_the_guard_fails_when_a_config_gains_a_worktree(tmp_path, git_identity_guard):
    snapshot, assert_unchanged, _ = git_identity_guard
    _git(tmp_path, "init", "-q")
    before = snapshot([tmp_path / ".git" / "config"])

    _git(tmp_path, "config", "core.worktree", str(tmp_path / "elsewhere"))
    with pytest.raises(AssertionError, match=r"core\.worktree /"):
        assert_unchanged(before)


def test_the_guard_refuses_a_config_that_is_already_poisoned(tmp_path, git_identity_guard):
    """Unchanged is not the same as sound: the 2026-10-22 flip predated the session."""
    snapshot, assert_unchanged, _ = git_identity_guard
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "core.bare", "true")
    before = snapshot([tmp_path / ".git" / "config"])
    with pytest.raises(AssertionError, match="core.bare"):
        assert_unchanged(before)  # nothing changed since the snapshot, and it still fails


def test_the_guard_reads_a_valueless_bare_as_true(tmp_path, git_identity_guard):
    snapshot, assert_unchanged, _ = git_identity_guard
    _git(tmp_path, "init", "-q")
    config = tmp_path / ".git" / "config"
    config.write_text(config.read_text().replace("bare = false", "bare"))
    with pytest.raises(AssertionError, match="core.bare"):
        assert_unchanged(snapshot([config]))
