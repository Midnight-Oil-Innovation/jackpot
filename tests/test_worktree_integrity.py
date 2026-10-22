"""No branch is checked out in two worktrees, and no checkout reports itself bare.

Git refuses to check one branch out twice -- except when the main worktree is
bare, which `find_shared_symref` skips. So `core.bare = true` on a normal
checkout is how `development` ended up in the main checkout and a linked
worktree at once (2026-10-22): the linked one pulled it forward, and the main
checkout's index and files stayed behind its ref. `git worktree list` shows the
main worktree as `bare` with no branch, so a duplicate-branch check alone is
blind to exactly this case; both are checked.
"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def worktree_problems(porcelain: str) -> list[str]:
    """Problems in `git worktree list --porcelain` output; [] when sound."""
    problems = []
    owner = {}
    for block in porcelain.strip().split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value
        path = fields.get("worktree", "?")
        if "bare" in fields:
            problems.append(f"{path} is listed as bare (core.bare=true on a checkout)")
        branch = fields.get("branch")
        if branch:
            if branch in owner:
                problems.append(f"{branch} is checked out in {owner[branch]} and {path}")
            owner[branch] = path
    return problems


def test_two_worktrees_on_one_branch_is_a_problem():
    out = (
        "worktree /r/jackpot\nHEAD aaa\nbranch refs/heads/development\n\n"
        "worktree /r/jackpot_x\nHEAD bbb\nbranch refs/heads/development\n"
    )
    assert worktree_problems(out) == [
        "refs/heads/development is checked out in /r/jackpot and /r/jackpot_x"
    ]


def test_a_bare_main_worktree_is_a_problem_even_with_no_duplicate_branch():
    out = (
        "worktree /r/jackpot\nbare\n\n"
        "worktree /r/jackpot_x\nHEAD bbb\nbranch refs/heads/development\n"
    )
    assert worktree_problems(out) == ["/r/jackpot is listed as bare (core.bare=true on a checkout)"]


def test_distinct_branches_and_detached_heads_are_sound():
    out = (
        "worktree /r/jackpot\nHEAD aaa\nbranch refs/heads/development\n\n"
        "worktree /r/a\nHEAD bbb\nbranch refs/heads/a\n\n"
        "worktree /r/d1\nHEAD ccc\ndetached\n\nworktree /r/d2\nHEAD ccc\ndetached\n"
    )
    assert worktree_problems(out) == []


def test_this_repository_has_sound_worktrees():
    proc = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    assert proc.returncode == 0, proc.stderr
    assert "worktree " in proc.stdout  # canary: a parse of nothing would pass vacuously
    assert worktree_problems(proc.stdout) == []
