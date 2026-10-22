# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""Every tracked ``test_*.py`` is reachable by a pytest run that CI performs.

A test file outside ``testpaths`` does not fail — it is silent, which is
indistinguishable from passing. ``backend/tests/auth/test_guards.py`` sat there
from 2026-08-29 to 2026-10-22 with 3 of its 5 tests failing and 2 asserting the
pre-M2-B1 authorization ladder, and nothing anywhere went red. The narrowed
``testpaths`` entry that excluded it (``backend/tests/storage``) recorded the
problem in a comment, which is the other way a defect survives: written down,
and checked by nothing.

This is the check. It reads ``testpaths`` from ``pyproject.toml`` rather than
restating it, so widening or narrowing that list cannot silently disagree with
the guard.
"""

from __future__ import annotations

import pathlib
import subprocess
import tomllib

REPO = pathlib.Path(__file__).resolve().parents[1]

# A tracked test_*.py may sit outside the root testpaths only for a reason that
# is itself checkable. Each entry names the thing that makes it true, and
# test_the_exemptions_are_still_reachable asserts that thing still holds — an
# exemption whose justification has evaporated reads as a live rule while
# covering nothing (Critical Rule 74).
EXEMPT_PREFIXES = {
    "pipelines/tests/": (
        "separate pytest project: pipelines/ is not a uv workspace member, so it "
        "carries its own pyproject.toml testpaths and is run by the pipelines-test "
        "job in .github/workflows/test.yml"
    ),
}

EXEMPT_FILES = {
    "backend/backend/credentials/test_helpers.py": (
        "not a test module — helpers imported BY tests, whose name happens to "
        "match test_*.py. Collected by nothing on purpose."
    ),
}


def _tracked_test_files() -> list[str]:
    # Not scripts/check_operator_strings.py's tracked_files() nor gen_status.py's
    # copy, though both run this same command: each swallows CalledProcessError
    # and answers [], which is exactly the silent-green that
    # test_the_listing_is_not_empty exists to catch. ``check=True`` is the point
    # of duplicating it.
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [
        p
        for p in out.split("\0")
        if p.endswith(".py") and pathlib.PurePosixPath(p).name.startswith("test_")
    ]


def _root_testpaths() -> list[str]:
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return config["tool"]["pytest"]["ini_options"]["testpaths"]


def _under(path: str, testpath: str) -> bool:
    """Whether ``path`` is collected by the ``testpaths`` entry ``testpath``.

    One definition of "under" because there are two callers that have to agree:
    the orphan check quantifies over roots, its dead-entry mirror quantifies
    over files, and a second spelling of this predicate is the shape Critical
    Rule 73 is about.
    """
    root = testpath.rstrip("/")
    return path == root or path.startswith(root + "/")


def _uncollected(test_files: list[str], testpaths: list[str]) -> set[str]:
    """The test files no entry in ``testpaths`` reaches.

    Exemptions are deliberately NOT applied here: the canary needs a function
    that answers only the structural question, so that an exemption cannot be
    what makes the canary pass.
    """
    return {f for f in test_files if not any(_under(f, t) for t in testpaths)}


def test_the_listing_is_not_empty() -> None:
    """Guard the guard. ``git ls-files`` returning nothing — wrong cwd, no git,
    a flag change — makes every assertion below vacuously true, and a repo with
    no orphans looks exactly like a listing that found no files at all.

    A floor rather than ``> 0``: a partial listing fails the same way as an
    empty one, just less obviously.
    """
    tracked = _tracked_test_files()
    assert len(tracked) > 100, (
        f"only {len(tracked)} tracked test_*.py found, which is too few to be "
        "real — the listing is broken, not the tree"
    )


def test_every_testpath_entry_still_holds_tests() -> None:
    """A ``testpaths`` entry pointing at a moved directory collects nothing and
    says nothing, which is this same defect from the other side.
    """
    tracked = _tracked_test_files()
    for entry in _root_testpaths():
        assert any(_under(f, entry) for f in tracked), (
            f"testpaths names {entry!r}, which holds no tracked test_*.py. "
            "Either the directory moved and the entry is dead, or the entry is "
            "a typo — both collect nothing silently."
        )


def test_no_tracked_test_file_sits_outside_testpaths() -> None:
    orphans = {
        f
        for f in _uncollected(_tracked_test_files(), _root_testpaths())
        if f not in EXEMPT_FILES and not f.startswith(tuple(EXEMPT_PREFIXES))
    }
    assert not orphans, (
        "these test files are collected by no pytest run:\n  "
        + "\n  ".join(sorted(orphans))
        + "\n\nAdd the directory to testpaths in pyproject.toml, move the file "
        "under one that is already there, or — if it is not a test module — add "
        "it to EXEMPT_FILES here with the reason."
    )


def test_the_check_can_actually_fail() -> None:
    """Canary, through the same function the check above calls.

    Asserting against the prefix logic directly would stay green with the loop
    in _uncollected gutted, which is the failure mode of every test that reads
    its own repository.
    """
    planted = "backend/backend/nowhere/test_planted_canary.py"
    testpaths = _root_testpaths()

    assert _uncollected([planted], testpaths) == {planted}
    # And the real roots are genuinely matched, so the function is not simply
    # returning everything it is handed.
    assert _uncollected(["tests/test_permissions.py"], testpaths) == set()


def test_the_exemptions_are_still_reachable() -> None:
    tracked = set(_tracked_test_files())

    # Asked of the tracked listing, not the filesystem: only tracked files ever
    # reach _uncollected, so an exempt path that exists on disk but is untracked
    # is exempting nothing while reading as a live rule.
    for path, reason in EXEMPT_FILES.items():
        assert path in tracked, (
            f"EXEMPT_FILES lists {path}, which is no longer a tracked test_*.py. "
            f"Delete the entry — a dead exemption reads as a granted one. ({reason})"
        )

    for prefix, reason in EXEMPT_PREFIXES.items():
        assert any(f.startswith(prefix) for f in tracked), (
            f"EXEMPT_PREFIXES lists {prefix}, which now matches no tracked test "
            f"file. Delete the entry. ({reason})"
        )

    # The pipelines exemption is only true while that project really does
    # declare its own testpaths and CI really does run them.
    pipelines_config = tomllib.loads(
        (REPO / "pipelines" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert pipelines_config["tool"]["pytest"]["ini_options"]["testpaths"], (
        "pipelines/ no longer declares testpaths, so pipelines/tests/ is not "
        "collected by anything and its EXEMPT_PREFIXES entry is false."
    )
    workflow = (REPO / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    assert "pipelines-test:" in workflow, (
        "the pipelines-test CI job is gone, so pipelines/tests/ runs nowhere "
        "and its EXEMPT_PREFIXES entry is false."
    )
