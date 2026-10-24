"""Fail the session if any test changed a real repository's git identity.

Tests that `git config user.name ...` rely on `cwd=` to reach their fixture
repo. Anything that overrides that -- git's hook environment (GIT_DIR), a
fixture whose `git init` was skipped under a TMPDIR inside a checkout, a branch
whose conftest predates tests/conftest.py's scrub -- lands the write in the
real `.git/config` instead, silently and permanently: every later commit is
authored "t". Linked worktrees share the common config, so one stale branch
poisons every checkout.

This guard snapshots `user.*` in the config files of this repo and its sibling
scripts_jackpot at session start and asserts they are unchanged at the end.
It reads the files with `git config --file`, which ignores GIT_DIR.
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
            ["git", "config", "--file", str(f), "--get-regexp", r"^user\.(name|email)$"],
            capture_output=True,
            text=True,
            env=_clean_env(),
        )
        snap[f] = proc.stdout  # exit 1 with empty stdout means "no such keys"
    return snap


def assert_identity_unchanged(before: dict[Path, str]) -> None:
    after = identity_snapshot(list(before))
    changed = {f: (before[f], after[f]) for f in before if before[f] != after[f]}
    assert not changed, (
        "a test wrote user.name/user.email into a real repository's .git/config "
        "(before, after): " + repr(changed)
    )


@pytest.fixture(scope="session", autouse=True)
def _real_git_identity_untouched():
    files = real_config_files()
    assert files, "guard found no real git config to watch -- it would pass vacuously"
    before = identity_snapshot(files)
    yield
    assert_identity_unchanged(before)


@pytest.fixture
def git_identity_guard():
    """Hand the guard's functions to the canary in tests/test_git_identity_guard.py.

    A fixture, not an import: `tests.conftest` is ambiguous across this repo's
    several test trees (see git_env_scrub in tests/conftest.py).
    """
    return identity_snapshot, assert_identity_unchanged, real_config_files
