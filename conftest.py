"""Fail the session if any test changed a real repository's git identity or layout.

Tests that `git config user.name ...` rely on `cwd=` to reach their fixture
repo. Anything that overrides that -- git's hook environment (GIT_DIR), a
fixture whose `git init` was skipped under a TMPDIR inside a checkout, a branch
whose conftest predates tests/conftest.py's scrub -- lands the write in the
real `.git/config` instead, silently and permanently: every later commit is
authored "t". Linked worktrees share the common config, so one stale branch
poisons every checkout.

`core.bare` and `core.worktree` are watched alongside `user.*` because a stray
write to either is as silent and as permanent, and does more damage. What wrote
the 2026-10-22 `core.bare = true` is not established (`git init --bare` under a
leaked GIT_DIR was tried and does not do it). `core.bare = true` on a checkout
is the worse of the two: git then treats the main worktree as bare and stops
refusing to check its branch out in a linked one (2026-10-22: `gh pr merge
--delete-branch` put `development` in two worktrees, and the main checkout's
index and files froze behind its ref).
`core.worktree` repoints the main checkout at another worktree's files.

This guard snapshots those keys in the config files of this repo and its
sibling scripts_jackpot at session start, refuses to start if either already
holds `core.bare = true` or any `core.worktree`, and asserts the snapshot is
unchanged at the end. It reads the files with `git config --file`, which
ignores GIT_DIR.
"""

import os
import subprocess
from pathlib import Path

import pytest

pytest_plugins = ["sandbox_skip"]  # tests/ is on pythonpath

_ROOT = Path(__file__).resolve().parent
# Linked worktrees share the common dir's config, so `rev-parse` is the answer
# for both the main checkout and any worktree of it.
_SIBLING = "scripts_jackpot"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def real_config_files() -> list[Path]:
    """`config` of this repo's common dir and of scripts_jackpot, if present."""
    files = []
    for repo in (_ROOT, _ROOT.parent / _SIBLING):
        if not repo.is_dir():
            continue
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            env=_clean_env(),
        )
        if proc.returncode == 0:
            files.append(Path(proc.stdout.strip()) / "config")
    return files


def identity_snapshot(config_files: list[Path]) -> dict[Path, str]:
    snap = {}
    for f in config_files:
        proc = subprocess.run(
            [
                "git",
                "config",
                "--file",
                str(f),
                "--get-regexp",
                r"^(user\.(name|email)|core\.(bare|worktree))$",
            ],
            capture_output=True,
            text=True,
            env=_clean_env(),
        )
        snap[f] = proc.stdout  # exit 1 with empty stdout means "no such keys"
    return snap


def assert_not_poisoned(snap: dict[Path, str]) -> None:
    """A checkout's shared config never legitimately says bare or points elsewhere."""
    bad = {}
    for f, text in snap.items():
        for line in text.splitlines():
            key, _, value = line.partition(" ")
            if key == "core.worktree" or (
                key == "core.bare" and value.lower() in ("", "true", "yes", "on", "1")
            ):
                bad.setdefault(f, []).append(line)
    assert not bad, (
        "a real repository's .git/config carries core.bare=true or core.worktree, "
        "which makes git treat the main checkout as bare or read another worktree's "
        "files; unset it before running anything else: " + repr(bad)
    )


def assert_identity_unchanged(before: dict[Path, str]) -> None:
    after = identity_snapshot(list(before))
    changed = {f: (before[f], after[f]) for f in before if before[f] != after[f]}
    assert not changed, (
        "a test wrote user.*, core.bare or core.worktree into a real repository's "
        ".git/config (before, after): " + repr(changed)
    )
    assert_not_poisoned(after)


@pytest.fixture(scope="session", autouse=True)
def _real_git_identity_untouched():
    files = real_config_files()
    assert files, "guard found no real git config to watch -- it would pass vacuously"
    before = identity_snapshot(files)
    assert_not_poisoned(before)
    yield
    assert_identity_unchanged(before)


@pytest.fixture
def git_identity_guard():
    """Hand the guard's functions to the canary in tests/test_git_identity_guard.py.

    A fixture, not an import: `tests.conftest` is ambiguous across this repo's
    several test trees (see git_env_scrub in tests/conftest.py).
    """
    return identity_snapshot, assert_identity_unchanged, real_config_files
