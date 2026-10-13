"""Canary and behaviour tests for scripts/hooks/pre-push.

The hook refuses to push any commit that reaches one of the five pitch
documents removed from history on 2026-10-12. Every test here drives the real
entry point -- the script file, in a subprocess, with the invocation shape git
or pre-commit actually uses -- because Critical Rule 74's anchor failure is a
canary that asserts against the pattern object while the loop consuming it is
dead. Asserting `is_purged("immune_platform.md")` would stay green with
`offenders()` gutted.

A denylist is exempt from Rule 74's anti-rot obligation (its entries are
reachable by construction), but the registration test is not: a hook that is
not wired into .pre-commit-config.yaml under the pre-push stage never runs,
and an unrun guard and a clean repo produce the same output.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK = REPO_ROOT / "scripts" / "hooks" / "pre-push"

PURGED = "immune_platform.md"
ZERO = "0" * 40


def _init_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.org"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)


def _commit(root: Path, rel: str, body: str, message: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    subprocess.run(["git", "add", rel], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True)


def _remove(root: Path, rel: str, message: str) -> None:
    subprocess.run(["git", "rm", "-q", rel], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True)


def _run(
    root: Path, *, env_to: str | None = "HEAD", stdin: str = ""
) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(root)}
    if env_to is not None:
        env["PRE_COMMIT_TO_REF"] = env_to
    return subprocess.run(
        [sys.executable, str(HOOK)],
        cwd=root,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def test_clean_history_passes(tmp_path):
    _init_repo(tmp_path)
    _commit(tmp_path, "docs/architecture.md", "fine\n", "docs: architecture")
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr


def test_purged_path_in_the_pushed_tree_is_refused(tmp_path):
    """The canary: an input the hook MUST flag, through the real entry point."""
    _init_repo(tmp_path)
    _commit(tmp_path, f"docs/archived/{PURGED}", "pitch\n", "docs: pitch")
    result = _run(tmp_path)
    assert result.returncode == 1
    assert f"docs/archived/{PURGED}" in result.stderr


def test_add_then_delete_inside_the_range_is_refused(tmp_path):
    """Tip tree is clean and the blob still travels, so probe 2 has to fire."""
    _init_repo(tmp_path)
    _commit(tmp_path, "docs/architecture.md", "fine\n", "docs: architecture")
    _commit(tmp_path, f"docs/{PURGED}", "pitch\n", "docs: pitch")
    _remove(tmp_path, f"docs/{PURGED}", "docs: drop pitch")

    tree = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert PURGED not in tree, "fixture is meant to have a clean tip tree"

    result = _run(tmp_path)
    assert result.returncode == 1
    assert "touches" in result.stderr


def test_an_unenumerated_directory_is_still_refused(tmp_path):
    """Matching is by basename. The file moved twice; a tenth path is not a hole."""
    _init_repo(tmp_path)
    _commit(tmp_path, f"notes/scratch/{PURGED}", "pitch\n", "notes: pitch")
    result = _run(tmp_path)
    assert result.returncode == 1


def test_git_stdin_invocation_shape_is_understood(tmp_path):
    """As a plain .git/hooks/pre-push: four fields on stdin, no pre-commit env."""
    _init_repo(tmp_path)
    _commit(tmp_path, "docs/architecture.md", "fine\n", "base")
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()
    _commit(tmp_path, f"docs/{PURGED}", "pitch\n", "docs: pitch")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()

    line = f"refs/heads/main {head} refs/heads/main {base}\n"
    result = _run(tmp_path, env_to=None, stdin=line)
    assert result.returncode == 1
    assert f"docs/{PURGED}" in result.stderr


def test_a_new_branch_the_remote_has_never_seen_is_checked(tmp_path):
    """remote sha is all-zeros, so the range is `tip --not --remotes`."""
    _init_repo(tmp_path)
    _commit(tmp_path, f"docs/{PURGED}", "pitch\n", "docs: pitch")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout.strip()

    line = f"refs/heads/main {head} refs/heads/main {ZERO}\n"
    result = _run(tmp_path, env_to=None, stdin=line)
    assert result.returncode == 1


def test_unrecognised_stdin_falls_back_rather_than_passing(tmp_path):
    """An unparsable stdin shape must not become a silent pass."""
    _init_repo(tmp_path)
    _commit(tmp_path, f"docs/{PURGED}", "pitch\n", "docs: pitch")
    result = _run(tmp_path, env_to=None, stdin="not a push line at all\n")
    assert result.returncode == 1


def test_hook_is_registered_in_pre_commit_config_under_the_pre_push_stage():
    """Guard the guard: an unwired hook and a clean repo print the same thing."""
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text())
    hooks = [
        hook
        for repo in config["repos"]
        if repo["repo"] == "local"
        for hook in repo["hooks"]
        if "scripts/hooks/pre-push" in hook.get("entry", "")
    ]
    assert len(hooks) == 1, "exactly one local hook must invoke scripts/hooks/pre-push"
    hook = hooks[0]
    assert hook["stages"] == ["pre-push"]
    assert hook.get("always_run") is True
    assert hook.get("pass_filenames") is False
    assert HOOK.exists() and HOOK.stat().st_mode & 0o111, "hook must exist and be executable"
